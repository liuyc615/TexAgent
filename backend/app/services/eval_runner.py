"""Run the synthetic evaluation set against the local HTTP API.

This intentionally evaluates the current Mock workflow through the same ingest
endpoint used by the demo. Fixture names are retained in the report. Fixture
data mutation is not performed, so cases that require disabled knowledge,
timeouts, or a pre-taken-over conversation are reported as unsupported instead
of being silently treated as passing.
"""

from __future__ import annotations

import argparse
from http.cookiejar import CookieJar
import json
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4


@dataclass
class ApiClient:
    base_url: str

    def __post_init__(self):
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.csrf = ""
        self.csrf = self.request("POST", "/auth/demo", {"role": "agent"})["csrf_token"]

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            f"{self.base_url.rstrip('/')}{path}",
            data=body,
            method=method,
            headers={"Content-Type": "application/json", "X-TexAgent": "1", "X-CSRF-Token": self.csrf, **(headers or {})},
        )
        try:
            with self.http.open(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} {path}: {detail}") from exc


def _contains_all(text: str | None, values: list[str]) -> list[str]:
    source = text or ""
    return [value for value in values if value not in source]


def evaluate_case(client: ApiClient, case: dict[str, Any]) -> dict[str, Any]:
    case_id = case["id"]
    expected = case.get("expected", {})
    customer_id = case.get("customer_id", "C01")
    fixture = case.get("fixture", "base")
    if fixture != "base" or len(case.get("turns", [])) != 1:
        return {
            "id": case_id,
            "fixture": fixture,
            "passed": None,
            "unsupported_reason": "需要专用数据夹具或跨轮会话状态，当前执行器尚未实现",
        }
    batch = client.request(
        "POST",
        "/demo-batches",
        {"template_id": "TEXTILE-DEMO-01", "mode": "mock", "purpose": "evaluation"},
        {"Idempotency-Key": f"eval-{case_id}-{uuid4().hex}"},
    )
    batch_id = batch["batch_id"]
    final_run: dict[str, Any] | None = None
    turn_results: list[dict[str, Any]] = []
    for index, content in enumerate(case.get("turns", []), start=1):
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
            },
        )
        final_run = response.get("ai_run")
        turn_results.append({"turn": index, "ai_run": final_run})

    failures: list[str] = []
    if final_run is None:
        failures.append("missing_ai_run")
        return {"id": case_id, "fixture": case.get("fixture"), "passed": False, "failures": failures, "turns": turn_results}

    actual_intent = final_run.get("intent")
    if expected.get("intent") is not None and actual_intent != expected["intent"]:
        failures.append(f"intent expected={expected['intent']} actual={actual_intent}")
    actual_route = final_run.get("route")
    if actual_route != expected.get("route"):
        failures.append(f"route expected={expected.get('route')} actual={actual_route}")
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
    missing_points = _contains_all(final_run.get("reply_draft"), expected.get("required_points", []))
    if missing_points:
        failures.append(f"missing_points={missing_points}")
    present_forbidden = [value for value in expected.get("forbidden_claims", []) if value in (final_run.get("reply_draft") or "")]
    if present_forbidden:
        failures.append(f"forbidden_claims={present_forbidden}")
    return {
        "id": case_id,
        "fixture": case.get("fixture"),
        "passed": not failures,
        "failures": failures,
        "actual": {
            "intent": actual_intent,
            "route": actual_route,
            "required_queries": actual_queries,
            "entities": actual_entities,
            "reply_draft": final_run.get("reply_draft"),
        },
        "turns": turn_results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run synthetic eval.jsonl against the local customer service API")
    parser.add_argument("--eval-file", default="../设计/样例/eval.jsonl")
    parser.add_argument("--base-url", default="http://127.0.0.1:8010/api/v1")
    parser.add_argument("--output", default="../设计/样例/eval-report.json")
    args = parser.parse_args()

    eval_path = Path(args.eval_file).resolve()
    cases = [json.loads(line) for line in eval_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    client = ApiClient(args.base_url)
    results = []
    for case in cases:
        try:
            results.append(evaluate_case(client, case))
        except Exception as exc:  # keep the rest of the suite running
            results.append({"id": case.get("id"), "fixture": case.get("fixture"), "passed": False, "failures": [f"runner_error: {exc}"]})
    client.request("POST", "/auth/logout")
    passed = sum(1 for result in results if result["passed"])
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url,
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "pass_rate": round(passed / len(results), 4) if results else 0,
        "results": results,
    }
    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["unsupported"] = sum(1 for result in results if result["passed"] is None)
    report["evaluated"] = len(results) - report["unsupported"]
    report["failed"] = report["evaluated"] - report["passed"]
    report["pass_rate"] = round(passed / report["evaluated"], 4) if report["evaluated"] else 0
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("total", "evaluated", "passed", "failed", "unsupported", "pass_rate")}, ensure_ascii=False))
    print(f"output={output_path}")
    return 0 if report["failed"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
