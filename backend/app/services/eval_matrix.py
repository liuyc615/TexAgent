"""Paired retrieval benchmark. Fixed intents and public corpus isolate ranking from routing."""
import json
from math import ceil
from statistics import fmean
from time import perf_counter
from uuid import uuid4

from sqlalchemy.orm import Session

from app.agent.tools.knowledge import search_query_for_intent
from app.db.session import engine
from app.db.models import KnowledgeDocument, KnowledgeVersion
from app.schemas import CreateBatchRequest
from app.services.demo_batches import create_batch, load_template
from app.services.eval_center import SAMPLE
from app.services.eval_ranking import score
from app.services.knowledge_index import index_published
from app.services.knowledge_search import search

SCOPE = "rag_matrix"
GROUPS = {
    "A": ("keyword", False, False),
    "B": ("vector", False, False),
    "C": ("hybrid", False, False),
    "D": ("hybrid", True, False),
    "E": ("hybrid", False, True),
    "F": ("hybrid", True, True),
}


def distractors():
    """Synthetic order-specific records. None defines a general product rule."""
    topics = [
        ("克重复测", "每平方米克重取样前先调湿，称量原始记录归档"),
        ("门幅裁剪", "布幅左右各留两厘米，裁片宽度以纸样为准"),
        ("纤维成分", "棉、涤纶与氨纶成分比例按批号留档，送检样编号另附"),
        ("检测报告翻译", "检测报告英文版本的翻译排版需核对项目单位"),
        ("出口认证标志", "目标市场认证标志印刷稿需核实证书图案尺寸"),
        ("寄样包装", "样布标签朝外，打样色卡和寄样清单分袋包装"),
        ("交期变更通知", "交期通知邮件标题标注订单号和预计日期变更次数"),
        ("退换货入库", "退货包裹到仓后按售后单号核对标签并拍照存档"),
        ("缩水测试", "水洗前后尺寸复核表需注明洗涤条件和留样位置"),
        ("色差复核", "同一光源对比图按染色色号命名，样卡与留样配套存放"),
    ]
    fabrics = ["精梳棉汗布", "棉氨弹力布", "涤棉斜纹", "全涤网布", "亚麻混纺",
               "摇粒绒", "纯棉平纹", "速干针织", "弹力斜纹", "双面绒"]
    for i, fabric in enumerate(fabrics):
        for j, (topic, note) in enumerate(topics):
            yield f"Z{i}{j}", f"试单 SX-{200+i} {fabric} · {topic}", f"仅限试单 SX-{200+i}。{note}。"


def dataset():
    docs = {f"{v['id']}@{v['version']}": v["title"] for v in load_template()["knowledge"]
            if v["visibility"] == "public" and v["status"] == "published"}
    docs.update({f"{key}@1": title for key, title, _ in distractors()})
    cases = []
    for line in SAMPLE.with_name("eval-rag-matrix.jsonl").read_text("utf8").splitlines():
        item = json.loads(line)
        if not set(item["targets"]) <= docs.keys() or any(c["id"] == item["id"] for c in cases):
            raise ValueError("invalid retrieval labels")
        grades = {ref: 3 if ref in item["targets"] else 0 for ref in docs}
        for ref in item.get("support", []):
            if ref not in docs or grades[ref] or not item["targets"]:
                raise ValueError("invalid supporting label")
            grades[ref] = 1
        cases.append({**item, "grades": grades})
    return cases, docs


def measure(db, batch, case, settings, group):
    mode, expand, rerank = GROUPS[group]
    query = search_query_for_intent(case["question"], case["intent"], expand)
    config = settings.model_copy(update={"reranker_mode": "local" if rerank else "off",
                                         "retrieval_mode": mode})
    started = perf_counter()
    found = search(db, batch, query, None, config, mode=mode, top_k=5, unrestricted_filters=True)
    ms = round((perf_counter() - started) * 1000, 2)
    if found.error or found.mode != mode:
        raise RuntimeError(found.error or "SEARCH_MODE")
    items = [{k: hit[k] for k in ("reference", "rank", "rrf_rank", "rerank_score",
                                  "lexical_score", "cosine_score")} for hit in found.trace()["candidates"]]
    refs = [x["reference"] for x in items]
    if not set(refs) <= case["grades"].keys():
        raise RuntimeError("UNJUDGED_DOCUMENT")
    return dict(query=query, items=items, ms=ms, status=found.rerank_status,
                fingerprint=found.fingerprint, rerank_ms=found.elapsed_ms,
                scores={str(k): score(refs, case["grades"], k, True) for k in (1, 3, 5)})


