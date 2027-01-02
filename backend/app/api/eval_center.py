"""Manager-only APIs for immutable offline runs."""
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, StrictInt
from app.services.eval_calibration import calibration, targets
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.human import _action, _operation
from app.db.models import AuditLog, EvalDataset, EvalResult, EvalRun, IdempotencyRecord
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.schemas import EvaluationCaseReviewRequest, StrictRequest
from app.services.eval_center import BUILD, SAMPLE, digest, parse_dataset, load_template, workspace_hash as source_hash
from app.services.eval_experiments import Experiment, experiment_snapshot, reserve, settle
from app.services.eval_jobs import ACTIVE, wake
from app.services import eval_matrix
from app.services.eval_scoring import report_quality

router = APIRouter(prefix="/batches/{batch_id}/ai/evaluations", tags=["Evaluation center"])


class Action(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)


class Dataset(Action):
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")
    jsonl: str | None = Field(default=None, max_length=500000)
    builtin: Literal["default", "memory", "quality", "agent", "planner-paraphrase", "rewrite", "safety"] = "default"


class Start(Action):
    dataset_id: UUID
    scope: Literal["calibration", "acceptance", "all", "rerun", "memory", "rag", "rewrite", "safety"]
    experiment: Experiment = Experiment()
    confirm_cost: bool = Field(default=False, strict=True)
    budget_cny: str | None = Field(default=None, pattern=r"^\d{1,6}(?:\.\d{1,12})?$")
    workspace_policy: bool = False
    preview_digest: str | None = None
    parent_id: UUID | None = None


class Baseline(Action):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")
    previous: UUID | None = None


class Review(EvaluationCaseReviewRequest):
    category: str = Field(min_length=1, max_length=40)


def reject(message, status=409):
    raise HTTPException(status, {"code": "EVALUATION_ERROR", "message": message})


def read(batch_id: UUID, actor: Actor = Depends(require("config:read"))):
    if actor.batch.id != batch_id or actor.batch.purpose != "demo":
        reject("仅支持当前演示工作区", 403)
    return actor


def write(actor: Actor = Depends(read), db: Session = Depends(get_db)):
    actor.require("config:write")
    db.refresh(actor.batch, with_for_update=True)
    if actor.batch.status != "active":
        reject("工作区已冻结")
    return actor


def owned(db, actor, model, key):
    row = db.get(model, key)
    if (not row or row.batch_id != actor.batch.id
            or (model is EvalDataset and "grades" in row.cases[0])):
        reject("记录不存在", 404)
    return row


def action(db, actor, op, body, **extra):
    old = _action(actor, db, op, body.action_id, {**body.model_dump(mode="json"), **extra})
    return old.resource_id if old else None


def save(db, actor, op, body, key, **details):
    item = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, op),
                                                     IdempotencyRecord.key == body.action_id))
    item.resource_id = str(key)
    db.add(AuditLog(batch_id=actor.batch.id, actor_id=actor.user.id, actor_role=actor.user.role,
                    action_id=body.action_id, action_type=op, resource_type="eval_center",
                    resource_id=str(key), result="succeeded", details=details, created_at=func.clock_timestamp()))
    db.commit()
    return {"id": str(key)}


def describe(dataset):
    cases = dataset.cases
    return {"id": dataset.id, "name": dataset.name, "digest": dataset.digest,
            "planner": bool(cases) and all(c.get("schema_version") == 3 for c in cases),
            "counts": {"safety": sum("safety" in c.get("tags", []) for c in cases),
                       "memory": sum(len(c["turns"]) > 1 for c in cases),
                       "rag": sum("knowledge" in c["expected"]["required_queries"] for c in cases),
                       "rewrite": sum(bool(c["expected"].get("query_rewrite")) for c in cases),
                       "agent": sum(c.get("schema_version") == 3 or bool(c["expected"].get("plan_steps")) for c in cases),
                       "quality": sum(bool(c["expected"].get("reference_answer")) for c in cases)},
            "created_at": dataset.created_at, "total": len(dataset.cases),
            "splits": {k: sum(c["split"] == k for c in dataset.cases)
                       for k in ("calibration", "validation", "regression")}}


