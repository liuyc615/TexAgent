"""Frozen experiments, conservative run-level accounting and diagnostic scoring."""
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from time import perf_counter
from typing import Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.timezone import SHANGHAI
from app.db.models import ModelBudgetReservation, ModelLibrary
from app.schemas import StrictRequest
from app.services import eval_query_rewrite, eval_ranking, eval_scoring, knowledge_reranker, model_budget
from app.services.ai_options import model_settings
from app.services.deepseek import DeepSeekClient
from app.services.eval_center import digest, snapshot
from app.agent.tools.knowledge import RULE_VERSION
from app.services.model_library import apply_profile, catalog


class Experiment(StrictRequest):
    query_rewrite_enabled: bool | None = Field(default=None, strict=True)
    rerank: bool = Field(default=False, strict=True)
    name: str | None = Field(default=None, max_length=80)
    mode: Literal["mock", "live"] = "mock"
    model_id: str | None = Field(default=None, max_length=100)
    repeats: int = Field(default=1, ge=1, le=5, strict=True)
    retrieval: Literal["keyword", "vector", "hybrid"] = "keyword"
    top_k: int | None = Field(default=None, ge=1, le=10)
    threshold: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    ttl: int | None = Field(default=None, ge=5, le=120)
    reply_prompt: str | None = Field(default=None, max_length=1000)
    intent_prompt: str | None = Field(default=None, max_length=1000)
    judge: bool = False
    judge_model_id: str | None = Field(default=None, min_length=1, max_length=100)


def judge_runtime(db, workspace, exp):
    if exp.judge_model_id and not exp.judge:
        reject("请先启用模型裁判")
    if not exp.judge:
        return None, None
    config = Experiment(mode="live", model_id=exp.judge_model_id or exp.model_id)
    settings = resolve(db, workspace, config)
    return settings, identity(settings, config)


def reject(message):
    raise HTTPException(409, {"code": "EVAL_EXPERIMENT", "message": message})


def resolve(db, workspace, exp):
    s = get_settings()
    library = db.get(ModelLibrary, workspace)
    profiles = catalog(s, library.profiles if library else {})
    live = exp.mode == "live"
    if live:
        profile = profiles.get(exp.model_id)
        if not profile or profile["kind"] != "chat" or not profile["enabled"]:
            reject("请选择已启用的对话模型")
        s = apply_profile(s, profile)
        if s.ai_mode != "live":
            reject("请选择已启用且配置完整的真实模型")
        if not s.deepseek_api_key.get_secret_value().strip() or not s.deepseek_message_budget_cny or not s.deepseek_rolling_budget_cny:
            reject("请先配置模型凭据、单轮预算和滚动预算")
        prices = (s.deepseek_input_cny_per_million, s.deepseek_cached_input_cny_per_million, s.deepseek_output_cny_per_million)
        if any(p is None or p < 0 for p in prices) or (s.chat_provider != "ollama" and (not prices[0] or not prices[2])):
            reject("模型单价不完整，不能启动真实评测")
    elif exp.judge or exp.reply_prompt or exp.intent_prompt or exp.model_id:
        reject("Mock 不执行提示词或模型裁判")
    if exp.retrieval != "keyword":
        saved = next((p for p in profiles.values()
                      if p["kind"] == "embedding" and p.get("default") and p.get("enabled")), None)
        if saved:
            if saved.get("provider") != "local":
                reject("评测向量检索仅允许本机模型")
            s = apply_profile(s, saved)
        if s.embedding_mode != "local" or s.embedding_endpoint:
            reject("需要配置本地 512 维向量模型")
    if exp.rerank:
        rank = next((p for p in profiles.values() if p["kind"] == "reranker"
                     and p.get("default") and p.get("enabled")), None)
        if rank:
            s = apply_profile(s, rank)
    if exp.rerank and (exp.retrieval != "hybrid" or not knowledge_reranker.configured(s)):
        reject("重排序需要混合检索及已启用的本地重排模型")
    return s.model_copy(update={"ai_mode": exp.mode, "embedding_endpoint": "",
        "embedding_mode": "mock" if exp.retrieval == "keyword" else "local",
        "retrieval_mode": exp.retrieval, "reranker_mode": "local" if exp.rerank else "off"})


def identity(s, exp):
    info = {"embedding": s.embedding_model if exp.retrieval != "keyword" else None,
            "cosine": s.knowledge_min_cosine, "default_k": s.knowledge_top_k,
            "default_threshold": s.knowledge_min_lexical_score}
    if exp.rerank:
        info.update(rerank=True, pool=s.reranker_top_n, rerank_timeout=s.reranker_timeout_ms,
                    reranker_threads=s.reranker_threads, ranker=digest(s.reranker_model_path))
    if exp.mode == "live":
        info.update(provider=s.chat_provider, model=s.deepseek_model,
                    endpoint_digest=digest(s.deepseek_base_url), unit=str(s.deepseek_message_budget_cny),
                    prices=[str(v) for v in (s.deepseek_input_cny_per_million,
                            s.deepseek_cached_input_cny_per_million, s.deepseek_output_cny_per_million)],
                    rolling=str(s.deepseek_rolling_budget_cny), max_tokens=s.deepseek_max_tokens,
                    temperature=s.deepseek_temperature, timeout=s.deepseek_timeout_seconds,
                    understanding=s.deepseek_enable_understanding)
    return info