def execute(case, settings):
    if settings.embedding_endpoint or settings.embedding_mode != "local" or settings.ai_mode != "mock":
        raise RuntimeError("local models required")
    with engine.connect() as conn:
        conn.begin()
        with Session(conn, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
            req = CreateBatchRequest(template_id="TEXTILE-DEMO-01", mode="mock", purpose="evaluation")
            batch, _ = create_batch(db, req, str(uuid4()), commit=False)
            extra = list(distractors())
            db.add_all(KnowledgeDocument(batch_id=batch.id, id=key, title=title)
                       for key, title, _ in extra)
            db.flush()
            db.add_all(KnowledgeVersion(batch_id=batch.id, document_id=key, id=key+"@1",
                       version=1, visibility="public", status="published",
                       valid_from=batch.initial_time, body=body) for key, _, body in extra)
            db.flush()
            index_published(db, batch.id, settings)
            db.flush()
            groups = {}
            for key in GROUPS:
                for attempt in (1, 2):
                    try:
                        groups[key] = measure(db, batch, case, settings, key)
                        groups[key]["attempts"] = attempt
                        break
                    except RuntimeError as exc:
                        if attempt == 2:
                            groups[key] = {"error": str(exc) if str(exc).isupper() and str(exc).isidentifier()
                                           else "SEARCH_FAILED", "attempts": attempt}
            return {**case, "groups": groups}


def rewrite_gain(valid, base, target):
    """Hold reranking constant. Only compare complete, paired observations."""
    pairs = [(row["groups"][base], row["groups"][target]) for row in valid if row["targets"]]
    negatives = [(row["groups"][base], row["groups"][target]) for row in valid if not row["targets"]]
    changed = [(a, b) for a, b in pairs if a["query"] != b["query"]]
    result = dict(base=base, target=target, count=len(pairs), changed=len(changed),
                  new_returns=sum(not a["items"] and bool(b["items"]) for a,b in negatives),
                  new_empty=sum(bool(a["items"]) and not b["items"] for a,b in negatives),
                  negatives=len(negatives), ranking={})
    for k in ("1", "3", "5"):
        result["ranking"][k] = {}
        for metric in ("recall", "mrr", "ndcg"):
            diffs = [b["scores"][k][metric] - a["scores"][k][metric] for a,b in pairs]
            changes = [d for d, (a,b) in zip(diffs, pairs) if a["query"] != b["query"]]
            result["ranking"][k][metric] = dict(
                delta=fmean(diffs) if diffs else None, changed_delta=fmean(changes) if changes else None,
                wins=sum(d > 0 for d in diffs), losses=sum(d < 0 for d in diffs),
                ties=sum(d == 0 for d in diffs))
    return result


def summarize(rows):
    valid = [r for r in rows if all("error" not in r["groups"][g] for g in GROUPS)]
    result = {}
    for key in GROUPS:
        samples = [r["groups"][key] for r in valid if r["targets"]]
        negative = [r["groups"][key] for r in valid if not r["targets"]]
        times = sorted(s["ms"] for s in samples + negative)
        result[key] = {
            "ranking": {k: {m: fmean(s["scores"][k][m] for s in samples)
                            for m in ("recall", "hit", "mrr", "precision", "ndcg")}
                        for k in ("1", "3", "5")} if samples else {},
            "latency": {str(p): times[ceil(len(times)*p/100)-1] if times else None for p in (50, 95)},
            "empty": sum(not s["items"] for s in negative),
            "applied": sum(s["status"] == "applied" for s in samples + negative),
            "competitive": {str(k): sum(len(s["items"]) > k for s in samples) for k in (1, 3, 5)},
            "errors": sum("error" in r["groups"][key] for r in rows),
            "retries": sum(r["groups"][key]["attempts"] > 1 for r in rows),
        }
    return dict(done=len(rows), errors=len(rows)-len(valid), queries=len(samples),
                negatives=len(negative), groups=result, verdict="仅诊断",
                rewrite_gain=[rewrite_gain(valid, "C", "D"), rewrite_gain(valid, "E", "F")])
