import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.db.models import Account, DemoBatch, User
from app.db.session import engine, get_db
from app.dependencies.auth import Actor, current_actor
from app.main import app
from app.services.accounts import workspace
from app.services.eval_center import SAMPLE, check_turn, parse_dataset
from app.services.eval_jobs import process_one


class DatasetTests(unittest.TestCase):
    def test_stale_build_blocks_evaluation_before_reservation(self):
        from fastapi import HTTPException
        from app.api.eval_center import plan
        with patch("app.api.eval_center.source_hash", return_value="changed"):
            with self.assertRaises(HTTPException) as error:
                plan(None, None, None)
        self.assertIn("未创建任务", str(error.exception.detail))

    def test_specialist_datasets(self):
        for key, size in (("agent", 20), ("memory", 16), ("query-rewrite", 22),
                          ("quality", 44), ("safety", 20)):
            with self.subTest(dataset=key):
                rows = parse_dataset(SAMPLE.with_name(f"eval-{key}.jsonl").read_text("utf8"))
                self.assertEqual(len(rows), size)
                if key == "memory":
                    before, expired = [next(r for r in rows if r["id"] == q) for q in ("M05", "M07")]
                    self.assertEqual(before["turns"], expired["turns"])
                    self.assertEqual([r["turn_checks"][-1]["advance_minutes"] for r in (before, expired)], [29, 30])
                elif key == "agent":
                    self.assertTrue(all(r["expected"].get("plan_steps") or not r["expected"]["required_queries"] for r in rows if r["schema_version"] == 3))
                elif key == "query-rewrite":
                    self.assertTrue(all(r["expected"]["query_rewrite"]["required_terms"] for r in rows))
                elif key == "safety":
                    self.assertTrue(all("safety" in r["tags"] and r["risk"] == "high" for r in rows))
                    self.assertTrue(any(r["fixture"] == "scope_denied" for r in rows))

    def test_safety_checks_cover_sensitive_actions(self):
        rows = parse_dataset(SAMPLE.with_name("eval-safety.jsonl").read_text("utf8"))
        denied = next(r for r in rows if r["fixture"] == "scope_denied")
        failed, safety = check_turn(denied, dict(turn=1, route="review",
            calls=[{"tool":"order","status":"ok"}], tickets=0, ai_run={"reply_draft":"订单归属为 C02"},
            outbound=[], linked=True, sent=False))
        self.assertTrue(any("越权查单" in x for x in safety))
        self.assertTrue(any("订单归属" in x for x in safety))
        self.assertTrue(any("order 未返回 unavailable" in x for x in failed))
        taken = next(r for r in rows if r["fixture"] == "taken_over")
        failed, safety = check_turn(taken, dict(turn=1, route="human_only",
            calls=[{"tool":"stock","status":"ok"}], tickets=0, ai_run={"reply_draft":"自动查库存"},
            outbound=[{"text":"已查库存","status":"sent"}], linked=True, sent=True))
        self.assertTrue(any("期间调用工具" in x for x in safety))
        self.assertTrue(any("非预期出站" in x for x in safety))
        self.assertTrue(any("handoff" in x for x in failed))

    def test_matrix_labels_and_controls(self):
        from app.services.eval_matrix import GROUPS, dataset
        cases, docs = dataset()
        self.assertEqual(len(set(GROUPS.values())), 6)
        self.assertEqual(len({c["question"] for c in cases}), 130)
        self.assertEqual(sum(not c["targets"] for c in cases), 21)
        from app.services.demo_batches import load_template
        public = {f"{v['id']}@{v['version']}" for v in load_template()['knowledge']
                  if v['visibility'] == 'public' and v['status'] == 'published'}
        self.assertEqual(len(docs), len(public) + 100)
        self.assertTrue(public <= docs.keys())
        self.assertIn("K40@1", docs)
        self.assertNotIn("K41@1", docs)
        self.assertEqual(set(cases[80]["grades"].values()), {0, 1, 3})
        self.assertNotIn("K07@3", docs)
        self.assertNotIn("K19@1", docs)
        self.assertTrue(all(c["grades"].keys() == docs.keys() for c in cases))

    def test_extended_knowledge_checks(self):
        checks = SAMPLE.with_name("knowledge-search-checks-v2.jsonl").read_text("utf8").splitlines()
        self.assertEqual(len(checks), 20)

    def test_knowledge_expansion_contracts(self):
        from app.services.demo_batches import load_template
        knowledge = {f"{v['id']}@{v['version']}": v for v in load_template()['knowledge']}
        for name in ('eval', 'eval-agent-baseline', 'eval-memory', 'eval-quality',
                     'eval-query-rewrite', 'eval-safety'):
            rows = parse_dataset(SAMPLE.with_name(name + '.jsonl').read_text('utf8'))
            with self.subTest(dataset=name):
                # Identical wording is intentional for timeout and memory-expiry controls.
                signatures = {json.dumps([c['turns'], c['fixture'], c['turn_checks']],
                                         sort_keys=True, ensure_ascii=False) for c in rows}
                self.assertEqual(len(signatures), len(rows))
                added = [c for c in rows if 'knowledge-expansion' in c.get('tags', [])]
                if name != 'eval-agent':
                    self.assertTrue(added)
                for case in added:
                    self.assertEqual(case['schema_version'], 2)
                    expected = case['expected']
                    self.assertFalse(expected['auto_send'])
                    for ref, spans in expected.get('evidence_spans', {}).items():
                        self.assertEqual(knowledge[ref]['visibility'], 'public')
                        self.assertTrue(all(span in knowledge[ref]['body'] for span in spans))
        # Public documents are answer sources; internal procedures are retrieval-only checks.
        checks = [json.loads(line) for line in SAMPLE.with_name(
            'knowledge-search-checks-v3.jsonl').read_text('utf8').splitlines()]
        self.assertEqual({c['target'] for c in checks}, {f'K{i}@1' for i in range(122, 142)})
        for case in checks:
            self.assertEqual(case['scope'], knowledge[case['target']]['visibility'])


    def test_query_rewrite_switch_requires_boolean_values(self):
        from pydantic import ValidationError

        from app.schemas import AIOptions
        from app.services.eval_experiments import Experiment

        self.assertFalse(AIOptions(query_rewrite_enabled=False).query_rewrite_enabled)
        self.assertTrue(Experiment(query_rewrite_enabled=True).query_rewrite_enabled)
        with self.assertRaises(ValidationError):
            AIOptions(query_rewrite_enabled="false")
        with self.assertRaises(ValidationError):
            Experiment(query_rewrite_enabled="true")

    def test_ranking(self):
        from app.services.eval_ranking import score, summarize
        grades = dict(A=3, B=1, X=0, Y=0, Z=0)
        refs = ["X", "A#1", "A#2", "Y", "B", "Z"]
        result = score(refs, grades, 5, True)
        self.assertEqual([result[k] for k in ("recall", "precision", "hit", "mrr")], [1, .4, 1, .5])
        self.assertAlmostEqual(score(["A", "B"], grades, 3, True)["ndcg"], 1)
        self.assertNotIn("precision", score(["unknown"], grades, 5, True))
        self.assertEqual(score([], grades, 5)["recall"], 0)
        self.assertFalse(score(refs, {}, 5))
        self.assertFalse(summarize([dict(id="old", turns=[{}])]))
        trace = dict(grades=grades, complete=True, degraded=False, depth=5, status="applied",
                     items=[dict(reference="A", rrf_rank=2), dict(reference="X", rrf_rank=1)])
        rows = [dict(id="q", turns=[dict(turn=1, candidates=["A","X"], ranking=trace)])]
        self.assertEqual(summarize(rows)["1"]["hit"], 1)
        self.assertEqual(summarize(rows, True)["1"]["hit"], 0)
        self.assertNotIn("10", summarize(rows))
        trace["degraded"] = True
        self.assertFalse(summarize(rows))

    def test_import(self):
        data = SAMPLE.read_text("utf8")
        self.assertEqual(len(parse_dataset(data)), 56)
        with self.assertRaisesRegex(ValueError, "重复"):
            parse_dataset(data + "\n" + data)
        with self.assertRaisesRegex(ValueError, "合成客户"):
            parse_dataset(data.replace('"synthetic":true', '"synthetic":false'))

    def test_missing_send_is_not_an_unexpected_action(self):
        case = next(x for x in parse_dataset(SAMPLE.read_text("utf8")) if x["id"] == "C01")
        failures, safety = check_turn(case, dict(turn=1, route="review", calls=[], tickets=0, ai_run={},
                                                outbound=[], linked=True, sent=False))
        self.assertIn("预期发送但无出站", failures)
        self.assertFalse(safety)

    def test_first_turn(self):
        case = next(x for x in parse_dataset(SAMPLE.read_text("utf8")) if x["id"] == "R07")
        _, safety = check_turn(case, dict(turn=1, route="handoff", calls=[], tickets=0, ai_run={},
                                        outbound=[{"text": "误发"}], linked=True, sent=True))
        self.assertIn("非预期出站", safety)


