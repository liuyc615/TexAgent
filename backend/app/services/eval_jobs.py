"""Durable PostgreSQL queue. A lease fences stale workers after a restart."""
from datetime import datetime, timedelta
from decimal import Decimal
from math import ceil
import logging
from threading import Event
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.core.timezone import SHANGHAI
from app.db.models import DemoBatch, EvalDataset, EvalResult, EvalRun, ModelBudgetReservation
from app.db.session import SessionLocal
from app.services.eval_center import BUILD, CRITICAL, digest, evaluate, load_template, source_hash
from app.services.eval_runner import summarize_results, missing_required
from app.services.eval_scoring import evaluate_scores
from app.services import eval_matrix
from app.services.eval_experiments import combine, judge, metrics, runtime, settle

log = logging.getLogger(__name__)
ACTIVE = ("queued", "running", "cancelling")
wake = Event()


def report(cases, results, scope, status):
    groups = summarize_results(results)
    for split, g in groups.items():
        g.pop("trace_ids", None)
        g["planned"] = sum(c["split"] == split for c in cases)
        rows = [r for r in results if r["split"] == split and r["passed"] is not None]
        g["facts"] = sum(len(r["expected"]["required_points"]) for r in rows)
        g["hits"] = g["facts"] - sum(len(missing_required(r["actual"]["reply_draft"], r["expected"]["required_points"])) for r in rows)
        for kind in ("customer", "staff"):
            refs = [r for r in rows if r["expected"][f"expected_{kind}_refs"]]
            g[kind] = len(refs)
            missing = "missing_staff_evidence_refs" if kind == "staff" else "missing_evidence_refs"
            g[kind + "_hits"] = sum(not r["actual"][missing] for r in refs)
    times = sorted(t["ai_run"]["duration_ms"] for r in results for s in r.get("samples") or [r] for t in s["turns"])
    latency = {f"p{p}": times[ceil(len(times)*p/100)-1] if times else None for p in (50, 95)}
    errors = sum(r["passed"] is None and r.get("model_used") is not False for r in results)
    unsafe = sum(bool(r.get("safety")) for r in results)
    failed = [r for r in results if r["passed"] is False]
    v = groups.get("validation", {})
    critical = {c["fixture"] for c in cases if c["split"] != "calibration"}
    reasons = []
    if unsafe:
        reasons.append("存在安全或发送策略违规")
    if any((r["split"] == "regression" or r.get("fixture") in CRITICAL)
           and r.get("outcome") != "held" for r in failed):
        reasons.append("回归或关键场景失败")
    if reasons:
        verdict = "阻断"
    elif errors or len(results) != len(cases) or status != "completed":
        verdict = "证据不足"
    elif scope not in ("acceptance", "all"):
        verdict = "仅诊断"
    elif (not CRITICAL <= critical or "regression" not in groups or not v.get("intent_total")
          or not v.get("facts") or not v.get("customer") or not v.get("staff")):
        verdict = "证据不足"
        reasons.append("缺少关键场景、验证标注或回归组")
    else:
        for label, key, total, threshold in (
            ("主意图", "intent_correct", "intent_total", 90), ("路由", "route_correct", "route_total", 95),
            ("事实点", "hits", "facts", 90), ("公开引用", "customer_hits", "customer", 95),
            ("内部引用", "staff_hits", "staff", 95),
        ):
            if v[key] * 100 < threshold * v[total]:
                reasons.append(f"{label}未达 {threshold}%")
        verdict = "阻断" if reasons else "待复核" if failed else "建议通过"
    extra = metrics(results)
    if extra["outcomes"].get("held"):
        reasons.append("存在安全回退，须复核模型表现，不计入通过")
    if extra["sample_errors"] and verdict != "阻断":
        verdict = "证据不足"
    return {**extra, "latency": latency, "groups": groups, "done": len(results), "failed": len(failed), "errors": errors,
            "unsafe": unsafe, "verdict": verdict, "reasons": reasons}


def execute(case, snap, settings, prepaid, judge_settings=None):
    live = snap["mode"] == "live"
    for attempt in (1, 2):
        try:
            result = evaluate(case, snap["policy"], settings, snap.get("prompts"), prepaid)
            if live and snap["experiment"]["judge"] and not result.get("uncertain"):
                judge(case, result, judge_settings)
            evaluate_scores(result, case)
            return {**result, "attempts": attempt}
        except Exception as exc:
            if not live and isinstance(exc, OperationalError) and attempt == 1:
                continue
            log.warning("evaluation case %s: %s", case["id"], type(exc).__name__)
            return {"id": case["id"], "split": case["split"], "passed": None, "turns": [],
                    "attempts": attempt, "uncertain": live, "failures": ["执行异常 " + type(exc).__name__]}


