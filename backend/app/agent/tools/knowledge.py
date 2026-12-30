import time
from typing import NamedTuple

from app.agent.policy import batch_policy
from app.agent.runtime import WorkflowRuntime
from app.agent.state import WorkflowState
from app.services import service_guidance, specifications
from app.services.knowledge_search import search


class KnowledgeResult(NamedTuple):
    evidence: list[dict]
    references: list[str]
    staff_references: list[str]
    trace: dict
    spec_check: dict


def search_query_for_intent(message: str, intent: str, query_rewrite_enabled: bool = True) -> str:
    if not query_rewrite_enabled:
        return message.strip()
    intent_terms = {
        "cert": (
            "检测报告申请 订单 检测项目 核实报告 版本 有效期 可提供范围"
            if service_guidance.is_report(message)
            else "认证范围 证书 目标市场 认证名称 型号 人工核对"
        ),
        "after_sales": "售后 退换货 赔付 受理 问题描述 照片 样布标签 客服核实",
        "quality": (
            "缩水 洗涤条件 测试前后尺寸 留样 复核 标准"
            if any(term in message for term in ("缩水", "水洗", "洗后", "尺寸"))
            else "色差 色偏 染色 样卡 留样 同一光源 对比图 复核"
        ),
    }
    return f"{message.strip()} {intent_terms.get(intent, '')}".strip()


def query_knowledge(
    ctx: WorkflowRuntime, state: WorkflowState, entities: dict, capture_call: bool
) -> KnowledgeResult:
    db = ctx.db
    batch = state["batch"]
    message = state["message"]
    steps = state.get("plan_steps")
    spec_check = {}
    evidence = []
    references = []
    staff_references = []
    product_id = entities.get("product_id")
    policy = batch_policy(batch)
    search_query = search_query_for_intent(
        message.content, state["intent"], policy.get("query_rewrite_enabled", True)
    )
    search_started = time.perf_counter()
    search_settings = ctx.settings_for(batch.id, batch_policy(batch))
    if ctx.force_mock and not db.info.get("experiment_settings"):
        search_settings = search_settings.model_copy(
            update={
                "embedding_mode": "mock",
                "reranker_mode": "off",
                "retrieval_mode": "keyword",
                "embedding_endpoint": "",
            }
        )
    found = search(
        db, batch, search_query, product_id, search_settings, color_code=entities.get("color_code")
    )
    knowledge_trace = found.trace()
    if capture_call:
        db.info["evaluation_candidates"] = [c.ref.split("#")[0] for c in found.candidates]
        db.info["evaluation_degraded"] = bool(found.error)
        db.info["evaluation_ranking"] = {
            "query": search_query,
            "depth": search_settings.reranker_top_n if found.mode == "hybrid" else 20,
            "degraded": bool(found.error),
            "status": found.rerank_status,
            "ms": found.elapsed_ms,
            "error": found.error,
            "fingerprint": found.fingerprint,
            "items": [
                {
                    k: c[k]
                    for k in (
                        "reference",
                        "rank",
                        "rrf_rank",
                        "rerank_score",
                        "lexical_score",
                        "cosine_score",
                    )
                }
                for c in knowledge_trace["candidates"]
            ],
        }
    knowledge_trace["search_ms"] = round((time.perf_counter() - search_started) * 1000, 2)
    knowledge_trace["vector_requested"] = search_settings.embedding_mode == "local"
    if (steps or state["intent"] == "spec") and product_id:
        spec_check = specifications.assess(found, product_id, message.content)
        knowledge_trace.update(
            {k: spec_check[k] for k in ("requested_fields", "missing_fields", "conflict_fields")}
        )
    for rank, hit in enumerate(found.hits, 1):
        evidence.append(
            {
                "kind": "knowledge",
                "status": "ok",
                **hit.metadata(rank),
                "field_names": spec_check.get("by_ref", {}).get(hit.ref, []),
                "approved": specifications.supported(hit),
                "lexical_score": hit.lexical,
                "cosine_score": hit.cosine,
                "visibility": getattr(hit.version, "visibility", None),
                "body": hit.text,
                "product_id": hit.version.product_id,
                "imported": hit.chunk is not None,
                "manual": getattr(hit.version, "source_type", None) == "manual",
                "search_mode": found.mode,
                "degraded": bool(found.error),
            }
        )
        if state["intent"] != "quality":
            references.append(hit.ref)
    if not found.hits:
        evidence.append(
            {
                "kind": "knowledge",
                "status": "not_found",
                "search_mode": found.mode,
                "degraded": bool(found.error),
            }
        )
    if state["intent"] == "quality":
        staff_found = search(
            db,
            batch,
            search_query,
            product_id,
            search_settings,
            scope="internal",
            color_code=entities.get("color_code"),
        )
        for hit in staff_found.hits:
            staff_references.append(hit.ref)
        evidence.extend(
            {
                "kind": "knowledge",
                "status": "ok",
                "visibility": "internal",
                **hit.metadata(rank),
                "lexical_score": hit.lexical,
                "cosine_score": hit.cosine,
                "body": hit.text,
                "product_id": hit.version.product_id,
                "imported": hit.chunk is not None,
                "manual": getattr(hit.version, "source_type", None) == "manual",
                "search_mode": staff_found.mode,
                "degraded": bool(staff_found.error),
            }
            for rank, hit in enumerate(staff_found.hits, 1)
        )
    return KnowledgeResult(evidence, references, staff_references, knowledge_trace, spec_check)
