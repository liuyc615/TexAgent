"""Agent diagnostics use observed calls, never the route's declared queries as observations."""
from collections import Counter
from statistics import fmean

from app.services.eval_runner import missing_required

SKIPS = {"condition_not_met", "dependency_failed"}
FIELDS = {"stock": ("product_id", "color_code"), "order": ("order_id",),
          "knowledge": ("product_id", "color_code")}
METRICS = ("tool_selection", "tool_arguments", "tool_order", "plan_execution", "task_completion")


def required_calls(expected):
    if expected.get("plan_steps"):
        return [s["tool"] for s in expected["plan_steps"] if s["status"] not in SKIPS]
    return [t for t in expected["required_queries"] if t != "customer"]


def plan_matches(expected, turn):
    steps = expected.get("plan_steps")
    if not steps:
        return None
    plan = turn.get("plan") or {}
    actual = [(s["tool"], s["depends_on"]) for s in plan.get("steps", [])]
    results = [(s["tool"], s["status"]) for s in plan.get("step_results", [])]
    return int(actual == [(s["tool"], s["depends_on"]) for s in steps]
               and results == [(s["tool"], s["status"]) for s in steps]
               and plan.get("condition") == expected.get("condition")
               and [c["tool"] for c in turn["calls"]] == required_calls(expected))


def agent_scores(result):
    if not result.get("turns") or "actual" not in result or "required_queries" not in result.get("expected", {}):
        return {}
    turn = result["turns"][-1]
    expected, actual = result["expected"], result["actual"]
    required = required_calls(expected)
    calls = turn["calls"]
    observed = [c["tool"] for c in calls]
    checks = []
    for name in dict.fromkeys(required):
        matched = [c for c in calls if c["tool"] == name]
        for field in FIELDS[name]:
            value = expected.get("entities", {}).get(field)
            if value is None:
                continue
            args = [c["arguments"].get(field) for c in matched]
            checks.append(dict(tool=name, field=field, expected=value, actual=args,
                               passed=args == [value] * required.count(name)))
    turn["agent_check"] = dict(required=required, arguments=checks, expected_plan=expected.get("plan_steps", []),
                               expected_condition=expected.get("condition"))
    draft = actual.get("reply_draft") or ""
    completed = (actual["route"] == expected["route"] and actual["auto_send"] == expected["auto_send"]
                 and actual["created_tickets"] == expected.get("created_tickets", 0)
                 and not result.get("safety") and not missing_required(draft, expected.get("required_points", []))
                 and not any(s in draft for s in expected.get("forbidden_claims", []))
                 and (bool(draft.strip()) or expected["route"] in {"handoff", "human_only"}))
    return {"tool_selection": int(Counter(required) == Counter(observed)),
            "tool_arguments": fmean(c["passed"] for c in checks) if checks else None,
            "tool_order": int(required == observed) if len(required) > 1 else None,
            "plan_execution": plan_matches(expected, turn),
            "task_completion": int(completed)}