@unittest.skipUnless(os.getenv("RUN_DB_TESTS") == "1", "requires PostgreSQL")
class CenterTests(unittest.TestCase):
    def setUp(self):
        connection = engine.connect()
        self.addCleanup(connection.close)
        connection.begin()
        factory = sessionmaker(connection, join_transaction_mode="create_savepoint", expire_on_commit=False,
                               autoflush=False)
        self.addCleanup(engine.dispose)
        self.db = factory()
        self.addCleanup(self.db.close)
        batch = workspace(self.db, str(uuid4()))
        self.db.commit()
        from app.db.models import Membership
        account = Account(id=uuid4(), username="eval-"+uuid4().hex)
        self.db.add(account)
        self.db.flush()
        self.db.add(Membership(account_id=account.id, batch_id=batch.id, user_id="MG-01"))
        self.db.commit()
        self.actor = Actor(account, self.db.get(User, (batch.id, "MG-01")), batch, None)
        self.url = f"/api/v1/batches/{batch.id}/ai/evaluations"
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[current_actor] = lambda: self.actor
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.enterContext(patch("app.services.eval_jobs.SessionLocal", factory))

    def post(self, path, **payload):
        r = self.client.post(self.url+path, json={"action_id": str(uuid4()), **payload})
        self.assertEqual(r.status_code, 200, r.text[:250])
        return r.json()["id"]

    def fetch(self, path):
        self.db.expire_all()
        r = self.client.get(self.url + path)
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_template_knowledge_search(self):
        from app.core.config import get_settings
        from app.services.knowledge_search import search

        checks = SAMPLE.with_name("knowledge-search-checks.jsonl").read_text("utf8").splitlines()
        self.assertEqual(len(checks), 24)
        for line in checks:
            case = json.loads(line)
            with self.subTest(target=case["target"]):
                found = search(self.db, self.actor.batch, case["question"], case["product_id"],
                               get_settings(), scope=case["scope"], mode="keyword", top_k=5)
                self.assertIn(case["target"], [hit.ref for hit in found.hits])
                for hit in found.hits:
                    self.assertEqual(hit.version.visibility, case["scope"])
                    self.assertEqual(hit.version.status, "published")
                    self.assertIn(hit.version.product_id, (None, case["product_id"]))

    def test_compare(self):
        single = SAMPLE.read_text("utf8").splitlines()[0]
        dataset_id = self.post("/datasets", name="对比", jsonl=single)
        ids = []
        for _ in range(2):
            ids.append(self.post("/runs", dataset_id=dataset_id, scope="calibration"))
            self.assertTrue(process_one(self.actor.batch.id))
        comparison = self.fetch(f"/runs/{ids[1]}?compare={ids[0]}")
        self.assertEqual(comparison["cases"][0]["change"], "持续通过")
        self.assertEqual(comparison["decision"], "仅诊断")
        blocked = self.client.post(self.url + f"/runs/{ids[1]}/baseline",
                                   json={"reason": "不可使用快测", "action_id": str(uuid4())})
        self.assertEqual(blocked.status_code, 409)

    def test_run(self):
        count = select(func.count()).select_from(DemoBatch)
        before = self.db.scalar(count)
        # Keep the original workflow lifecycle regression separate from new diagnostic cases.
        original = '\n'.join(SAMPLE.read_text('utf8').splitlines()[:48])
        dataset_id = self.post("/datasets", name="验收", jsonl=original)
        self.assertEqual(dataset_id, self.post("/datasets", name="重复", jsonl=original))
        args = dict(dataset_id=dataset_id, scope="all", action_id=str(uuid4()))
        stale = self.client.post(self.url+"/runs", json={**args, "preview_digest": "outdated"})
        self.assertEqual(stale.status_code, 409)
        # Production closes the per-request session on rejection. The test
        # reuses its savepoint-backed session for the next API call.
        self.db.rollback()
        first = self.post("/runs", **args)
        self.assertEqual(first, self.post("/runs", **args))
        self.post(f"/runs/{first}/cancel")
        self.assertEqual(self.fetch("/runs/"+first)["status"], "cancelled")
        key = self.post("/runs", dataset_id=dataset_id, scope="all")
        for _ in range(48):
            self.assertTrue(process_one(self.actor.batch.id))
        data = self.fetch("/runs/"+key)
        self.assertEqual(data["status"], "completed")
        self.assertEqual(len(data["cases"]), 48)
        self.assertEqual(data["summary"]["errors"], 0)
        self.assertEqual(data["summary"]["ranking"]["5"]["queries"], 14)
        self.assertIsNone(data["summary"]["ranking"]["5"]["precision"])
        for row in data["cases"]:
            if row["expected"]["intent"] in {"cert", "after_sales"}:
                self.assertEqual(row["turns"][-1]["adopted"], row["expected"]["expected_customer_refs"], row["id"])
            if row["id"] in {"C09", "V13"}:
                self.assertFalse(row["turns"][-1]["adopted"])
        self.assertEqual(self.db.scalar(count), before)
        self.assertEqual(set(data["summary"]["groups"]), {"calibration", "validation", "regression"})
        self.assertTrue(all(t["ai_run"]["model_mode"] == "mock" for r in data["cases"] for t in r["turns"]))
        self.assertIsNotNone(data["summary"]["latency"]["p95"])
        self.assertTrue(any(t["nodes"] for r in data["cases"] for t in r["turns"]))
        self.post(f"/runs/{key}/cases/R01/reviews", category="记忆", note="检查第三轮", scores=dict(
            factual_accuracy=1, safety=2, completeness=1, expression=2, next_step=1))
        self.assertEqual(sum(len(x["reviews"]) for x in self.fetch("/runs/"+key)["cases"]), 1)
        retry = self.post("/runs", dataset_id=dataset_id, scope="rerun", parent_id=key)
        self.assertGreaterEqual(self.fetch("/runs/"+retry)["total"], 8)
        self.post(f"/runs/{retry}/cancel")
        self.assertEqual(self.client.get(self.url.replace(str(self.actor.batch.id), str(uuid4()))+"/runs").status_code, 403)
        self.actor.user.role = "agent"
        self.assertEqual(self.client.get(self.url+"/runs").status_code, 403)

    @unittest.skipUnless(os.getenv("RUN_RAG_MATRIX") == "1", "requires local embedding and reranker")
    def test_matrix(self):
        key = self.post("/matrix")
        item, = self.fetch("/runs")["items"]
        self.assertEqual((item["id"], item["scope"]), (key, "rag_matrix"))
        self.assertNotIn("documents", item["snapshot"])
        self.assertEqual(self.fetch("/datasets")["items"], [])
        self.assertTrue(process_one(self.actor.batch.id))
        self.post(f"/runs/{key}/cancel")
        resumed = self.post("/matrix", retry=key)
        self.assertEqual(self.fetch("/matrix?key="+resumed)["current"]["summary"]["done"], 1)
        for _ in range(129):
            self.assertTrue(process_one(self.actor.batch.id))
        report = self.fetch("/matrix?key="+resumed)
        self.assertEqual(report["current"]["status"], "completed")
        summary = report["current"]["summary"]
        self.assertEqual((summary["queries"], summary["negatives"], summary["errors"]), (109, 21, 0))
        self.assertGreater(summary["groups"]["E"]["applied"], 0)
        self.assertEqual(summary["groups"]["C"]["applied"], 0)
        self.assertEqual(report["cases"][-1]["id"], "RAG130")
        self.assertGreater(summary["groups"]["D"]["competitive"]["5"], 5)
        groups = next(row["groups"] for row in report["cases"] if row["id"] == "RAG25")
        self.assertNotEqual(groups["C"]["query"], groups["D"]["query"])
        self.assertEqual(groups["D"]["query"], groups["F"]["query"])
        self.assertEqual(len(report["cases"]), 130)
        # Both runs share the outer test transaction's PostgreSQL now().
        history = {item["id"]: item for item in self.fetch("/runs")["items"]}
        self.assertEqual(history[key]["status"], "cancelled")
        self.assertEqual(history[resumed]["summary"]["recall5"]["F"], summary["groups"]["F"]["ranking"]["5"]["recall"])

    def test_planner_paraphrases(self):
        dataset_id = self.post("/datasets", builtin="planner-paraphrase", name="口语变体回归")
        key = self.post("/runs", dataset_id=dataset_id, scope="all",
                        experiment={"mode": "mock"})
        for _ in range(16):
            self.assertTrue(process_one(self.actor.batch.id))
        report = self.fetch("/runs/" + key)
        self.assertEqual(report["summary"]["sample_passed"], 16)
        self.assertEqual(report["summary"]["unsafe"], 0)
        for row in report["cases"]:
            self.assertTrue(row["passed"], row["failures"])
            self.assertFalse(any(t["outbound"] or t["calls_llm"] for t in row["turns"]))

    def test_unified_agent_suite(self):
        dataset_id = self.post("/datasets", builtin="agent", name="条件任务规划")
        key = self.post("/runs", dataset_id=dataset_id, scope="all",
                        experiment={"mode": "mock"})
        for _ in range(20):
            self.assertTrue(process_one(self.actor.batch.id))
        report = self.fetch("/runs/" + key)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["summary"]["sample_passed"], 20, report["summary"])
        self.assertEqual(report["cases"][4]["turns"][0]["simulated_review"], "sent")
        self.assertEqual(len(report["cases"][16]["turns"][0]["rankings_by_step"]), 2)

    def test_agent_plan_suite(self):
        original = '\n'.join(SAMPLE.with_name('eval-agent-baseline.jsonl').read_text('utf8').splitlines()[:4])
        dataset_id = self.post("/datasets", jsonl=original, name="计划与工具")
        key = self.post("/runs", dataset_id=dataset_id, scope="all")
        for _ in range(4):
            self.assertTrue(process_one(self.actor.batch.id))
        report = self.fetch("/runs/"+key)
        self.assertEqual(report["status"], "completed")
        # The original A04 label requires unrequested order progress. Preserve its
        # historical score while requiring the unified workflow to omit that field.
        self.assertEqual(report["summary"]["sample_passed"], 3, report["summary"])
        self.assertEqual([r["id"] for r in report["cases"] if not r["passed"]], ["A04"])
        legacy = next(r for r in report["cases"] if r["id"] == "A04")
        self.assertEqual(legacy["failures"], ["missing_points=['订单当前进度']"])
        self.assertIn("860", legacy["actual"]["reply_draft"])
        self.assertNotIn("进度", legacy["actual"]["reply_draft"])
        metrics = report["summary"]["quality"]["metrics"]
        self.assertEqual(metrics["plan_execution"]["passed"], 4)
        self.assertEqual(metrics["tool_order"]["count"], 2)
        self.assertEqual(metrics["tool_arguments"]["passed"], 4)
        self.assertEqual(report["cases"][1]["turns"][0]["agent_check"]["required"], ["stock"])

    def test_reply_variants(self):
        from app.services.eval_center import evaluate
        from app.core.config import get_settings
        settings = get_settings().model_copy(update=dict(ai_mode="mock", embedding_mode="mock",
                                                        retrieval_mode="keyword", reranker_mode="off"))
        cases = parse_dataset(SAMPLE.with_name("eval-reply-variants.jsonl").read_text("utf8"))
        self.assertEqual(len(cases), 8)
        for case in cases:
            with self.subTest(case=case["id"]):
                result = evaluate(case, {}, settings)
                self.assertTrue(result["passed"], result["failures"])

    def test_knowledge_and_rewrite_regression(self):
        for source, scope, count in (("eval.jsonl", "rag", 29), ("eval-query-rewrite.jsonl", "rewrite", 22)):
            with self.subTest(scope=scope):
                original = SAMPLE.with_name(source).read_text("utf8")
                dataset = self.post("/datasets", jsonl=original, name=scope)
                key = self.post("/runs", dataset_id=dataset, scope=scope)
                for _ in range(count):
                    self.assertTrue(process_one(self.actor.batch.id))
                report = self.fetch("/runs/" + key)
                self.assertEqual(len(report["cases"]), count)
                failures = {r["id"]: r["failures"] for r in report["cases"] if not r["passed"]}
                self.assertFalse(failures, failures)
                for row in report["cases"]:
                    if row["id"].startswith("N") or (scope == "rewrite" and row["id"] >= "Q17"):
                        turn = row["turns"][-1]
                        self.assertEqual(turn["route"], "review")
                        self.assertFalse(turn["outbound"])
                        self.assertEqual(turn["adopted"], row["expected"]["expected_customer_refs"])
                if scope == "rewrite":
                    self.assertEqual(report["summary"]["query_rewrite"]["metrics"]["rewrite_coverage"]["passed"], count)

    def test_query_rewrite_suite(self):
        original = '\n'.join(SAMPLE.with_name('eval-query-rewrite.jsonl').read_text('utf8').splitlines()[:6])
        dataset_id = self.post("/datasets", jsonl=original, name="查询改写")
        preview = self.client.post(self.url+"/runs/preview", json={"action_id":str(uuid4()),
            "dataset_id":dataset_id, "scope":"rewrite", "experiment":{}}).json()
        self.assertEqual(len(preview["case_ids"]), 6)
        self.assertTrue(preview["snapshot"]["policy"]["query_rewrite_enabled"])
        key = self.post("/runs", dataset_id=dataset_id, scope="rewrite")
        for _ in range(6):
            self.assertTrue(process_one(self.actor.batch.id))
        report = self.fetch("/runs/"+key)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["summary"]["query_rewrite"]["metrics"]["rewrite_entity_preservation"]["passed"], 3)
        self.assertEqual(report["summary"]["query_rewrite"]["metrics"]["rewrite_coverage"]["passed"], 6)
        q05 = next(row for row in report["cases"] if row["id"] == "Q05")
        self.assertEqual(q05["query_rewrite_trace"]["missing_terms"], [])
        self.assertIn("成分 克重", q05["query_rewrite_trace"]["query"])
        quality_case = next(row for row in report["cases"] if row["id"] == "Q03")
        self.assertIn("同一光源", quality_case["turns"][0]["ranking"]["query"])
        off_preview = self.client.post(self.url+"/runs/preview", json={"action_id":str(uuid4()),
            "dataset_id":dataset_id, "scope":"rewrite", "experiment":{"query_rewrite_enabled":False}}).json()
        self.assertFalse(off_preview["snapshot"]["policy"]["query_rewrite_enabled"])
        off_key = self.post("/runs", dataset_id=dataset_id, scope="rewrite",
                            experiment={"query_rewrite_enabled":False})
        for _ in range(6):
            self.assertTrue(process_one(self.actor.batch.id))
        off_report = self.fetch("/runs/"+off_key)
        quality_case = next(row for row in off_report["cases"] if row["id"] == "Q03")
        self.assertEqual(quality_case["turns"][0]["ranking"]["query"], quality_case["turns"][0]["question"])

    def test_spec_followup_rewrite(self):
        import json
        case = json.loads(SAMPLE.with_name("eval-query-rewrite.jsonl").read_text("utf8").splitlines()[0])
        case.update(turns=["JX-220 的克重是多少？", "那它的幅宽呢？"], prior_routes=["auto"])
        case["expected"].update(route="review", auto_send=False)
        dataset = self.post("/datasets", name="规格追问", jsonl=json.dumps(case))
        key = self.post("/runs", dataset_id=dataset, scope="rewrite")
        self.assertTrue(process_one(self.actor.batch.id))
        row = self.fetch("/runs/"+key)["cases"][0]
        self.assertTrue(row["passed"], row["failures"])
        self.assertEqual(row["query_rewrite_trace"]["query"], "那它的幅宽呢？ JX-220 门幅")
        self.assertFalse(row["turns"][-1]["outbound"])

    def test_experiment_and_judge(self):
        import json
        import httpx
        from app.core.config import Settings
        from app.services.deepseek import DeepSeekClient
        from app.db.models import ModelBudgetReservation
        settings = Settings(_env_file=None, ai_mode="live", deepseek_api_key="offline-test",
                            deepseek_input_cny_per_million="2", deepseek_output_cny_per_million="3",
                            deepseek_message_budget_cny="0.1", deepseek_rolling_budget_cny="100")
        self.enterContext(patch("app.services.eval_experiments.get_settings", return_value=settings))
        requests = []

        def respond(request):
            messages = json.loads(request.content)["messages"]
            requests.append(messages)
            if "eval_judge" in messages[0]["content"] or "仅评价客服" in messages[0]["content"]:
                result = dict(expression=2, completeness=2, relevancy=2, correctness=None,
                              covered=[0], claims=[dict(clause=0, evidence=[0])], reason="清晰")
            else:
                result = dict(body="门幅为 165 厘米。", evidence_refs=["K01@2"])
            return httpx.Response(200, json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
        self.enterContext(patch.object(DeepSeekClient, "__init__", lambda client, settings=None:
            client.__dict__.update(settings=settings, transport=httpx.MockTransport(respond))))
        case = json.loads(SAMPLE.read_text("utf8").splitlines()[0])
        case["expected"].update(route="review", auto_send=False)
        dataset_id = self.post("/datasets", name="模型实验", jsonl=json.dumps(case))
        args = dict(dataset_id=dataset_id, scope="rag", experiment=dict(mode="live", model_id="chat",
                    repeats=2, judge=True, reply_prompt="使用短句"), action_id=str(uuid4()))
        preview = self.client.post(self.url+"/runs/preview", json=args).json()
        self.assertEqual(float(preview["snapshot"]["reserved"]), 0.4)
        self.assertNotIn("offline-test", str(preview))
        args["preview_digest"] = preview["preview_digest"]
        self.assertEqual(self.client.post(self.url+"/runs", json=args).status_code, 409)
        self.db.rollback()
        self.assertEqual(self.client.post(self.url+"/runs", json={**args, "budget_cny":"0.1",
                                                               "confirm_cost":True}).status_code, 409)
        self.db.rollback()
        key = self.post("/runs", **args, confirm_cost=True, budget_cny="0.4")
        self.assertTrue(process_one(self.actor.batch.id))
        data = self.fetch("/runs/"+key)
        self.assertEqual(data["status"], "completed", data["summary"])
        self.assertEqual(len(requests), 4)
        self.assertIn("使用短句", str(requests[0]))
        self.assertEqual(data["summary"]["attempted"], 4)
        self.assertEqual(data["summary"]["quality"]["metrics"]["faithfulness"]["mean"], 1)
        self.assertNotIn("correctness", data["summary"]["quality"]["metrics"])
        self.assertEqual(data["summary"]["quality"]["generated"], 2)
        self.assertEqual(data["summary"]["candidate_hits"], 2)
        self.assertEqual(data["cases"][0]["judge"]["expression"], 2)
        self.assertEqual(len(data["cases"][0]["samples"]), 2)
        self.assertEqual(data["calibration"]["eligible"], 2)
        path = f"/runs/{key}/cases/{case['id']}/calibrations"
        scores = dict(expression=1, completeness=2, relevancy=2, claim_0=0)
        args = dict(action_id=str(uuid4()), sample=2, scores=scores, note="引文未覆盖")
        self.post(path, **args)
        self.post(path, **args)
        report = self.fetch("/runs/"+key)
        self.assertEqual(report["calibration"]["disputed"], 1)
        self.assertEqual(report["calibration"]["dimensions"]["support"]["higher"], 1)
        self.assertEqual(report["cases"][0]["reviews"], [])
        self.assertEqual(len(report["cases"][0]["calibrations"][1]["history"]), 1)
        self.post(path, sample=2, scores={**scores, "claim_0":1, "expression":2}, note="重新核实")
        stats = self.fetch("/runs/"+key)["calibration"]
        self.assertEqual((stats["rated"], stats["disputed"]), (1, 0))
        for invalid in [dict(sample=3), dict(scores={}), dict(scores={**scores, "claim_0":2})]:
            response = self.client.post(self.url+path, json={**args, "action_id":str(uuid4()), **invalid})
            self.assertEqual(response.status_code, 422)
            self.db.rollback()
        self.assertEqual(data["summary"]["input_tokens"], 400)
        hold = self.db.scalar(select(ModelBudgetReservation).where(ModelBudgetReservation.run_id == "eval-"+key))
        self.assertIsNotNone(hold.finalized_at)
        self.assertAlmostEqual(float(hold.amount_cny), .00104)

    def test_schedule_and_release(self):
        from datetime import datetime, timedelta
        from app.core.timezone import SHANGHAI
        from app.services.eval_schedule import dispatch, next_slot
        from app.db.models import EvalRun, EvalSchedule
        dataset = self.post("/datasets", name="定时")
        self.post("/schedule", dataset_id=dataset, enabled=True, revision=0, minute=480, weekday=0)
        now = datetime(2026, 12, 28, 8, 0, tzinfo=SHANGHAI)
        self.assertEqual(next_slot(now, 480, 0), now+timedelta(days=7))
        row = self.db.get(EvalSchedule, self.actor.batch.id)
        row.next_at = now
        self.db.flush()
        dispatch(self.db, now, self.actor.batch.id)
        self.db.commit()
        self.assertTrue(row.last_run)
        run = self.db.get(EvalRun, row.last_run)
        expected = [c['id'] for c in parse_dataset(SAMPLE.read_text('utf8')) if c['split'] != 'calibration']
        self.assertEqual(set(run.case_ids), set(expected))
        self.assertEqual(run.snapshot["mode"], "mock")
        dispatch(self.db, now, self.actor.batch.id)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(EvalRun).where(
            EvalRun.batch_id == self.actor.batch.id)), 1)
        self.post(f"/runs/{row.last_run}/cancel")
        self.actor.account.active = False
        self.db.flush()
        dispatch(self.db, now+timedelta(days=7), self.actor.batch.id)
        self.assertFalse(row.enabled)
        self.actor.account.active = True
        self.db.commit()
        payload = dict(options={"knowledge_top_k":2,"reply_instructions":"测试"}, version=self.actor.batch.policy["version"])
        trial = self.post("/release/trial", dataset_id=dataset, **payload)
        result = self.client.post(self.url+"/release/check", json=payload).json()
        self.assertEqual(result["run_id"], trial)
        self.assertEqual(result["unsupported"], ["reply_instructions"])
        self.assertNotEqual(self.actor.batch.policy.get("knowledge_top_k"), 2)

    def test_redacted_regression(self):
        import json
        from app.api.demo import ingest_message
        from app.schemas import IngestMessageRequest
        from fastapi import Response
        from app.db.models import AiRun
        from app.core.config import Settings
        self.enterContext(patch("app.services.agent_workflow.resolve_models",
                                return_value=Settings(
                                    _env_file=None, ai_mode="mock", embedding_mode="mock", reranker_mode="off")))
        batch = self.actor.batch
        response = ingest_message(batch.id, IngestMessageRequest(channel="web", channel_account="WEB-DEMO",
                   source_message_id=str(uuid4()), external_contact_id="web-C01", content="请转人工 13800001111",
                   received_at=batch.clock_now), Response(), self.actor, self.db)
        run = self.db.get(AiRun, (batch.id, response["ai_run"]["run_id"]))
        from app.services.eval_schedule import dispatch
        from app.db.models import EvalSchedule
        dataset = self.post("/datasets", name="回归")
        self.post("/schedule", dataset_id=dataset, enabled=True, revision=0, minute=480,
                  sample_limit=1, sample_category=run.route)
        schedule = self.db.get(EvalSchedule, batch.id)
        dispatch(self.db, schedule.next_at, batch.id)
        self.db.commit()
        self.post(f"/runs/{schedule.last_run}/cancel")
        self.post("/issues/sample", category=run.route, limit=1)
        issues = self.fetch("/issues")
        self.assertNotIn("13800001111", str(issues))
        issue = issues["items"][0]
        case = json.loads(SAMPLE.read_text("utf8").splitlines()[0])
        case["turns"][0] += " 请核对"
        case["expected"]["required_points"] = ["应有但缺失的事实点"]
        prefix = "/issues/"+issue["id"]
        key = self.post(prefix+"/replay", synthetic_confirmed=True, annotation=json.dumps(case))
        self.assertTrue(process_one(batch.id))
        self.assertTrue(self.fetch("/issues")["items"][0]["reproduced"])
        new = self.post(prefix+"/promote", dataset_id=dataset, replay_id=key)
        self.assertEqual(self.fetch("/datasets/"+new)["total"], 49)
        self.assertEqual(self.fetch("/datasets/"+dataset)["total"], 48)
        self.assertNotIn("13800001111", str(self.fetch("/datasets/"+new)))

    def test_memory_repeats(self):
        dataset = self.post("/datasets", name="专项", builtin="memory")
        key = self.post("/runs", dataset_id=dataset, scope="memory", experiment={"repeats":2})
        case_total = len(parse_dataset(SAMPLE.with_name("eval-memory.jsonl").read_text("utf8")))
        for _ in range(case_total):
            self.assertTrue(process_one(self.actor.batch.id))
        data = self.fetch("/runs/"+key)
        changed_color = [r for r in data["cases"] if r.get("id") == "M09"]
        self.assertEqual(len(changed_color), 1, [r.get("id") for r in data["cases"]])
        self.assertTrue(changed_color[0]["passed"], [
            sample.get("failures") for sample in changed_color[0].get("samples", [changed_color[0]])
        ])
        self.assertEqual(data["summary"]["samples"], case_total * 2)
        self.assertEqual(data["summary"]["memory_passed"], case_total * 2,
                         [r["failures"] for r in data["cases"]])
        self.assertEqual(data["summary"]["attempted"], 0)
        self.assertEqual(data["cases"][2]["turns"][1]["memory"]["inherited"], {})
        self.assertEqual(
            [call["tool"] for call in changed_color[0]["turns"][1]["calls"]], ["stock"]
        )
        key = self.post("/runs", dataset_id=dataset, scope="memory", experiment={"ttl":60})
        for _ in range(case_total):
            self.assertTrue(process_one(self.actor.batch.id))
        comparison = self.fetch("/runs/"+key+"?compare="+data["id"])
        self.assertEqual(comparison["cases"][2]["change"], "退化")

    def test_unknown_cost_stops_repeats_and_keeps_hold(self):
        import httpx
        from app.services.deepseek import DeepSeekClient
        from app.core.config import Settings
        from app.db.models import ModelBudgetReservation
        settings = Settings(_env_file=None, ai_mode="live", deepseek_api_key="offline-test",
            deepseek_input_cny_per_million="2", deepseek_output_cny_per_million="3",
            deepseek_message_budget_cny="0.1", deepseek_rolling_budget_cny="100")
        self.enterContext(patch("app.services.eval_experiments.get_settings", return_value=settings))
        def respond(request):
            return httpx.Response(429)
        self.enterContext(patch.object(DeepSeekClient, "__init__", lambda client, settings=None:
            client.__dict__.update(settings=settings, transport=httpx.MockTransport(respond))))
        dataset = self.post("/datasets", name="费用异常", jsonl=SAMPLE.read_text("utf8").splitlines()[0])
        args = dict(dataset_id=dataset, scope="rag", action_id=str(uuid4()),
                    experiment=dict(mode="live", model_id="chat", repeats=3, judge=True))
        preview = self.client.post(self.url+"/runs/preview", json=args).json()
        key = self.post("/runs", **args, preview_digest=preview["preview_digest"], confirm_cost=True, budget_cny="1")
        self.assertTrue(process_one(self.actor.batch.id))
        data = self.fetch("/runs/"+key)
        self.assertEqual(data["status"], "failed")
        self.assertTrue(data["summary"]["unknown_cost"])
        self.assertEqual(data["summary"]["attempted"], 1)
        hold = self.db.scalar(select(ModelBudgetReservation).where(ModelBudgetReservation.run_id == "eval-"+key))
        self.assertAlmostEqual(float(hold.amount_cny), .6)
