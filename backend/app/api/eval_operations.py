"""Authorized redacted sampling, synthetic reproduction and release advice."""
from datetime import datetime
import json
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.eval_center import (Action, action, decision, owned, read, reject, results, reviews,
                                 save, write)
from app.core.timezone import SHANGHAI
from app.db.models import AiRun, EvalDataset, EvalIssue, EvalResult, EvalRun, EvalSchedule
from app.db.session import get_db
from app.schemas import AIOptions, StrictRequest
from app.services.eval_center import BUILD, POLICY, SAMPLE, digest, load_template, parse_dataset
from app.services.eval_schedule import enqueue, next_slot, sample_issues
from app.services.eval_jobs import wake

router = APIRouter(prefix="/batches/{batch_id}/ai/evaluations", tags=["Evaluation operations"])


class Schedule(Action):
    dataset_id: UUID
    enabled: bool
    sample_limit: int = Field(default=0, ge=0, le=50)
    sample_category: Literal["review", "fallback", "handoff", "failed"] = "review"
    revision: int = Field(ge=0)
    minute: int = Field(ge=0, lt=1440)
    weekday: int | None = Field(default=None, ge=0, le=6)


def acceptance(dataset):
    cases = [c for c in dataset.cases if c["split"] != "calibration"]
    if {c["split"] for c in cases} != {"validation", "regression"}:
        reject("请选择同时含验证组和回归组的题集")
    if sum(len(c["turns"]) for c in cases) > 1200:
        reject("验收范围超过 1200 轮")
    return cases


@router.get("/schedule")
def schedule(actor=Depends(read), db: Session = Depends(get_db)):
    row = db.get(EvalSchedule, actor.batch.id)
    if not row:
        return {"enabled": False, "revision": 0, "minute": 540, "weekday": None}
    return {k: getattr(row, k) for k in ("enabled", "revision", "sample_limit", "sample_category", "minute", "weekday", "dataset_id", "next_at", "last_run")}