def experiment_snapshot(db, batch, workspace_policy, exp, cases):
    s = resolve(db, batch.id, exp)
    snap = snapshot(batch, workspace_policy)
    policy = snap["policy"]
    for field, value in (("knowledge_top_k", exp.top_k), ("knowledge_min_lexical_score", exp.threshold),
                         ("context_ttl_minutes", exp.ttl)):
        if value is not None:
            policy[field] = value
    if exp.query_rewrite_enabled is not None:
        policy["query_rewrite_enabled"] = exp.query_rewrite_enabled
    prompts = {}
    turns = sum(len(c["turns"]) for c in cases) * exp.repeats
    if turns > 1200:
        reject("单次实验最多执行 1200 轮")
    if exp.mode == "live":
        if workspace_policy:
            for key in ("understanding_enabled", "generation_enabled",
                        "intent_confidence", "temperature", "max_tokens", "timeout_seconds", "retry_enabled"):
                if key in batch.policy:
                    policy[key] = batch.policy[key]
            prompts = dict(batch.configuration.get("ai_instructions", {}))
        for key, value in (("reply_instructions", exp.reply_prompt), ("intent_instructions", exp.intent_prompt)):
            if value is not None:
                prompts[key] = value.strip()
    judge_settings, judge_info = judge_runtime(db, batch.id, exp)
    judge_count = len(cases)*exp.repeats if exp.judge else 0
    snap["judge_runtime"] = judge_info
    snap["planner_scorer"]="dag-execution-1"
    snap["quality_version"] = eval_scoring.VERSION
    snap["rewrite_rules"] = RULE_VERSION
    if any(c.get("expected", {}).get("query_rewrite") for c in cases):
        snap["rewrite_version"] = eval_query_rewrite.VERSION
    snap["quality_targets"] = eval_scoring.TARGETS
    snap["same_model"] = bool(judge_info and judge_info["model"] == s.deepseek_model
                              and judge_info["provider"] == s.chat_provider)
    limit = turns * s.deepseek_message_budget_cny if exp.mode == "live" else Decimal(0)
    if judge_settings:
        limit += judge_count * judge_settings.deepseek_message_budget_cny
        if limit > judge_settings.deepseek_rolling_budget_cny:
            reject("超出裁判滚动预算")
    if limit > 0 and (limit > s.deepseek_rolling_budget_cny or limit >= 1000000):
        reject(f"任务需预留 {limit} 元，超出预算。请缩小范围或减少重复次数")
    snap.update(mode=exp.mode, retrieval=exp.retrieval, experiment=exp.model_dump(),
                runtime=identity(s, exp), prompts=prompts, repeats=exp.repeats,
                turns=turns, reserved=str(limit), workspace_policy=workspace_policy,
                external_calls=turns*(6 if policy.get("retry_enabled", True) else 3)+judge_count
                if exp.mode == "live" else 0)
    return snap


def runtime(db, run):
    snap = run.snapshot
    exp = Experiment(**snap.get("experiment", {}))
    s = resolve(db, run.batch_id, exp)
    if snap.get("runtime") and identity(s, exp) != snap["runtime"]:
        raise RuntimeError("snapshot changed")
    judge_settings, info = judge_runtime(db, run.batch_id, exp)
    if snap.get("judge_runtime") != info:
        raise RuntimeError("judge snapshot changed")
    return model_settings(s, snap["policy"]), judge_settings


def reserve(db, run):
    if run.snapshot["mode"] != "live":
        return
    amount = Decimal(run.snapshot["reserved"])
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": model_budget._LOCK_ID})
    used = db.scalar(select(func.sum(ModelBudgetReservation.amount_cny)).where(
        ModelBudgetReservation.created_at >= datetime.now(SHANGHAI)-timedelta(days=model_budget.WINDOW_DAYS))) or 0
    limits = [Decimal(run.snapshot["runtime"]["rolling"])]
    if run.snapshot.get("judge_runtime"):
        limits.append(Decimal(run.snapshot["judge_runtime"]["rolling"]))
    if used + amount > min(limits):
        reject("滚动预算余额不足，请缩小评测范围")
    db.add(ModelBudgetReservation(run_id="eval-"+str(run.id), amount_cny=amount))


