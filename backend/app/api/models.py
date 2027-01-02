from datetime import datetime
from time import monotonic
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.agent import test_chat, test_rank
from app.core.config import get_settings
from app.core.timezone import SHANGHAI
from app.db.models import DemoBatch, KnowledgeJob, KnowledgeVersion, ModelLibrary
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.services.ai_options import model_settings
from app.services.authorization import record
from app.services.embeddings import encode_texts
from app.services.knowledge_index import index_published
from app.services.model_library import (Profile, apply_profile, catalog, endpoints, folders, inherited,
                                       masked_key, normalize, reject)

router = APIRouter(prefix="/ai/models", tags=["AI models"])


class Change(BaseModel):
    action: Literal["save", "delete", "toggle", "default", "test"]
    revision: int
    id: str = ""
    profile: Profile | None = None
    confirm: bool = False


@router.get("")
def library(actor: Actor = Depends(require("config:read")), db: Session = Depends(get_db)):
    s = get_settings()
    row = db.get(ModelLibrary, actor.batch.id)
    items = []
    for key, p in catalog(s, row.profiles if row else {}).items():
        safe = {k: v for k, v in p.items() if k not in ("encrypted", "inherit_key")}
        mask = masked_key(s, p)
        safe.update(id=key, builtin=key in inherited(s), has_key=bool(mask), masked_key=mask)
        items.append(safe)
    return dict(items=items, revision=row.revision if row else 0, folders={k: folders(k) for k in ("embedding", "reranker")},
                endpoints={k: endpoints(s, k) for k in ("deepseek", "openai", "bailian", "ollama")})


def probe_vector(settings):
    if settings.embedding_mode != "local" or not encode_texts(["模型连接测试"], settings):
        reject("无法生成 512 维向量，请检查模型和运行环境", 409)


def rebuild(db, batch_id, settings):
    if db.scalar(select(KnowledgeJob.id).where(KnowledgeJob.batch_id == batch_id,
            KnowledgeJob.status.in_(["running", "queued", "partial"]))):
        reject("请先完成进行中或部分失败的索引任务", 409)
    probe_vector(settings)
    drafts = db.scalars(select(KnowledgeVersion).where(
        KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.status == "draft").with_for_update()).all()
    for draft in drafts:
        if draft.index_state in ("queued", "running"):
            reject("仍有索引任务，请稍后再切换", 409)
        if draft.index_profile == "hybrid":
            draft.prepared_hash = None
            draft.index_state = "pending"
    try:
        return index_published(db, batch_id, settings)
    except RuntimeError:
        reject("重建失败，请检查向量模型和索引任务。已保留原配置", 409)


@router.post("")
def change(body: Change, actor: Actor = Depends(require("config:write")), db: Session = Depends(get_db)):
    bid = actor.batch.id
    if body.action != "test":
        if db.scalar(select(DemoBatch.status).where(DemoBatch.id == bid).with_for_update()) != "active":
            reject("当前批次已冻结", 409)
    s = get_settings()
    row = db.get(ModelLibrary, bid, populate_existing=True)
    if body.revision != (row.revision if row else 0):
        reject("模型已变更，请刷新后重试", 409)
    saved = dict(row.profiles) if row else {}
    items = catalog(s, saved)
    key = body.id or uuid4().hex
    old = items.get(key)
    if not old and (body.id or body.action != "save"):
        reject("模型不存在", 404)
    count = None
    if body.action == "test":
        start = monotonic()
        runtime = apply_profile(s, old)
        if old["provider"] == "openai" and not body.confirm:
            reject("请确认测试费用")
        if old["kind"] == "chat":
            if not body.confirm:
                reject("请确认测试费用")
            return test_chat(actor, db, model_settings(runtime, actor.batch.policy))
        if old["kind"] == "reranker":
            result = test_rank(runtime.model_copy(update={"embedding_mode":"local"}))
        else:
            probe_vector(runtime)
            result = dict(elapsed_ms=round((monotonic() - start) * 1000))
        record(db, actor, "model_test", "model", key)
        db.commit()
        return result
    if body.action == "save":
        if not body.profile:
            reject("请填写模型信息")
        data = normalize(s, body.profile, old)
        if any(k != key and p["name"].casefold() == data["name"].casefold() for k, p in items.items()):
            reject("该模型名称已存在")
        if old and old["default"] and not body.confirm:
            reject("请确认修改当前默认模型")
        if old and old["default"] and old["kind"] == "embedding":
            candidate = apply_profile(s, data)
            if not old["enabled"] or (old["model"], old.get("endpoint", "")) != (data["model"], data["endpoint"]):
                count = rebuild(db, bid, candidate)
            elif key == "embedding" and "provider" not in saved.get(key, {}):
                # A label edit must retain the inherited index identifier.
                data = {k: data[k] for k in ("name", "description")}
        if old and old["default"] and old["kind"] == "reranker" and (not old["enabled"] or old["model"] != data["model"]):
            test_rank(apply_profile(s, data).model_copy(update={"embedding_mode": "local"}))
        metadata = dict(enabled=True, default=False, creator=actor.user.display_name,
                        created_at=datetime.now(SHANGHAI).isoformat())
        if old:
            metadata = {k: old[k] for k in metadata if k in old}
        if old and old["default"]:
            if old["kind"] == "chat":
                apply_profile(s, data)
            metadata["enabled"] = True
        saved[key] = {**metadata, **data}
    elif body.action == "default":
        if not body.confirm or not old["enabled"] or old["default"]:
            reject("请选择已启用的其他模型并确认")
        runtime = apply_profile(s, old)
        if old["kind"] == "embedding":
            count = rebuild(db, bid, runtime)
        elif old["kind"] == "reranker":
            test_rank(runtime.model_copy(update={"embedding_mode": "local"}))
        elif not all([runtime.deepseek_api_key.get_secret_value(), runtime.deepseek_message_budget_cny,
                      runtime.deepseek_rolling_budget_cny, runtime.deepseek_input_cny_per_million is not None,
                      runtime.deepseek_output_cny_per_million is not None]):
            reject("请先配置密钥、价格和两项预算")
        for k, p in items.items():
            if p["kind"] == old["kind"]:
                saved[k] = {**p, "default": k == key}
    elif body.action == "toggle" and old["default"] and old["enabled"]:
        if not body.confirm:
            reject("请确认停用默认模型", 409)
        saved[key] = {**saved.get(key, {}), "enabled": False, "default": False}
    elif old["default"]:
        reject("请先切换默认模型", 409)
    elif body.action == "delete":
        if key in inherited(s):
            reject("服务端预置模型仅可停用")
        del saved[key]
    else:
        if not old["enabled"] and old["kind"] == "chat":
            apply_profile(s, old)
        saved[key] = {**old, "enabled": not old["enabled"]}
    if not row:
        row = ModelLibrary(batch_id=bid)
        db.add(row)
    row.revision, row.profiles = body.revision + 1, saved
    record(db, actor, "model_" + body.action, "model", key, {"revision": row.revision})
    db.commit()
    return dict(id=key, revision=body.revision + 1, indexed=count)
