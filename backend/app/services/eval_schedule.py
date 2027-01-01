"""Daily/weekly, Shanghai local time. Coalesce missed slots into one run."""
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from app.core.timezone import SHANGHAI
from app.db.models import Account, AiRun, EvalIssue, Membership, AuditLog, DemoBatch, EvalDataset, EvalRun, EvalSchedule, User
from app.db.session import SessionLocal
from app.services.eval_center import BUILD, digest, workspace_hash
from app.services.eval_experiments import Experiment, experiment_snapshot


def next_slot(now, minute, weekday):
    now = now.astimezone(SHANGHAI)
    due = now.replace(hour=minute//60, minute=minute%60, second=0, microsecond=0)
    if weekday is not None:
        due += timedelta(days=(weekday-due.weekday()) % 7)
    if due <= now:
        due += timedelta(days=1 if weekday is None else 7)
    return due


def enqueue(db, batch, dataset, cases, scope):
    from app.services.eval_jobs import ACTIVE
    if workspace_hash() != BUILD:
        return None
    if db.scalar(select(EvalRun.id).where(EvalRun.batch_id == batch.id, EvalRun.status.in_(ACTIVE))):
        return None
    ids = [c["id"] for c in cases]
    snap = experiment_snapshot(db, batch, True, Experiment(), cases)
    snap["selection"] = digest([dataset.digest, ids, scope])
    baseline = db.scalar(select(EvalRun.id).where(EvalRun.dataset_id == dataset.id, EvalRun.baseline))
    run = EvalRun(id=uuid4(), batch_id=batch.id, dataset_id=dataset.id, scope=scope,
                  baseline_id=baseline, status="queued", snapshot=snap, case_ids=ids)
    db.add(run)
    return run


def sample_issues(db, workspace, category, limit):
    condition = {"review": AiRun.route == "review", "handoff": AiRun.route == "handoff",
                 "fallback": AiRun.model_mode.endswith("_fallback"), "failed": AiRun.state == "failed"}[category]
    seen = select(EvalIssue.source_id).where(EvalIssue.batch_id == workspace)
    rows = db.scalars(select(AiRun).where(AiRun.batch_id == workspace, condition,
                      AiRun.id.not_in(seen), AiRun.state != "running").order_by(
                      AiRun.created_at.desc(), AiRun.id).limit(limit)).all()
    intents = {"stock", "order", "quality", "delivery", "greeting", "after_sales", "cert", "spec"}
    for r in rows:
        # Never copy the source text, customer identity, business entities, or draft.
        db.add(EvalIssue(batch_id=workspace, source_id=r.id, sample={
            "intent": r.intent if r.intent in intents else "other", "route": r.route,
            "category": category, "edited": r.reply_draft != r.original_reply_draft}))
    return rows


def dispatch(db, now, workspace=None):
    query = select(EvalSchedule).where(EvalSchedule.enabled, EvalSchedule.next_at <= now)
    if workspace is not None:
        query = query.where(EvalSchedule.batch_id == workspace)
    for item in db.scalars(query.order_by(EvalSchedule.next_at).limit(20).with_for_update(skip_locked=True)):
        batch = db.scalar(select(DemoBatch).where(DemoBatch.id == item.batch_id).with_for_update(skip_locked=True))
        if not batch:
            continue
        actor = db.get(User, (batch.id, item.actor_id))
        account = db.get(Account, item.account_id) if item.account_id else None
        member = db.scalar(select(Membership).where(Membership.batch_id == batch.id,
            Membership.account_id == item.account_id, Membership.user_id == item.actor_id))
        if not account or not account.active or not member:
            item.enabled = False
            continue
        dataset = db.get(EvalDataset, item.dataset_id)
        if (batch.status != "active" or batch.purpose != "demo" or not actor or not actor.active
                or actor.role != "manager" or not dataset or dataset.batch_id != batch.id):
            item.enabled = False
            continue
        cases = [c for c in dataset.cases if c["split"] != "calibration"]
        run = enqueue(db, batch, dataset, cases, "acceptance")
        if not run:
            continue
        if item.sample_limit:
            run.snapshot["sampled"] = len(sample_issues(db, batch.id, item.sample_category, item.sample_limit))
        run.snapshot["scheduled_for"] = item.next_at.isoformat()
        db.add(AuditLog(batch_id=batch.id, actor_id=actor.id, actor_role=actor.role, action_id=str(uuid4()),
                        action_type="eval_scheduled", resource_type="eval_center", resource_id=str(run.id),
                        result="succeeded", details={"scheduled_for": item.next_at.isoformat()}))
        item.last_run = run.id
        item.next_at = next_slot(now, item.minute, item.weekday)


def tick():
    with SessionLocal.begin() as db:
        dispatch(db, datetime.now(SHANGHAI))
