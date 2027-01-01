"""Opt-in PostgreSQL API tests using savepoints and simulated cloud responses.

Set RUN_DB_TESTS=1 after applying Alembic migrations. Every test rolls back
its outer transaction, even when application endpoints call commit().
"""

import json
import os
import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.db.models import AiRun, AuditLog, Contact, ContactIdentity, Conversation, DemoBatch, Message, ModelBudgetReservation, Ticket, TicketDraft, TicketDraftVersion, TicketEvent, TraceEvent, User
from app.db.session import SessionLocal, get_db
from app.main import app
from app.services.deepseek import DeepSeekClient
from app.db.models import Membership, Account
from app.services.demo_batches import create_batch, batch_response
from app.schemas import CreateBatchRequest


@unittest.skipUnless(os.environ.get("RUN_DB_TESTS") == "1", "set RUN_DB_TESTS=1 to test PostgreSQL")
class DeepSeekDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(get_settings().database_url)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        self.connection = self.engine.connect()
        self.transaction = self.connection.begin()
        self.db = Session(bind=self.connection, join_transaction_mode="create_savepoint")
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = self.demo_client("agent")
        self.manager = self.demo_client("manager")
        self.requests = []
        self.config = Settings(
            _env_file=None, ai_mode="live", deepseek_api_key="offline-integration-secret",
            deepseek_input_cny_per_million="2", deepseek_cached_input_cny_per_million="0.2",
            deepseek_message_budget_cny="0.1",
            deepseek_rolling_budget_cny="10",
            deepseek_output_cny_per_million="3",
        )

        def respond(request):
            self.requests.append(request)
            data = json.loads(json.loads(request.content)["messages"][1]["content"])
            return httpx.Response(200, json={
                "model": "deepseek-offline-integration",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                    "body": "请客服复核这款面料的规格资料。", "evidence_refs": data["allowed_evidence_refs"],
                }, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 25, "prompt_cache_hit_tokens": 20},
            })

        cloud_client = DeepSeekClient(self.config, httpx.MockTransport(respond))
        self.patches = [
            patch("app.services.agent_workflow.get_settings", return_value=self.config),
            patch("app.services.deepseek.DeepSeekClient", return_value=cloud_client),
            patch("app.services.knowledge_search.encode_texts", return_value=None),
        ]
        # The production budget ledger commits separately. Keep offline calls inside
        # the rollback fixture except for the explicit cross-session ledger test.
        if self._testMethodName != "test_rolling_model_budget_is_atomic_cross_batch_and_refunds_unused_reserve":
            ledger = sessionmaker(bind=self.connection, join_transaction_mode="create_savepoint")
            self.patches.append(patch("app.services.model_budget.SessionLocal", ledger))
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.client.close()
        self.manager.close()
        app.dependency_overrides.clear()
        self.db.close()
        self.transaction.rollback()
        self.connection.close()

    def demo_client(self, role):
        client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 4000),
                            headers={"X-TexAgent": "1"})
        login = client.post("/api/v1/auth/demo", json={"role": role})
        self.assertEqual(login.status_code, 200, login.text)
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        return client

    def batch(self, purpose="evaluation"):
        # Isolated test fixtures bind both real sessions to their respective business identities.
        batch, _ = create_batch(self.db, CreateBatchRequest(
            template_id="TEXTILE-DEMO-01", mode="mock", purpose=purpose,
        ), str(uuid4()))
        for name, user in (("demo:agent", "CS-01"), ("demo:manager", "MG-01")):
            account = self.db.scalar(select(Account).where(Account.username == name))
            self.db.add(Membership(account_id=account.id, batch_id=batch.id, user_id=user))
        self.db.commit()
        return {**batch_response(batch), "batch_id": str(batch.id), "clock_now": batch.initial_time.isoformat()}

    def test_evaluation_review_permissions_and_history(self):
        path = "/api/v1/ai/evaluations/latest"
        self.assertEqual(self.client.get(path).status_code, 403)
        report = self.manager.get(path).json()
        self.assertTrue(report["dataset_current"])
        self.assertEqual(len(report["cases"]), 48)
        first = report["cases"][0]
        self.assertTrue(first["questions"])
        batch = self.manager.get("/api/v1/demo-batches/current").json()["batch_id"]
        run = report["evaluation_run_id"]
        url = f"/api/v1/batches/{batch}/ai/evaluations/{run}/cases/{first['id']}/reviews"
        scores = dict(factual_accuracy=2, completeness=1, safety=0, expression=2, next_step=1)
        payload = {"action_id": str(uuid4()), "scores": scores, "note": "测试评审"}
        self.assertEqual(self.client.post(url, json=payload).status_code, 403)
        self.assertEqual(self.manager.post(url.replace(run, "old"), json=payload).status_code, 409)
        for bad in ({"safety": 2}, {**scores, "safety": 3}, {**scores, "expression": True}):
            self.assertEqual(self.manager.post(url, json={**payload, "scores": bad}).status_code, 422)
        for _ in range(2):
            response = self.manager.post(url, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
        payload["scores"]["safety"] = 1
        self.assertEqual(self.manager.post(url, json=payload).status_code, 409)
        payload["action_id"] = str(uuid4())
        self.assertEqual(self.manager.post(url, json=payload).status_code, 200)
        reviews = self.manager.get(path).json()["cases"][0]["reviews"]
        self.assertEqual(len(reviews), len(first["reviews"]) + 2)
        self.assertEqual(sorted(r["scores"]["safety"] for r in reviews[:2]), [0, 1])
        self.assertFalse(self.requests)

    def test_issue_analysis_separates_receipts_and_costs(self):
        batch = self.batch()
        prefix = f"/api/v1/batches/{batch['batch_id']}/analytics/issues"
        self.assertIsNone(self.client.get(prefix).json()["daily"][-1]["rate"])
        self.config.ai_mode = "mock"
        self.ingest(batch, "你好")
        self.ingest(batch, "JX-999 的 19-4024 有库存吗？", customer="C02")
        data = self.client.get(prefix).json()
        self.assertNotIn("costs", data)
        self.assertEqual(data["stock"], {"not_found": 1})
        self.assertEqual(data["daily"][-1]["rate"], 0.5)
        self.assertEqual(data["calls"], 0)
        self.assertEqual(data["issues"][0]["count"], 1)
        manager_data = self.manager.get(prefix).json()
        self.assertTrue(manager_data["costs"])
        self.assertIn("customer", {item["group"] for item in manager_data["costs"]})
        example = self.manager.get(prefix + "/greeting").json()["items"][0]
        self.assertEqual(example["delivery"], "sent")
        self.assertEqual(example["original"], example["final"])
        self.assertEqual(example["cost"]["calls"], 0)
        self.assertNotIn("cost", self.client.get(prefix + "/greeting").json()["items"][0])
        self.assertIsNone(self.client.get(prefix + "/stock").json()["items"][0]["delivery"])

    def test_issue_cost_groups_reconcile_and_pages_do_not_overlap(self):
        batch = self.batch()
        prefix = f"/api/v1/batches/{batch['batch_id']}/analytics/issues"
        result = self.ingest(batch)
        run = self.db.get(AiRun, (batch["batch_id"], result["ai_run"]["run_id"]))
        self.assertGreater(run.estimated_cost_cny, 0)
        self.config.ai_mode = "mock"
        for _ in range(11):
            self.ingest(batch, "你好", customer="C02")
        data = self.manager.get(prefix).json()
        example = self.manager.get(prefix + "/spec").json()["items"][0]
        for group in ("customer", "channel", "day"):
            buckets = [r for r in data["costs"] if r["group"] == group]
            self.assertEqual(sum(r["calls"] for r in buckets), example["cost"]["calls"])
            self.assertAlmostEqual(sum(float(r["estimated_cost_cny"]) for r in buckets), float(run.estimated_cost_cny))
        first = self.client.get(prefix + "/greeting").json()
        last = self.client.get(prefix + "/greeting?page=2").json()
        self.assertTrue(first["has_next"])
        self.assertFalse(last["has_next"])
        self.assertEqual(len({i["run_id"] for i in first["items"] + last["items"]}), 11)
        self.assertEqual(self.client.get(prefix + "/greeting?page=0").status_code, 422)

    def test_order_lookup_cannot_distinguish_unknown_from_out_of_scope(self):
        self.config.ai_mode = "mock"
        results = []
        for number in ("TX-20261216-015", "TX-99999999-999"):
            run = self.ingest(self.batch(), f"查查 {number} 的生产情况", customer="C05")["ai_run"]
            results.append(run["reply_draft"])
            self.assertEqual(run["route"], "review")
            self.assertFalse(run["evidence_refs"])
        self.assertIn("核实身份", results[0])
        self.assertEqual(*results)

    def test_thresholds_are_versioned_and_shared_by_preview_and_workflow(self):
        batch_id = self.manager.get("/api/v1/demo-batches/current").json()["batch_id"]
        row = self.db.get(DemoBatch, batch_id)
        prefix = f"/api/v1/batches/{batch_id}"
        payload = {"action_id": str(uuid4()), "expected_version": row.policy["version"],
                   "stock_max_age_minutes": 5, "intent_confidence": 0.95, "knowledge_min_lexical_score": 1,
                   "auto_paused": True}
        for key, invalid in [("stock_max_age_minutes", 31), ("intent_confidence", 0.5), ("knowledge_min_lexical_score", 0)]:
            self.assertEqual(self.manager.post(prefix + "/workspace", json={**payload, key: invalid}).status_code, 422)
        saved = self.manager.post(prefix + "/workspace", json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["workspace"]["stock_max_age_minutes"], 5)
        stale = self.manager.post(prefix + "/workspace", json={**payload, "action_id": str(uuid4())})
        self.assertEqual(stale.status_code, 409)
        preview = self.manager.post("/api/v1/ai/preview", json={"message": "你好"}).json()
        self.assertEqual(preview["policy_reason"], "AUTO_PAUSED")
        self.assertEqual(preview["policy_version"], payload["expected_version"] + 1)
        spec = self.manager.post("/api/v1/ai/preview", json={"message": "JX-220 门幅 abcdefgh"}).json()
        self.assertFalse(any(item.get("reference") for item in spec["evidence"]))

    def test_ai_settings_draft_publication_and_history(self):
        path = "/api/v1/ai/config"
        batch = self.manager.get("/api/v1/demo-batches/current").json()
        save = f"/api/v1/batches/{batch['batch_id']}/workspace"
        original = self.manager.get(path).json()
        self.assertEqual(self.client.get(path).status_code, 403)
        options = {"auto_intents": [], "knowledge_top_k": 2, "temperature": 0.35, "planning_enabled": True,
                   "reply_instructions": "仅用于此次发布", "auto_paused": False, "suggest_only": False,
                   "query_rewrite_enabled": False}
        draft = self.manager.post("/api/v1/ai/preview", json={"message": "你好", "options": options})
        self.assertEqual(draft.json()["policy_reason"], "INTENT_NOT_ENABLED")
        self.assertEqual(self.manager.get(path).json()["options"], original["options"])
        payload = {"expected_version": original["policy_version"], "action_id": str(uuid4()), **options}
        for invalid in [{"max_tokens": 5000}, {"knowledge_top_k": 12}, {"temperature": -1},
                        {"auto_paused": True, "suggest_only": True}]:
            self.assertEqual(self.manager.post(save, json={**payload, **invalid}).status_code, 422)
        saved = self.manager.post(save, json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertNotIn("仅用于此次发布", self.client.get("/api/v1/demo-batches/current").text)
        current = self.manager.get(path).json()
        self.assertEqual(current["options"]["reply_instructions"], options["reply_instructions"])
        self.assertFalse(current["options"]["query_rewrite_enabled"])
        self.assertTrue(current["options"]["planning_enabled"])
        self.assertEqual(current["history"][0]["options"], current["options"])
        self.assertEqual(current["history"][1]["options"], original["options"])
        old = self.manager.post("/api/v1/ai/preview", json={"message": "你好", "expected_version": original["policy_version"]})
        self.assertEqual(old.status_code, 409)
        restored = self.manager.post(save, json={**original["options"], "action_id": str(uuid4()),
                                                  "expected_version": current["policy_version"]})
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(self.manager.get(path).json()["options"], original["options"])

    def test_connection_probe_uses_fixed_input_and_single_attempt(self):
        def respond(request):
            body = json.loads(request.content)
            self.assertEqual(json.loads(body["messages"][1]["content"])["message"], "你好")
            return httpx.Response(200, json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                    "intent": "greeting", "entities": {}, "confidence": 1.0,
                })}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            })

        client = DeepSeekClient(self.config, httpx.MockTransport(respond))
        with patch("app.api.agent.get_settings", return_value=self.config), \
                patch("app.services.model_budget.reserve", return_value=(Decimal("0.1"), None)), \
                patch("app.services.model_budget.finalize") as finalize, \
                patch("app.services.deepseek.DeepSeekClient", return_value=client):
            response = self.manager.post("/api/v1/ai/connection-test", json={"confirm_cost": True})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["verified"])
            self.assertEqual(len(response.json()["calls"]), 1)
            self.assertEqual(response.json()["calls"][0]["input_tokens"], 100)
            finalize.assert_called_once()

    def test_paid_diagnostics_require_confirmation_and_reserve_without_business_writes(self):
        path = "/api/v1/ai/live-preview"
        probe = "/api/v1/ai/connection-test"
        payload = {"message": "JX-220 的门幅是多少？", "options": {"reply_instructions": "用短句回复", "generation_enabled": True,
                                                             "understanding_enabled": False}}
        self.assertEqual(self.manager.post(path, json=payload).status_code, 422)
        payload["confirm_cost"] = True
        self.assertEqual(self.client.post(path, json=payload).status_code, 403)
        self.assertEqual(self.manager.post(probe, json={}).status_code, 422)
        before = self.db.scalar(select(func.count()).select_from(AiRun))
        with patch("app.api.agent.get_settings", return_value=self.config), \
                patch("app.services.model_budget.reserve", return_value=(Decimal("0.1"), None)), \
                patch("app.services.model_budget.finalize") as finalize:
            response = self.manager.post(path, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["calls"][0]["attempted"])
            self.assertIn("用短句回复", json.loads(self.requests[0].content)["messages"][0]["content"])
            self.assertNotIn("offline-integration-secret", response.text)
            self.assertEqual(response.json()["route"], "review")
            payload["options"]["generation_enabled"] = False
            self.assertEqual(self.manager.post(path, json=payload).json()["calls"], [])
            self.assertEqual(finalize.call_count, 2)
            with patch("app.services.model_budget.reserve", return_value=(Decimal(0), "BUDGET_EXCEEDED")):
                self.assertEqual(self.manager.post(probe, json={"confirm_cost": True}).status_code, 409)
            self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(AiRun)), before)

    def test_ai_preview_is_mock_only_and_does_not_persist_business_records(self):
        batch_id = self.manager.get("/api/v1/demo-batches/current").json()["batch_id"]
        self.assertEqual(self.client.post("/api/v1/ai/preview", json={"message": "你好"}).status_code, 403)
        counts_before = {
            model: self.db.scalar(select(func.count()).select_from(model).where(model.batch_id == batch_id))
            for model in (Conversation, Message, AiRun, TraceEvent, Ticket)
        }
        with patch("app.services.agent_workflow.get_settings", return_value=self.config.model_copy(
                update={"deepseek_enable_understanding": True, "embedding_mode": "local", "reranker_mode": "local"})), \
                patch("app.services.knowledge_search.encode_texts", side_effect=AssertionError), \
                patch("app.services.knowledge_search.rerank", side_effect=AssertionError):
            spec = self.manager.post("/api/v1/ai/preview", json={"message": "JX-220 的门幅是多少？"})
            self.assertEqual(spec.status_code, 200, spec.text)
            self.assertEqual(spec.json()["intent"], "spec")
            quality = self.manager.post("/api/v1/ai/preview", json={"message": "色差怎么处理？"}).json()
            self.assertEqual(quality["route"], "review")
            self.assertFalse(any("body" in item for item in quality["evidence"]))
            response = self.manager.post("/api/v1/ai/preview", json={"message": "你好，在吗？"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["mode"], "mock")
        self.assertFalse(response.json()["persisted"])
        self.assertEqual(response.json()["intent"], "greeting")
        self.assertEqual(self.requests, [])
        counts_after = {
            model: self.db.scalar(select(func.count()).select_from(model).where(model.batch_id == batch_id))
            for model in counts_before
        }
        self.assertEqual(counts_after, counts_before)

    def managed_run(self, batch, result):
        response = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/runs/{result['ai_run']['run_id']}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def ingest(self, batch, text="JX-220 的成分和克重是多少？", source=None, conversation_id=None, customer="C01", channel="web"):
        payload = {
            "channel": channel, "channel_account": "WEB-DEMO" if channel == "web" else "WC-DEMO", "external_contact_id": f"{channel}-{customer}",
            "source_message_id": source or str(uuid4()), "received_at": batch["clock_now"],
            "content": text, "attachments": [],
        }
        if conversation_id:
            payload["conversation_id"] = conversation_id
        response = self.client.post(f"/api/v1/batches/{batch['batch_id']}/messages:ingest", json=payload)
        self.assertIn(response.status_code, (200, 201), response.text)
        return response.json()

    def test_top_k_through_workflow_prompt_and_search_api(self):
        from datetime import datetime

        from app.db.models import KnowledgeDocument, KnowledgeVersion

        batch = self.batch()
        for i in range(10):
            doc_id = f"DEMO-SPEC-{i}"
            self.db.add(KnowledgeDocument(
                batch_id=batch["batch_id"], id=doc_id, title="JX-220 规格补充",
            ))
            self.db.flush()
            self.db.add(KnowledgeVersion(
                batch_id=batch["batch_id"], id=f"{doc_id}@1", document_id=doc_id,
                version=1, product_id="JX-220", body="成分和克重为纯棉、220 克/平方米",
                visibility="public", status="published", valid_from=datetime.fromisoformat(batch["clock_now"]),
            ))
        self.db.commit()
        self.config.knowledge_top_k = 8
        data = self.ingest(batch)
        self.assertEqual(len(data["ai_run"]["evidence_refs"]), 8)
        knowledge_effectiveness = self.client.get(
            f"/api/v1/batches/{batch['batch_id']}/analytics/knowledge-effectiveness",
        )
        self.assertEqual(knowledge_effectiveness.status_code, 200, knowledge_effectiveness.text)
        self.assertEqual(knowledge_effectiveness.json()["query_count"], 1)
        self.assertEqual(knowledge_effectiveness.json()["hit_count"], 1)
        self.assertEqual(knowledge_effectiveness.json()["hit_rate"], 1)
        prompt = json.loads(json.loads(self.requests[-1].content)["messages"][1]["content"])
        self.assertEqual(len(prompt["evidence"]), 8)
        self.assertEqual(len(prompt["allowed_evidence_refs"]), 8)
        path = f"/api/v1/batches/{batch['batch_id']}/knowledge/search"
        body = {"query": "JX-220 的成分和克重是多少？", "scope": "public",
                "product_id": "JX-220", "message_id": data["message_id"]}
        with patch("app.schemas.get_settings", return_value=self.config):
            for extra, expected in (({}, 8), ({"top_k": 3}, 3), ({}, 8), ({"top_k": 10}, 10)):
                response = self.client.post(path, json={**body, **extra})
                self.assertEqual(response.status_code, 200, response.text)
                payload = response.json()
                self.assertEqual(payload["effective_top_k"], expected)
                self.assertEqual(len(payload["items"]), expected)
                if expected == 8:
                    self.assertEqual(
                        [f"{h['document_id']}@{h['version']}" for h in payload["items"]],
                        data["ai_run"]["evidence_refs"],
                    )
            for invalid in (None, True, 0, 11, 2.3):
                bad = self.client.post(path, json={**body, "top_k": invalid})
                self.assertEqual(bad.status_code, 422)
            inferred = self.client.post(path, json={k: v for k, v in body.items() if k != "product_id"})
            self.assertEqual(inferred.status_code, 200, inferred.text)
            self.assertEqual(len(inferred.json()["items"]), 8)
            mismatch = self.client.post(path, json={**body, "product_id": "JX-180"})
            self.assertEqual(mismatch.status_code, 409)
            missing = self.client.post(path, json={**body, "message_id": "OTHER"})
            self.assertEqual(missing.status_code, 404)

    def test_hybrid_query_on_pgvector_with_separate_scopes(self):
        from app.db.models import KnowledgeVersion
        from app.services.knowledge_reranker import Ranking

        batch = self.batch()
        data = self.ingest(batch)
        self.config.embedding_mode = "local"
        self.config.reranker_mode = "local"
        vector = [1.0] + [0.0] * 511
        ids = {"public": set(), "internal": set()}
        for row in self.db.scalars(select(KnowledgeVersion).where(
            KnowledgeVersion.batch_id == batch["batch_id"], KnowledgeVersion.status == "published",
        )):
            row.embedding = vector
            row.embedding_model = self.config.embedding_model
            ids[row.visibility].add(row.id + "#0")
        self.db.commit()
        path = f"/api/v1/batches/{batch['batch_id']}/knowledge/search"

        def score(_path, _text, candidates, _deadline, _threads):
            return Ranking({key: float(i) for i, key in enumerate(candidates)}, "test")

        with patch("app.api.demo.get_settings", return_value=self.config), patch(
            "app.services.knowledge_search.encode_texts", return_value=[vector]
        ), patch("app.services.knowledge_reranker._predict", side_effect=score) as predict:
            for scope in ids:
                body = {"query": "质量", "scope": scope, "message_id": data["message_id"], "top_k": 1}
                response = self.client.post(path, json=body)
                self.assertEqual(response.status_code, 200, response.text)
                payload = response.json()
                self.assertEqual(payload["search_mode"], "hybrid")
                self.assertEqual(payload["rerank_status"], "applied", payload)
                inputs = list(predict.call_args.args[2])
                self.assertGreater(len(inputs), 1)
                self.assertTrue(set(inputs) <= ids[scope])
                self.assertEqual(payload["items"][0]["chunk_id"], inputs[-1])
                self.assertEqual(payload["items"][0]["usable"], scope == "public")

    def test_live_draft_usage_trace_and_idempotency(self):
        batch = self.batch()
        response = self.ingest(batch, source="same-message")
        self.assertNotIn("estimated_cost_cny", response["ai_run"])
        run = self.managed_run(batch, response)
        self.assertEqual(run["model_mode"], "deepseek")
        self.assertEqual(run["state"], "waiting_review")
        self.assertEqual(run["input_tokens"], 100)
        self.assertEqual(run["currency"], "CNY")
        self.assertAlmostEqual(float(run["estimated_cost_cny"]), 0.000239, places=12)
        self.assertEqual(run["model_metadata"]["cost_status"], "estimated")
        repeated = self.ingest(batch, source="same-message")
        self.assertEqual(repeated["ai_run"]["run_id"], run["run_id"])
        self.assertEqual(len(self.requests), 1)
        trace = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/traces/{run['trace_id']}").json()
        self.assertEqual(trace["events"][-1]["output"]["model_call"]["model"], "deepseek-offline-integration")
        self.assertNotIn("offline-integration-secret", json.dumps(trace))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Ticket).where(Ticket.batch_id == batch["batch_id"])), 0)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Message).where(Message.batch_id == batch["batch_id"], Message.direction == "outbound")), 0)

    def test_rolling_model_budget_is_atomic_cross_batch_and_refunds_unused_reserve(self):
        from app.services.model_budget import finalize, reserve

        first_id, second_id, third_id = ("budget-" + uuid4().hex for _ in range(3))
        with SessionLocal.begin() as db:
            db.execute(select(func.pg_advisory_xact_lock(202612270027)))
            baseline = db.scalar(select(func.coalesce(func.sum(ModelBudgetReservation.amount_cny), 0))) or Decimal(0)
        rolling_limit = baseline + Decimal("0.01")
        try:
            self.assertEqual(reserve(first_id, Decimal("0.01"), rolling_limit), (Decimal("0.01"), None))
            self.assertEqual(reserve(second_id, Decimal("0.01"), rolling_limit),
                             (Decimal(0), "BUDGET_EXCEEDED"))
            finalize(first_id, [{"attempted": True, "estimated_cost_cny": "0.004"}])
            self.assertEqual(reserve(third_id, Decimal("0.006"), rolling_limit),
                             (Decimal("0.006"), None))
            self.assertEqual(reserve("budget-" + uuid4().hex, Decimal("0.0001"), None),
                             (Decimal(0), "BUDGET_NOT_CONFIGURED"))
        finally:
            with SessionLocal.begin() as db:
                db.execute(delete(ModelBudgetReservation).where(
                    ModelBudgetReservation.run_id.in_([first_id, second_id, third_id])))

    def test_ticket_draft_versions_confirmation_events_and_idempotency(self):
        batch = self.batch()
        first = self.ingest(batch, text="JX-220 色号 19-4024 样布需要复核。")
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        draft_body = {
            "action_id": str(uuid4()), "conversation_id": first["conversation_id"],
            "category": "quality", "title": "19-4024 样布复核",
            "description": "核对客户原话、关联订单和必要资料。", "priority": "high",
            "evidence_refs": ["M01"],
        }
        created = self.client.post(prefix + "/ticket-drafts", json=draft_body)
        self.assertEqual(created.status_code, 201, created.text)
        draft = created.json()
        self.assertEqual(draft["draft_version"], 1)
        self.assertEqual(self.client.get(prefix + f"/ticket-drafts/{draft['draft_id']}").json()["draft_version"], 1)

        edited = self.client.post(prefix + f"/ticket-drafts/{draft['draft_id']}/versions", json={
            "action_id": str(uuid4()), "base_version": 1, "category": "quality",
            "title": "19-4024 样布复核（更新）", "description": "补充留样和规格核对。",
            "priority": "urgent", "evidence_refs": ["M01", "DOC-QUALITY-01"],
        })
        self.assertEqual(edited.status_code, 201, edited.text)
        self.assertEqual(edited.json()["draft_version"], 2)
        replayed_edit = self.client.post(edited.request.url, json=json.loads(edited.request.content))
        self.assertTrue(replayed_edit.json()["duplicate"])
        self.assertEqual(replayed_edit.json()["draft_version"], 2)
        stale_edit = self.client.post(prefix + f"/ticket-drafts/{draft['draft_id']}/versions", json={
            "action_id": str(uuid4()), "base_version": 1, "category": "quality",
            "title": "过期编辑", "description": "不应保存。", "priority": "normal",
        })
        self.assertEqual(stale_edit.status_code, 409, stale_edit.text)

        self.ingest(batch, text="补充：客户希望今天给出复核结论。", conversation_id=first["conversation_id"])
        stale_confirm = self.client.post(prefix + f"/ticket-drafts/{draft['draft_id']}:confirm", json={
            "action_id": str(uuid4()), "draft_version": 2, "confirm": True,
        })
        self.assertEqual(stale_confirm.status_code, 409, stale_confirm.text)

        fresh = self.client.post(prefix + "/ticket-drafts", json={
            **draft_body, "action_id": str(uuid4()), "title": "复核后正式工单",
        })
        self.assertEqual(fresh.status_code, 201, fresh.text)
        fresh_payload = fresh.json()
        confirm_body = {"action_id": str(uuid4()), "draft_version": fresh_payload["draft_version"], "confirm": True}
        confirmed = self.client.post(prefix + f"/ticket-drafts/{fresh_payload['draft_id']}:confirm", json=confirm_body)
        self.assertEqual(confirmed.status_code, 201, confirmed.text)
        ticket_id = confirmed.json()["ticket_id"]
        duplicate = self.client.post(prefix + f"/ticket-drafts/{fresh_payload['draft_id']}:confirm", json=confirm_body)
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertTrue(duplicate.json()["duplicate"])
        replayed_with_new_action = self.client.post(prefix + f"/ticket-drafts/{fresh_payload['draft_id']}:confirm", json={
            "action_id": str(uuid4()), "draft_version": fresh_payload["draft_version"], "confirm": True,
        })
        self.assertEqual(replayed_with_new_action.status_code, 200, replayed_with_new_action.text)
        self.assertEqual(replayed_with_new_action.json()["ticket_id"], ticket_id)
        self.assertTrue(replayed_with_new_action.json()["duplicate"])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Ticket).where(Ticket.batch_id == batch["batch_id"])), 1)

        detail = self.client.get(prefix + f"/tickets/{ticket_id}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual([event["event_type"] for event in detail.json()["events"]], ["created"])
        qa_account = Account(username=f"qa:{uuid4()}")
        self.db.add(qa_account)
        self.db.flush()
        self.db.add(User(batch_id=batch["batch_id"], id="QA-TEST", display_name="质量测试", role="quality"))
        self.db.flush()
        self.db.add(Membership(account_id=qa_account.id, batch_id=batch["batch_id"], user_id="QA-TEST"))
        self.db.commit()
        targets = self.client.get(prefix + "/assignees").json()["items"]
        quality = next(row for row in targets if row["role"] == "quality")
        assigned = self.client.post(prefix + f"/tickets/{ticket_id}:assign", json={
            "action_id": str(uuid4()), "assignee_id": quality["id"], "role": "quality", "expected_version": 1,
        })
        self.assertEqual(assigned.status_code, 200, assigned.text)
        accepted = self.client.post(prefix + f"/tickets/{ticket_id}:transition", json={
            "action_id": str(uuid4()), "expected_version": assigned.json()["row_version"], "action": "accept",
        })
        self.assertEqual(accepted.status_code, 200, accepted.text)
        events = self.client.get(prefix + f"/tickets/{ticket_id}").json()["events"]
        self.assertEqual([event["event_type"] for event in events], ["created", "assigned", "ticket_accept"])
        ticket_detail = self.client.get(prefix + f"/tickets/{ticket_id}").json()
        original_due = ticket_detail["sla_due_at"]
        for action, note, evidence in [
            ("request_confirmation", "已向客户反馈处理方案。", ["MSG-CUSTOMER-1"]),
            ("customer_object", "客户要求补充核对。", ["MSG-CUSTOMER-2"]),
            ("request_confirmation", "补充核对后再次反馈。", ["MSG-CUSTOMER-3"]),
            ("customer_confirm", "客户确认处理完成。", ["MSG-CUSTOMER-4"]),
        ]:
            transitioned = self.client.post(prefix + f"/tickets/{ticket_id}:transition", json={
                "action_id": str(uuid4()), "expected_version": ticket_detail["row_version"],
                "action": action, "note": note, "evidence_refs": evidence,
            })
            self.assertEqual(transitioned.status_code, 200, transitioned.text)
            ticket_detail = self.client.get(prefix + f"/tickets/{ticket_id}").json()
        self.assertEqual(ticket_detail["status"], "resolved")
        self.assertEqual(ticket_detail["sla_due_at"], original_due)
        missing_closure = self.client.post(prefix + f"/tickets/{ticket_id}:transition", json={
            "action_id": str(uuid4()), "expected_version": ticket_detail["row_version"], "action": "close",
        })
        self.assertEqual(missing_closure.status_code, 409)
        closed = self.client.post(prefix + f"/tickets/{ticket_id}:transition", json={
            "action_id": str(uuid4()), "expected_version": ticket_detail["row_version"], "action": "close",
            "note": "客服已确认客户认可处理方案。", "evidence_refs": ["MSG-CUSTOMER-4"],
        })
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual(closed.json()["status"], "closed")

    def test_human_takeover_stops_further_cloud_calls(self):
        batch = self.batch()
        first = self.ingest(batch)
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        takeover = self.client.post(f"{prefix}/conversations/{first['conversation_id']}/takeover", json={
            "action_id": str(uuid4()), "expected_version": first["current_message_version"], "reason": "review",
        })
        self.assertEqual(takeover.status_code, 200, takeover.text)
        self.assertEqual(takeover.json()["owner_mode"], "human_copilot")
        second = self.ingest(batch, text="JX-220 色号 19-4024 还有多少库存？", conversation_id=first["conversation_id"])
        self.assertEqual(second["ai_run"]["route"], "human_only")
        self.assertEqual(second["ai_run"]["required_queries"], [])
        self.assertEqual(len(self.requests), 1)

    def test_copilot_can_be_disabled_after_takeover(self):
        batch = self.batch()
        first = self.ingest(batch)
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        takeover = self.client.post(f"{prefix}/conversations/{first['conversation_id']}/takeover", json={
            "action_id": str(uuid4()), "expected_version": first["current_message_version"], "reason": "review",
        })
        self.assertEqual(takeover.json()["owner_mode"], "human_copilot")
        disabled = self.client.post(f"{prefix}/conversations/{first['conversation_id']}/copilot", json={
            "action_id": str(uuid4()), "expected_version": takeover.json()["current_message_version"], "enabled": False,
        })
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json()["owner_mode"], "human")

    def test_rate_limit_persists_fallback_and_unknown_cost(self):
        batch = self.batch()
        requests = []

        def limited(request):
            requests.append(request)
            return httpx.Response(429, json={"error": "private provider diagnostics"})

        client = DeepSeekClient(self.config, httpx.MockTransport(limited))
        with patch("app.services.deepseek.DeepSeekClient", return_value=client):
            result = self.ingest(batch)
        run = self.managed_run(batch, result)
        self.assertEqual(len(requests), 1)
        self.assertEqual(run["model_mode"], "deepseek_fallback")
        self.assertEqual(run["route"], "review")
        self.assertTrue(run["reply_draft"])
        self.assertEqual(run["model_metadata"]["unpriced_call_count"], 1)
        self.assertIsNone(run["estimated_cost_cny"])
        self.assertIsNone(run["legacy_estimated_cost_usd"])
        trace = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/traces/{run['trace_id']}").json()
        self.assertEqual(trace["events"][-1]["status"], "degraded")
        self.assertEqual(trace["events"][-1]["error_code"], "HTTP_429")
        self.assertNotIn("private provider diagnostics", json.dumps(trace))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Message).where(
            Message.batch_id == batch["batch_id"], Message.direction == "outbound",
        )), 0)

    def test_missing_usage_does_not_report_a_complete_zero_cost(self):
        batch = self.batch(purpose="demo")

        def no_usage(request):
            data = json.loads(json.loads(request.content)["messages"][1]["content"])
            return httpx.Response(200, json={
                "model": "deepseek-offline-integration",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                    "body": "请客服复核这款面料的规格资料。", "evidence_refs": data["allowed_evidence_refs"],
                }, ensure_ascii=False)}}],
            })

        client = DeepSeekClient(self.config, httpx.MockTransport(no_usage))
        with patch("app.services.deepseek.DeepSeekClient", return_value=client):
            result = self.ingest(batch, conversation_id="V01")
        call = self.managed_run(batch, result)["model_metadata"]["calls"][0]
        self.assertFalse(call["usage_known"])
        self.assertEqual(call["cost_status"], "usage_unknown")
        metrics = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/analytics/overview").json()["metrics"]
        self.assertFalse(metrics["cost_is_complete"])
        self.assertEqual(metrics["unpriced_call_count"], 1)

    def test_spec_does_not_query_inventory_and_stock_returns_only_two_fields(self):
        batch = self.batch()
        spec = self.ingest(batch)
        self.assertEqual(spec["ai_run"]["required_queries"], ["knowledge"])
        # Use an independent customer conversation so the earlier review route
        # does not intentionally suppress the next stock request.
        other = self.batch()
        stock = self.ingest(other, text="JX-220 色号 19-4024 还有多少库存？")
        self.assertEqual(stock["ai_run"]["required_queries"], ["stock"])
        response = self.client.get(f"/api/v1/batches/{other['batch_id']}/inventory/available", params={
            "product_id": "JX-220", "color_code": "19-4024", "message_id": stock["message_id"],
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()), {"available_quantity", "updated_at"})
        self.assertEqual(len(self.requests), 1)

    def test_internal_quality_sop_stays_out_of_customer_model_and_trace(self):
        batch = self.batch()
        result = self.ingest(batch, text="这批面料有色差，能判断是不是染错了吗？")
        run = result["ai_run"]
        self.assertEqual(run["evidence_refs"], [])
        self.assertIn("K07@3", run["staff_evidence_refs"])
        prompt = json.loads(json.loads(self.requests[-1].content)["messages"][1]["content"])
        self.assertNotIn("K07@3", prompt["allowed_evidence_refs"])
        self.assertNotIn("色差处理 SOP", str(prompt["evidence"]))
        manager_run = self.managed_run(batch, result)
        agent_run = self.client.get(
            f"/api/v1/batches/{batch['batch_id']}/runs/{run['run_id']}"
        ).json()
        self.assertIn("K07@3", manager_run["staff_evidence_refs"])
        self.assertIn("K07@3", agent_run["staff_evidence_refs"])
        manager_trace = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/traces/{run['trace_id']}").json()
        agent_trace = self.client.get(f"/api/v1/batches/{batch['batch_id']}/traces/{run['trace_id']}").json()
        self.assertIn("K07@3", str(manager_trace))
        self.assertIn("K07@3", str(agent_trace))

    def test_policy_refresh_after_draft_generation(self):
        from app.services.agent_workflow import build_workflow
        from sqlalchemy import update
        batch = self.batch()
        graph = build_workflow(self.db)
        def pause_before_send(state):
            output = graph.invoke(state)
            self.assertEqual(output["route"], "auto")
            row = state["batch"]
            self.db.execute(update(DemoBatch).where(DemoBatch.id == row.id).values(
                configuration={**row.configuration, "workspace": {"version": 2, "auto_paused": True}}
            ).execution_options(synchronize_session=False))
            return output
        with patch("app.services.agent_workflow.build_workflow") as workflow:
            workflow.return_value.invoke.side_effect = pause_before_send
            result = self.ingest(batch, text="你好")
        run = self.managed_run(batch, result)
        self.assertEqual(run["route"], "review")
        self.assertEqual(run["model_metadata"]["policy_version"], 2)
        self.assertFalse(self.db.scalar(select(Message.id).where(
            Message.batch_id == batch["batch_id"], Message.direction == "outbound")))

    def test_manager_pause_blocks_new_automatic_reply_without_retroactive_send(self):
        batch = self.batch()
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        paused = self.manager.post(prefix + "/workspace", json={
            "action_id": str(uuid4()), "expected_version": 1, "auto_paused": True,
        })
        self.assertEqual(paused.status_code, 200, paused.text)
        result = self.ingest(batch, text="您好，第一次来咨询。")
        self.assertEqual(result["ai_run"]["route"], "review")
        timeline = self.client.get(prefix + f"/conversations/{result['conversation_id']}/messages").json()
        self.assertFalse(any(item["direction"] == "outbound" for item in timeline["items"]))
        trace = self.manager.get(prefix + f"/traces/{result['ai_run']['trace_id']}").json()
        policy_event = next(event for event in trace["events"] if event["node"] == "policy_check")
        self.assertEqual(policy_event["output"]["reason_code"], "AUTO_PAUSED")

    def test_unknown_delivery_receipt_requires_reconciliation_before_sent(self):
        batch = self.batch()
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        configured = self.manager.post(prefix + "/workspace", json={
            "action_id": str(uuid4()), "expected_version": 1, "receipt_mode": "unknown",
        })
        self.assertEqual(configured.status_code, 200, configured.text)
        result = self.ingest(batch, text="您好，第一次来咨询。")
        self.assertEqual(result["ai_run"]["route"], "auto")
        self.assertEqual(result["ai_run"]["state"], "waiting_review")
        timeline = self.client.get(prefix + f"/conversations/{result['conversation_id']}/messages").json()
        outbound = [item for item in timeline["items"] if item["direction"] == "outbound"]
        self.assertEqual(len(outbound), 1)
        self.assertEqual(outbound[0]["status"], "unknown")
        message_id = outbound[0]["message_id"]
        receipt = self.client.post(prefix + f"/messages/{message_id}:receipt", json={
            "action_id": str(uuid4()), "status": "sent", "external_message_id": "MOCK-ACK-1",
        })
        self.assertEqual(receipt.status_code, 200, receipt.text)
        self.assertEqual(receipt.json()["status"], "sent")
        again = self.client.post(prefix + f"/messages/{message_id}:receipt", json={
            "action_id": str(uuid4()), "status": "sent",
        })
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.json()["duplicate"])
        final = self.client.get(prefix + f"/conversations/{result['conversation_id']}/messages").json()
        self.assertEqual(len([item for item in final["items"] if item["direction"] == "outbound"]), 1)

    def test_review_and_manual_receipts(self):
        for manual in (False, True):
            batch = self.batch()
            prefix = f"/api/v1/batches/{batch['batch_id']}"
            data = self.ingest(batch)
            conversation = prefix + "/conversations/" + data["conversation_id"]
            if manual:
                self.client.post(conversation + "/takeover", json={
                    "action_id": str(uuid4()), "expected_version": 1, "reason": "review"}).raise_for_status()
            self.manager.post(prefix + "/workspace", json={
                "action_id": str(uuid4()), "expected_version": 1, "receipt_mode": "unknown"}).raise_for_status()
            send = (conversation + "/messages:send" if manual
                    else prefix + "/runs/" + data["ai_run"]["run_id"] + ":send")
            payload = {"action_id": str(uuid4()), "confirm": True, "conversation_version": 1,
                       "body": "收到，正在为您核对。", "citation_ids": []}
            first = self.client.post(send, json=payload)
            self.assertEqual(first.status_code, 202, first.text)
            self.assertEqual(first.json()["outbound_status"], "unknown")
            self.assertEqual(self.client.post(send, json=payload).json()["outbound_status"], "unknown")
            self.assertEqual(self.client.post(send, json=dict(payload, action_id=str(uuid4()))).status_code, 409)
            path = prefix + "/messages/" + first.json()["outbound_message_id"]
            self.client.post(path + ":receipt", json={"action_id": str(uuid4()), "status": "failed"}).raise_for_status()
            self.manager.post(prefix + "/workspace", json={
                "action_id": str(uuid4()), "expected_version": 2, "receipt_mode": "success"}).raise_for_status()
            retry = self.client.post(path + ":retry", json={"action_id": str(uuid4()), "expected_attempt": 1,
                                                           "confirm": True, "conversation_version": 1})
            self.assertEqual(retry.status_code, 200, retry.text)
            self.assertEqual(retry.json()["status"], "sent")
            detail = self.client.get(conversation).json()
            self.assertEqual(detail["status"], "waiting_customer")
            self.assertEqual(detail["owner_mode"], "human_copilot" if manual else "ai")

    def test_unknown_blocks_resend_and_failed_retries_same_message_once(self):
        batch = self.batch()
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        def mode(name, revision):
            result = self.manager.post(prefix + "/workspace", json={
                "action_id": str(uuid4()), "expected_version": revision, "receipt_mode": name})
            self.assertEqual(result.status_code, 200, result.text)
        mode("unknown", 1)
        data = self.ingest(batch, text="您好")
        run = data["ai_run"]["run_id"]
        path = prefix + "/messages/" + run + "-AI"
        body = {"action_id": str(uuid4()), "conversation_version": 1, "confirm": True}
        self.assertEqual(self.client.post(prefix + "/runs/" + run + ":send", json=body).status_code, 409)
        self.assertEqual(self.client.post(path + ":retry", json=dict(body, expected_attempt=1)).status_code, 409)
        receipt = {"action_id": str(uuid4()), "status": "failed"}
        self.assertEqual(self.client.post(path + ":receipt", json=receipt).status_code, 200)
        mode("success", 2)
        retry = dict(body, action_id=str(uuid4()), expected_attempt=1)
        self.assertEqual(self.client.post(path + ":retry", json=retry).json()["status"], "sent")
        self.assertTrue(self.client.post(path + ":retry", json=retry).json()["duplicate"])
        self.assertEqual(self.client.post(path + ":receipt", json=receipt).status_code, 409)
        rows = self.client.get(prefix + "/conversations/" + data["conversation_id"] + "/messages").json()["items"]
        self.assertEqual([r["delivery_attempt"] for r in rows if r["direction"] == "outbound"], [2])

    def test_selected_frontend_conversation_is_respected(self):
        batch = self.batch(purpose="demo")
        response = self.ingest(batch, text="JX-220 色号 19-4024 还有多少库存？", conversation_id="V02", channel="wecom")
        self.assertEqual(response["conversation_id"], "V02")
        self.assertEqual(response["ai_run"]["required_queries"], ["stock"])

    def test_automatic_reply_is_persisted_once_and_recovered(self):
        batch = self.batch()
        result = self.ingest(batch, text="JX-220 色号 19-4024 还有多少库存？", source="stock-once")
        self.ingest(batch, text="JX-220 色号 19-4024 还有多少库存？", source="stock-once")
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        timeline = self.client.get(f"{prefix}/conversations/{result['conversation_id']}/messages").json()
        outbound = [item for item in timeline["items"] if item["direction"] == "outbound"]
        self.assertEqual(len(outbound), 1)
        self.assertTrue(outbound[0]["automated"])
        self.assertEqual(outbound[0]["content"], result["ai_run"]["reply_draft"])
        trace = self.manager.get(f"{prefix}/traces/{result['ai_run']['trace_id']}").json()
        self.assertEqual(trace["events"][-1]["node"], "mock_send")
        self.assertEqual(len(self.requests), 0)
        self.assertEqual(trace["message_id"], result["message_id"])
        self.assertEqual(trace["duration_ms"], result["ai_run"]["duration_ms"])
        self.assertEqual(trace["model_call_count"], 0)
        for event in trace["events"]:
            self.assertGreaterEqual(event["duration_us"], 0)
            self.assertNotIn("_duration_us", event["output"])
        inbound = next(m for m in timeline["items"] if m["message_id"] == result["message_id"])
        self.assertEqual(inbound["trace"]["trace_id"], trace["trace_id"])
        self.assertIsNone(outbound[0]["trace"])
        self.assertEqual(trace["events"][-2]["output"]["draft_evidence_refs"], result["ai_run"]["evidence_refs"])

    def test_stock_name_confirms_model_and_only_requests_color(self):
        batch = self.batch()
        run = self.ingest(batch, "速干网眼布现在有多少米？")["ai_run"]
        self.assertEqual(run["route"], "clarify")
        self.assertEqual(run["required_queries"], [])
        self.assertIn("面料型号是 JX-145", run["reply_draft"])
        self.assertIn("请补充色号", run["reply_draft"])
        self.assertNotIn("补充面料型号", run["reply_draft"])
        self.assertEqual(self.requests, [])

    def test_stock_name_fills_product_after_color(self):
        batch = self.batch()
        first = self.ingest(batch, "还有货吗？")
        path = f"/api/v1/batches/{batch['batch_id']}/conversations/{first['conversation_id']}"
        second = self.ingest(batch, "19-4024")
        self.assertIn("色号是 19-4024", second["ai_run"]["reply_draft"])
        self.assertNotIn("补充色号", second["ai_run"]["reply_draft"])
        for turn in (first, second):
            self.assertEqual(turn["ai_run"]["route"], "clarify")
            self.assertEqual(turn["ai_run"]["required_queries"], [])
        run = self.ingest(batch, "纯棉精梳汗布")["ai_run"]
        self.assertEqual(run["entities"], {"product_id": "JX-220", "color_code": "19-4024"})
        self.assertEqual(run["route"], "auto")
        self.assertEqual(run["required_queries"], ["stock"])
        memory = self.client.get(path).json()["memory"]
        self.assertEqual(memory["source_message_id"], second["message_id"])
        self.assertEqual(memory["active"]["status"], "completed")
        self.assertEqual(self.requests, [])

    def test_memory_stock_follow_and_clear(self):
        batch = self.batch()
        first = self.ingest(batch, "查 JX-220 库存")
        path = f"/api/v1/batches/{batch['batch_id']}/conversations/{first['conversation_id']}"
        self.assertEqual(self.client.get(path).json()["memory"]["active"]["missing_slots"], ["color_code"])
        self.ingest(batch, "19-4024")
        detail = self.client.get(path).json()
        self.assertEqual(detail["pending_context"], {})
        self.assertEqual(detail["memory"]["active"]["status"], "completed")
        self.assertEqual(detail["memory"]["source_message_id"], first["message_id"])
        third = self.ingest(batch, "那 12-7890 呢？")
        self.assertEqual(third["ai_run"]["route"], "review")
        self.assertEqual(third["ai_run"]["entities"], {"product_id": "JX-220", "color_code": "12-7890"})
        self.assertEqual(third["ai_run"]["required_queries"], ["stock"])
        ref = self.client.get(path).json()["memory"]
        self.assertEqual(ref["source_message_id"], first["message_id"])
        payload = {"action_id": str(uuid4()), "expected_version": ref["version"],
                   "conversation_version": 3, "reason": "客户更正"}
        clear = self.client.post(path + "/context/clear", json=payload)
        self.assertEqual(clear.status_code, 200, clear.text)
        self.assertTrue(self.client.post(path + "/context/clear", json=payload).json()["duplicate"])
        self.assertIsNone(self.client.get(path + "/context").json()["reply_draft"])
        self.assertEqual(self.requests, [])

    def test_memory_reviewed_followup_and_takeover(self):
        batch = self.batch()
        base = f"/api/v1/batches/{batch['batch_id']}"
        first = self.ingest(batch, "查 JX-220 19-4024 库存")
        path = base + "/conversations/" + first["conversation_id"]
        run = self.ingest(batch, "这个还有多少？")["ai_run"]
        self.assertEqual(run["route"], "review")
        self.assertEqual(run["required_queries"], ["stock"])
        self.assertEqual(self.client.get(path).json()["memory"]["active"], {})
        sent = self.client.post(base + "/runs/" + run["run_id"] + ":send", json={
            "action_id": str(uuid4()), "conversation_version": 2, "expected_draft_version": 1, "confirm": True})
        self.assertEqual(sent.status_code, 202, sent.text)
        self.assertEqual(self.client.get(path).json()["memory"]["active"]["status"], "completed")
        self.client.post(path + "/takeover", json={"action_id": str(uuid4()), "expected_version": 2,
                                                  "reason": "人工核对"}).raise_for_status()
        self.client.post(path + "/resume-ai", json={"action_id": str(uuid4()), "expected_version": 2}).raise_for_status()
        self.assertEqual(self.client.get(path).json()["memory"]["active"], {})

    def test_memory_expiry_and_no_renewal_on_chat(self):
        batch = self.batch()
        base = f"/api/v1/batches/{batch['batch_id']}"
        self.manager.post(base + "/workspace", json={"action_id": str(uuid4()), "expected_version": 1,
                                                    "context_ttl_minutes": 5}).raise_for_status()
        first = self.ingest(batch, "查 JX-220 库存")
        path = base + "/conversations/" + first["conversation_id"]
        original = self.client.get(path).json()["memory"]["active"]
        self.ingest(batch, "谢谢")
        self.assertEqual(self.client.get(path).json()["memory"]["active"], original)
        self.manager.post(base + "/workspace", json={"action_id": str(uuid4()), "expected_version": 2,
                                                    "advance_minutes": 5}).raise_for_status()
        self.assertEqual(self.client.get(path).json()["memory"]["active"], {})
        self.assertEqual(self.ingest(batch, "19-4024")["ai_run"]["required_queries"], [])

    def test_memory_multi_product_requires_clarification(self):
        batch = self.batch()
        run = self.ingest(batch, "JX-220 不要了，改查 JX-101 的 19-4024 库存")["ai_run"]
        self.assertEqual(run["required_queries"], [])
        self.assertEqual(run["route"], "clarify")

    def test_memory_clear_during_generation(self):
        from app.services.agent_workflow import build_workflow
        from app.services.conversation_memory import clear

        batch = self.batch()
        first = self.ingest(batch, "查 JX-220 库存")
        def delayed(*args, **kwargs):
            graph = build_workflow(*args, **kwargs)
            invoke = graph.invoke
            def complete(state):
                result = invoke(state)
                clear(state["conversation"])
                self.db.commit()
                return result
            graph.invoke = complete
            return graph
        with patch("app.services.agent_workflow.build_workflow", side_effect=delayed):
            result = self.ingest(batch, "19-4024")
        self.assertEqual(result["ai_run"]["state"], "invalidated")
        items = self.client.get(f"/api/v1/batches/{batch['batch_id']}/conversations/"
                                f"{first['conversation_id']}/messages").json()["items"]
        self.assertEqual(sum(m["direction"] == "outbound" for m in items), 1)

    def test_memory_late_receipt_after_clear(self):
        batch = self.batch()
        base = f"/api/v1/batches/{batch['batch_id']}"
        self.manager.post(base + "/workspace", json={
            "action_id": str(uuid4()), "expected_version": 1, "receipt_mode": "unknown"}).raise_for_status()
        first = self.ingest(batch, "查询 JX-220 库存")
        path = base + "/conversations/" + first["conversation_id"]
        self.assertEqual(self.client.get(path).json()["memory"]["active"], {})
        self.client.post(path + "/context/clear", json={"action_id": str(uuid4()), "expected_version": 0,
                         "conversation_version": 1, "reason": "清空"}).raise_for_status()
        self.client.post(base + "/messages/" + first["ai_run"]["run_id"] + "-AI:receipt",
                         json={"action_id": str(uuid4()), "status": "sent"}).raise_for_status()
        self.assertEqual(self.client.get(path).json()["memory"]["active"], {})

    def test_memory_channel_sequence_and_isolation(self):
        batch = self.batch()
        base = f"/api/v1/batches/{batch['batch_id']}"
        payload = {"channel": "web", "channel_account": "WEB-DEMO", "external_contact_id": "web-C01",
                   "received_at": batch["clock_now"], "content": "查 JX-220 库存"}
        def post(seq):
            return self.client.post(base + "/messages:ingest", json={
                **payload, "source_message_id": str(uuid4()), "channel_seq": seq}).json()
        first = post(10)
        old = post(9)
        self.assertTrue(old["archived"])
        self.assertEqual(old["current_message_version"], 1)
        self.assertIsNone(old["ai_run"])
        other = self.ingest(batch, "19-4024", channel="wecom")
        self.assertNotEqual(first["conversation_id"], other["conversation_id"])
        self.assertEqual(other["ai_run"]["required_queries"], [])
        self.assertEqual(other["ai_run"]["route"], "clarify")

    def test_memory_lease_and_fragment_recovery(self):
        from datetime import UTC, datetime, timedelta
        batch = self.batch()
        with patch("app.api.demo.run_message", return_value=None):
            first = self.ingest(batch, "查库存")
            second = self.ingest(batch, "JX-220")
        third = self.ingest(batch, "19-4024", source="recover")
        run = self.db.scalar(select(AiRun).where(AiRun.id == third["ai_run"]["run_id"]))
        self.assertEqual(run.context_ref["input_ids"], [m["message_id"] for m in (first, second, third)])
        self.assertEqual(run.required_queries, ["stock"])
        self.assertEqual(run.route, "auto")
        with patch("app.services.agent_workflow.build_workflow", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.ingest(batch, "查 JX-220 库存", source="interrupted")
        pending = self.db.scalar(select(AiRun).where(AiRun.conversation_id == first["conversation_id"],
                                                    AiRun.state == "running"))
        pending.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        self.db.commit()
        recovered = self.ingest(batch, "查 JX-220 库存", source="interrupted")
        self.assertEqual(recovered["ai_run"]["run_id"], pending.id)
        self.assertEqual(pending.attempt_count, 2)
        self.assertEqual(pending.state, "succeeded")

    def test_each_inbound_keeps_its_own_trace_after_clarification(self):
        batch = self.batch()
        first = self.ingest(batch, text="JX-220 有现货吗？")
        conversation_id = first["conversation_id"]
        second = self.ingest(batch, text="色号 19-4024", conversation_id=conversation_id)
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        items = self.client.get(f"{prefix}/conversations/{conversation_id}/messages").json()["items"]
        by_id = {item["message_id"]: item["trace"] for item in items}
        for result in (first, second):
            summary = by_id[result["message_id"]]
            self.assertEqual(summary["trace_id"], result["ai_run"]["trace_id"])
            self.assertNotIn("model_metadata", summary)
        self.assertEqual(by_id[first["message_id"]]["route"], "clarify")
        self.assertEqual(by_id[second["message_id"]]["route"], "auto")
        trace = self.client.get(f"{prefix}/traces/{second['ai_run']['trace_id']}").json()
        self.assertEqual(trace["events"][0]["output"]["context_message_id"], first["message_id"])
        self.assertNotIn("model_call", trace["events"][0]["output"])

    def test_selected_conversation_requires_matching_contact(self):
        batch = self.batch(purpose="demo")
        response = self.client.post(f"/api/v1/batches/{batch['batch_id']}/messages:ingest", json={
            "conversation_id": "V02", "channel": "web", "channel_account": "WEB-DEMO",
            "external_contact_id": "web-C02", "source_message_id": str(uuid4()),
            "received_at": batch["clock_now"], "content": "库存", "attachments": [],
        })
        self.assertEqual(response.status_code, 403, response.text)

    def test_overview_distinguishes_tokens_known_cost_and_unpriced_calls(self):
        batch = self.batch(purpose="demo")
        result = self.ingest(batch, conversation_id="V01")
        overview = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/analytics/overview")
        self.assertEqual(overview.status_code, 200, overview.text)
        metrics = overview.json()["metrics"]
        self.assertEqual(metrics["input_tokens"], self.managed_run(batch, result)["input_tokens"])
        self.assertTrue(metrics["cost_is_complete"])
        self.assertEqual(metrics["tickets_created"], 0)
        cost_detail = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/costs").json()
        self.assertGreater(cost_detail["model_call_count"], 0)
        self.assertGreater(cost_detail["input_tokens"], 0)
        self.assertGreater(cost_detail["output_tokens"], 0)
        self.assertGreater(cost_detail["priced_call_count"], 0)
        self.assertEqual(cost_detail["pending_reconciliation_cny"], cost_detail["estimated_cny"])
        self.assertIn("input_cost_cny", cost_detail)
        self.assertIn("cached_input_cost_cny", cost_detail)
        self.assertIn("output_cost_cny", cost_detail)
        stored = self.db.get(AiRun, (batch["batch_id"], result["ai_run"]["run_id"]))
        stored.model_metadata = {**stored.model_metadata, "unpriced_call_count": 1, "cost_status": "incomplete"}
        self.db.commit()
        metrics = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/analytics/overview").json()["metrics"]
        self.assertFalse(metrics["cost_is_complete"])
        self.assertEqual(metrics["unpriced_call_count"], 1)

    def test_ai_daily_links_costs_to_inbound_and_feedback_to_registration(self):
        from datetime import datetime, timedelta, timezone
        from app.db.models import CustomerFeedback

        batch = self.batch(purpose="demo")
        bid = batch["batch_id"]
        path = f"/api/v1/batches/{bid}/analytics/ai-daily"
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.manager.get(path + "?days=31").status_code, 422)
        self.assertEqual(len(self.manager.get(path).json()["items"]), 7)
        result = self.ingest(batch, conversation_id="V01")
        stored = self.db.get(AiRun, (bid, result["ai_run"]["run_id"]))
        at = datetime.fromisoformat(batch["clock_now"]).astimezone(timezone.utc).replace(hour=15, minute=59)
        self.db.get(Message, (bid, stored.message_id)).created_at = at
        stored.duration_ms = 250
        self.db.add(CustomerFeedback(batch_id=bid, conversation_id=stored.conversation_id,
                                     customer_id="C01", rating=4, customer_quote="很满意",
                                     recorded_by="CS-01", created_at=at + timedelta(minutes=1),
                                     updated_at=at + timedelta(days=1)))
        self.db.commit()
        response = self.manager.get(path + "?days=14")
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()["items"]
        self.assertEqual(len(rows), 14)
        prior, service, feedback = rows[-3:]
        self.assertIsNone(prior["p95_ms"])
        self.assertEqual(service["messages"], 1)
        self.assertEqual(service["unanswered"], 0)
        self.assertEqual(service["calls"], 1)
        self.assertEqual(service["p95_ms"], 250)
        self.assertEqual(service["tokens"], [80, 20, 25])
        self.assertEqual(list(map(Decimal, service["cost_parts_cny"])),
                         [Decimal("0.00016"), Decimal("0.000004"), Decimal("0.000075")])
        self.assertEqual(Decimal(service["estimated_cny"]), stored.estimated_cost_cny)
        self.assertEqual(feedback["ratings"], [0, 0, 0, 1, 0])
        self.assertEqual(feedback["messages"], 0)
        self.assertEqual(sum(service["ratings"]), 0)

    def test_ai_daily_distinguishes_stock_miss_and_normal_clarification(self):
        self.config.ai_mode = "mock"
        batch = self.batch()
        self.ingest(batch, "还有库存吗？")
        self.ingest(batch, "JX-999 的 19-4024 有库存吗？", customer="C02")
        row = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/analytics/ai-daily").json()["items"][-1]
        self.assertEqual(row["messages"], 2)
        self.assertEqual(row["unanswered"], 1)
        self.assertEqual(row["reasons"]["business"], 1)
        self.assertEqual(row["unknown"], 0)
        self.assertEqual(row["calls"], 0)

    def test_overview_rates_use_latest_run_per_conversation(self):
        batch = self.batch(purpose="demo")
        first = self.ingest(batch, text="JX-220 色号 19-4024 还有多少库存？", conversation_id="V01", customer="C01", channel="web")
        self.ingest(batch, text="请转人工核实", conversation_id="V01", customer="C01", channel="web")
        self.assertEqual(first["ai_run"]["route"], "auto")
        metrics = self.manager.get(f"/api/v1/batches/{batch['batch_id']}/analytics/overview").json()["metrics"]
        self.assertLessEqual(metrics["auto_reply_rate"], 1)
        self.assertLessEqual(metrics["human_takeover_rate"], 1)
        self.assertLessEqual(metrics["auto_reply_rate"] + metrics["human_takeover_rate"], 1)
        self.assertEqual(metrics["auto_reply_rate"], round(metrics["auto_reply_conversation_count"] / metrics["ai_processed_conversation_count"], 4))
        self.assertEqual(metrics["human_takeover_rate"], round(metrics["human_takeover_conversation_count"] / metrics["ai_processed_conversation_count"], 4))

    def test_confirmed_send_is_audited_and_role_restricted(self):
        batch = self.batch()
        inbound = self.ingest(batch)
        self._assert_confirmed_send(batch, inbound)

    def test_conflicting_approved_fact_beyond_top_k_blocks_auto_reply(self):
        from app.db.models import KnowledgeDocument, KnowledgeVersion
        from app.services.specifications import extract
        batch = self.batch()
        self.config.ai_mode = "mock"
        self.config.knowledge_top_k = 1
        bid = batch["batch_id"]
        self.db.add(KnowledgeDocument(batch_id=bid, id="Z99", title="补充说明"))
        self.db.flush()
        text = "克重 210 克/平方米。"
        self.db.add(KnowledgeVersion(batch_id=bid, id="Z99@1", document_id="Z99", version=1,
            product_id="JX-220", visibility="public", status="published", body=text,
            valid_from=self.db.get(DemoBatch, bid).clock_now, facts=extract(text), trust_level="authoritative"))
        self.db.commit()
        run = self.ingest(batch, text="JX-220 克重？")["ai_run"]
        self.assertEqual(run["route"], "review")
        self.assertIn("冲突", run["reply_draft"])
        self.assertNotIn("克/平方米", run["reply_draft"])
        self.assertEqual(run["evidence_refs"], ["K01@2"])

    def test_partial_spec_has_only_approved_fields_and_no_automatic_send(self):
        self.config.ai_mode = "mock"
        batch = self.batch()
        data = self.ingest(batch, text="JX-220 的耐磨次数和克重？")
        run = data["ai_run"]
        self.assertEqual(run["route"], "review")
        self.assertIn("220 克/平方米", run["reply_draft"])
        self.assertIn("耐磨次数需要核实", run["reply_draft"])
        self.assertNotIn("门幅", run["reply_draft"])
        base = f"/api/v1/batches/{batch['batch_id']}/runs/{run['run_id']}"
        refs = self.client.get(base + "/knowledge-citations").json()["items"]
        self.assertEqual(refs[0]["field_names"], ["weight_gsm"])
        for text, ids in [("克重为220 克/平方米", []), ("门幅 220 厘米", [refs[0]["citation_id"]])]:
            reply = self.client.post(base + ":send", json={"body": text, "confirm": True,
                "citation_ids": ids, "action_id": str(uuid4())})
            self.assertEqual(reply.json()["error"]["code"], "UNSUPPORTED_SPEC_CLAIM")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Message).where(
            Message.batch_id == batch["batch_id"], Message.direction == "outbound")), 0)

    def test_public_citation_is_saved_once_and_survives_disable(self):
        batch = self.batch()
        data = self.ingest(batch)
        base = f"/api/v1/batches/{batch['batch_id']}"
        path = base + "/runs/" + data["ai_run"]["run_id"]
        items = self.client.get(path + "/knowledge-citations").json()["items"]
        self.assertTrue(items[0]["draft_used"] and items[0]["prompt_included"])
        body = {"action_id": str(uuid4()), "confirm": True, "conversation_version": 1}
        sent = self.client.post(path + ":send", json=body)
        self.assertEqual(sent.status_code, 202, sent.text)
        self.assertTrue(self.client.post(path + ":send", json=body).json()["duplicate"])
        detail = base + "/knowledge/documents/K01?version=2"
        current = self.client.get(detail).json()
        self.assertEqual((current["version"], current["current_version"]), (2, 2))
        self.assertEqual(self.manager.get(base + "/knowledge/documents/K01?version=9999").status_code, 404)
        self.assertEqual(self.manager.post(base + "/knowledge/documents/K01/versions/2:disable").status_code, 200)
        self.assertEqual(self.client.get(detail).status_code, 404)
        historical = self.manager.get(detail).json()
        self.assertEqual(historical["body"], current["body"])
        self.assertNotEqual(historical["current_version"], 2)
        url = base + "/conversations/" + data["conversation_id"] + "/messages"
        row = self.client.get(url).json()["items"][-1]
        self.assertIn("K01@2", row["evidence_refs"])
        ref = next(c for c in row["citations"] if c["reference"] == "K01@2")
        self.assertFalse(ref["reusable"])
        self.assertIn("220", ref["quote"]["body"])
        example = self.manager.get(base + "/analytics/issues/spec").json()["items"][0]
        self.assertEqual(example["quotes"]["K01@2"]["body"], ref["quote"]["body"])
        self.assertEqual(example["final_quotes"]["K01@2"]["body"], ref["quote"]["body"])
        self.assertEqual(ref["confirmed_by"], "CS-01")
        path_refs = base + "/knowledge/documents/K01/references"
        usage = self.manager.get(path_refs + "?version=2&page_size=1").json()
        self.assertEqual(usage["total"], 1)
        self.assertEqual(usage["items"][0]["message_id"], row["message_id"])
        self.assertEqual(self.manager.get(path_refs + "?version=1").json()["total"], 0)
        self.assertEqual(self.manager.get(path_refs + "?from=2099-01-01").json()["total"], 0)
        feedback = base + "/knowledge/citations/" + ref["citation_id"] + ":feedback"
        payload = {"action_id": "feedback-1", "rating": "outdated"}
        headers = {"Idempotency-Key": "feedback-1"}
        created = self.client.post(feedback, headers=headers, json=payload).json()
        self.assertEqual(created["audit_id"], self.client.post(feedback, headers=headers, json=payload).json()["audit_id"])
        conv = self.db.get(Conversation, (batch["batch_id"], data["conversation_id"]))
        conv.assignee_id = "OTHER"
        self.db.commit()
        self.assertEqual(self.client.get(path_refs).json()["total"], 0)
        self.assertEqual(self.client.post(feedback, headers=headers, json=payload).status_code, 404)
        conv.assignee_id = None
        self.db.commit()
        stats = self.client.get(base + "/analytics/knowledge-effectiveness").json()
        self.assertEqual(stats["draft_citation_adoption_rate"], 1)
        self.assertIn({"version_id": "K01@2", "message_count": 1}, stats["version_usage"])
        self.assertEqual(self.client.get(base + "/analytics/knowledge-effectiveness?to=2000-01-01").json()["version_usage"], [])
        self.assertEqual(self.client.get(path + "/knowledge-citations").json()["items"][0]["outbound_message_id"],
                         row["message_id"])

    def test_stale_and_foreign_citations_are_rejected(self):
        batch = self.batch()
        data = self.ingest(batch)
        base = f"/api/v1/batches/{batch['batch_id']}"
        path = base + "/runs/" + data["ai_run"]["run_id"]
        body = {"action_id": str(uuid4()), "confirm": True, "citation_ids": ["K07@3"]}
        self.assertEqual(self.client.post(path + ":send", json=body).json()["error"]["code"], "INVALID_CITATION")
        self.manager.post(base + "/knowledge/documents/K01/versions/2:disable")
        body = {"action_id": str(uuid4()), "confirm": True}
        self.assertEqual(self.client.post(path + ":send", json=body).json()["error"]["code"], "EVIDENCE_STALE")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Message).where(
            Message.batch_id == batch["batch_id"], Message.direction == "outbound")), 0)

    def test_manual_citation_bound_to_inbound_and_auto_citation(self):
        # This fixture stubs vector encoding. Use the same offline settings for
        # manual search and the workflow, regardless of the developer's .env.
        api_settings = patch("app.api.agent.get_settings", return_value=self.config)
        api_settings.start()
        self.addCleanup(api_settings.stop)
        batch = self.batch()
        self.config.ai_mode = "mock"
        data = self.ingest(batch)
        base = f"/api/v1/batches/{batch['batch_id']}"
        conv = base + "/conversations/" + data["conversation_id"]
        timeline = self.client.get(conv + "/messages").json()["items"]
        self.assertEqual(timeline[-1]["evidence_refs"], ["K01@2"])
        self.assertEqual(timeline[-1]["citations"][0]["confirmed_by"], "system")
        stats = self.client.get(base + "/analytics/knowledge-effectiveness").json()
        self.assertIsNone(stats["draft_citation_adoption_rate"])
        self.assertEqual(stats["version_usage"], [{"version_id": "K01@2", "message_count": 1}])
        path = base + "/messages/" + data["message_id"] + "/knowledge-citations"
        payload = {"conversation_version": 1, "reference": "K01@2", "query": "JX-220 克重"}
        attached = self.client.post(path, json=payload).json()
        self.assertEqual(attached, self.client.post(path, json=payload).json())
        self.assertIn("citation_id", attached)
        self.assertEqual(self.client.post(path, json={**payload, "reference": "K07@3"}).status_code, 409)
        owner = self.db.get(Conversation, (batch["batch_id"], data["conversation_id"]))
        owner.owner_mode = "human"
        self.db.commit()
        response = self.client.post(conv + "/messages:send", json={
            "action_id": str(uuid4()), "confirm": True, "conversation_version": 1,
            "body": "这款是纯棉。", "citation_ids": [attached["citation_id"]],
        })
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.client.get(conv + "/messages").json()["items"][-1]["evidence_refs"], ["K01@2"])

    def test_legacy_usd_is_retained_and_excluded_from_cny(self):
        batch = self.batch(purpose="demo")
        inbound = self.ingest(batch, conversation_id="V01")
        stored = self.db.get(AiRun, (batch["batch_id"], inbound["ai_run"]["run_id"]))
        stored.estimated_cost_cny = None
        stored.estimated_cost = 0.123456
        stored.model_metadata = {"currency": "USD", "unpriced_call_count": 1, "calls": [{"attempted": True}]}
        self.db.commit()
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        metrics = self.manager.get(f"{prefix}/analytics/overview").json()["metrics"]
        self.assertEqual(metrics["estimated_cost_cny"], 0)
        self.assertEqual(metrics["legacy_usd_call_count"], 1)
        self.assertEqual(metrics["unpriced_call_count"], 0)
        self.assertFalse(metrics["cost_is_complete"])
        run = self.manager.get(f"{prefix}/runs/{stored.id}").json()
        self.assertIsNone(run["estimated_cost_cny"])
        self.assertAlmostEqual(float(run["legacy_estimated_cost_usd"]), 0.123456, places=6)

    def _assert_confirmed_send(self, batch, inbound):
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        action = str(uuid4())
        body = {"action_id": action, "confirm": True, "conversation_version": inbound["current_message_version"], "body": "请客服复核。"}
        forbidden = self.manager.post(f"{prefix}/runs/{inbound['ai_run']['run_id']}:send", json=body)
        self.assertEqual(forbidden.status_code, 403)
        omitted = self.client.post(f"{prefix}/runs/{inbound['ai_run']['run_id']}:send", json=body)
        self.assertEqual(omitted.json()["error"]["code"], "CITATIONS_REQUIRED")
        body.update(action_id=str(uuid4()), citation_ids=[])
        sent = self.client.post(f"{prefix}/runs/{inbound['ai_run']['run_id']}:send", json=body)
        self.assertEqual(sent.status_code, 202, sent.text)
        repeated = self.client.post(f"{prefix}/runs/{inbound['ai_run']['run_id']}:send", json=body)
        self.assertTrue(repeated.json()["duplicate"])
        restored = self.client.get(f"{prefix}/runs/{inbound['ai_run']['run_id']}").json()
        self.assertIsNone(restored["reply_draft"])
        timeline = self.client.get(f"{prefix}/conversations/{inbound['conversation_id']}/messages").json()
        outbound = [item for item in timeline["items"] if item["direction"] == "outbound"]
        self.assertEqual(len(outbound), 1)
        self.assertFalse(outbound[0]["automated"])
        stats = self.client.get(prefix + "/analytics/knowledge-effectiveness").json()
        self.assertEqual(stats["draft_citation_adoption_rate"], 0)
        self.assertEqual(stats["version_usage"], [])
        audit = self.manager.get(f"{prefix}/audit-logs").json()
        self.assertEqual(audit["total"], 1)
        self.assertEqual(audit["items"][0]["action_type"], "send_reply")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.batch_id == batch["batch_id"])), 1)
    def test_closed_conversation_gets_new_linked_conversation_on_next_message(self):
        batch = self.batch()
        first = self.ingest(batch, text="您好，第一次来咨询。", source="before-close")
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        body = {"action_id": str(uuid4()), "expected_version": first["current_message_version"],
                "reason": "问题处理完成"}
        closed = self.client.post(prefix + f"/conversations/{first['conversation_id']}:close", json=body)
        self.assertEqual(closed.status_code, 200, closed.text)
        replay = self.client.post(prefix + f"/conversations/{first['conversation_id']}:close", json=body)
        self.assertTrue(replay.json()["duplicate"])
        rejected = self.client.post(prefix + "/messages:ingest", json={
            "conversation_id": first["conversation_id"], "channel": "web", "channel_account": "WEB-DEMO",
            "external_contact_id": "web-C01", "source_message_id": "explicit-closed",
            "received_at": batch["clock_now"], "content": "旧会话不能继续接收", "attachments": [],
        })
        self.assertEqual(rejected.status_code, 409, rejected.text)
        next_message = self.ingest(batch, text="又来咨询库存", source="after-close")
        self.assertNotEqual(next_message["conversation_id"], first["conversation_id"])
        self.assertEqual(self.client.get(prefix + f"/conversations/{first['conversation_id']}").json()["status"], "closed")

    def test_reply_draft_save_refresh_and_final_send_audit(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        conversation_id, message_id, run_id = "CV-reply-save", "MSG-reply-save", "RUN-reply-save"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="pending_agent",
                                 owner_mode="pending_takeover", current_message_version=1, last_message_at=now))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="reply-save-in", direction="inbound",
                            status="received", content="询问规格", attachment_refs=[], created_at=now))
        self.db.flush()
        self.db.add(AiRun(batch_id=batch_id, id=run_id, trace_id="TR-reply-save", conversation_id=conversation_id,
                          message_id=message_id, intent="spec", additional_intents=[], entities={}, route="review",
                          risk_level="low", required_queries=[], evidence_refs=[], staff_evidence_refs=[],
                          state="waiting_review", reply_draft="初始草稿", reply_draft_version=1,
                          model_mode="mock", model_metadata={}))
        self.db.commit()
        prefix = f"/api/v1/batches/{batch_id}"
        saved = self.client.put(prefix + f"/runs/{run_id}/draft", json={
            "action_id": "save-reply-1", "expected_draft_version": 1, "conversation_version": 1,
            "body": "客服核对后的最终内容",
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["draft_version"], 2)
        self.assertEqual(self.client.get(prefix + f"/conversations/{conversation_id}/context").json()["reply_draft"]["body"], "客服核对后的最终内容")
        sent = self.client.post(prefix + f"/runs/{run_id}:send", json={
            "action_id": "send-reply-final", "confirm": True, "conversation_version": 1,
            "expected_draft_version": 2, "body": "客服核对后的最终内容",
        })
        self.assertEqual(sent.status_code, 202, sent.text)
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action_id == "send-reply-final"))
        item = self.manager.get(prefix + "/analytics/issues/spec").json()["items"][0]
        self.assertEqual(item["delivery"], "sent")
        self.assertEqual(item["final"], "客服核对后的最终内容")
        self.assertEqual(audit.details["final_body"], "客服核对后的最终内容")
        self.assertEqual(audit.details["draft_version"], 2)

    def test_new_customer_message_invalidates_old_reply_draft(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        identity = self.db.scalar(select(ContactIdentity).where(
            ContactIdentity.batch_id == batch_id, ContactIdentity.channel == "web",
            ContactIdentity.account == "WEB-DEMO", ContactIdentity.external_id == "web-C01",
        ))
        conversation_id, message_id, run_id = "CV-draft-stale", "MSG-draft-stale", "RUN-draft-stale"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=identity.contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="pending_agent",
                                 owner_mode="pending_takeover", current_message_version=1, last_message_at=now))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="draft-stale-in", direction="inbound",
                            status="received", content="旧问题", attachment_refs=[], created_at=now))
        self.db.flush()
        old_run = AiRun(batch_id=batch_id, id=run_id, trace_id="TR-draft-stale", conversation_id=conversation_id,
                        message_id=message_id, intent="quality", additional_intents=[], entities={}, route="review",
                        risk_level="high", required_queries=[], evidence_refs=[], staff_evidence_refs=[],
                        state="waiting_review", reply_draft="基于旧消息的草稿", reply_draft_version=1,
                        model_mode="mock", model_metadata={})
        self.db.add(old_run)
        self.db.commit()
        prefix = f"/api/v1/batches/{batch_id}"
        message = self.client.post(prefix + "/messages:ingest", json={
            "conversation_id": conversation_id, "channel": "web", "channel_account": "WEB-DEMO",
            "external_contact_id": "web-C01", "source_message_id": "draft-stale-follow-up",
            "received_at": batch["clock_now"], "content": "客户补充了新的色号", "attachments": [],
        })
        self.assertEqual(message.status_code, 201, message.text)
        self.assertEqual(old_run.state, "invalidated")
        self.assertIsNone(self.client.get(prefix + f"/conversations/{conversation_id}/context").json()["reply_draft"])
        rejected = self.client.post(prefix + f"/runs/{run_id}:send", json={
            "action_id": "send-stale-draft", "confirm": True, "conversation_version": 2,
            "expected_draft_version": 1, "body": "基于旧消息的草稿",
        })
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertIn("DRAFT_INVALIDATED", rejected.text)

    def test_ticket_priority_change_is_versioned_and_keeps_sla_deadline(self):
        from datetime import datetime, timedelta

        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        identity = self.db.scalar(select(ContactIdentity).where(
            ContactIdentity.batch_id == batch_id, ContactIdentity.channel == "web",
            ContactIdentity.account == "WEB-DEMO", ContactIdentity.external_id == "web-C01",
        ))
        conversation_id, message_id, ticket_id = "CV-priority", "MSG-priority", "TK-priority"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=identity.contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="agent_processing",
                                 owner_mode="human", assignee_id="CS-01", current_message_version=1, last_message_at=now))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="priority-source", direction="inbound",
                            status="received", content="工单优先级核对", attachment_refs=[], created_at=now))
        self.db.flush()
        due_at = now + timedelta(hours=8)
        self.db.add(Ticket(batch_id=batch_id, id=ticket_id, conversation_id=conversation_id, message_id=message_id,
                           customer_id="C01", contact_id=identity.contact_id, channel="web", customer_text="工单优先级核对",
                           title="优先级核对", description="测试处理", agent_id="CS-01", priority="normal",
                           status="pending", assigned_to=None, row_version=1, sla_due_at=due_at,
                           created_at=now, source_type="created"))
        self.db.commit()
        response = self.client.post(f"/api/v1/batches/{batch_id}/tickets/{ticket_id}:transition", json={
            "action_id": "priority-change-1", "expected_version": 1, "action": "set_priority", "priority": "urgent",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["priority"], "urgent")
        refreshed = self.client.get(f"/api/v1/batches/{batch_id}/tickets/{ticket_id}").json()
        self.assertEqual(refreshed["row_version"], 2)
        self.assertEqual(datetime.fromisoformat(refreshed["sla_due_at"].replace("Z", "+00:00")), due_at)
        self.assertEqual(refreshed["events"][-1]["details"]["previous_priority"], "normal")

    def test_ticket_attachment_upload_is_scoped_idempotent_and_downloadable(self):
        from datetime import timedelta

        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        identity = self.db.scalar(select(ContactIdentity).where(
            ContactIdentity.batch_id == batch_id, ContactIdentity.channel == "web",
            ContactIdentity.account == "WEB-DEMO", ContactIdentity.external_id == "web-C01",
        ))
        conversation_id, message_id, ticket_id = "CV-attachment", "MSG-attachment", "TK-attachment"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=identity.contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="agent_processing",
                                 owner_mode="human", assignee_id="CS-01", current_message_version=1, last_message_at=now))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="attachment-source", direction="inbound",
                            status="received", content="报告附件", attachment_refs=[], created_at=now))
        self.db.flush()
        self.db.add(Ticket(batch_id=batch_id, id=ticket_id, conversation_id=conversation_id, message_id=message_id,
                           customer_id="C01", contact_id=identity.contact_id, channel="web", customer_text="报告附件",
                           title="附件授权核对", description="测试内部文件", agent_id="CS-01", priority="normal",
                           status="pending", assigned_to=None, row_version=1, sla_due_at=now + timedelta(hours=8),
                           created_at=now, source_type="created"))
        self.db.commit()
        path = f"/api/v1/batches/{batch_id}/tickets/{ticket_id}/attachments"
        payload = {"file": ("检测记录.txt", b"internal report", "text/plain")}
        uploaded = self.client.post(path, files=payload, data={"action_id": "attachment-upload-1"})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        attachment = uploaded.json()
        duplicate = self.client.post(path, files=payload, data={"action_id": "attachment-upload-1"})
        self.assertEqual(duplicate.status_code, 201, duplicate.text)
        self.assertTrue(duplicate.json()["duplicate"])
        collision = self.client.post(path, files={
            "file": ("different.txt", b"different report", "text/plain"),
        }, data={"action_id": "attachment-upload-1"})
        self.assertEqual(collision.status_code, 409, collision.text)
        items = self.client.get(path).json()["items"]
        self.assertEqual([item["attachment_id"] for item in items], [attachment["attachment_id"]])
        downloaded = self.client.get(path + "/" + attachment["attachment_id"])
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        self.assertEqual(downloaded.content, b"internal report")
        self.assertEqual(downloaded.headers["x-content-type-options"], "nosniff")
        quality = self.demo_client("quality")
        self.assertIn(quality.get(path + "/" + attachment["attachment_id"]).status_code, (403, 404))
        quality.close()

    def test_takeover_invalidates_old_pending_reply_draft(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        identity = self.db.scalar(select(ContactIdentity).where(
            ContactIdentity.batch_id == batch_id, ContactIdentity.channel == "web",
            ContactIdentity.account == "WEB-DEMO", ContactIdentity.external_id == "web-C01",
        ))
        conversation_id, message_id, run_id = "CV-takeover-stale", "MSG-takeover-stale", "RUN-takeover-stale"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=identity.contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="pending_agent",
                                 owner_mode="pending_takeover", current_message_version=1, last_message_at=now))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="takeover-stale-in", direction="inbound",
                            status="received", content="待审消息", attachment_refs=[], created_at=now))
        self.db.flush()
        run = AiRun(batch_id=batch_id, id=run_id, trace_id="TR-takeover-stale", conversation_id=conversation_id,
                    message_id=message_id, intent="quality", additional_intents=[], entities={}, route="review",
                    risk_level="high", required_queries=[], evidence_refs=[], staff_evidence_refs=[],
                    state="waiting_review", reply_draft="待审回复", reply_draft_version=1,
                    model_mode="mock", model_metadata={})
        self.db.add(run)
        self.db.commit()
        takeover = self.client.post(f"/api/v1/batches/{batch_id}/conversations/{conversation_id}/takeover", json={
            "action_id": "takeover-stale-1", "expected_version": 1, "reason": "客服接管重新核对",
        })
        self.assertEqual(takeover.status_code, 200, takeover.text)
        self.assertEqual(run.state, "invalidated")
        rejected = self.client.post(f"/api/v1/batches/{batch_id}/runs/{run_id}:send", json={
            "action_id": "takeover-stale-send", "confirm": True, "conversation_version": 1,
            "expected_draft_version": 1, "body": "待审回复",
        })
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertIn("DRAFT_INVALIDATED", rejected.text)

    def test_customer_profile_tags_and_followups_are_versioned_and_audited(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        self.db.add(Conversation(batch_id=batch_id, id="CV-customer-profile", customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="waiting_customer",
                                 owner_mode="ai", assignee_id=None, current_message_version=0,
                                 last_message_at=self.db.get(DemoBatch, batch_id).clock_now))
        self.db.commit()
        prefix = f"/api/v1/batches/{batch['batch_id']}/customers/C01"
        initial = self.client.get(prefix)
        self.assertEqual(initial.status_code, 200, initial.text)
        self.assertEqual(initial.json()["service_tags"], [])
        self.assertEqual(initial.json()["service_summary"]["conversation_count"], 1)
        self.assertIsNone(initial.json()["service_summary"]["transaction_amount_cny"])
        body = {"action_id": "customer-profile-1", "expected_version": initial.json()["row_version"],
                "service_tags": ["重点客户", "关注交期"], "followup": "已记录本周的面料需求跟进。"}
        updated = self.client.patch(prefix, json=body)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["service_tags"], ["重点客户", "关注交期"])
        replay = self.client.patch(prefix, json=body)
        self.assertTrue(replay.json()["duplicate"])
        detail = self.client.get(prefix).json()
        self.assertEqual(detail["row_version"], 2)
        self.assertEqual(len(detail["followups"]), 1)
        self.assertEqual(detail["followups"][0]["content"], "已记录本周的面料需求跟进。")
        conflict = self.client.patch(prefix, json={**body, "action_id": "customer-profile-stale", "expected_version": 1})
        self.assertEqual(conflict.status_code, 409, conflict.text)

    def test_start_customer_conversation_is_confirmed_scoped_and_idempotent(self):
        batch = self.batch(purpose="demo")
        batch_id = batch["batch_id"]
        contact_id = self.db.scalar(select(Contact.id).where(
            Contact.batch_id == batch_id, Contact.customer_id == "C01",
        ))
        self.db.add(Conversation(
            batch_id=batch_id, id="CV-start-customer", customer_id="C01", contact_id=contact_id,
            channel="web", channel_account="WEB-DEMO", status="waiting_customer",
            owner_mode="ai", assignee_id=None, current_message_version=1,
            last_message_at=self.db.get(DemoBatch, batch_id).clock_now,
        ))
        self.db.commit()
        endpoint = f"/api/v1/batches/{batch_id}/customers/C01/conversations"
        identity = self.db.scalar(select(ContactIdentity).where(
            ContactIdentity.batch_id == batch_id, ContactIdentity.contact_id == contact_id,
        ))
        profile = self.client.get(f"/api/v1/batches/{batch_id}/customers/C01")
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json()["contacts"][0]["identities"], [
            {"channel": "web", "channel_account": "WEB-DEMO"},
            {"channel": "wecom", "channel_account": "WC-DEMO"},
        ])
        payload = {
            "action_id": "customer-outreach-1", "confirm": True, "contact_id": contact_id,
            "channel": identity.channel, "channel_account": identity.account,
            "body": "您好，我们想跟进近期的面料需求。",
        }
        started = self.client.post(endpoint, json=payload)
        self.assertEqual(started.status_code, 201, started.text)
        self.assertEqual(started.json()["outbound_status"], "sent")
        conversation_id = started.json()["conversation_id"]
        conversation = self.db.get(Conversation, (batch_id, conversation_id))
        message = self.db.get(Message, (batch_id, started.json()["message_id"]))
        self.assertEqual(conversation.owner_mode, "human")
        self.assertEqual(conversation.status, "waiting_customer")
        self.assertEqual(conversation.assignee_id, "CS-01")
        self.assertEqual(conversation.current_message_version, 1)
        self.assertEqual(message.direction, "outbound")
        self.assertEqual(message.content, payload["body"])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(AiRun).where(
            AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id,
        )), 0)
        replay = self.client.post(endpoint, json=payload)
        self.assertEqual(replay.status_code, 201, replay.text)
        self.assertTrue(replay.json()["duplicate"])
        self.assertEqual(replay.json()["conversation_id"], conversation_id)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Message).where(
            Message.batch_id == batch_id, Message.source_message_id == payload["action_id"],
        )), 1)
        audit = self.db.scalar(select(AuditLog).where(
            AuditLog.batch_id == batch_id, AuditLog.action_type == "start_customer_conversation",
        ))
        self.assertTrue(audit.details["simulated"])
        wrong_contact = self.db.scalar(select(Contact.id).where(
            Contact.batch_id == batch_id, Contact.customer_id == "C02",
        ))
        rejected = self.client.post(endpoint, json={**payload, "action_id": "customer-outreach-wrong",
                                                    "contact_id": wrong_contact})
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertIn("CONTACT_CHANNEL_IDENTITY_MISMATCH", rejected.text)
        wrong_batch = self.client.post(f"/api/v1/batches/{uuid4()}/customers/C01/conversations", json=payload)
        self.assertEqual(wrong_batch.status_code, 403, wrong_batch.text)

    def test_customer_feedback_requires_closed_conversation_and_is_versioned(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        self.db.add(Conversation(batch_id=batch_id, id="CV-feedback", customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="closed", owner_mode="human",
                                 assignee_id=None, current_message_version=1, last_message_at=now))
        self.db.commit()
        endpoint = f"/api/v1/batches/{batch_id}/conversations/CV-feedback/feedback"
        body = {"action_id": "feedback-1", "expected_version": 0, "rating": 4,
                "customer_quote": "处理过程清楚，结果符合预期。"}
        saved = self.client.put(endpoint, json=body)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["row_version"], 1)
        replay = self.client.put(endpoint, json=body)
        self.assertTrue(replay.json()["duplicate"])
        stale = self.client.put(endpoint, json={**body, "action_id": "feedback-stale", "rating": 2})
        self.assertEqual(stale.status_code, 409, stale.text)
        profile = self.client.get(f"/api/v1/batches/{batch_id}/customers/C01").json()
        self.assertEqual(profile["service_summary"]["satisfaction_count"], 1)
        self.assertEqual(profile["service_summary"]["satisfaction_average"], 4)
        analytics = self.client.get(f"/api/v1/batches/{batch_id}/analytics/conversations").json()
        self.assertEqual(analytics["satisfaction_count"], 1)
        self.assertEqual(analytics["satisfaction_average"], 4)
        customer_analytics = self.client.get(f"/api/v1/batches/{batch_id}/analytics/customers").json()
        customer = next(item for item in customer_analytics["items"] if item["customer_id"] == "C01")
        self.assertEqual(customer["conversation_count"], 1)
        self.assertEqual(customer["satisfaction_average"], 4)

    def test_ai_effectiveness_distinguishes_direct_edit_and_rejection(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        conversation_id = "CV-ai-effect"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="agent_processing",
                                 owner_mode="pending_takeover", assignee_id=None, current_message_version=3,
                                 last_message_at=now))
        self.db.flush()
        run_ids = ["RUN-ai-direct", "RUN-ai-edited", "RUN-ai-rejected"]
        for index, run_id in enumerate(run_ids):
            message_id = f"MSG-ai-effect-{index}"
            self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                                channel_account="WEB-DEMO", source_message_id=f"ai-effect-source-{index}",
                                direction="inbound", status="received", content="AI效果统计", attachment_refs=[], created_at=now))
            self.db.flush()
            self.db.add(AiRun(batch_id=batch_id, id=run_id, trace_id=f"TR-{run_id}", conversation_id=conversation_id,
                              message_id=message_id, intent="spec", additional_intents=[], entities={}, route="review",
                              risk_level="medium", required_queries=[], evidence_refs=[], staff_evidence_refs=[],
                              state="invalidated" if index == 2 else "succeeded", reply_draft=None,
                              original_reply_draft=f"AI原建议{index}", model_mode="mock", model_metadata={}))
        self.db.flush()
        self.db.add_all([
            AuditLog(batch_id=batch_id, action_id="effect-send-direct", actor_id="CS-01", actor_role="agent",
                     action_type="send_reply", resource_type="conversation", resource_id=conversation_id,
                     result="succeeded", details={"run_id": run_ids[0], "final_body": "AI原建议0"}, created_at=now),
            AuditLog(batch_id=batch_id, action_id="effect-send-edited", actor_id="CS-01", actor_role="agent",
                     action_type="send_reply", resource_type="conversation", resource_id=conversation_id,
                     result="succeeded", details={"run_id": run_ids[1], "final_body": "人工修改后发送"}, created_at=now),
            AuditLog(batch_id=batch_id, action_id="effect-edit", actor_id="CS-01", actor_role="agent",
                     action_type="save_reply_draft", resource_type="ai_run", resource_id=run_ids[1],
                     result="succeeded", details={"body": "人工修改后发送"}, created_at=now),
            AuditLog(batch_id=batch_id, action_id="effect-reject", actor_id="CS-01", actor_role="agent",
                     action_type="reject_reply_draft", resource_type="ai_run", resource_id=run_ids[2],
                     result="succeeded", details={}, created_at=now),
        ])
        self.db.commit()
        response = self.client.get(f"/api/v1/batches/{batch_id}/analytics/ai-effectiveness")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["completed_review_count"], 3)
        self.assertEqual(result["directly_adopted_count"], 1)
        self.assertEqual(result["modified_and_sent_count"], 1)
        self.assertEqual(result["rejected_count"], 1)
        self.assertAlmostEqual(result["direct_adoption_rate"], 1 / 3, places=4)

    def test_analytics_trends_returns_daily_zero_filled_window_and_rejects_unknown_metric(self):
        from datetime import datetime, time, timedelta
        from zoneinfo import ZoneInfo

        batch = self.batch()
        initial_day = self.db.get(DemoBatch, batch["batch_id"]).initial_time.date()
        batch_id = batch["batch_id"]
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        conversation_id, message_id = "CV-trend", "MSG-trend"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="waiting_customer",
                                 owner_mode="ai", current_message_version=1,
                                 last_message_at=datetime.combine(initial_day + timedelta(days=1), time(12), tzinfo=ZoneInfo("Asia/Shanghai"))))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="trend-source", direction="inbound",
                            status="received", content="趋势样例", attachment_refs=[],
                            created_at=datetime.combine(initial_day + timedelta(days=1), time(12), tzinfo=ZoneInfo("Asia/Shanghai"))))
        self.db.commit()
        prefix = f"/api/v1/batches/{batch['batch_id']}/analytics/trends"
        response = self.client.get(prefix, params={
            "metric": "conversations", "from": (initial_day - timedelta(days=1)).isoformat(),
            "to": (initial_day + timedelta(days=1)).isoformat(),
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["items"]), 3)
        self.assertEqual([item["value"] for item in response.json()["items"]], [0, 0, 1])
        drilldown = self.client.get(f"/api/v1/batches/{batch_id}/analytics/drilldown", params={
            "kind": "conversations", "channel": "web", "status": "waiting_customer",
            "from": (initial_day + timedelta(days=1)).isoformat(),
            "to": (initial_day + timedelta(days=1)).isoformat(),
        })
        self.assertEqual(drilldown.status_code, 200, drilldown.text)
        self.assertEqual(drilldown.json()["total"], 1)
        self.assertEqual(drilldown.json()["items"][0]["id"], conversation_id)
        self.assertIsNone(drilldown.json()["items"][0]["first_response_at"])
        stats = self.client.get(f"/api/v1/batches/{batch_id}/analytics/conversations").json()
        self.assertEqual(stats["hourly_counts"]["12"], 1)
        self.assertEqual(stats["first_response_buckets"]["unresponded"], 1)
        for hour, bucket, count in [(12, "unresponded", 1), (13, "unresponded", 0), (12, "1_5m", 0)]:
            filtered = self.client.get(f"/api/v1/batches/{batch_id}/analytics/drilldown",
                                       params={"hour": hour, "response_bucket": bucket})
            self.assertEqual(filtered.status_code, 200, filtered.text)
            self.assertEqual(filtered.json()["total"], count)
        all_conversations = self.client.get(
            f"/api/v1/batches/{batch_id}/analytics/drilldown",
            params={"kind": "conversations"},
        )
        self.assertEqual(all_conversations.status_code, 200, all_conversations.text)
        self.assertEqual(all_conversations.json()["items"][0]["id"], conversation_id)
        comparison = self.client.get(f"/api/v1/batches/{batch_id}/analytics/compare", params={
            "from": (initial_day + timedelta(days=1)).isoformat(),
            "to": (initial_day + timedelta(days=1)).isoformat(),
        })
        self.assertEqual(comparison.status_code, 200, comparison.text)
        self.assertEqual(comparison.json()["changes"]["conversation_count"]["current"], 1)
        self.assertEqual(comparison.json()["changes"]["conversation_count"]["previous"], 0)
        self.assertIsNone(comparison.json()["changes"]["conversation_count"]["change_rate"])
        invalid_drilldown = self.client.get(f"/api/v1/batches/{batch_id}/analytics/drilldown", params={"kind": "costs"})
        self.assertEqual(invalid_drilldown.status_code, 422)
        rejected = self.client.get(prefix, params={"metric": "cost"})
        self.assertEqual(rejected.status_code, 422)

    def test_rejected_reply_draft_is_invalidated_and_audited(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        conversation_id, message_id, run_id = "CV-reject", "MSG-reject", "RUN-reject"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="pending_agent",
                                 owner_mode="pending_takeover", current_message_version=1, last_message_at=now))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="reject-source", direction="inbound",
                            status="received", content="需要人工判断", attachment_refs=[], created_at=now))
        self.db.flush()
        run = AiRun(batch_id=batch_id, id=run_id, trace_id="TR-reject", conversation_id=conversation_id,
                    message_id=message_id, intent="quality", additional_intents=[], entities={}, route="review",
                    risk_level="high", required_queries=[], evidence_refs=[], staff_evidence_refs=[],
                    state="waiting_review", reply_draft="不适用的回复建议", reply_draft_version=3,
                    model_mode="mock", model_metadata={})
        self.db.add(run)
        self.db.commit()
        path = f"/api/v1/batches/{batch_id}/runs/{run_id}/draft:reject"
        body = {"action_id": "reject-draft-1", "expected_draft_version": 3,
                "conversation_version": 1, "reason": "需先核实客户提供的质量信息"}
        rejected = self.client.post(path, json=body)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(run.state, "invalidated")
        self.assertIsNone(run.reply_draft)
        replay = self.client.post(path, json=body)
        self.assertTrue(replay.json()["duplicate"])
        audit = self.db.scalar(select(AuditLog).where(AuditLog.action_id == "reject-draft-1"))
        self.assertEqual(audit.details["reason"], body["reason"])

    def test_manager_pause_invalidates_existing_drafts_even_after_resume(self):
        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        conversation_id, message_id, run_id = "CV-pause-old", "MSG-pause-old", "RUN-pause-old"
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="pending_agent",
                                 owner_mode="pending_takeover", current_message_version=1, last_message_at=now))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="pause-old-source", direction="inbound",
                            status="received", content="需要复核的旧消息", attachment_refs=[], created_at=now))
        self.db.flush()
        run = AiRun(batch_id=batch_id, id=run_id, trace_id="TR-pause-old", conversation_id=conversation_id,
                    message_id=message_id, intent="quality", additional_intents=[], entities={}, route="review",
                    risk_level="high", required_queries=[], evidence_refs=[], staff_evidence_refs=[],
                    state="waiting_review", reply_draft="暂停前生成的回复", reply_draft_version=1,
                    model_mode="mock", model_metadata={})
        self.db.add(run)
        self.db.commit()
        prefix = f"/api/v1/batches/{batch_id}"
        paused = self.manager.post(prefix + "/workspace", json={
            "action_id": "pause-old-draft", "expected_version": 1, "auto_paused": True,
        })
        self.assertEqual(paused.status_code, 200, paused.text)
        self.assertEqual(run.state, "invalidated")
        self.assertEqual(paused.json()["workspace"]["auto_paused"], True)
        resumed = self.manager.post(prefix + "/workspace", json={
            "action_id": "resume-new-messages", "expected_version": 2, "auto_paused": False,
        })
        self.assertEqual(resumed.status_code, 200, resumed.text)
        rejected = self.client.post(prefix + f"/runs/{run_id}:send", json={
            "action_id": "send-paused-old-draft", "confirm": True,
            "conversation_version": 1, "expected_draft_version": 1,
        })
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertIn("DRAFT_INVALIDATED", rejected.text)

    def test_ticket_analytics_returns_scoped_status_and_sla_metrics(self):
        from datetime import timedelta

        batch = self.batch()
        batch_id = batch["batch_id"]
        now = self.db.get(DemoBatch, batch_id).clock_now
        contact_id = self.db.scalar(select(Contact.id).where(Contact.batch_id == batch_id, Contact.customer_id == "C01"))
        conversation_id, message_id, ticket_id = "CV-sla-stats", "MSG-sla-stats", "TK-sla-stats"
        ticket_created = now - timedelta(hours=2)
        ticket_resolved = now - timedelta(minutes=90)
        ticket_due = now - timedelta(hours=1)
        self.db.add(Conversation(batch_id=batch_id, id=conversation_id, customer_id="C01", contact_id=contact_id,
                                 channel="web", channel_account="WEB-DEMO", status="waiting_customer",
                                 owner_mode="human", assignee_id="CS-01", current_message_version=1,
                                 last_message_at=ticket_created))
        self.db.flush()
        self.db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation_id, channel="web",
                            channel_account="WEB-DEMO", source_message_id="sla-stats-message", direction="inbound",
                            status="received", content="SLA分析样例", attachment_refs=[], created_at=ticket_created))
        self.db.flush()
        self.db.add(Ticket(batch_id=batch_id, id=ticket_id, conversation_id=conversation_id, message_id=message_id,
                           customer_id="C01", contact_id=contact_id, channel="web", customer_text="SLA分析样例",
                           title="SLA统计", description="统计用例", agent_id="CS-01", priority="normal",
                           status="resolved", assigned_to=None, row_version=2, sla_due_at=ticket_due,
                           created_at=ticket_created, source_type="created"))
        self.db.flush()
        self.db.add(TicketEvent(batch_id=batch_id, id="TE-sla-stats", ticket_id=ticket_id, sequence_no=1,
                                event_type="ticket_resolve", from_status="in_progress", to_status="resolved",
                                actor_id="CS-01", actor_role="agent", note="已解决", evidence_refs=[], details={},
                                created_at=ticket_resolved))
        self.db.commit()
        response = self.client.get(f"/api/v1/batches/{batch['batch_id']}/analytics/tickets")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(set(data["status_counts"]), {
            "pending", "assigned", "in_progress", "awaiting_customer", "resolved", "closed",
        })
        self.assertEqual(sum(data["status_counts"].values()), 1)
        self.assertEqual(data["status_counts"]["resolved"], 1)
        self.assertEqual(data["overdue_count"], 0)
        self.assertEqual(data["on_time_resolution_rate"], 1)
        self.assertEqual(data["average_resolution_seconds"], 1800)
        self.assertEqual(data["by_issue"][0]["intent"], "unclassified")
        self.assertEqual(data["by_owner"][0]["assignee"], "unassigned")
        prefix = f"/api/v1/batches/{batch_id}/analytics/"
        for index, deadline in enumerate([ticket_due, now + timedelta(minutes=10)]):
            self.db.add(Ticket(batch_id=batch_id, id=f"open-{index}", conversation_id=conversation_id,
                               message_id=message_id, customer_id="C01", contact_id=contact_id, channel="web",
                               customer_text="时间测试", agent_id="CS-01", priority="normal", status="pending",
                               sla_due_at=deadline, created_at=ticket_created, source_type="created"))
            self.db.flush()
        self.db.commit()
        stats = self.client.get(prefix + "tickets").json()
        self.assertEqual(stats["due_count"], 2)
        self.assertEqual(stats["on_time_resolution_rate"], 0.5)
        self.assertEqual(sum(day["created"] for day in stats["trend"]), 3)
        for sla, target in [("soon", "open-1"), ("overdue", "open-0")]:
            detail = self.client.get(prefix + "drilldown", params={
                "kind": "tickets", "sla": sla, "assignee": "unassigned", "intent": "unclassified",
            })
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual([item["id"] for item in detail.json()["items"]], [target])

    def test_conversation_analytics_handles_empty_authorized_scope(self):
        batch = self.batch()
        response = self.client.get(f"/api/v1/batches/{batch['batch_id']}/analytics/conversations")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["conversation_count"], 0)
        self.assertEqual(response.json()["unresponded_conversation_count"], 0)
        self.assertIsNone(response.json()["average_first_response_seconds"])


if __name__ == "__main__":
    unittest.main()
