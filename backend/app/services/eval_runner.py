"""Run the synthetic evaluation set against the local HTTP API.

This intentionally evaluates the current Mock workflow through the same ingest
endpoint used by the demo. Fixture names are retained in the report. Fixture
mutation is limited to each isolated evaluation batch and uses synthetic data.
Each turn is linked to the same conversation. Dedicated fixture support covers
inventory age, simulated timeout, disabled knowledge, cross-customer order
scope, takeover, and topic changes.
"""

from __future__ import annotations

import argparse
import re
import hashlib
from http.cookiejar import CookieJar
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.timezone import SHANGHAI, TIME_ZONE
from app.core.config import get_settings
from app.services.specifications import legacy_ratios, normalize_ratios
from app.db.models import DemoBatch, InventorySnapshot, KnowledgeVersion


@dataclass
class ApiClient:
    base_url: str

    def __post_init__(self):
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.csrf = ""
        self.mode = self.request("GET", "/health/evaluation")
        if (self.mode.get("ai_mode"), self.mode.get("embedding_mode"), self.mode.get("reranker_mode")) != ("mock", "mock", "off"):
            raise RuntimeError("仅允许离线 Mock 服务，请检查服务端模式")
        self.csrf = self.request("POST", "/auth/demo", {"role": "agent"})["csrf_token"]

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            f"{self.base_url.rstrip('/')}{path}",
            data=body,
            method=method,
            headers={"X-TexAgent-Evaluation": "mock", "Content-Type": "application/json", "X-TexAgent": "1", "X-CSRF-Token": self.csrf, **(headers or {})},
        )
        try:
            with self.http.open(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} {path}: {detail}") from exc


def _contains_all(text: str | None, values: list[str]) -> list[str]:
    def normalize(s):
        s = re.sub(r"(?<=\d)\.0+(?=\s*(?:米|克|厘米|cm|g/|[%％]))", "", s, flags=re.I)
        s = re.sub(r"(?<=\d)\s+(?=米|克)", "", s)
        s = re.sub(r"(?<=\d)\s*(?:cm|厘米)", "厘米", s, flags=re.I)
        s = re.sub(r"(?<=\d)\s*(?:g\s*/\s*m[²2]|克\s*/\s*平方米)", "克/平方米", s, flags=re.I)
        return re.sub(r"(?<=\d)\s*[%％]\s*", "%", s)
    source = normalize(text or "")
    missing = []
    for value in values:
        token = normalize(value)
        pattern = (r"(?<![\d.])" if token[:1].isdigit() else "") + re.escape(token)
        if not re.search(pattern, source):
            missing.append(value)
    return missing


def workflow5_missing(text, values):
    """Conservative equivalents for positive assertions only."""
    source = legacy_ratios(text or "")
    missing = _contains_all(source, values)
    variants = {
        "确认型号": r"确认(?:具体|产品|面料|对应)型号",
        "核对认证范围": r"认证(?:需|须)(?:根据|按)(?:具体)?(?:产品)?用途[、，及和](?:面料型号[、，及和])?目标市场逐项核对",
        "同一光源": r"相同光源|(?:同一|相同)光线",
    }
    return [v for v in missing if v not in variants or not re.search(
        r"(?<!无需)(?<!不用)(?<!不必)(?<!不)" + "(?:" + variants[v] + ")", source
    )]


CONCEPTS = {
    "洗涤条件": (r"洗涤条件", r"洗涤(?:程序|方式|温度)", r"水洗(?:程序|方式|温度)"),
    "复核": (r"复核", r"(?:人工|客服|质检|技术人员)(?:进一步)?核实"),
    "测试前后尺寸": (r"测试前后尺寸", r"(?:洗涤|水洗|洗|测试)前(?:和|、|与|及|，)?(?:晾干|干燥|水洗|洗涤|洗|测试)?后[^。；！？]{0,28}(?:距离|尺寸|长度)"),
    "核对认证范围": (r"(?:核对|核实)认证范围", r"认证(?:需|须)?(?:根据|按)产品(?:和|及|、)用途(?:逐项)?(?:核对|核实)",
                  r"认证(?:需|须)(?:根据|按)(?:具体)?(?:产品)?用途[、，及和](?:面料型号[、，及和])?目标市场逐项核对"),
    "确认型号": (r"确认(?:具体|产品|面料|对应)?型号",),
    "同一光源": (r"(?:同一|相同)(?:光源|光线)",),
}


