"""Compare human ratings with the judge on the same immutable draft."""
from collections import defaultdict


def targets(sample):
    judge = sample.get("judge")
    if not judge or sample.get("judge_error") or not sample.get("turns") or not sample["turns"][-1].get("model_draft"):
        return {}
    values = {k: judge[k] for k in ("expression", "completeness", "relevancy")}
    if sample.get("expected", {}).get("reference_answer") and judge.get("correctness") is not None:
        values["correctness"] = judge["correctness"]
    for i, claim in enumerate(judge.get("claims", [])):
        values[f"claim_{i}"] = int(bool(claim["support"]))
    return values


def calibration(rows, logs):
    history = defaultdict(list)
    for log in logs:
        entry = log.details
        history[entry["case_id"], entry["sample"]].append({**entry, "created_at": log.created_at})
    totals = {}
    eligible = rated = disputed = 0
    for row in rows:
        row["calibrations"] = []
        for index, sample in enumerate(row.get("samples") or [row], 1):
            values = targets(sample)
            if not values:
                continue
            eligible += 1
            notes = history[row["id"], index]
            differences = {}
            if notes:
                rated += 1
                for key, value in values.items():
                    diff = value - notes[0]["scores"][key]
                    group = "support" if key.startswith("claim_") else key
                    counts = totals.setdefault(group, dict(higher=0, lower=0, matched=0))
                    counts["higher" if diff > 0 else "lower" if diff < 0 else "matched"] += 1
                    if diff:
                        differences[key] = diff
                disputed += bool(differences)
            row["calibrations"].append(dict(sample=index, history=notes, differences=differences, judge=values))
    return dict(eligible=eligible, rated=rated, disputed=disputed, dimensions=totals)