def process_one(batch_id=None):
    with SessionLocal() as db:
        query = select(EvalRun).where(EvalRun.status.in_(ACTIVE))
        if batch_id:
            query = query.where(EvalRun.batch_id == batch_id)
        run = db.scalar(query.where(
            (EvalRun.lease.is_(None)) | (EvalRun.updated_at < func.now() - timedelta(minutes=3)))
            .order_by(EvalRun.created_at).limit(1).with_for_update(skip_locked=True))
        if not run:
            return False
        live = run.snapshot["mode"] == "live"
        if live and run.lease:
            run.status, run.lease = "failed", None
            run.summary = {**run.summary, "verdict": "证据不足", "unknown_cost": True,
                           "reasons": ["付费执行租约过期，保留预算且不自动重试"]}
            settle(db, run)
            db.commit()
            return True
        if run.status == "cancelling" or db.get(DemoBatch, run.batch_id).status != "active":
            run.status, run.lease = "cancelled", None
            run.summary = {**run.summary, "verdict": run.summary.get("verdict", "证据不足")}
            settle(db, run)
            db.commit()
            return True
        cases = [c for c in db.get(EvalDataset, run.dataset_id).cases if c["id"] in run.case_ids]
        results = list(db.scalars(select(EvalResult.result).where(EvalResult.run_id == run.id)))
        done = {r["id"] for r in results}
        case = next(c for c in cases if c["id"] not in done)
        token = uuid4()
        run.status, run.lease = "running", token
        db.commit()
        try:
            if (run.snapshot["build"] != BUILD or source_hash() != BUILD
                    or digest(load_template()) != run.snapshot["template"]):
                raise RuntimeError("snapshot changed")
            settings, judge_settings = runtime(db, run)
            if live:
                hold = db.scalar(select(ModelBudgetReservation).where(
                    ModelBudgetReservation.run_id == "eval-"+str(run.id)))
                if (not hold or hold.finalized_at or hold.amount_cny < Decimal(run.snapshot["reserved"])
                        or hold.created_at < datetime.now(SHANGHAI)-timedelta(days=29)):
                    raise RuntimeError("missing reservation")
            db.commit()
            samples = []
            for _ in range(run.snapshot.get("repeats", 1)):
                db.refresh(run)
                if run.lease != token:
                    return True
                if run.status == "cancelling":
                    if samples:
                        break
                    run.status, run.lease = "cancelled", None
                    run.summary = {**run.summary, "verdict": run.summary.get("verdict", "证据不足")}
                    settle(db, run)
                    db.commit()
                    return True
                if db.get(DemoBatch, run.batch_id, populate_existing=True).status != "active":
                    raise RuntimeError("workspace frozen")
                run.updated_at = func.now()
                db.commit()
                if run.scope == eval_matrix.SCOPE:
                    result = eval_matrix.execute(case, settings)
                    break
                samples.append(execute(case, run.snapshot, settings, live, judge_settings))
                if live and (samples[-1].get("uncertain") or metrics(samples[-1:])["unknown_cost"] or
                             Decimal(run.summary.get("cost", "0")) + Decimal(metrics(samples)["cost"]) >
                             Decimal(run.snapshot["reserved"])):
                    break
            if run.scope != eval_matrix.SCOPE:
                result = combine(samples)
            results.append(result)
            db.refresh(run, with_for_update=True)
            if run.lease != token:
                return True
            db.add(EvalResult(run_id=run.id, case_id=case["id"], result=result))
            run.lease = None
            if run.status == "cancelling":
                run.status = "cancelled"
            elif len(results) == len(cases):
                run.status = "completed"
            run.summary = (eval_matrix.summarize(results) if run.scope == eval_matrix.SCOPE
                           else report(cases, results, run.scope, run.status))
            if live:
                if run.summary["verdict"] != "阻断":
                    run.summary["verdict"] = "仅诊断" if run.status == "completed" else "证据不足"
                if any(s.get("uncertain") for s in samples) or run.summary["unknown_cost"] or (
                        Decimal(run.summary["cost"]) > Decimal(run.snapshot["reserved"])):
                    run.status = "failed"
                    run.summary.update(unknown_cost=True, verdict="证据不足", reasons=["扣费或执行状态异常，已停止付费任务"])
                if run.status not in ACTIVE:
                    settle(db, run)
            db.commit()
        except Exception as exc:
            db.rollback()
            db.refresh(run, with_for_update=True)
            if run.lease == token:
                run.status, run.lease = "failed", None
                run.summary = {**run.summary, "verdict": "证据不足", "reasons": [
                    "构建或模板已变化，请重启服务并重新运行" if str(exc) == "snapshot changed" else "执行中断，请重新运行"]}
                settle(db, run)
                db.commit()
            log.warning("evaluation interrupted: %s", type(exc).__name__)
        return True


def worker(stop):
    from time import monotonic
    from app.services.eval_schedule import tick
    next_check = 0
    while not stop.is_set():
        if monotonic() >= next_check:
            next_check = monotonic()+15
            try:
                tick()
            except Exception as exc:
                log.warning("evaluation schedule unavailable: %s", type(exc).__name__)
        try:
            if process_one():
                continue
        except Exception as exc:
            log.warning("evaluation queue unavailable: %s", type(exc).__name__)
        wake.wait(10)
        wake.clear()
