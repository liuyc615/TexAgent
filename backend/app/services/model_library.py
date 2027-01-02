"""Resolve batch models without putting secrets in workspace or workflow state."""
import os
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.orm import Session

from app.db.models import ModelLibrary

ROOT = (Path.cwd() if os.environ.get("TEXAGENT_MANAGED_DEV") == "1" else Path(__file__).resolve().parents[2]) / "models"
PRICES = dict(cached_price="deepseek_cached_input_cny_per_million", input_price="deepseek_input_cny_per_million", output_price="deepseek_output_cny_per_million",
              message_budget="deepseek_message_budget_cny", rolling_budget="deepseek_rolling_budget_cny")


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: Literal["deepseek", "openai", "bailian", "local", "ollama"]
    kind: Literal["chat", "embedding", "reranker"]
    name: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=100)
    endpoint: str = Field(default="", max_length=300)
    description: str = Field(default="", max_length=300)
    key: SecretStr = Field(default=SecretStr(""), max_length=2048)
    input_price: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=8)
    cached_price: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=8)
    output_price: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=8)
    message_budget: Decimal | None = Field(default=None, gt=0, max_digits=16, decimal_places=8)
    rolling_budget: Decimal | None = Field(default=None, gt=0, max_digits=16, decimal_places=8)


def reject(message, status=422):
    raise HTTPException(status, {"code": "MODEL_CONFIGURATION", "message": message})


def endpoints(s, provider):
    if provider == "deepseek":
        return ["https://api.deepseek.com"]
    if provider == "bailian":
        return ["https://dashscope.aliyuncs.com/compatible-mode/v1"]
    if provider == "ollama":
        return ["http://127.0.0.1:11434/v1"]
    if provider == "openai":
        return ["https://api.openai.com/v1"]
    return []


def endpoint_allowed(provider, value):
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        parts.port
    except ValueError:
        return False
    if parts.username or parts.password or parts.query or parts.fragment:
        return False
    if provider == "deepseek":
        return parts.scheme == "https" and host == "api.deepseek.com" and parts.path in ("", "/") and parts.port is None
    if provider == "bailian":
        return (parts.scheme == "https" and parts.port is None and parts.path == "/compatible-mode/v1"
                and (host == "dashscope.aliyuncs.com" or host.endswith(".maas.aliyuncs.com")))
    if provider == "openai":
        return parts.scheme == "https" and host == "api.openai.com" and parts.path == "/v1" and parts.port is None
    if provider == "ollama":
        return parts.scheme in ("http", "https") and host in ("localhost", "127.0.0.1", "::1")
    return False


def folders(kind):
    return sorted(p.name for p in ROOT.iterdir() if p.is_dir() and p.resolve().parent == ROOT.resolve()
                  and (((p / "config.json").is_file()
                        and ((any(p.glob("*.safetensors"))
                              and (p / "modules.json").exists() == (kind == "embedding"))
                             or (kind == "embedding" and (p / "model.onnx").is_file()
                                 and (p / "vocab.txt").is_file())))
                       or (kind == "reranker" and (p / "model_int8.onnx").is_file()))) if ROOT.exists() else []


def inherited(s):
    def item(kind, name, model, enabled, **extra):
        return dict(kind=kind, name=name, model=model, enabled=enabled, default=True, **extra)

    result = {
        "chat": item("chat", "DeepSeek", "deepseek-flash", False, provider="deepseek",
                      endpoint="https://api.deepseek.com", inherit_key=False,
                      cached_price=None, input_price=None, output_price=None,
                      message_budget=None, rolling_budget=None),
    }
    embedding_models = folders("embedding")
    if "bge-small-zh-v1.5" in embedding_models:
        result["embedding"] = item(
            "embedding", "bge-small-zh-v1.5", "bge-small-zh-v1.5", True,
            provider="local", embedding_id="BAAI/bge-small-zh-v1.5",
        )
    reranker_models = folders("reranker")
    if reranker_models:
        result["reranker"] = dict(
            kind="reranker", name="本地重排序", model=reranker_models[0],
            enabled=False, default=False, provider="local",
        )
    return result


def catalog(s, saved):
    items = inherited(s)
    for key, value in saved.items():
        items[key] = {**items.get(key, {}), **value}
    return {k: p for k, p in items.items() if "provider" in p}


def cipher(s):
    try:
        return Fernet(s.model_encryption_key.get_secret_value().encode())
    except ValueError:
        reject("请先在服务端配置 MODEL_ENCRYPTION_KEY", 409)


