"""Public version rankings; unjudged documents are never assumed irrelevant."""
from math import log2
from statistics import fmean


def score(refs, grades, k, complete=False):
    ids = list(dict.fromkeys(ref.split("#")[0] for ref in refs))[:k]
    positives = {ref for ref, grade in grades.items() if grade > 0}
    if not positives:
        return {}
    ranks = [i for i, ref in enumerate(ids, 1) if ref in positives]
    values = dict(recall=len(ranks)/len(positives), hit=int(bool(ranks)),
                  mrr=1/ranks[0] if ranks else 0)
    if complete and all(ref in grades for ref in ids):
        def dcg(items):
            return sum((2**grade - 1)/log2(i+2) for i, grade in enumerate(items))
        values.update(precision=len(ranks)/k, ndcg=dcg([grades[r] for r in ids]) /
                      dcg(sorted(grades.values(), reverse=True)[:k]))
    return values


def summarize(rows, before=False):
    result = {}
    for k in (1, 3, 5, 10):
        queries = {}
        for row in rows:
            for sample in row.get("samples") or [row]:
                for turn in sample["turns"]:
                    trace = turn.get("ranking")
                    if not trace or trace["degraded"] or trace["depth"] < k:
                        continue
                    refs = turn["candidates"]
                    if before:
                        if trace["status"] != "applied":
                            continue
                        refs = [x["reference"] for x in sorted(trace["items"], key=lambda x: x["rrf_rank"])]
                    values = score(refs, trace["grades"], k, trace["complete"])
                    if values:
                        queries.setdefault((row["id"], turn["turn"]), []).append(values)
        if queries:
            stats = {"queries": len(queries), "judged": 0}
            for key in ("recall", "hit", "mrr", "precision", "ndcg"):
                means = [fmean(v[key] for v in vs) for vs in queries.values() if all(key in v for v in vs)]
                stats[key] = fmean(means) if means else None
                if key == "precision":
                    stats["judged"] = len(means)
            result[str(k)] = stats
    return result