def settle(db, run):
    if run.snapshot["mode"] != "live":
        return
    reservation = db.scalar(select(ModelBudgetReservation).where(
        ModelBudgetReservation.run_id == "eval-"+str(run.id)).with_for_update())
    if reservation and not reservation.finalized_at:
        if not run.summary.get("unknown_cost") and run.status != "failed":
            reservation.amount_cny = Decimal(run.summary.get("cost", "0"))
        else:
            reservation.amount_cny = max(reservation.amount_cny, Decimal(run.summary.get("cost", "0")))
        reservation.finalized_at = datetime.now(SHANGHAI)


def judge(case, result, settings):
    raw = result["turns"][-1].get("model_draft")
    if not raw:
        result["judge_skipped"] = "无可评分的末轮模型原稿"
        return
    data = eval_scoring.judge_input(case, raw)
    call = DeepSeekClient(settings).request_stage(
        "eval_judge", eval_scoring.PROMPT, data, eval_scoring.Assessment,
        deadline=perf_counter()+settings.deepseek_timeout_seconds,
        budget_remaining=settings.deepseek_message_budget_cny, retry=False)
    result["judge"] = (eval_scoring.restore(result, call.value.model_dump(), data)
                       if isinstance(call.value, eval_scoring.Assessment) else None)
    result["judge_call"] = call.metadata()


def combine(samples):
    selected = next((r for r in samples if r.get("outcome") == "failed"), None)
    selected = selected or next((r for r in samples if r["passed"] is False),
                    next((r for r in samples if r["passed"] is None), samples[0]))
    out = dict(selected)
    out["safety"] = sorted({v for r in samples for v in r.get("safety", [])})
    out["samples"] = samples if len(samples) > 1 else []
    out["unstable"] = len({(r["passed"], r.get("actual", {}).get("route"),
                           r.get("actual", {}).get("reply_draft")) for r in samples}) > 1
    return out


def metrics(rows):
    samples = [s for r in rows for s in (r.get("samples") or [r])]
    turns = [t for s in samples for t in s["turns"]]
    calls = [c for t in turns for c in t.get("calls_llm", [])]
    calls.extend(s["judge_call"] for s in samples if s.get("judge_call"))
    billed = [c for c in calls if c["attempted"]]
    known = sum((Decimal(c["estimated_cost_cny"]) for c in billed if c["estimated_cost_cny"] is not None), Decimal(0))
    rag = [s for s in samples if s.get("expected", {}).get("expected_customer_refs") and s["turns"]]
    memory = [s for s in samples if len(s["turns"]) > 1]
    reranked = [t for t in turns if (t.get("ranking") or {}).get("status") == "applied"]
    sample_count = len(samples)
    passed_count = sum(s["passed"] is True for s in samples)
    cost_value = known if not any(c["estimated_cost_cny"] is None for c in billed) else None
    return {"quality": eval_scoring.summarize(samples),
            "outcomes": dict(Counter(s["outcome"] for s in samples if "outcome" in s)),
            "query_rewrite": {"version": eval_query_rewrite.VERSION, "metrics": eval_query_rewrite.summarize(rows)},
            "ranking": eval_ranking.summarize(rows),
            "rerank_before": eval_ranking.summarize(rows, before=True),
            "rerank_after": eval_ranking.summarize([{"id": r["id"], "turns": [
                t for t in r["turns"] if (t.get("ranking") or {}).get("status") == "applied"
            ]} for r in samples]),
            "rerank_applied": len(reranked),
            "rerank_fallback": sum((t.get("ranking") or {}).get("status") == "fallback" for t in turns),
            "rule_only": sum(s.get("model_used") is False for s in samples),
            "attempted": len(billed), "stages": dict(Counter(c["stage"] for c in billed)),
            "input_tokens": sum(c["input_tokens"] for c in billed),
            "output_tokens": sum(c["output_tokens"] for c in billed),
            "fallbacks": sum(c["status"] != "succeeded" for c in calls if c["stage"] != "eval_judge"),
            "unknown_cost": cost_value is None,
            "cost": str(known),
            "cost_per_sample": str(cost_value / sample_count) if cost_value is not None and sample_count else None,
            "cost_per_passed": str(cost_value / passed_count) if cost_value is not None and passed_count else None,
            "cost_per_100": str(cost_value * Decimal(100) / sample_count) if cost_value is not None and sample_count else None,
            "pass_rate": passed_count / sample_count if sample_count else None,
            "unstable": sum(r.get("unstable", False) for r in rows),
            "samples": sample_count, "sample_passed": passed_count,
            "rag": len(rag), "candidate_hits": sum(set(s["expected"]["expected_customer_refs"]) <=
                set(s["turns"][-1].get("candidates", [])) for s in rag),
            "adopted_hits": sum(set(s["expected"]["expected_customer_refs"]) <=
                set(s["turns"][-1].get("adopted", [])) for s in rag),
            "memory": len(memory), "memory_passed": sum(s["passed"] is True for s in memory),
            "sample_errors": sum(s["passed"] is None for s in samples)}