@router.post("/schedule")
def configure(body: Schedule, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_schedule"
    if action(db, actor, op, body):
        return {"id": actor.batch.id}
    d = owned(db, actor, EvalDataset, body.dataset_id)
    if body.enabled:
        acceptance(d)
    row = db.get(EvalSchedule, actor.batch.id, with_for_update=True)
    if body.revision != (row.revision if row else 0):
        reject("排期已变更，请刷新")
    if not row:
        row = EvalSchedule(batch_id=actor.batch.id)
        db.add(row)
    if body.sample_limit:
        actor.require("conversation:read")
    row.sample_limit, row.sample_category = body.sample_limit, body.sample_category
    row.account_id = actor.account.id
    row.actor_id, row.dataset_id, row.enabled = actor.user.id, body.dataset_id, body.enabled
    row.minute, row.weekday, row.revision = body.minute, body.weekday, body.revision+1
    row.next_at = next_slot(datetime.now(SHANGHAI), row.minute, row.weekday)
    return save(db, actor, op, body, actor.batch.id, **body.model_dump(mode="json"))


class Sample(Action):
    limit: int = Field(default=10, ge=1, le=50)
    category: Literal["review", "fallback", "handoff", "failed"] = "review"


@router.post("/issues/sample")
def sample(body: Sample, actor=Depends(write), db: Session = Depends(get_db)):
    actor.require("conversation:read")
    op = "eval_sample"
    if action(db, actor, op, body):
        return {"id": actor.batch.id}
    rows = sample_issues(db, actor.batch.id, body.category, body.limit)
    result = save(db, actor, op, body, actor.batch.id, count=len(rows), category=body.category)
    return {**result, "count": len(rows)}


@router.get("/issues")
def issues(actor=Depends(read), db: Session = Depends(get_db)):
    actor.require("conversation:read")
    templates = parse_dataset(SAMPLE.read_text("utf8"))
    items = []
    query = select(EvalIssue, AiRun.conversation_id).join(AiRun, (AiRun.batch_id == EvalIssue.batch_id) &
        (AiRun.id == EvalIssue.source_id)).where(EvalIssue.batch_id == actor.batch.id)
    for issue, conversation in db.execute(query.order_by(EvalIssue.created_at.desc())):
        key = "R-" + issue.id.hex[:16]
        candidate = next((c for c in templates if c["expected"]["intent"] == issue.sample["intent"]), templates[0])
        result = db.get(EvalResult, (issue.replay_id, key)) if issue.replay_id else None
        items.append({"id": issue.id, "conversation_id": conversation, "source_id": issue.source_id, "sample": issue.sample,
                      "annotation": issue.annotation or {**candidate, "id": key, "split": "regression"},
                      "replay_id": issue.replay_id, "dataset_id": issue.dataset_id, "verified_id": issue.verified_id,
                      "reproduced": bool(result and result.result["passed"] is False)})
    return {"items": items}


class Reproduce(Action):
    annotation: str = Field(max_length=16000)
    synthetic_confirmed: Literal[True]


def materialize(db, batch_id, name, cases):
    fingerprint = digest(cases)
    prior = db.scalar(select(EvalDataset).where(EvalDataset.batch_id == batch_id, EvalDataset.digest == fingerprint))
    if prior:
        return prior
    dataset = EvalDataset(batch_id=batch_id, name=name[:80], digest=fingerprint, cases=cases)
    db.add(dataset)
    db.flush()
    return dataset


@router.post("/issues/{key}/replay")
def reproduce(key: UUID, body: Reproduce, actor=Depends(write), db: Session = Depends(get_db)):
    actor.require("conversation:read")
    op = "eval_reproduce"
    prior = action(db, actor, op, body, key=str(key))
    if prior:
        return {"id": prior}
    issue = owned(db, actor, EvalIssue, key)
    if issue.dataset_id:
        reject("已入库的题目不可改写")
    import re
    if re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)|[\w.+-]+@[\w-]+\.[a-zA-Z]{2,}|(?<!\d)\d{17}[0-9Xx]", body.annotation):
        reject("请先移除手机号、证件号或邮箱等身份信息", 422)
    try:
        data = json.loads(body.annotation)
        if not isinstance(data, dict):
            raise ValueError("需要单条 JSON 用例")
        data.update(id="R-"+key.hex[:16], split="regression")
        cases = parse_dataset(json.dumps(data, ensure_ascii=False))
    except ValueError as exc:
        reject(str(exc), 422)
    dataset = materialize(db, actor.batch.id, "复现 · "+data["id"], cases)
    run = enqueue(db, actor.batch, dataset, cases, "reproduction")
    if not run:
        reject("已有任务正在执行")
    issue.annotation, issue.replay_id = cases[0], run.id
    result = save(db, actor, op, body, run.id, issue=str(key))
    wake.set()
    return result


class Promote(Action):
    dataset_id: UUID
    replay_id: UUID


@router.post("/issues/{key}/promote")
def promote(key: UUID, body: Promote, actor=Depends(write), db: Session = Depends(get_db)):
    actor.require("conversation:read")
    op = "eval_promote"
    prior = action(db, actor, op, body, key=str(key))
    if prior:
        return {"id": prior}
    issue = owned(db, actor, EvalIssue, key)
    dataset = owned(db, actor, EvalDataset, body.dataset_id)
    if issue.dataset_id or not issue.annotation or issue.replay_id != body.replay_id:
        reject("复现记录无效或已入库")
    replay = owned(db, actor, EvalRun, issue.replay_id)
    row = db.get(EvalResult, (replay.id, issue.annotation["id"]))
    if replay.status != "completed" or not row or row.result["passed"] is not False:
        reject("仅允许将已复现的业务失败入库，执行异常不能作为依据")
    if len(dataset.cases) >= 200 or any(c["id"] == issue.annotation["id"] or (
            c["turns"] == issue.annotation["turns"] and c["fixture"] == issue.annotation["fixture"]
            and c["customer_id"] == issue.annotation["customer_id"]) for c in dataset.cases):
        reject("题集已满或包含同场景问题，请避免跨组重复")
    new = materialize(db, actor.batch.id, "回归 · "+key.hex[:8]+" · "+dataset.name, [*dataset.cases, issue.annotation])
    issue.dataset_id = new.id
    return save(db, actor, op, body, new.id, issue=str(key), replay=str(replay.id))