def brief(run):
    return {"id": run.id, "scope": run.scope, "status": run.status, "created_at": run.created_at,
            "baseline": run.baseline, "baseline_id": run.baseline_id, "parent_id": run.parent_id,
            "dataset_id": run.dataset_id, "total": len(run.case_ids), "summary": run.summary,
            "snapshot": run.snapshot}


@router.get("/datasets")
def datasets(actor=Depends(read), db: Session = Depends(get_db)):
    return {"items": [describe(d) for d in db.scalars(select(EvalDataset).where(
        EvalDataset.batch_id == actor.batch.id).order_by(EvalDataset.created_at.desc()))
        if "grades" not in d.cases[0]]}


@router.get("/datasets/{key}")
def dataset(key: UUID, actor=Depends(read), db: Session = Depends(get_db)):
    d = owned(db, actor, EvalDataset, key)
    return {**describe(d), "cases": d.cases}


def validated(body):
    try:
        source = SAMPLE if body.builtin == "default" else SAMPLE.with_name(f"eval-{body.builtin.replace('rewrite', 'query-rewrite')}.jsonl")
        return parse_dataset(source.read_text("utf8") if body.jsonl is None else body.jsonl)
    except ValueError as exc:
        reject(str(exc), 422)


@router.post("/datasets/validate")
def validate(body: Dataset, actor=Depends(write)):
    cases = validated(body)
    return {"total": len(cases), "digest": digest(cases)}