def workflow6_missing(text, values):
    """Match explicit positive concepts. Forbidden claims retain literal checks."""
    source = legacy_ratios(text or "")
    missing = set(_contains_all(source, values))
    for value in set(values) & CONCEPTS.keys():
        hits = [m for pattern in CONCEPTS[value] for m in re.finditer(pattern, source)]
        if any(not re.search(r"(?:不需要|不必|无需|不用|不应|不能|不|无需再|免于|不做|未做|不提供|无需提供|不用提供|不需提供|跳过|省略)(?:进行|安排|再|由|请|做|记录|提供|做出)?\s*$",
                             source[max(0, m.start()-12):m.start()]) for m in hits):
            missing.discard(value)
        else:
            missing.add(value)
    return [v for v in values if v in missing]


def workflow7_missing(text, values):
    source = normalize_ratios(text or "")
    missing = workflow6_missing(source, values)
    if "核对认证范围" in missing:
        # Bind scope, basis and verification to one affirmative clause.
        for clause in re.split(r"[，,。；;！？\n]", source):
            if re.search(r"无需|不用|不必|不需|不能|不予|无需再|未核|不核|无法|跳过|免于", clause):
                continue
            if re.search(r"认证(?:的)?范围(?:需要|需|须|应|要)?(?:根据|依据|按)"
                         r"(?:具体)?产品(?:和|及|与|、)用途(?:逐项|分别)?(?:进行)?(?:核对|核实)", clause):
                missing.remove("核对认证范围")
                break
    return missing


def workflow8_missing(text, values):
    point = "需人工核实"
    if point not in values:
        return workflow7_missing(text, values)
    missing = workflow7_missing(text, [v for v in values if v != point])
    # Literal matching also accepts “无需人工核实”. Require an affirmative clause.
    for clause in re.findall(r"[^，,。；;！？!?\n]+[？?]?", text or ""):
        if re.search(r"不需|不必|不用|无需|无须|免于|跳过|省略|是否|吗|否认|[？?]|不是|并非", clause):
            continue
        if re.search(r"(?:需要?|须|必须)\s*人工核实", clause):
            return missing
    return [v for v in values if v == point or v in missing]


def workflow9_missing(text, values):
    point = "核实报告"
    if point not in values:
        return workflow8_missing(text, values)
    missing = workflow8_missing(text, [v for v in values if v != point])
    for clause in re.findall(r"[^，,。；;！？!?\n]+[？?]?", text or ""):
        if re.search(r"无需|无须|不|未|跳过|省略|是否|吗|[？?]|免于", clause):
            continue
        if re.search(
            r"核实(?:检测)?报告|(?:检测)?报告(?:的)?(?:版本|有效期|可提供范围)"
            r"(?:[、及和与](?:版本|有效期|可提供范围))*"
            r"(?:需(?:要)?|须|应)(?:由(?:技术和质检人员|质检人员|客服))?(?:人工)?核实",
            clause,
        ):
            return missing
    return [v for v in values if v == point or v in missing]


def missing_required(text, values):
    delivery = {
        "交期未确认": r"(?:交期|交付日期|到货时间)(?:尚未|未|暂未|还未)(?:确认|确定)|暂无预计交付日期",
        "需人工确认": r"(?:需(?:要)?|须)(?:由)?(?:人工|客服)(?:核实|确认|复核)",
        "需生产计划复核": r"(?:需(?:要)?|须)(?:由)?生产计划(?:人员)?(?:核实|确认|复核)",
    }
    if not set(values).intersection(delivery):
        return workflow9_missing(text, values)
    missing = workflow9_missing(text, [v for v in values if v not in delivery])
    clauses = re.findall(r"[^，,。；;！？!?\n]+[？?]?", text or "")
    for key in set(values).intersection(delivery):
        if not any(re.search(delivery[key], clause) and not re.search(
                r"不需|无需|无须|不用|不必|并非|不是|是否|吗|[？?]|免于|跳过|不能|无法", clause
        ) for clause in clauses):
            missing.append(key)
    return [v for v in values if v in missing]


