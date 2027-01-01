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
        return [s.deepseek_base_url]
    urls = [v.strip().rstrip("/") for v in s.model_endpoints.split(",")]
    if provider == "bailian":
        # Workspace-specific domains must be explicitly authorized by the server.
        allowed = [v for v in urls if urlsplit(v).scheme == "https"
                   and not urlsplit(v).username and not urlsplit(v).query
                   and not urlsplit(v).fragment and not urlsplit(v).port
                   and (urlsplit(v).hostname or "").endswith(".maas.aliyuncs.com")
                   and urlsplit(v).path == "/compatible-mode/v1"]
        return list(dict.fromkeys(["https://dashscope.aliyuncs.com/compatible-mode/v1", *allowed]))
    if provider == "ollama":
        return [v for v in urls if urlsplit(v).scheme in ("http", "https") and not urlsplit(v).username
                and not urlsplit(v).query and not urlsplit(v).fragment
                and urlsplit(v).hostname in ("localhost", "127.0.0.1", "::1")]
    return [v for v in urls if v.startswith("https://") and not urlsplit(v).username
            and not urlsplit(v).query and not urlsplit(v).fragment]


def folders(kind):
    return sorted(p.name for p in ROOT.iterdir() if p.is_dir() and p.resolve().parent == ROOT.resolve()
                  and (((p / "config.json").is_file() and any(p.glob("*.safetensors"))
                        and (p / "modules.json").exists() == (kind == "embedding"))
                       or (kind == "reranker" and (p / "model_int8.onnx").is_file()))) if ROOT.exists() else []


def inherited(s):
    def item(kind, name, model, enabled, **extra):
        return dict(kind=kind, name=name, model=model, enabled=enabled, default=True, **extra)

    return {
        "chat": item("chat", "DeepSeek", s.deepseek_model, s.ai_mode == "live", provider="deepseek",
                     endpoint=s.deepseek_base_url, inherit_key=True,
                     **{k: str(getattr(s, v)) if getattr(s, v) is not None else None for k, v in PRICES.items()}),
        "embedding": item("embedding", s.embedding_model.split("/")[-1],
                          Path(s.embedding_model_path or s.embedding_model).name, s.embedding_mode == "local", provider="local"),
        "reranker": item("reranker", "本地重排序", Path(s.reranker_model_path or "未部署").name,
                         s.reranker_mode == "local", provider="local"),
    }


def catalog(s, saved):
    items = inherited(s)
    for key, value in saved.items():
        items[key] = {**items.get(key, {}), **value}
    return items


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
    else:
        if form.kind != "chat" and not (form.provider in ("ollama", "openai") and form.kind == "embedding"):
            reject("供应商不支持此类型")
        if form.endpoint not in endpoints(s, form.provider):
            reject("请使用服务端允许的 API 地址")
        if form.provider == "ollama":
            p.update(input_price="0", output_price="0")
        elif secret := form.key.get_secret_value().strip():
            if not secret.isascii() or not secret.isprintable():
                reject("密钥格式不正确")
            p["encrypted"] = cipher(s).encrypt(secret.encode()).decode()
            p["inherit_key"] = False
        elif old and old["endpoint"] == form.endpoint and (old.get("encrypted") or old.get("inherit_key")):
            p.update({k: old[k] for k in ("encrypted", "inherit_key") if k in old})
        else:
            reject("新增模型或更换地址时需要填写密钥")
    return p


def profile_secret(s, p):
    if p.get("inherit_key"):
        return s.deepseek_api_key
    try:
        return SecretStr(cipher(s).decrypt(p["encrypted"].encode()).decode())
    except InvalidToken:
        reject("密钥无法解密，请重新设置", 409)


def masked_key(s, p):
    if not (p.get("inherit_key") or p.get("encrypted")):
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
                                        embedding_model=p["model"], embedding_endpoint=""))
    if p["endpoint"] not in endpoints(s, p["provider"]):
        reject("模型地址已不在允许列表中", 409)
    if p["provider"] == "ollama":
        key = SecretStr("ollama")
    else:
        key = profile_secret(s, p)
    prices = {}
    for field, attr in PRICES.items():
        value = Decimal(p[field]) if p.get(field) is not None else None
        ceiling = getattr(s, attr)
        if field.endswith("budget") and ceiling is not None and value is not None:
            value = min(value, ceiling)
        prices[attr] = value
    if kind == "embedding":
        cloud = p["provider"] == "openai"
        if cloud and (s.ai_mode != "live" or not all(prices[v] for v in
                ("deepseek_input_cny_per_million", "deepseek_message_budget_cny", "deepseek_rolling_budget_cny"))):
            reject("云端向量需要 live 模式、正数单价及两项预算", 409)
        suffix = "@" + sha256(p["endpoint"].encode()).hexdigest()[:12] if cloud or p["endpoint"] != "http://127.0.0.1:11434/v1" else ""
        return s.model_copy(update=dict(embedding_mode="local", embedding_endpoint=p["endpoint"],
            embedding_request_model=p["model"], embedding_model=p["provider"] + "/" + p["model"] + suffix, embedding_key=key if cloud else SecretStr(""),
            embedding_price=prices["deepseek_input_cny_per_million"],
            embedding_limit=prices["deepseek_message_budget_cny"], embedding_rolling=prices["deepseek_rolling_budget_cny"]))
    if prices["deepseek_cached_input_cny_per_million"] is None:
        prices["deepseek_cached_input_cny_per_million"] = prices["deepseek_input_cny_per_million"]
    return s.model_copy(update=dict(chat_provider=p["provider"], deepseek_model=p["model"],
        deepseek_base_url=p["endpoint"], deepseek_api_key=key, **prices))


def resolve_models(db, batch_id, s):
    if not isinstance(db, Session) or not batch_id:
        return s
    row = db.get(ModelLibrary, batch_id)
    if row:
        for p in sorted(row.profiles.values(), key=lambda item: item.get("kind") == "chat"):
            if p.get("default") and p.get("enabled") and "provider" in p:
                try:
                    s = apply_profile(s, p)
                except HTTPException:
                    # A missing file or revoked endpoint must not prevent a manager from repairing it.
                    # Never silently use a different provider.
                    disabled = {"chat": dict(deepseek_api_key=SecretStr(""), deepseek_model=p["model"],
                                             chat_provider=p["provider"]),
                                "embedding": dict(embedding_mode="mock"),
                                "reranker": dict(reranker_mode="off")}
                    s = s.model_copy(update=disabled[p["kind"]])
    return s