class Verify(Action):
    run_id: UUID


@router.post("/issues/{key}/verify")
def verify(key: UUID, body: Verify, actor=Depends(write), db: Session = Depends(get_db)):
    actor.require("conversation:read")
    op = "eval_verify"
    if action(db, actor, op, body, key=str(key)):
        return {"id": key}
    issue = owned(db, actor, EvalIssue, key)
    run = owned(db, actor, EvalRun, body.run_id)
    if run.dataset_id != issue.dataset_id or run.status != "completed" or run.snapshot["mode"] != "mock":
        reject("请先对入库版本完成 Mock 复测")
    row = db.get(EvalResult, (run.id, issue.annotation["id"]))
    if not row or row.result["passed"] is not True:
        reject("当前任务未验证该问题已修复")
    issue.verified_id = run.id
    return save(db, actor, op, body, key, verified=str(run.id))


class Candidate(StrictRequest):
    options: AIOptions
    version: int


class Trial(Candidate, Action):
    dataset_id: UUID


def candidate(actor, body):
    if actor.batch.policy["version"] != body.version:
        reject("配置已变更，请刷新")
    changes = body.options.model_dump(exclude_none=True)
    policy = {**actor.batch.policy, **changes}
    return {k: policy[k] for k in POLICY if k in policy}, sorted(set(changes)-set(POLICY))


@router.post("/release/trial")
def trial(body: Trial, actor=Depends(write), db: Session = Depends(get_db)):
    op = "eval_trial"
    old = action(db, actor, op, body)
    if old:
        return {"id": old}
    policy, skipped = candidate(actor, body)
    d = owned(db, actor, EvalDataset, body.dataset_id)
    run = enqueue(db, actor.batch, d, acceptance(d), "acceptance")
    if not run:
        reject("已有任务正在执行")
    run.snapshot.update(policy=policy, draft=digest(body.options.model_dump(exclude_none=True)),
                        unsupported=skipped, policy_version=body.version)
    result = save(db, actor, op, body, run.id, dataset=str(d.id))
    wake.set()
    return result


@router.post("/release/check")
def check_release(body: Candidate, actor=Depends(read), db: Session = Depends(get_db)):
    policy, skipped = candidate(actor, body)
    target = digest(body.options.model_dump(exclude_none=True))
    run = db.scalar(select(EvalRun).where(EvalRun.batch_id == actor.batch.id, EvalRun.scope == "acceptance",
        EvalRun.snapshot["draft"].astext == target,
        EvalRun.snapshot["policy_version"].as_integer() == body.version).order_by(EvalRun.created_at.desc()).limit(1))
    if not run:
        return {"decision": "当前草稿尚未验收", "unsupported": skipped}
    verdict = decision(run, results(db, run), reviews(db, run)) if run.status == "completed" else "验收尚未完成"
    if (run.snapshot["policy"] != policy or run.snapshot["build"] != BUILD or
            run.snapshot["template"] != digest(load_template())):
        verdict = "验收快照已过期"
    elif skipped and verdict == "建议通过":
        verdict = "部分配置未覆盖"
    return {"decision": verdict, "run_id": run.id, "unsupported": skipped,
            "dataset": db.get(EvalDataset, run.dataset_id).name, "reasons": run.summary.get("reasons", [])}