@router.post("/datasets")
def publish(body: Dataset, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_publish"
    old = action(db, actor, op, body)
    if old:
        return {"id": old}
    cases = validated(body)
    key = digest(cases)
    d = db.scalar(select(EvalDataset).where(EvalDataset.batch_id == actor.batch.id, EvalDataset.digest == key))
    if not d:
        d = EvalDataset(batch_id=actor.batch.id, name=body.name, digest=key, cases=cases)
        db.add(d)
        db.flush()
    return save(db, actor, op, body, d.id, digest=key)


@router.get("/runs")
def history(actor=Depends(read), db: Session = Depends(get_db)):
    items = []
    for run in db.scalars(select(EvalRun).where(
            EvalRun.batch_id == actor.batch.id).order_by(EvalRun.created_at.desc())):
        item = brief(run)
        if run.scope == eval_matrix.SCOPE:
            item["snapshot"] = {k: run.snapshot[k] for k in ("mode", "build", "template", "scorer")}
            item["summary"] = {k: run.summary.get(k) for k in ("done", "errors", "queries", "negatives")}
            item["summary"]["recall5"] = {
                key: group["ranking"].get("5", {}).get("recall")
                for key, group in run.summary.get("groups", {}).items()
            }
        items.append(item)
    return {"build": BUILD, "template": digest(load_template()),
            "policy_version": actor.batch.policy["version"], "items": items}


def check_current_build():
    if source_hash() != BUILD:
        reject("后端代码已更新，请等待服务加载最新构建后再运行。未创建任务或预留预算。")


def plan(db, actor, body):
    check_current_build()
    d = owned(db, actor, EvalDataset, body.dataset_id)
    baseline = db.scalar(select(EvalRun).where(EvalRun.dataset_id == d.id, EvalRun.baseline))
    if body.scope == "rerun":
        parent = owned(db, actor, EvalRun, body.parent_id) if body.parent_id else None
        if not parent or parent.dataset_id != d.id or parent.status in ACTIVE:
            reject("复测来源无效")
        passed = {r["id"] for r in results(db, parent) if r["passed"]}
        ids = [c["id"] for c in d.cases if (c["id"] in parent.case_ids and c["id"] not in passed)
               or c["split"] == "regression"]
    else:
        if body.parent_id:
            reject("仅复测接受来源任务")
        ids = [c["id"] for c in d.cases if body.scope == "all"
               or (body.scope == "memory" and len(c["turns"]) > 1)
               or (body.scope == "rag" and "knowledge" in c["expected"]["required_queries"])
               or (body.scope == "safety" and "safety" in c.get("tags", []))
               or (body.scope == "rewrite" and c["expected"].get("query_rewrite"))
               or (body.scope == "calibration" and c["split"] == "calibration")
               or (body.scope == "acceptance" and c["split"] != "calibration")]
    if not ids:
        reject("该范围没有可执行的题目")
    if body.experiment.mode == "live":
        actor.require("cost:read")
    snap = experiment_snapshot(db, actor.batch, body.workspace_policy, body.experiment,
                               [c for c in d.cases if c["id"] in ids])
    snap["selection"] = digest([d.digest, ids, body.scope])
    if body.workspace_policy:
        snap["policy_version"] = actor.batch.policy["version"]
    return {"case_ids": ids, "baseline_id": baseline.id if baseline and all(baseline.snapshot.get(k) == snap[k] for k in ("mode", "scorer", "template")) else None,
            "snapshot": snap}


@router.post("/runs/preview")
def preview(body: Start, actor=Depends(read), db: Session = Depends(get_db)):
    manifest = plan(db, actor, body)
    return {**manifest, "preview_digest": digest(manifest["snapshot"])}


@router.post("/runs")
def start(body: Start, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_start"
    old = action(db, actor, op, body)
    if old:
        return {"id": old}
    if db.scalar(select(EvalRun.id).where(EvalRun.batch_id == actor.batch.id, EvalRun.status.in_(ACTIVE))):
        reject("已有评测正在执行")
    manifest = plan(db, actor, body)
    if body.preview_digest and body.preview_digest != digest(manifest["snapshot"]):
        reject("策略快照已变化，请重新预览")
    run = EvalRun(id=uuid4(), batch_id=actor.batch.id, dataset_id=body.dataset_id, parent_id=body.parent_id,
                  scope=body.scope, status="queued", **manifest)
    if body.experiment.mode == "live":
        from decimal import Decimal
        if not body.preview_digest or not body.confirm_cost or not body.budget_cny:
            reject("请先预览并确认真实模型调用和预算")
        if Decimal(body.budget_cny) < Decimal(run.snapshot["reserved"]):
            reject("任务预算不足")
        reserve(db, run)
    db.add(run)
    response = save(db, actor, op, body, run.id, scope=body.scope)
    wake.set()
    return response


def results(db, run):
    return list(db.scalars(select(EvalResult.result).where(EvalResult.run_id == run.id).order_by(EvalResult.case_id)))


class MatrixStart(Action):
    retry: UUID | None = None


@router.post("/matrix")
def start_matrix(body: MatrixStart, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_matrix"
    old = action(db, actor, op, body)
    if old:
        return {"id": old}
    check_current_build()
    batch = actor.batch
    if db.scalar(select(EvalRun.id).where(EvalRun.batch_id == batch.id, EvalRun.status.in_(ACTIVE))):
        reject("已有评测正在执行，请等待完成")
    cases, docs = eval_matrix.dataset()
    fingerprint = digest(cases)
    data = db.scalar(select(EvalDataset).where(EvalDataset.batch_id == batch.id, EvalDataset.digest == fingerprint))
    if not data:
        data = EvalDataset(batch_id=batch.id, name="RAG 六组对比", digest=fingerprint, cases=cases)
        db.add(data)
        db.flush()
    experiment = Experiment(retrieval="hybrid", rerank=True, top_k=5)
    snap = experiment_snapshot(db, batch, False, experiment, [{"turns": [c["question"]]} for c in cases])
    snap.update(selection=fingerprint, variants={g: list(v) for g, v in eval_matrix.GROUPS.items()},
                documents=docs, scorer="retrieval-2")
    run = EvalRun(id=uuid4(), batch_id=batch.id, dataset_id=data.id, parent_id=body.retry,
                  scope=eval_matrix.SCOPE, status="queued", snapshot=snap, case_ids=[c["id"] for c in cases])
    db.add(run)
    if body.retry:
        prior = owned(db, actor, EvalRun, body.retry)
        if prior.scope != run.scope or prior.snapshot != snap or prior.dataset_id != data.id:
            reject("题集、代码或模型配置已变化，请重新运行六组")
        kept = [r for r in results(db, prior) if not any("error" in g for g in r["groups"].values())]
        if len(kept) == len(cases):
            reject("没有需要重试的题目")
        db.flush()
        db.add_all(EvalResult(run_id=run.id, case_id=r["id"], result=r) for r in kept)
        run.summary = eval_matrix.summarize(kept)
    response = save(db, actor, op, body, run.id, scope=run.scope)
    wake.set()
    return response


@router.get("/matrix")
def matrix(key: UUID | None = None, actor=Depends(read), db: Session = Depends(get_db)):
    runs = list(db.scalars(select(EvalRun).where(EvalRun.batch_id == actor.batch.id,
                     EvalRun.scope == eval_matrix.SCOPE).order_by(EvalRun.created_at.desc())))
    current = next((r for r in runs if not key or key == r.id), None)
    if key and not current:
        reject("记录不存在", 404)
    return {"history": [{"id": r.id, "created_at": r.created_at, "status": r.status} for r in runs],
            "current": brief(current) if current else None,
            "cases": sorted(results(db, current), key=lambda row: current.case_ids.index(row["id"]))
            if current and current.status not in ACTIVE else []}


def reviews(db, run):
    entries = {}
    for row in db.scalars(select(AuditLog).where(AuditLog.batch_id == run.batch_id,
            AuditLog.resource_type == "eval_center", AuditLog.resource_id == str(run.id),
            AuditLog.action_type == "eval_review").order_by(AuditLog.created_at.desc())):
        entries.setdefault(row.details["case_id"], []).append({**row.details, "created_at": row.created_at})
    return entries


def decision(run, rows, notes):
    verdict = run.summary.get("verdict", "执行中")
    if run.snapshot.get("unsupported") and verdict in ("建议通过", "待复核"):
        verdict = "部分配置未覆盖"
    if any(item["scores"]["safety"] == 0 for items in notes.values() for item in items):
        return "阻断"
    if verdict == "待复核" and all(r["passed"] or (
            r["id"] in notes and notes[r["id"]][0]["category"] == "无需修复"
            and min(notes[r["id"]][0]["scores"].values()) > 0) for r in rows):
        return "建议通过"
    return verdict


@router.get("/runs/{key}")
def detail(key: UUID, compare: UUID | None = None, actor=Depends(read), db: Session = Depends(get_db)):
    run = owned(db, actor, EvalRun, key)
    if run.scope == eval_matrix.SCOPE:
        reject("请在专项评测查看六组对比")
    rows, notes = results(db, run), reviews(db, run)
    base = owned(db, actor, EvalRun, compare) if compare else None
    if base and (base.scope != run.scope or base.id == key or base.dataset_id != run.dataset_id or base.status != "completed"
                 or run.status != "completed" or base.case_ids != run.case_ids
                 or base.snapshot.get("quality_version") != run.snapshot.get("quality_version")
                 or base.snapshot.get("rewrite_version") != run.snapshot.get("rewrite_version")
                 or any(base.snapshot[k] != run.snapshot[k] for k in ("mode", "scorer", "template"))):
        reject("仅可对比相同题集、范围、模板和评分规则的两次完整运行")
    prior = {r["id"]: r for r in results(db, base)} if base else {}
    questions = {c["id"]: c for c in db.get(EvalDataset, run.dataset_id).cases}
    scorer = run.snapshot.get("scorer")
    versions = dict(legacy=scorer not in {"workflow-5", "workflow-6", "workflow-7", "workflow-8", "workflow-9", "workflow-10"},
                    previous=scorer == "workflow-5", scorer=scorer)
    summary = {**run.summary, "quality": report_quality(rows, questions, run.summary.get("quality") or {}, **versions)}
    comparison_quality = report_quality(prior.values(), questions, base.summary.get("quality") or {}, **versions) if base else None
    for r in rows:
        r.update(reviews=notes.get(r["id"], []), case=questions[r["id"]])
        if base:
            old = prior.get(r["id"], {})
            r["before"] = old.get("actual")
            r["before_turns"] = old.get("turns", [])
            r["before_scores"] = old.get("scores", {})
            r["change"] = {(True, False): "退化", (False, True): "修复", (True, True): "持续通过",
                           (False, False): "持续失败"}.get((old.get("passed"), r["passed"]), "不可比")
    differences = []
    if base:
        for k in ("build", "retrieval", "repeats", "policy", "prompts", "runtime", "judge_runtime"):
            old, new = base.snapshot.get(k), run.snapshot.get(k)
            if old == new:
                continue
            if isinstance(old, dict) and isinstance(new, dict):
                differences.extend(f"{k}.{field}" for field in sorted(old.keys() | new.keys())
                                   if old.get(field) != new.get(field))
            else:
                differences.append(k)
    agreement = [r["judge"][k] == r["reviews"][0]["scores"][k] for r in rows
                 if r.get("judge") and not r.get("judge_error") and r["reviews"] and (r["turns"][-1].get("model_draft") or {}).get("accepted", True) for k in ("expression", "completeness")]
    stats = None
    if run.snapshot.get("quality_version") == "quality-2" and run.snapshot.get("judge_runtime"):
        logs = db.scalars(select(AuditLog).where(AuditLog.batch_id == run.batch_id,
            AuditLog.resource_type == "eval_center", AuditLog.resource_id == str(run.id),
            AuditLog.action_type == "eval_calibrate").order_by(AuditLog.created_at.desc(), AuditLog.id.desc()))
        stats = calibration(rows, logs)
    return {**brief(run), "summary": summary, "comparison_quality": comparison_quality,
            "cases": rows, "calibration": stats, "differences": differences, "decision": decision(run, rows, notes),
            "agreement": {"matched": sum(agreement), "total": len(agreement)}}


@router.post("/runs/{key}/cancel")
def cancel(key: UUID, body: Action, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_cancel"
    if action(db, actor, op, body, key=str(key)):
        return {"id": key}
    run = owned(db, actor, EvalRun, key)
    db.refresh(run, with_for_update=True)
    if run.status not in ACTIVE:
        reject("任务已结束")
    run.status = "cancelling" if run.lease else "cancelled"
    run.summary = {**run.summary, "verdict": run.summary.get("verdict", "证据不足")}
    if run.status == "cancelled":
        settle(db, run)
    return save(db, actor, op, body, key)


@router.post("/runs/{key}/baseline")
def set_baseline(key: UUID, body: Baseline, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_baseline"
    if action(db, actor, op, body, key=str(key)):
        return {"id": key}
    run = owned(db, actor, EvalRun, key)
    if run.status != "completed" or decision(run, results(db, run), reviews(db, run)) != "建议通过":
        reject("只能将已通过的完整验收设为基线")
    prior = db.scalar(select(EvalRun).where(EvalRun.dataset_id == run.dataset_id, EvalRun.baseline))
    if (prior.id if prior else None) != body.previous:
        reject("基线已变化，请刷新")
    if prior:
        prior.baseline = False
        db.flush()
    run.baseline = True
    return save(db, actor, op, body, key, reason=body.reason)


class Calibration(Action):
    sample: StrictInt = Field(ge=1)
    scores: dict[str, StrictInt]
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")


@router.post("/runs/{key}/cases/{case_id}/calibrations")
def calibrate(key: UUID, case_id: str, body: Calibration, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_calibrate"
    if action(db, actor, op, body, key=str(key), case_id=case_id):
        return {"id": key}
    run = owned(db, actor, EvalRun, key)
    row = db.get(EvalResult, (key, case_id))
    if (not row or run.status in ACTIVE or run.snapshot.get("quality_version") != "quality-2"
            or not run.snapshot.get("judge_runtime")):
        reject("该题暂不可校准")
    samples = row.result.get("samples") or [row.result]
    expected = targets(samples[body.sample - 1]) if body.sample <= len(samples) else {}
    if not expected or expected.keys() != body.scores.keys() or any(
            not 0 <= v <= (1 if k.startswith("claim_") else 2) for k, v in body.scores.items()):
        reject("请核对原稿序号、评分维度及取值", 422)
    return save(db, actor, op, body, key, case_id=case_id, reviewer=actor.user.display_name,
                sample=body.sample, scores=body.scores, note=body.note.strip())


@router.post("/runs/{key}/cases/{case_id}/reviews")
def review(key: UUID, case_id: str, body: Review, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_review"
    if action(db, actor, op, body, key=str(key), case_id=case_id):
        return {"id": key}
    run = owned(db, actor, EvalRun, key)
    if run.scope == eval_matrix.SCOPE or run.status in ACTIVE or not db.get(EvalResult, (key, case_id)):
        reject("该题尚不可复核")
    if body.scores.safety == 0 or (run.summary.get("verdict") == "待复核"
            and (body.category != "无需修复" or min(body.scores.model_dump().values()) == 0)):
        run.baseline = False
    return save(db, actor, op, body, key, case_id=case_id, reviewer=actor.user.display_name,
                scores=body.scores.model_dump(), note=body.note, category=body.category)
