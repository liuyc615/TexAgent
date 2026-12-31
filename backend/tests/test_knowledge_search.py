import math
import unittest
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from pydantic import ValidationError

from app.core.config import Settings
from app.schemas import KnowledgeSearchRequest
from app.services.agent_workflow import build_workflow
from app.services.knowledge_reranker import Ranking, RerankError
from app.services.knowledge_search import search


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.batch = SimpleNamespace(id=uuid4(), initial_time=datetime.now(timezone.utc))
        self.config = Settings(
            _env_file=None, ai_mode="mock", embedding_mode="local", reranker_mode="local",
            knowledge_top_k=5, reranker_timeout_ms=1500,
        )
        self.rows = [
            (SimpleNamespace(id=f"K{i}@1", version=1, body="克重 220", product_id="JX-220",
                             embedding_model=self.config.embedding_model),
             SimpleNamespace(id=f"K{i}", title="JX-220 规格书"))
            for i in range(1, 9)
        ]
        self.scores = {f"K{i}@1#0": 1.0 if i == 6 else 0.0 for i in range(1, 9)}
        self.db = MagicMock()
        self.db.execute.side_effect = self.execute
        self.enterContext(patch("app.services.knowledge_search.encode_texts",
                                return_value=[[1.0] + [0.0] * 511]))

    def execute(self, stmt):
        is_vector = len(stmt.column_descriptions) == 2 and stmt.column_descriptions[0]["name"] == "id"
        data = ([(v.id, i / 10) for i, (v, _) in enumerate(self.rows)] if is_vector
                else [(v, d, None, v.body) for v, d in self.rows])
        return SimpleNamespace(all=lambda: data)

    def search(self, k=None):
        return search(self.db, self.batch, "JX-220 克重", "JX-220", self.config, top_k=k)

    def test_independent_retrieval_modes(self):
        self.config.reranker_mode = "off"
        def run(mode, **options):
            return search(self.db, self.batch, "克重", None, self.config, mode=mode, **options)
        with patch("app.services.knowledge_search.encode_texts", side_effect=AssertionError):
            self.assertEqual(run("keyword").hits[0].metadata(1)["score_type"], "lexical_coverage")
        vector = run("vector", min_cosine=0.85)
        self.assertEqual([c.ref for c in vector.hits], ["K1@1", "K2@1"])
        self.assertEqual(vector.hits[1].metadata(2)["score_type"], "cosine")
        self.assertAlmostEqual(vector.hits[1].metadata(2)["score"], 0.9)
        hybrid = run("hybrid", min_cosine=0.85)
        self.assertAlmostEqual(hybrid.hits[0].rrf, 2/61)
        self.assertAlmostEqual(hybrid.hits[2].rrf, 1/63)
        with patch("app.services.knowledge_search.encode_texts", return_value=None):
            self.assertEqual(run("vector").hits, [])

    def test_config_and_request_validation(self):
        data = dict(query="规格", message_id="M1", scope="public")
        with patch("app.schemas.get_settings", return_value=Settings(_env_file=None, knowledge_top_k=8)):
            self.assertEqual(KnowledgeSearchRequest(**data).top_k, 8)
            self.assertEqual(KnowledgeSearchRequest(**data, top_k=3).top_k, 3)
            self.assertEqual(KnowledgeSearchRequest(**data).top_k, 8)
            for value in [None, 0, 11, True, 1.5, "3"]:
                with self.subTest(value=value), self.assertRaises(ValidationError):
                    KnowledgeSearchRequest(**data, top_k=value)
        for value in (0, 11, "invalid"):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None, knowledge_top_k=value)
        for value in (-0.01, 1.01, float("nan")):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None, knowledge_min_lexical_score=value)

    def test_keyword_floor_removes_incidental_overlap_and_keeps_grounded_match(self):
        self.config.embedding_mode = "mock"
        self.config.reranker_mode = "off"
        self.config.knowledge_min_lexical_score = 0.1
        self.rows = [
            (SimpleNamespace(id="K01@1", version=1, body="色差 留样 同一光源 对比图 复核",
                             product_id=None, embedding_model=self.config.embedding_model),
             SimpleNamespace(id="K01", title="色差处理 SOP")),
            (SimpleNamespace(id="K18@1", version=1, body="复核报价时核对价格",
                             product_id=None, embedding_model=self.config.embedding_model),
             SimpleNamespace(id="K18", title="报价核对")),
        ]
        result = search(
            self.db, self.batch, "我想咨询面料的色差问题，请问需要提供什么资料？ 同一光源 对比图 留样复核",
            None, self.config,
        )
        self.assertEqual([item.ref for item in result.hits], ["K01@1"])
        self.assertEqual(result.trace()["min_lexical_score"], 0.1)
        self.assertEqual(result.summary()["reason_code"], None)

    def test_rerank_before_limit_and_stable_ties(self):
        self.config.reranker_threads = 6
        with patch("app.services.knowledge_reranker._predict",
                   return_value=Ranking(self.scores, "fixture")) as predict:
            result = self.search()
            self.assertEqual(len(predict.call_args.args[2]), 8)
            self.assertEqual(predict.call_args.args[4], 6)
            self.assertEqual(result.rerank_status, "applied")
            self.assertEqual([h.rrf_rank for h in result.hits], [6, 1, 2, 3, 4])
            self.assertEqual(self.search(1).hits[0].ref, "K6@1")
            self.assertEqual(len(self.search(10).hits), 8)
            self.assertEqual(result.trace()["returned_count"], 5)
            self.assertNotIn("克重 220", str(result.trace()))

    def test_fail_whole_ranking_on_invalid_scores_or_identity(self):
        for change in ({"K1@1#0": math.nan}, {"K1@1#0": math.inf},
                       {"unknown": 1}, {"missing": 1}, {}):
            scores = dict(self.scores)
            if "missing" in change or not change:
                scores.pop("K2@1#0")
            scores.update(change)
            with self.subTest(change=change), patch(
                "app.services.knowledge_reranker._predict", return_value=Ranking(scores, "fixture")
            ):
                result = self.search(3)
                self.assertEqual(result.rerank_status, "fallback")
                self.assertEqual(result.error, "RERANKER_INVALID_OUTPUT")
                self.assertEqual([h.ref for h in result.hits], ["K1@1", "K2@1", "K3@1"])
                self.assertTrue(all(c.rerank_score is None for c in result.candidates))

    def test_missing_weights_and_overlength_input_restore_rrf(self):
        self.config.reranker_model_path = ""
        self.assertEqual(self.search(1).error, "RERANKER_UNAVAILABLE")
        model = MagicMock()
        model.max_length = 3
        model.tokenizer.model_max_length = 512
        model.tokenizer.return_value = {"input_ids": [0, 1, 2, 3]}
        with patch("app.services.knowledge_reranker._load", return_value=(model, "fixture")):
            result = self.search(2)
        self.assertEqual(result.error, "RERANKER_INPUT_TOO_LONG")
        self.assertEqual([c.ref for c in result.hits], ["K1@1", "K2@1"])
        model.predict.assert_not_called()

    def test_timeout_rejects_late_result(self):
        unblock = Event()
        finished = Event()

        def slow(*args):
            unblock.wait(timeout=2)
            finished.set()
            return Ranking(self.scores, "late")

        self.config.reranker_timeout_ms = 50
        with patch("app.services.knowledge_reranker._predict", side_effect=slow):
            try:
                result = self.search(1)
                self.assertEqual(result.error, "RERANKER_TIMEOUT")
            finally:
                unblock.set()
            self.assertTrue(finished.wait(timeout=1))
            self.assertEqual(result.hits[0].ref, "K1@1")
            self.assertIsNone(result.hits[0].rerank_score)

    def test_skip_and_vector_degradation(self):
        with patch("app.services.knowledge_search.rerank") as predict:
            self.config.reranker_mode = "off"
            self.assertEqual(len(self.search(2).hits), 2)
            self.config.reranker_mode = "local"
            self.rows = self.rows[:1]
            self.assertEqual(self.search().rerank_status, "skipped")
            self.rows[0][0].embedding_model = "other"
            result = self.search()
            self.assertTrue(result.summary()["degraded"])
            self.assertEqual(result.mode, "mock_keyword")
            self.assertEqual(len(result.hits), 1)
            self.rows = []
            self.assertEqual(self.search().summary()["reason_code"], "NO_EVIDENCE")
            predict.assert_not_called()

    def test_workflow_fallback_prevents_auto_send(self):
        self.config.knowledge_top_k = 3
        with patch("app.services.agent_workflow.get_settings", return_value=self.config), patch(
            "app.services.knowledge_reranker._predict", side_effect=RerankError("RERANKER_TIMEOUT")
        ):
            result = build_workflow(self.db).invoke({
                "batch": self.batch, "message": SimpleNamespace(id="M1", content="JX-220 克重"),
                "conversation": SimpleNamespace(owner_mode="ai", pending_context={}),
                "trace_events": [], "evidence_refs": [], "evidence": [],
            })
        self.assertEqual(result["route"], "review")
        self.assertEqual(len(result["evidence_refs"]), 3)
        event = next(e for e in result["trace_events"] if e["node"] == "query")
        self.assertEqual(event["error_code"], "RERANKER_TIMEOUT")
        self.assertEqual(event["output_summary"]["knowledge"]["effective_top_k"], 3)
