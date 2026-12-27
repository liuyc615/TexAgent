"""Review the published synthetic Mock report without running the evaluator."""
import hashlib
import json
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.human import _action, _operation
from app.db.models import AuditLog, IdempotencyRecord
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.schemas import EvaluationCaseReviewRequest

router = APIRouter(tags=["AI evaluations"])
SAMPLES = Path(__file__).resolve().parents[3] / "设计" / "样例"


def _report():
    try:
        report = json.loads((SAMPLES / "eval-report.json").read_bytes())
        data = (SAMPLES / "eval.jsonl").read_bytes()
        if report["model"]["mode"] != "mock" or not report["evaluation_run_id"]:
            raise ValueError
        # A checkout may have converted the JSONL line endings since evaluation.
        lf = data.replace(b"\r\n", b"\n")
        current = any(hashlib.sha256(blob).hexdigest() == report["dataset"]["sha256"]
                      for blob in (lf, lf.replace(b"\n", b"\r\n")))
        questions = {}
        if current:
            for line in data.decode("utf-8").splitlines():
                if line.strip():
                    case = json.loads(line)
                    if case["synthetic"] is not True:
                        raise ValueError
                    questions[case["id"]] = case
        results = report["results"]
        ids = {item["id"] for item in results}
        if len(ids) != len(results) or (current and ids != questions.keys()):
            raise ValueError
        cases = []
        for item in results:
            question = questions.get(item["id"], {})
            expected = item.get("expected") or question.get("expected", {})
            actual = item.get("actual") or {}
            failures = [msg.split(":")[0].split("=")[0] if msg.startswith(
                ("runner_error", "outbound_check_error", "ticket_check_error")) else msg
                for msg in item.get("failures", [])]
            cases.append({
                "id": item["id"], "split": item["split"], "passed": item["passed"],
                "fixture": item.get("fixture"), "questions": question.get("turns", []),
                "failures": failures, "trace_ids": item.get("trace_ids", []),
                "expected": {k: expected[k] for k in ("intent", "route", "required_queries",
                    "required_points", "forbidden_claims", "expected_customer_refs", "auto_send") if k in expected},
                "actual": {k: actual[k] for k in ("intent", "route", "required_queries", "reply_draft",
                    "evidence_refs", "auto_send", "created_tickets") if k in actual},
                "reviews": [],
            })
        return {
            "evaluation_run_id": report["evaluation_run_id"], "generated_at": report["generated_at"],
            "rules_version": report["model"]["rules_version"], "dataset_current": current,
            "quality_metrics": report["quality_metrics"], "safety": report["safety_zero_tolerance"],
            "cases": cases,
        }
    except FileNotFoundError:
        raise HTTPException(404, {"code": "NO_REPORT", "message": "尚无 Mock 评测报告或数据集"}) from None
    except (ValueError, OSError, TypeError, KeyError, AttributeError):
        raise HTTPException(503, {"code": "INVALID_REPORT", "message": "Mock 评测报告暂不可用"}) from None


def _review(row):
    return {"reviewer": row.details["reviewer"], "actor_id": row.actor_id,
            "created_at": row.created_at, "scores": row.details["scores"], "note": row.details["note"]}


@router.get("/ai/evaluations/latest", summary="读取已发布的 Mock 报告和当前工作区的人工评分")
def latest(actor: Actor = Depends(require("config:read")), db: Session = Depends(get_db)) -> dict:
    report = _report()
    cases = {item["id"]: item for item in report["cases"]}
    reviews = db.scalars(select(AuditLog).where(
        AuditLog.batch_id == actor.batch.id, AuditLog.resource_type == "evaluation",
        AuditLog.resource_id == report["evaluation_run_id"], AuditLog.action_type == "review_case",
    ).order_by(AuditLog.created_at.desc(), AuditLog.id))
    for row in reviews:
        if row.details["case_id"] in cases:
            cases[row.details["case_id"]]["reviews"].append(_review(row))
    return report


@router.post("/batches/{batch_id}/ai/evaluations/{run_id}/cases/{case_id}/reviews",
             summary="追加一份五维人工评分，保留历次意见")
def review(batch_id: UUID, run_id: str, case_id: str, body: EvaluationCaseReviewRequest,
           actor: Actor = Depends(require("config:write")), db: Session = Depends(get_db)) -> dict:
    db.refresh(actor.batch, with_for_update=True)
    report = _report()
    if (actor.batch.status != "active" or actor.batch.purpose != "demo"
            or report["evaluation_run_id"] != run_id or not report["dataset_current"]):
        raise HTTPException(409, {"code": "REPORT_CHANGED", "message": "批次或报告已变更，请刷新后再复核"})
    if not any(item["id"] == case_id for item in report["cases"]):
        raise HTTPException(404, {"code": "CASE_NOT_FOUND", "message": "评测问题不存在"})
    payload = {"run_id": run_id, "case_id": case_id, **body.model_dump()}
    prior = _action(actor, db, "review_case", body.action_id, payload)
    if prior:
        return _review(db.get(AuditLog, UUID(prior.resource_id)))
    row = AuditLog(batch_id=batch_id, actor_id=actor.user.id, actor_role=actor.user.role,
                   action_id=body.action_id, action_type="review_case", resource_type="evaluation",
                   resource_id=run_id, result="succeeded",
                   details={**payload, "reviewer": actor.user.display_name})
    db.add(row)
    db.flush()
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "review_case"),
        IdempotencyRecord.key == body.action_id))
    record.resource_id = str(row.id)
    result = _review(row)
    db.commit()
    return result
