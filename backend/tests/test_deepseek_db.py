"""Opt-in PostgreSQL API tests using savepoints and simulated cloud responses.

Set RUN_DB_TESTS=1 after applying Alembic migrations. Every test rolls back
its outer transaction, even when application endpoints call commit().
"""

import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import AiRun, AuditLog, DemoBatch, Message, Ticket
from app.db.session import get_db
from app.main import app
from app.services.deepseek import DeepSeekClient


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
        self.client = TestClient(app)
        self.requests = []
        self.config = Settings(
            _env_file=None, ai_mode="live", deepseek_api_key="offline-integration-secret",
            deepseek_input_cost_per_million="2", deepseek_cached_input_cost_per_million="0.2",
            deepseek_output_cost_per_million="3",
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
            patch("app.services.agent_workflow.encode_texts", return_value=None),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.client.close()
        app.dependency_overrides.clear()
        self.db.close()
        self.transaction.rollback()
        self.connection.close()

    def batch(self, purpose="evaluation"):
        response = self.client.post("/api/v1/demo-batches", headers={"Idempotency-Key": f"integration-{uuid4()}"}, json={
            "template_id": "TEXTILE-DEMO-01", "mode": "mock", "purpose": purpose,
        })
        self.assertEqual(response.status_code, 201, response.text)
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

    def test_live_draft_usage_trace_and_idempotency(self):
        batch = self.batch()
        response = self.ingest(batch, source="same-message")
        run = response["ai_run"]
        self.assertEqual(run["model_mode"], "deepseek")
        self.assertEqual(run["state"], "waiting_review")
        self.assertEqual(run["input_tokens"], 100)
        self.assertEqual(run["model_metadata"]["cost_status"], "estimated")
        repeated = self.ingest(batch, source="same-message")
        self.assertEqual(repeated["ai_run"]["run_id"], run["run_id"])
        self.assertEqual(len(self.requests), 1)
        trace = self.client.get(f"/api/v1/batches/{batch['batch_id']}/traces/{run['trace_id']}").json()
        self.assertEqual(trace["events"][-1]["output"]["model_call"]["model"], "deepseek-offline-integration")
        self.assertNotIn("offline-integration-secret", json.dumps(trace))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Ticket).where(Ticket.batch_id == batch["batch_id"])), 0)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(Message).where(Message.batch_id == batch["batch_id"], Message.direction == "outbound")), 0)

    def test_human_takeover_stops_further_cloud_calls(self):
        batch = self.batch()
        first = self.ingest(batch)
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        takeover = self.client.post(f"{prefix}/conversations/{first['conversation_id']}/takeover", json={
            "action_id": str(uuid4()), "expected_version": first["current_message_version"], "reason": "review", "assignee_id": "CS-01",
        })
        self.assertEqual(takeover.status_code, 200, takeover.text)
        second = self.ingest(batch, text="JX-220 色号 19-4024 还有多少库存？", conversation_id=first["conversation_id"])
        self.assertEqual(second["ai_run"]["route"], "handoff")
        self.assertEqual(second["ai_run"]["required_queries"], [])
        self.assertEqual(len(self.requests), 1)

    def test_rate_limit_persists_fallback_and_unknown_cost(self):
        batch = self.batch()
        requests = []

        def limited(request):
            requests.append(request)
            return httpx.Response(429, json={"error": "private provider diagnostics"})

        client = DeepSeekClient(self.config, httpx.MockTransport(limited))
        with patch("app.services.deepseek.DeepSeekClient", return_value=client):
            result = self.ingest(batch)
        run = result["ai_run"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(run["model_mode"], "deepseek_fallback")
        self.assertEqual(run["route"], "review")
        self.assertTrue(run["reply_draft"])
        self.assertEqual(run["model_metadata"]["unpriced_call_count"], 1)
        trace = self.client.get(f"/api/v1/batches/{batch['batch_id']}/traces/{run['trace_id']}").json()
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
        call = result["ai_run"]["model_metadata"]["calls"][0]
        self.assertFalse(call["usage_known"])
        self.assertEqual(call["cost_status"], "usage_unknown")
        metrics = self.client.get(f"/api/v1/batches/{batch['batch_id']}/analytics/overview").json()["metrics"]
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
        trace = self.client.get(f"{prefix}/traces/{result['ai_run']['trace_id']}").json()
        self.assertEqual(trace["events"][-1]["node"], "mock_send")
        self.assertEqual(len(self.requests), 0)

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
        overview = self.client.get(f"/api/v1/batches/{batch['batch_id']}/analytics/overview")
        self.assertEqual(overview.status_code, 200, overview.text)
        metrics = overview.json()["metrics"]
        self.assertEqual(metrics["input_tokens"], result["ai_run"]["input_tokens"])
        self.assertTrue(metrics["cost_is_complete"])
        self.assertEqual(metrics["tickets_created"], 0)
        stored = self.db.get(AiRun, (batch["batch_id"], result["ai_run"]["run_id"]))
        stored.model_metadata = {**stored.model_metadata, "unpriced_call_count": 1, "cost_status": "incomplete"}
        self.db.commit()
        metrics = self.client.get(f"/api/v1/batches/{batch['batch_id']}/analytics/overview").json()["metrics"]
        self.assertFalse(metrics["cost_is_complete"])
        self.assertEqual(metrics["unpriced_call_count"], 1)

    def test_confirmed_send_is_audited_and_role_restricted(self):
        batch = self.batch()
        inbound = self.ingest(batch)
        prefix = f"/api/v1/batches/{batch['batch_id']}"
        action = str(uuid4())
        body = {"action_id": action, "confirm": True, "conversation_version": inbound["current_message_version"], "body": "请客服复核。"}
        forbidden = self.client.post(f"{prefix}/runs/{inbound['ai_run']['run_id']}:send", headers={"X-Demo-Role": "manager"}, json=body)
        self.assertEqual(forbidden.status_code, 403)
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
        audit = self.client.get(f"{prefix}/audit-logs").json()
        self.assertEqual(audit["total"], 1)
        self.assertEqual(audit["items"][0]["action_type"], "send_reply")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.batch_id == batch["batch_id"])), 1)


if __name__ == "__main__":
    unittest.main()