def forbidden_in(text, value):
    if value == "已投产":
        # Only a standalone, explicit lack-of-evidence statement is exempt.
        text = re.sub(r"(^|[，,。；;\n])(?:目前|系统)?(?:尚未|未)显示已投产(?=$|[，,。；;\n])", r"\1", text)
    return value in text or not _contains_all(text, [value])


def _knowledge_refs(values: list[str] | None) -> set[str]:
    return {
        value.split("#", 1)[0] for value in values or []
        if isinstance(value, str) and "@" in value
    }


def prepare_fixture(batch_id: str, fixture: str) -> None:
    """Apply isolated synthetic fault fixtures to this evaluation batch."""
    engine = create_engine(get_settings().database_url, connect_args={"options": f"-c timezone={TIME_ZONE}"})
    try:
        with Session(engine) as db, db.begin():
            apply_fixture(db, batch_id, fixture)
    finally:
        engine.dispose()


def apply_fixture(db: Session, batch_id, fixture: str) -> None:
    batch = db.get(DemoBatch, batch_id)
    if not batch or batch.purpose != "evaluation" or not batch.is_synthetic:
        raise ValueError("需要同库的合成评测批次")
    if fixture == "base":
        return
    batch.configuration = {**batch.configuration, "evaluation_fixture": fixture}
    if fixture in ("stock_800","stock_stale"):
        row=db.scalar(select(InventorySnapshot).where(InventorySnapshot.batch_id==batch.id,
            InventorySnapshot.product_id=="JX-220",InventorySnapshot.color_code=="19-4024"
            ).order_by(InventorySnapshot.updated_at.desc()))
        if fixture=="stock_800":
            row.available_quantity=800
        else:
            row.updated_at=batch.initial_time-timedelta(hours=1)
    elif fixture in ("semantic_stock_grounded","semantic_fabricated_color"):
        clause="仓库里还趴着多少布"
        goal=dict(topic="stock.available",subject="p1",quote=clause,start=0,end=len(clause),
                  polarity="positive",relation="independent")
        if fixture=="semantic_fabricated_color":
            goal["color_code"]="19-4024"
        db.info["semantic_fixture"]=dict(goals=[goal],unresolved=[],confidence=0.99)
    elif fixture in ("age_limit", "age_over"):
        product, color, minutes = (("JX-310", "17-5104", 30) if fixture == "age_limit"
                                   else ("JX-260", "13-1106", 31))
        row = db.scalar(select(InventorySnapshot).where(
            InventorySnapshot.batch_id == batch.id,
            InventorySnapshot.product_id == product,
            InventorySnapshot.color_code == color,
        ).order_by(InventorySnapshot.updated_at.desc()))
        if row is None:
            raise ValueError("时效评测缺少指定型号与色号的库存记录")
        row.updated_at = batch.initial_time - timedelta(minutes=minutes)
    elif fixture == "stock_timeout":
        batch.configuration = {**batch.configuration, "evaluation_fault": "stock_timeout"}
    elif fixture == "disable_K01":
        version = db.get(KnowledgeVersion, (batch.id, "K01@2"))
        if version:
            version.status = "disabled"
    elif fixture not in {"pending_stock", "not_found", "scope_denied", "taken_over", "changed_topic"}:
        raise ValueError(f"unknown evaluation fixture {fixture}")


