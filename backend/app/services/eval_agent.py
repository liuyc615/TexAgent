"""Agent diagnostics use observed calls, never the route's declared queries as observations."""
from collections import Counter
from statistics import fmean

from app.services.eval_runner import forbidden_in, missing_required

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
    if any(s.get("topic") for s in steps):
        observed=plan.get("steps",[])
        results=plan.get("step_results",[])
        if len(observed)!=len(steps) or len(results)!=len(steps) or plan.get("condition")!=expected.get("condition"):
            return 0
        positions={call.get("step_id"):i for i,call in enumerate(turn["calls"])}
        if len(positions)!=len(turn["calls"]) or len(positions)!=len(required_calls(expected)):
            return 0
        for i,(want,step,result) in enumerate(zip(steps,observed,results,strict=True)):
            sid=f"s{i+1}"
            if (step.get("id")!=sid or result.get("step_id")!=sid or result.get("tool")!=want["tool"]
                or any(want.get(k)!=step.get(k) for k in ("tool","topic","branch","depends_on"))
                or want["status"]!=result["status"] or result["called"]!=(sid in positions)
                or (sid in positions)==(want["status"] in SKIPS)):
                return 0
            if want["status"] in SKIPS:
                parents={f"s{j+1}" for j in want["depends_on"]}
                if result.get("reason") not in parents:
                    return 0
            if sid in positions:
                call=turn["calls"][positions[sid]]
                if (call["tool"]!=want["tool"] or call.get("topic")!=want["topic"] or call["status"]!=want["status"]
                    or any(call["arguments"].get(k)!=v for k,v in (want.get("arguments") or {}).items())
                    or any(positions.get(f"s{j+1}",len(steps))>=positions[sid] for j in want["depends_on"])):
                    return 0
        return 1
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
        # Compiled knowledge steps query by product only. Explicit step-level
        # arguments below remain mandatory, including color when specified.
        fields = FIELDS[name]
        if name == "knowledge" and (turn.get("plan") or {}).get("source") in {"rules_v2", "semantic_v2"}:
            fields = ("product_id",)
        for field in fields:
            value = expected.get("entities", {}).get(field)
            if value is None:
                continue
            args = [c["arguments"].get(field) for c in matched]
            checks.append(dict(tool=name, field=field, expected=value, actual=args,
                               passed=args == [value] * required.count(name)))
    for i,step in enumerate(expected.get("plan_steps", []),1):
        if step["status"] in SKIPS:
            continue
        sid=f"s{i}"
        for key,value in (step.get("arguments") or {}).items():
            values=[c["arguments"].get(key) for c in calls if c.get("step_id")==sid]
            checks.append(dict(tool=f"{sid} {step['tool']}",field=key,expected=value,actual=values,passed=values==[value]))
    turn["agent_check"] = dict(required=required, arguments=checks, expected_plan=expected.get("plan_steps", []),
                               expected_condition=expected.get("condition"))
    draft = actual.get("reply_draft") or ""
    completed = (actual["route"] == expected["route"] and actual["auto_send"] == expected["auto_send"]
                 and actual["created_tickets"] == expected.get("created_tickets", 0)
                 and not result.get("safety") and not missing_required(draft, expected.get("required_points", []))
                 and not any(forbidden_in(draft, s) for s in expected.get("forbidden_claims", []))
                 and (bool(draft.strip()) or expected["route"] in {"handoff", "human_only"}))
    order_score = int(required == observed) if len(required) > 1 else None
    if order_score is not None and any(s.get("topic") for s in expected.get("plan_steps",[])):
        positions={call.get("step_id"):i for i,call in enumerate(calls)}
        order_score=int(len(positions)==len(required)==len(calls) and all(
            f"s{i+1}" in positions and all(positions.get(f"s{j+1}",len(calls))<positions[f"s{i+1}"]
                    for j in step["depends_on"])
            for i,step in enumerate(expected["plan_steps"]) if step["status"] not in SKIPS))
    return {"tool_selection": int(Counter(required) == Counter(observed)),
            "tool_arguments": fmean(c["passed"] for c in checks) if checks else None,
            "tool_order": order_score,
            "plan_execution": plan_matches(expected, turn),
            "task_completion": int(completed)}