def normalize(s, form, old):
    p = form.model_dump(mode="json", exclude={"key"})
    if old and (old["kind"], old["provider"]) != (form.kind, form.provider):
        reject("编辑时不能改变模型类型或供应商")
    if form.provider == "local":
        if form.kind == "chat" or form.model not in folders(form.kind):
            reject("请选择服务器 models 目录中已安装的模型")
        p["endpoint"] = ""
        if form.kind == "embedding" and form.model == "bge-small-zh-v1.5":
            p["embedding_id"] = "BAAI/bge-small-zh-v1.5"
    else:
        if form.kind != "chat" and not (form.provider in ("ollama", "openai") and form.kind == "embedding"):
            reject("供应商不支持此类型")
        if not endpoint_allowed(form.provider, form.endpoint):
            reject("API 地址不在供应商允许范围内")
        if form.provider == "ollama":
            p.update(input_price="0", output_price="0")
        elif secret := form.key.get_secret_value().strip():
            if not secret.isascii() or not secret.isprintable():
                reject("密钥格式不正确")
            p["encrypted"] = cipher(s).encrypt(secret.encode()).decode()
            p["inherit_key"] = False
        elif old and old.get("endpoint") == form.endpoint and old.get("encrypted"):
            p["encrypted"] = old["encrypted"]
            p["inherit_key"] = False
        else:
            reject("新增模型或更换地址时需要填写密钥")
    return p


def profile_secret(s, p):
    if not p.get("encrypted"):
        reject("请先在模型配置页填写密钥", 409)
    try:
        return SecretStr(cipher(s).decrypt(p["encrypted"].encode()).decode())
    except InvalidToken:
        reject("密钥无法解密，请重新设置", 409)


def masked_key(s, p):
    if not p.get("encrypted"):
        return None
    try:
        value = profile_secret(s, p).get_secret_value().strip()
    except HTTPException:
        return None
    if not value:
        return None
    prefix = "sk-" if value.startswith("sk-") else ""
    suffix = value[-4:] if len(value) >= len(prefix) + 10 else ""
    return prefix + "******" + suffix


def apply_profile(s, p):
    kind = p["kind"]
    if p["provider"] == "local":
        if p["model"] not in folders(kind):
            reject("本地模型目录不可用", 409)
        path = str(ROOT / p["model"])
        if kind == "reranker":
            return s.model_copy(update=dict(reranker_mode="local", reranker_model_path=path))
        return s.model_copy(update=dict(embedding_mode="local", embedding_model_path=path,
                                        embedding_model=p.get("embedding_id", p["model"]), embedding_endpoint=""))
    if not endpoint_allowed(p["provider"], p["endpoint"]):
        reject("模型地址不在供应商允许范围内", 409)
    if p["provider"] == "ollama":
        key = SecretStr("ollama")
    else:
        key = profile_secret(s, p)
    prices = {}
    for field, attr in PRICES.items():
        value = Decimal(p[field]) if p.get(field) is not None else None
        prices[attr] = value
    if kind == "embedding":
        cloud = p["provider"] == "openai"
        if cloud and (
            not key.get_secret_value().strip()
            or not all(prices[v] for v in (
                "deepseek_input_cny_per_million", "deepseek_message_budget_cny",
                "deepseek_rolling_budget_cny",
            ))
        ):
            reject("云端向量需要模型密钥、正数单价及两项预算", 409)
        suffix = "@" + sha256(p["endpoint"].encode()).hexdigest()[:12] if cloud or p["endpoint"] != "http://127.0.0.1:11434/v1" else ""
        return s.model_copy(update=dict(embedding_mode="local", embedding_endpoint=p["endpoint"],
            embedding_request_model=p["model"], embedding_model=p.get("embedding_id", p["provider"] + "/" + p["model"] + suffix), embedding_key=key if cloud else SecretStr(""),
            embedding_price=prices["deepseek_input_cny_per_million"],
            embedding_limit=prices["deepseek_message_budget_cny"], embedding_rolling=prices["deepseek_rolling_budget_cny"]))
    if prices["deepseek_cached_input_cny_per_million"] is None:
        prices["deepseek_cached_input_cny_per_million"] = prices["deepseek_input_cny_per_million"]
    if not key.get_secret_value().strip():
        reject("请先在模型配置页录入模型密钥", 409)
    if any(prices[name] is None for name in (
        "deepseek_input_cny_per_million", "deepseek_cached_input_cny_per_million",
        "deepseek_output_cny_per_million", "deepseek_message_budget_cny",
        "deepseek_rolling_budget_cny",
    )):
        reject("请先在模型配置页填写价格和两项预算", 409)
    if p["provider"] != "ollama" and (not prices["deepseek_input_cny_per_million"] or not prices["deepseek_output_cny_per_million"]):
        reject("请填写正数输入和输出单价", 409)
    return s.model_copy(update=dict(ai_mode="live", chat_provider=p["provider"], deepseek_model=p["model"],
        deepseek_base_url=p["endpoint"], deepseek_api_key=key, **prices))


def resolve_models(db, batch_id, s):
    if not isinstance(db, Session) or not batch_id:
        return s
    row = db.get(ModelLibrary, batch_id)
    profiles = catalog(s, row.profiles if row else {})
    for p in sorted(profiles.values(), key=lambda item: item.get("kind") == "chat"):
        if p.get("default") and p.get("enabled") and "provider" in p:
            try:
                s = apply_profile(s, p)
            except HTTPException:
                continue
    return s