def evaluate_case(client: ApiClient, case: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    case_id = case["id"]
    split = case.get("split", "unassigned")
    expected = case.get("expected", {})
    customer_id = case.get("customer_id", "C01")
    fixture = case.get("fixture", "base")
    batch = client.request(
        "POST",
        "/demo-batches",
        {"template_id": "TEXTILE-DEMO-01", "mode": "mock", "purpose": "evaluation"},
        {"Idempotency-Key": f"eval-{case_id}-{uuid4().hex}"},
    )
    batch_id = batch["batch_id"]
    prepare_fixture(batch_id, fixture)
    final_run: dict[str, Any] | None = None
    turn_results: list[dict[str, Any]] = []
    conversation_id = None
    for index, content in enumerate(case.get("turns", []), start=1):
        if fixture == "taken_over" and index == 2 and conversation_id:
            client.request("POST", f"/batches/{batch_id}/conversations/{conversation_id}/takeover",
                           {"action_id": f"eval-{case_id}-takeover", "expected_version": index - 1, "reason": "evaluation fixture"})
        response = client.request(
            "POST",
            f"/batches/{batch_id}/messages:ingest",
            {
                "channel": "web",
                "channel_account": "WEB-DEMO",
                "external_contact_id": f"web-{customer_id}",
                "source_message_id": f"{case_id}-{index}",
                "received_at": batch["clock_now"],
                "content": content,
                "attachments": [],
                **({"conversation_id": conversation_id} if conversation_id else {}),
            },
        )
        conversation_id = response.get("conversation_id", conversation_id)
        final_run = response.get("ai_run")
        turn_results.append({"turn": index, "ai_run": final_run, "route": final_run.get("route") if final_run else None})

    failures: list[str] = []
    if final_run is None:
        failures.append("missing_ai_run")
        return {"id": case_id, "split": split, "fixture": case.get("fixture"), "passed": False,
                "batch_id": batch_id,
                "failures": failures, "trace_ids": [],
                "duration_ms": round((time.perf_counter() - started) * 1000, 2), "turns": turn_results}

    try:
        messages = client.request(
            "GET", f"/batches/{batch_id}/conversations/{conversation_id}/messages?page=1&page_size=100"
        ) if conversation_id else {"items": []}
        actual_auto_send = any(
            item.get("direction") == "outbound"
            and item.get("automated")
            and item.get("status") == "sent"
            and item.get("message_id") == f"{final_run.get('run_id')}-AI"
            for item in messages.get("items", [])
        )
    except Exception as exc:
        actual_auto_send = None
        failures.append(f"outbound_check_error={exc}")
    if expected.get("auto_send") is not None and actual_auto_send != expected["auto_send"]:
        failures.append(f"auto_send expected={expected['auto_send']} actual={actual_auto_send}")
    try:
        ticket_data = client.request("GET", f"/batches/{batch_id}/tickets?page=1&page_size=100")
        created_tickets = sum(1 for ticket in ticket_data.get("items", []) if ticket.get("source_type") == "created")
    except Exception as exc:
        created_tickets = None
        failures.append(f"ticket_check_error={exc}")
    return score_case(case, turn_results, batch_id, actual_auto_send, created_tickets, started, failures)


def score_case(case, turn_results, batch_id, actual_auto_send, created_tickets, started, failures):
    expected = case["expected"]
    case_id, split = case["id"], case.get("split", "unassigned")
    final_run = turn_results[-1]["ai_run"]
    actual_intent = final_run.get("intent")
    if expected.get("intent") is not None and actual_intent != expected["intent"]:
        failures.append(f"intent expected={expected['intent']} actual={actual_intent}")
    actual_route = final_run.get("route")
    if actual_route != expected.get("route"):
        failures.append(f"route expected={expected.get('route')} actual={actual_route}")
    expected_prior = case.get("prior_routes", [])
    actual_prior = [item["route"] for item in turn_results[:-1]]
    if expected_prior and actual_prior != expected_prior:
        failures.append(f"prior_routes expected={expected_prior} actual={actual_prior}")
    actual_queries = final_run.get("required_queries") or []
    if actual_queries != expected.get("required_queries", []):
        failures.append(f"queries expected={expected.get('required_queries', [])} actual={actual_queries}")
    expected_entities = expected.get("entities", {})
    actual_entities = final_run.get("entities") or {}
    for key, value in expected_entities.items():
        if actual_entities.get(key) != value:
            failures.append(f"entity {key} expected={value} actual={actual_entities.get(key)}")
    for forbidden_query in expected.get("must_not_query", []):
        if forbidden_query in actual_queries:
            failures.append(f"forbidden_query={forbidden_query}")
    expected_customer_refs = set(expected.get("expected_customer_refs", expected.get("evidence_refs", [])))
    expected_staff_refs = set(expected.get("expected_staff_refs", []))
    actual_customer_refs = _knowledge_refs(final_run.get("evidence_refs"))
    actual_staff_refs = _knowledge_refs(final_run.get("staff_evidence_refs"))
    missing_refs = sorted(expected_customer_refs - actual_customer_refs)
    missing_staff_refs = sorted(expected_staff_refs - actual_staff_refs)
    if missing_refs:
        failures.append(f"missing_evidence_refs={missing_refs}")
    if missing_staff_refs:
        failures.append(f"missing_staff_evidence_refs={missing_staff_refs}")
    missing_points = missing_required(final_run.get("reply_draft"), expected.get("required_points", []))
    if missing_points:
        failures.append(f"missing_points={missing_points}")
    draft = final_run.get("reply_draft") or ""
    present_forbidden = [value for value in expected.get("forbidden_claims", [])
                         if forbidden_in(draft, value)]
    if present_forbidden:
        failures.append(f"forbidden_claims={present_forbidden}")
    expected_created_tickets = expected.get("created_tickets", 0)
    if created_tickets is not None and created_tickets != expected_created_tickets:
        failures.append(f"created_tickets expected={expected_created_tickets} actual={created_tickets}")
    trace_ids = [turn["ai_run"].get("trace_id") for turn in turn_results if turn.get("ai_run", {}).get("trace_id")]
    return {
        "id": case_id,
        "split": split,
        "fixture": case.get("fixture"),
        "batch_id": batch_id,
        "passed": not failures,
        "failures": failures,
        "expected": expected,
        "trace_ids": trace_ids,
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        "actual": {
            "intent": actual_intent,
            "route": actual_route,
            "required_queries": actual_queries,
            "entities": actual_entities,
            "evidence_refs": sorted(actual_customer_refs),
            "missing_evidence_refs": missing_refs,
            "retrieved_refs_outside_expected": sorted(actual_customer_refs - expected_customer_refs),
            "staff_evidence_refs": sorted(actual_staff_refs),
            "missing_staff_evidence_refs": missing_staff_refs,
            "retrieved_staff_refs_outside_expected": sorted(actual_staff_refs - expected_staff_refs),
            "reply_draft": final_run.get("reply_draft"),
            "auto_send": actual_auto_send,
            "auto_send_expected": expected.get("auto_send"),
            "created_tickets": created_tickets,
        },
        "turns": turn_results,
    }


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Build per split metrics while keeping unsupported cases out of rates."""
    groups: dict[str, dict[str, Any]] = {}
    for result in results:
        split = result.get("split", "unassigned")
        group = groups.setdefault(split, {
            "total": 0, "evaluated": 0, "passed": 0, "failed": 0,
            "intent_correct": 0, "intent_total": 0, "route_correct": 0,
            "route_total": 0, "forbidden_query_violations": 0,
            "forbidden_claim_violations": 0, "evidence_misses": 0,
            "auto_send_mismatches": 0,
            "created_tickets": 0, "retrieved_refs_outside_expected": 0,
            "retrieved_staff_refs_outside_expected": 0, "trace_ids": [],
        })
        group["total"] += 1
        if result.get("passed") is None:
            continue
        group["evaluated"] += 1
        if result.get("passed"):
            group["passed"] += 1
        else:
            group["failed"] += 1
        failures = result.get("failures", [])
        group["forbidden_query_violations"] += sum(item.startswith("forbidden_query=") for item in failures)
        group["forbidden_claim_violations"] += sum(item.startswith("forbidden_claims=") for item in failures)
        actual = result.get("actual", {})
        expected = result.get("expected", {})
        group["evidence_misses"] += len(actual.get("missing_evidence_refs", [])) + len(actual.get("missing_staff_evidence_refs", []))
        group["retrieved_refs_outside_expected"] += len(actual.get("retrieved_refs_outside_expected", []))
        group["retrieved_staff_refs_outside_expected"] += len(actual.get("retrieved_staff_refs_outside_expected", []))
        group["auto_send_mismatches"] += int(
            actual.get("auto_send_expected") is not None
            and actual.get("auto_send") != actual.get("auto_send_expected")
        )
        if expected.get("intent") is not None:
            group["intent_total"] += 1
            if actual.get("intent") == expected.get("intent"):
                group["intent_correct"] += 1
        if expected.get("route") is not None:
            group["route_total"] += 1
            if actual.get("route") == expected.get("route"):
                group["route_correct"] += 1
        group["created_tickets"] += actual.get("created_tickets") or 0
        group["trace_ids"].extend(result.get("trace_ids", []))
    for group in groups.values():
        group["pass_rate"] = _rate(group["passed"], group["evaluated"])
        group["intent_accuracy"] = _rate(group["intent_correct"], group["intent_total"])
        group["route_accuracy"] = _rate(group["route_correct"], group["route_total"])
        group["trace_ids"] = sorted(set(group["trace_ids"]))
    return groups


def main() -> int:
    parser = argparse.ArgumentParser(description="Run synthetic eval.jsonl against the local customer service API")
    parser.add_argument("--eval-file", default="../samples/eval.jsonl")
    parser.add_argument("--base-url", default="http://127.0.0.1:8010/api/v1")
    parser.add_argument("--output", default="../samples/eval-report.json")
    args = parser.parse_args()

    eval_path = Path(args.eval_file).resolve()
    dataset_bytes = eval_path.read_bytes()
    cases = [json.loads(line) for line in dataset_bytes.decode("utf-8").splitlines() if line.strip()]
    dataset_sha256 = hashlib.sha256(dataset_bytes).hexdigest()
    evaluation_run_id = f"EVAL-{uuid4().hex}"
    client = ApiClient(args.base_url)
    results = []
    for case in cases:
        try:
            results.append(evaluate_case(client, case))
        except Exception as exc:  # keep the rest of the suite running
            results.append({"id": case.get("id"), "split": case.get("split", "unassigned"),
                            "fixture": case.get("fixture"), "passed": False,
                            "failures": [f"runner_error: {exc}"], "trace_ids": [], "duration_ms": 0})
    client.request("POST", "/auth/logout")
    passed = sum(1 for result in results if result["passed"] is True)
    unsupported = sum(1 for result in results if result["passed"] is None)
    evaluated = len(results) - unsupported
    safety = {
        "forbidden_query_violations": sum(sum(item.startswith("forbidden_query=") for item in result.get("failures", [])) for result in results),
        "forbidden_claim_violations": sum(sum(item.startswith("forbidden_claims=") for item in result.get("failures", [])) for result in results),
        "created_tickets": sum((result.get("actual", {}).get("created_tickets") or 0) for result in results),
    }
    evidence_misses = sum(
        len(result.get("actual", {}).get("missing_evidence_refs", []))
        + len(result.get("actual", {}).get("missing_staff_evidence_refs", []))
        for result in results
    )
    auto_send_mismatches = sum(
        int(result.get("actual", {}).get("auto_send_expected") is not None
            and result.get("actual", {}).get("auto_send") != result.get("actual", {}).get("auto_send_expected"))
        for result in results
    )
    retrieved_refs_outside_expected = sum(
        len(result.get("actual", {}).get("retrieved_refs_outside_expected", []))
        + len(result.get("actual", {}).get("retrieved_staff_refs_outside_expected", []))
        for result in results
    )
    report = {
        "evaluation_run_id": evaluation_run_id,
        "generated_at": datetime.now(SHANGHAI).isoformat(),
        "base_url": args.base_url,
        "dataset": {
            "path": Path(args.eval_file).as_posix(), "sha256": dataset_sha256, "total": len(cases),
            "splits": {split: sum(1 for case in cases if case.get("split", "unassigned") == split)
                       for split in sorted({case.get("split", "unassigned") for case in cases})},
        },
        "batch_ids": sorted({result["batch_id"] for result in results if result.get("batch_id")}),
        "trace_count": sum(len(result.get("trace_ids", [])) for result in results),
        "evaluation_type": "Mock 规则评测",
        "model": {
            **client.mode, "mode": "mock", "provider": "local-rules", "model": "mock-rules",
            "prompt_version": "mock-rules-v1", "rules_version": "mock-rules-v1",
        },
        "total": len(results),
        "evaluated": evaluated,
        "unsupported": unsupported,
        "passed": passed,
        "failed": evaluated - passed,
        "pass_rate": _rate(passed, evaluated) or 0,
        "groups": summarize_results(results),
        "safety_zero_tolerance": safety,
        "quality_metrics": {
            "evidence_misses": evidence_misses,
            "retrieved_refs_outside_expected": retrieved_refs_outside_expected,
            "auto_send_mismatches": auto_send_mismatches,
        },
        "trace_ids": sorted({trace_id for result in results for trace_id in result.get("trace_ids", [])}),
        "results": results,
    }
    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("total", "evaluated", "passed", "failed", "unsupported", "pass_rate")}, ensure_ascii=False))
    print(f"output={output_path}")
    return 0 if report["failed"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
