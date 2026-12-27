"""Exercise the public auth API against PostgreSQL. All account and business writes roll back."""
import os
import unittest
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import COOKIE, digest, now
from app.db.models import Account, AuditLog, CustomerOrder, LoginSession
from app.db.session import engine, get_db
from app.main import app
from app.services.accounts import NewAccount, add_account, workspace

API = "/api/v1"
PASSWORD = "fixture-only-" + uuid4().hex


@unittest.skipUnless(os.getenv("RUN_DB_TESTS") == "1", "requires local database")
class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(engine.dispose)

    def setUp(self):
        connection = engine.connect()
        self.addCleanup(connection.close)
        transaction = connection.begin()
        self.addCleanup(transaction.rollback)
        self.db = Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False,
                          autoflush=False)
        self.addCleanup(self.db.close)
        app.dependency_overrides[get_db] = lambda: self.db
        self.addCleanup(app.dependency_overrides.clear)
        self.batch = workspace(self.db, "test-" + uuid4().hex)
        self.prefix = f"{API}/batches/{self.batch.id}"
        self.admin_id, self.admin = self.member("manager", True)

    def client(self):
        client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 4100),
                            headers={"X-TexAgent": "1", "Origin": "http://localhost"})
        self.addCleanup(client.close)
        return client

    def login(self, username, password=PASSWORD):
        client = self.client()
        result = client.post(API + "/auth/login", json={"username": username, "password": password})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("HttpOnly", result.headers["set-cookie"])
        self.assertIn("SameSite=lax", result.headers["set-cookie"])
        self.assertNotIn("password", result.text)
        client.headers["X-CSRF-Token"] = result.json()["csrf_token"]
        return client

    def member(self, role, system_access=False):
        account, user = add_account(self.db, self.batch.id, NewAccount(
            username=uuid4().hex, display_name="测试人员", role=role,
            system_access=system_access, password=PASSWORD,
        ))
        self.db.commit()
        return user.id, self.login(account.username)

    def test_restart_demo_is_shared_and_isolated(self):
        agent_id, agent = self.member("agent")
        path = API + "/demo-batches/restart"
        body = {"source_id": str(self.batch.id), "action_id": str(uuid4())}
        self.assertEqual(agent.post(path, json=body).status_code, 403)
        self.assertEqual(agent.get(API + "/demo-batches/history").status_code, 403)
        self.batch.configuration = {**self.batch.configuration, "clock_now": "2027-01-01T00:00:00+08:00"}
        self.db.commit()
        result = self.admin.post(path, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        fresh = result.json()["batch_id"]
        self.assertNotEqual(fresh, str(self.batch.id))
        self.assertTrue(self.admin.post(path, json=body).json()["duplicate"])
        self.assertEqual(self.admin.post(path, json={**body, "action_id": str(uuid4())}).status_code, 409)
        self.assertEqual(agent.get(self.prefix + "/tickets").status_code, 403)
        self.assertEqual(agent.get(API + "/me").json()["user_id"], agent_id)
        current = agent.get(API + "/demo-batches/current").json()
        self.assertEqual(current["batch_id"], fresh)
        self.assertEqual(current["clock_now"], current["initial_time"])
        self.assertEqual(self.admin.get(API + "/me").json()["batch_id"], fresh)
        self.assertEqual(self.admin.get(API + "/demo-batches/history").json()["items"][0]["batch_id"], str(self.batch.id))
        self.assertEqual(len(self.admin.get(API + "/users").json()["items"]), 2)

    def test_freeze_demo_is_management_only_and_audited(self):
        _, agent = self.member("agent")
        path = f"{API}/demo-batches/{self.batch.id}/freeze"
        key = str(uuid4())
        self.assertEqual(agent.post(path, headers={"Idempotency-Key": key}).status_code, 403)
        result = self.admin.post(path, headers={"Idempotency-Key": key})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["status"], "frozen")
        self.assertFalse(result.json()["duplicate"])
        self.db.refresh(self.batch)
        self.assertEqual(self.batch.status, "frozen")
        self.assertEqual(self.db.scalar(select(AuditLog.action_type).where(
            AuditLog.batch_id == self.batch.id, AuditLog.action_type == "demo_frozen")), "demo_frozen")
        self.assertEqual(self.admin.get(API + "/me").status_code, 401)

    def test_session_lifecycle_and_csrf(self):
        anon = self.client()
        self.assertEqual(anon.get(API + "/health/live").status_code, 200)
        self.assertEqual(anon.get(API + "/me").status_code, 401)
        self.assertEqual(anon.get(self.prefix + "/tickets").status_code, 401)
        me = self.admin.get(API + "/me").json()
        self.assertTrue(me["system_access"])
        self.assertEqual(me["user_id"], self.admin_id)
        self.assertEqual(self.admin.post(API + "/auth/logout", headers={"X-CSRF-Token": ""}).status_code, 403)
        self.assertEqual(self.admin.post(API + "/auth/logout", headers={"Origin": "https://example.org"}).status_code, 403)
        session = self.db.get(LoginSession, digest(self.admin.cookies[COOKIE]))
        self.assertEqual(self.admin.post(API + "/auth/logout", headers={
            "Origin": "http://localhost:4173",
        }).status_code, 403)
        second = self.login(me["username"])
        self.assertEqual(self.admin.post(API + "/auth/logout").status_code, 200)
        self.assertEqual(second.get(API + "/me").status_code, 200)
        self.db.refresh(session)
        self.assertIsNotNone(session.revoked_at)
        self.assertEqual(self.admin.get(API + "/me").status_code, 401)
        client = self.login(me["username"])
        self.db.get(LoginSession, digest(client.cookies[COOKIE])).expires_at = now() - timedelta(minutes=1)
        self.db.commit()
        self.assertEqual(client.get(API + "/me").status_code, 401)

    def test_password_change_revokes_every_session(self):
        username = self.admin.get(API + "/me").json()["username"]
        second = self.login(username)
        account = self.db.scalar(select(Account).where(Account.username == username))
        self.assertTrue(account.password_hash.startswith("$argon2id$"))
        self.assertEqual(self.admin.post(API + "/auth/password", json={
            "current_password": PASSWORD, "new_password": PASSWORD + "New",
        }).status_code, 200)
        self.assertEqual(second.get(API + "/me").status_code, 401)
        self.assertEqual(second.post(API + "/auth/login", json={
            "username": username, "password": PASSWORD,
        }).status_code, 401)
        self.login(username, PASSWORD + "New")

    def test_create_change_disable_and_audit(self):
        body = {"username": uuid4().hex, "password": PASSWORD, "display_name": "运营", "role": "manager"}
        created = self.admin.post(API + "/users", json=body)
        self.assertEqual(created.status_code, 201, created.text)
        self.assertNotIn("password", created.text)
        target = API + "/users/" + created.json()["account_id"]
        client = self.login(body["username"])
        self.assertEqual(client.get(API + "/users").status_code, 403)
        self.assertEqual(self.admin.patch(target, json={"role": "agent", "system_access": True}).status_code, 422)
        self.assertEqual(self.admin.patch(target, json={"role": "agent"}).status_code, 200)
        self.assertEqual(client.get(API + "/me").status_code, 401)
        changed = self.login(body["username"])
        self.assertEqual(changed.get(API + "/me").json()["role"], "agent")
        self.assertEqual(self.admin.patch(target, json={"role": "agent", "active": False}).status_code, 200)
        self.assertEqual(changed.get(API + "/me").status_code, 401)
        self.assertEqual(client.post(API + "/auth/login", json={
            "username": body["username"], "password": PASSWORD,
        }).status_code, 401)
        logs = self.admin.get(self.prefix + "/audit-logs").json()["items"]
        self.assertEqual(logs[0]["actor_id"], self.admin_id)
        updates = [row["details"] for row in logs if row["action_type"] == "account_updated"]
        self.assertEqual(len(updates), 2)
        self.assertTrue(any(change["before"]["active"] and not change["after"]["active"] for change in updates))
        self.assertNotIn(PASSWORD, str(logs))
        self.assertNotIn("password_hash", self.admin.get(API + "/users").text)

    def test_queue_owner_order_scope_and_financial_fields(self):
        owner_id, first = self.member("agent")
        _, second = self.member("agent")
        path = self.prefix + "/conversations/V01"
        data = {"action_id": str(uuid4()), "reason": "review", "expected_version": 1}
        self.assertEqual(self.admin.post(path + "/takeover", json=data).status_code, 403)
        self.assertEqual(first.post(path + "/takeover", json=data).json()["assignee_id"], owner_id)
        for suffix in ("", "/messages", "/context"):
            self.assertEqual(second.get(path + suffix).status_code, 404)
        self.assertEqual(second.get(self.prefix + "/conversations").json()["total"], 2)
        self.assertEqual(self.admin.get(path).status_code, 200)
        self.assertEqual(first.get(f"{API}/batches/{uuid4()}/tickets").status_code, 403)
        self.assertEqual(first.get(self.prefix + "/audit-logs").status_code, 403)
        self.assertNotIn("estimated_cost_cny", first.get(self.prefix + "/analytics/overview").text)
        self.assertIn("estimated_cost_cny", self.admin.get(self.prefix + "/analytics/overview").text)
        other = self.db.scalar(select(CustomerOrder).where(
            CustomerOrder.batch_id == self.batch.id, CustomerOrder.customer_id != "C01"))
        self.assertEqual(first.post(path + "/tickets:confirm", json={
            "action_id": str(uuid4()), "order_id": other.id,
        }).status_code, 404)
        self.assertEqual(self.db.scalar(select(AuditLog.actor_id).where(
            AuditLog.batch_id == self.batch.id, AuditLog.action_type == "takeover")), owner_id)

    def test_assigned_ticket_only_and_manager_read_only(self):
        _, agent = self.member("agent")
        quality_id, quality = self.member("quality")
        _, other = self.member("quality")
        created = agent.post(self.prefix + "/conversations/V03/tickets:confirm", json={
            "action_id": str(uuid4()), "confirm": True,
            "title": "19-4024 色差复核", "description": "核对客户确认样和留样。",
            "customer_text": "客户原始反馈：样布偏紫。",
        })
        self.assertEqual(created.status_code, 201, created.text)
        ticket = agent.get(self.prefix + "/tickets").json()["items"][0]
        self.assertEqual(ticket["title"], "19-4024 色差复核")
        self.assertEqual(ticket["description"], "核对客户确认样和留样。")
        self.assertEqual(ticket["customer_text"], "客户原始反馈：样布偏紫。")
        tickets = self.prefix + "/tickets"
        path = tickets + "/" + created.json()["ticket_id"]
        self.assertEqual(agent.post(path + ":assign", json={
            "action_id": str(uuid4()), "assignee_id": quality_id, "role": "sales", "expected_version": 1,
        }).status_code, 422)
        assigned = agent.post(path + ":assign", json={
            "action_id": str(uuid4()), "assignee_id": quality_id, "role": "quality", "expected_version": 1,
        })
        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertEqual(quality.get(tickets).json()["total"], 1)
        self.assertEqual(other.get(tickets).json()["total"], 0)
        self.assertEqual(quality.get(self.prefix + "/conversations").status_code, 403)
        self.assertEqual(quality.get(self.prefix + "/analytics/overview").status_code, 403)
        docs = quality.get(self.prefix + "/knowledge/documents").json()["items"]
        self.assertTrue(all(doc["visibility"] == "public" for doc in docs))
        self.assertEqual(quality.post(self.prefix + "/knowledge/search", json={
            "query": "质量", "scope": "internal", "message_id": "M01",
        }).status_code, 403)
        action = {"action": "accept", "action_id": str(uuid4()), "expected_version": assigned.json()["row_version"]}
        self.assertEqual(other.post(path + ":transition", json=action).status_code, 404)
        self.assertEqual(self.admin.post(path + ":transition", json=action).status_code, 403)
        self.assertEqual(quality.post(path + ":transition", json=action).status_code, 200)

    def test_sla_once(self):
        from datetime import datetime
        _, agent = self.member("agent")
        path = self.prefix + "/workspace"
        data = {"action_id": "advance", "expected_version": 1, "advance_minutes": 2}
        self.assertEqual(agent.post(path, json=data).status_code, 403)
        start = datetime.fromisoformat(self.admin.post(path, json=data).json()["clock_now"])
        ticket = agent.post(self.prefix + "/conversations/V03/tickets:confirm", json={
            "action_id": "high", "confirm": True, "priority": "high"}).json()
        due = datetime.fromisoformat(ticket["sla_due_at"])
        self.assertEqual(due - start, timedelta(hours=4))
        for version, minutes in [(2, 210), (3, 30)]:
            change = dict(data, action_id=str(version), expected_version=version, advance_minutes=minutes, high_hours=8)
            self.assertEqual(self.admin.post(path, json=change).status_code, 200)
            self.assertTrue(self.admin.post(path, json=change).json()["duplicate"])
            self.assertEqual(len(agent.get(self.prefix + "/notifications").json()["items"]), version-1)
        detail = agent.get(self.prefix + "/tickets/" + ticket["ticket_id"]).json()
        self.assertEqual(detail["status"], "pending")
        self.assertEqual(datetime.fromisoformat(detail["sla_due_at"]), due)
        self.assertEqual([e["event_type"] for e in detail["events"]], ["created", "sla_warning", "sla_due"])
        new = agent.post(self.prefix + "/conversations/V03/tickets:confirm", json={
            "action_id": "second", "confirm": True, "priority": "high"}).json()
        self.assertEqual(datetime.fromisoformat(new["sla_due_at"]) - due, timedelta(hours=8))

    def test_notifications_are_personal_idempotent_and_preserve_ticket(self):
        _, agent = self.member("agent")
        _, other = self.member("agent")
        quality_id, quality = self.member("quality")
        _, other_quality = self.member("quality")
        created = agent.post(self.prefix + "/conversations/V03/tickets:confirm", json={
            "action_id": "notification-ticket", "confirm": True, "priority": "high"})
        self.assertEqual(created.status_code, 201, created.text)
        ticket_path = self.prefix + "/tickets/" + created.json()["ticket_id"]
        assigned = agent.post(ticket_path + ":assign", json={
            "action_id": "notification-assign", "assignee_id": quality_id,
            "role": "quality", "expected_version": 1})
        self.assertEqual(assigned.status_code, 200, assigned.text)
        advanced = self.admin.post(self.prefix + "/workspace", json={
            "action_id": "notification-clock", "expected_version": 1, "advance_minutes": 240})
        self.assertEqual(advanced.status_code, 200, advanced.text)
        path = self.prefix + "/notifications"
        listing = agent.get(path)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json()["unread_count"], 2)
        self.assertTrue(all(not item["acknowledged"] for item in listing.json()["items"]))
        self.assertEqual(other.get(path).json()["items"], [])
        self.assertEqual(quality.get(path).json()["unread_count"], 2)
        self.assertEqual(other_quality.get(path).json()["unread_count"], 0)
        before = agent.get(ticket_path).json()
        notice_id = listing.json()["items"][0]["id"]
        ack = path + "/" + notice_id + ":ack"
        body = {"action_id": "notification-ack"}
        self.assertEqual(self.client().post(ack, json=body).status_code, 401)
        self.assertEqual(agent.post(ack, json=body, headers={"X-CSRF-Token": ""}).status_code, 403)
        self.assertEqual(other.post(ack, json=body).status_code, 404)
        self.assertEqual(other_quality.post(ack, json=body).status_code, 404)
        self.assertEqual(agent.post(f"{API}/batches/{uuid4()}/notifications/{notice_id}:ack", json=body).status_code, 403)
        result = agent.post(ack, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(result.json()["duplicate"])
        self.assertTrue(agent.post(ack, json=body).json()["duplicate"])
        self.assertTrue(agent.post(ack, json={"action_id": "another-ack"}).json()["duplicate"])
        after = agent.get(path).json()
        self.assertEqual(after["unread_count"], 1)
        self.assertFalse(after["items"][0]["acknowledged"])
        self.assertTrue(after["items"][1]["acknowledged"])
        self.assertEqual(self.admin.get(path).json()["unread_count"], 2)
        self.assertEqual(quality.get(path).json()["unread_count"], 2)
        self.assertFalse(quality.post(ack, json=body).json()["duplicate"])
        self.assertEqual(quality.get(path).json()["unread_count"], 1)
        second_id = after["items"][0]["id"]
        self.assertEqual(agent.post(path + "/" + second_id + ":ack", json=body).status_code, 409)
        self.assertEqual(agent.get(ticket_path).json(), before)
        logs = self.db.scalars(select(AuditLog).where(
            AuditLog.batch_id == self.batch.id, AuditLog.action_type == "notification_acknowledged",
            AuditLog.resource_id == notice_id)).all()
        self.assertEqual(len(logs), 2)

    def test_trace_list_is_paginated_filtered_and_scoped(self):
        _, agent = self.member("agent")
        _, other = self.member("agent")
        payload = {
            "channel": "web", "channel_account": "WEB-DEMO", "external_contact_id": "trace-list-contact",
            "source_message_id": "trace-list-message", "received_at": self.batch.clock_now.isoformat(),
            "content": "JX-220 的成分和克重是多少？", "attachments": [],
        }
        ingested = agent.post(self.prefix + "/messages:ingest", json=payload)
        self.assertEqual(ingested.status_code, 201, ingested.text)
        trace_id = ingested.json()["ai_run"]["trace_id"]
        listed = agent.get(self.prefix + "/traces?page=1&page_size=1")
        self.assertEqual(listed.status_code, 200, listed.text)
        data = listed.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["trace_id"], trace_id)
        self.assertGreater(len(data["items"][0]["events"]), 0)
        state = ingested.json()["ai_run"]["state"]
        self.assertEqual(agent.get(self.prefix + f"/traces?status={state}").json()["total"], 1)
        other_state = "waiting_review" if state == "succeeded" else "succeeded"
        self.assertEqual(agent.get(self.prefix + f"/traces?status={other_state}").json()["total"], 0)
        self.assertEqual(agent.get(self.prefix + "/traces?conversation_id=missing").json()["total"], 0)
        self.assertEqual(agent.get(self.prefix + "/traces?status=bogus").status_code, 422)
        self.assertEqual(other.get(self.prefix + "/traces").json()["total"], 1)
        self.assertEqual(agent.get(f"{API}/batches/{uuid4()}/traces").status_code, 403)

    def test_cost_summary_is_management_only_and_explicit_about_reconciliation(self):
        _, agent = self.member("agent")
        denied = agent.get(self.prefix + "/costs")
        self.assertEqual(denied.status_code, 403)
        result = self.admin.get(self.prefix + "/costs")
        self.assertEqual(result.status_code, 200, result.text)
        payload = result.json()
        self.assertEqual(payload["mode"], "mock")
        self.assertEqual(payload["currency"], "CNY")
        self.assertEqual(payload["estimated_cny"], 0)
        self.assertEqual(payload["billed_cny"], None)
        self.assertEqual(payload["pending_reconciliation_cny"], 0)
        self.assertIn(payload["rolling_budget_status"], {"configured", "unconfigured", "unavailable"})
        self.assertIn("rolling_budget_used_cny", payload)
        self.assertIn("rolling_budget_remaining_cny", payload)

    def test_candidate_requires_redaction_and_review(self):
        from app.db.models import Ticket
        _, agent = self.member("agent")
        res = agent.post(self.prefix + "/conversations/V03/tickets:confirm", json={"action_id":"candidate", "confirm":True})
        ticket = self.db.get(Ticket, (self.batch.id, res.json()["ticket_id"]))
        path = self.prefix + "/tickets/" + ticket.id + ":knowledge-candidate"
        body = {"action_id":"candidate", "solution":"统一光源复查留样", "redacted":True}
        self.assertEqual(agent.post(path,json=body).status_code,409)
        ticket.status="resolved"
        self.db.commit()
        self.assertEqual(agent.post(path,json=dict(body,action_id="bad",solution="请联系13812345678")).status_code,422)
        result = agent.post(path,json=dict(body,action_id="valid"))
        self.assertEqual(result.status_code,201,result.text)
        self.assertTrue(agent.post(path,json=dict(body,action_id="valid")).json()["duplicate"])
        base=self.prefix+"/knowledge/documents/"+result.json()["document_id"]+"/versions"
        self.assertEqual(agent.get(base).json()["items"],[])
        self.assertEqual(self.admin.post(base+"/1:publish?visibility=public").status_code,409)
        self.assertEqual(self.admin.post(base+"/1:publish").status_code,200)
        self.assertEqual(agent.get(base).json()["items"][0]["body"],body["solution"])
        self.assertEqual(agent.get(self.prefix+"/conversations/V03/context").status_code,200)

    def test_demo_local_only_and_separate_batch(self):
        client = self.client()
        result = client.post(API + "/auth/demo", json={"role": "sales"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotEqual(result.json()["batch_id"], str(self.batch.id))
        self.assertEqual(client.get(self.prefix + "/tickets").status_code, 403)
        with patch("app.core.security.get_settings", return_value=Settings(_env_file=None, app_env="production")):
            self.assertFalse(client.get(API + "/auth/options").json()["demo_enabled"])
            self.assertEqual(client.get(API + "/me").status_code, 401)
            self.assertEqual(client.post(API + "/auth/demo", json={"role": "sales"}).status_code, 403)

    def test_import_preview_review_search_and_promotion(self):
        from app.services.knowledge_search import search

        base = self.prefix + "/knowledge"
        _, agent = self.member("agent")
        data = {"action_id": str(uuid4())}
        original = ("# 规格\n" + "普通工序。" * 110 + "\n## 验收\n紫色样片复验标准。").encode()
        upload = {"file": ("样例.md", original, "text/markdown")}
        self.assertEqual(agent.post(base + "/imports", files=upload, data=data).status_code, 403)
        response = self.admin.post(base + "/imports", files=upload, data=data)
        self.assertEqual(response.status_code, 201, response.text)
        preview = response.json()
        repeated = self.admin.post(base + "/imports", files=upload, data=data)
        self.assertEqual(repeated.json()["import_id"], preview["import_id"])
        self.assertGreater(preview["chunk_count"], 2)
        self.assertNotIn("original", preview)
        path = base + "/imports/" + preview["import_id"]
        self.assertEqual(agent.get(path).status_code, 403)
        self.assertEqual(self.admin.get(path).json()["preview_hash"], preview["preview_hash"])
        updated = self.admin.post(path + ":preview", json={
            "preview_hash": preview["preview_hash"], "options": {"product_id": "JX-220"},
        })
        self.assertEqual(updated.status_code, 200, updated.text)
        payload = {"preview_hash": preview["preview_hash"], "groups": [{"group_id": "1"}]}
        self.assertEqual(self.admin.post(path + ":confirm", json=payload).status_code, 409)
        payload["preview_hash"] = updated.json()["preview_hash"]
        saved = self.admin.post(path + ":confirm", json=payload)
        self.assertEqual(saved.status_code, 201, saved.text)
        draft = saved.json()["drafts"][0]
        duplicate = self.admin.post(path + ":confirm", json=payload)
        self.assertTrue(duplicate.json()["duplicate"])
        self.assertEqual(duplicate.json()["drafts"][0]["id"], draft["id"])
        settings = Settings(_env_file=None, embedding_mode="mock")

        def hits(scope):
            return [c for c in search(self.db, self.batch, "紫色样片复验", "JX-220", settings,
                                      scope=scope).hits if c.document.id == draft["id"]]

        self.assertFalse(hits("internal"))
        self.assertFalse(hits("public"))
        imported, = [row for row in self.admin.get(base + "/drafts").json()["items"]
                     if row["id"] == draft["id"]]
        self.assertTrue(imported["imported"])
        self.assertEqual(imported["visibility"], "internal")
        publish = base + "/documents/" + draft["id"] + "/versions/1:publish?visibility=public"
        self.assertEqual(agent.post(publish).status_code, 403)
        self.assertEqual(self.admin.post(publish).status_code, 200)
        self.assertFalse(hits("internal"))
        hit, = hits("public")
        chunks = updated.json()["groups"][0]["chunks"]
        ordinal, = [i for i, chunk in enumerate(chunks) if "紫色样片" in chunk["text"]]
        self.assertEqual(hit.chunk.ordinal, ordinal)
        self.assertEqual(hit.text, chunks[ordinal]["text"])
        self.assertIn("紫色样片", hit.text)
        self.assertNotIn("普通工序", hit.text)
        self.assertEqual(hit.ref, f"{draft['id']}@1#{ordinal}")
        self.assertEqual(hit.chunk.source_spans[-1]["locator"]["line"], 4)
        self.assertEqual(hit.metadata(1)["source_spans"][-1]["locator"]["line"], 4)
        response = agent.post(base + "/search", json={
            "message_id": "M01", "query": "紫色样片复验", "product_id": "JX-220",
            "top_k": 1, "scope": "public",
        })
        self.assertEqual(response.status_code, 200, response.text)
        result, = response.json()["items"]
        self.assertEqual(result["reference"], hit.ref)
        self.assertEqual(result["snippet"], hit.text)
        self.assertEqual(result["source_spans"], chunks[ordinal]["source_spans"])
        listed, = [row for row in self.admin.get(base + "/documents").json()["items"]
                   if row["document_id"] == draft["id"]]
        self.assertTrue(listed["imported"])
        self.assertEqual(listed["body"], updated.json()["groups"][0]["body"])
        self.assertFalse(any(c.document.id == draft["id"] for c in search(
            self.db, self.batch, "紫色样片复验", "JX-180", settings
        ).hits))

    def test_import_rollback_color_and_duplicate_file_review(self):
        from app.services.knowledge_search import search

        base = self.prefix + "/knowledge"
        content = "型号,色号,说明\nJX-220,003,特殊色样\nJX-180,003,其他色样".encode()
        file = {"file": ("产品.csv", content)}
        first = self.admin.post(base + "/imports", files=file, data={"action_id": str(uuid4())})
        self.assertEqual(first.status_code, 201, first.text)
        second = self.admin.post(base + "/imports", files=file, data={"action_id": str(uuid4())}).json()
        self.assertTrue(second["warnings"])
        path = base + "/imports/" + second["import_id"] + ":confirm"
        body = {"preview_hash": second["preview_hash"], "groups": [{"group_id": "1"}]}
        self.assertEqual(self.admin.post(path, json=body).status_code, 409)
        body["acknowledge_warnings"] = True
        result = self.admin.post(path, json=body)
        self.assertEqual(result.status_code, 201, result.text)
        draft, = result.json()["drafts"]
        publish = base + "/documents/" + draft["id"] + "/versions/1:publish"
        self.assertEqual(self.admin.post(publish).status_code, 200)
        listed, = [doc for doc in self.admin.get(base + "/documents").json()["items"]
                   if doc["document_id"] == draft["id"]]
        self.assertEqual(listed["color_code"], "003")
        for code, expected in [(None, 0), ("004", 0), ("003", 1)]:
            found = search(self.db, self.batch, "特殊色样", "JX-220", Settings(_env_file=None),
                           scope="internal", color_code=code)
            self.assertEqual(sum(c.document.id == draft["id"] for c in found.hits), expected)
        invalid = self.admin.post(base + "/imports", files={"file": ("abc.xls", b"x")},
                                  data={"action_id": str(uuid4())})
        self.assertEqual(invalid.status_code, 415)

    def test_public_import_hit_enters_review_and_trace_omits_chunk_text(self):
        _, agent = self.member("agent")
        base = self.prefix + "/knowledge"
        config = Settings(_env_file=None, ai_mode="mock", embedding_mode="mock", knowledge_top_k=1)
        self.enterContext(patch("app.services.agent_workflow.get_settings", return_value=config))
        self.enterContext(patch("app.api.demo.get_settings", return_value=config))
        source_text = "细纹面料克重 220 克/平方米，批次标识 KB-TRACE-PRIVATE-93"
        uploaded = self.admin.post(base + "/imports", files={
            "file": ("spec.csv", ("型号,规格\nJX-220," + source_text).encode()),
        }, data={"action_id": str(uuid4())})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        preview = uploaded.json()
        confirmed = self.admin.post(base + "/imports/" + preview["import_id"] + ":confirm", json={
            "preview_hash": preview["preview_hash"], "groups": [{"group_id": "1"}],
        })
        self.assertEqual(confirmed.status_code, 201, confirmed.text)
        draft, = confirmed.json()["drafts"]
        published = self.admin.post(base + f"/documents/{draft['id']}/versions/1:publish?visibility=public")
        self.assertEqual(published.status_code, 200, published.text)

        incoming = agent.post(self.prefix + "/messages:ingest", json={
            "channel": "web", "channel_account": "WEB-TRACE",
            "external_contact_id": "web-trace-review", "source_message_id": str(uuid4()),
            "received_at": self.batch.initial_time.isoformat(),
            "content": "JX-220 细纹面料克重是多少？", "attachments": [],
        })
        self.assertEqual(incoming.status_code, 201, incoming.text)
        run = incoming.json()["ai_run"]
        self.assertEqual(run["route"], "review")
        self.assertEqual(run["state"], "waiting_review")
        self.assertEqual(run["evidence_refs"], [draft["id"] + "@1#0"])

        trace = agent.get(self.prefix + "/traces/" + run["trace_id"])
        self.assertEqual(trace.status_code, 200, trace.text)
        nodes = {event["node"]: event for event in trace.json()["events"]}
        self.assertEqual(nodes["risk_check"]["output"]["reason_code"], "IMPORTED_KNOWLEDGE_REVIEW")
        self.assertNotIn("mock_send", nodes)
        result, = nodes["query"]["output"]["results"]
        self.assertEqual(result["reference"], run["evidence_refs"][0])
        self.assertEqual(result["source_spans"][0]["locator"]["record"], 2)
        self.assertNotIn("body", result)
        self.assertNotIn("KB-TRACE-PRIVATE-93", trace.text)

    def test_import_version_switch_preserves_scope_and_survives_index_failure(self):
        from app.db.models import KnowledgeVersion
        from app.services.knowledge_reranker import Ranking

        base = self.prefix + "/knowledge"
        config = Settings(_env_file=None, embedding_mode="local", reranker_mode="local")
        vector = [1.0] + [0.0] * 511

        def upload(rows):
            data = ("型号,色号,说明\n" + rows).encode()
            result = self.admin.post(base + "/imports", files={"file": ("试样.csv", data)},
                                     data={"action_id": str(uuid4())})
            self.assertEqual(result.status_code, 201, result.text)
            preview = result.json()
            return (base + "/imports/" + preview["import_id"] + ":confirm",
                    {"preview_hash": preview["preview_hash"], "groups": [{"group_id": "1"}]})

        path, body = upload("JX-220,007,旧样")
        doc, = self.admin.post(path, json=body).json()["drafts"]
        doc_id = doc["id"]
        versions = base + "/documents/" + doc_id + "/versions/"
        self.assertEqual(self.admin.post(versions + "1:publish").status_code, 200)
        path, body = upload("JX-220,008,异色\nJX-220,007,新样\nJX-220,007,复核报告")
        target, = body["groups"]
        target.update(document_id=doc_id, expected_version=1)
        self.assertEqual(self.admin.post(path, json=body).status_code, 409)
        target.update(group_id="2", expected_version=2)
        self.assertEqual(self.admin.post(path, json=body).status_code, 409)
        target["expected_version"] = 1
        saved = self.admin.post(path, json=body)
        self.assertEqual(saved.status_code, 201, saved.text)
        latest, = saved.json()["drafts"]
        self.assertEqual((latest["id"], latest["version"], latest["chunk_count"]), (doc_id, 2, 2))
        old = self.db.get(KnowledgeVersion, (self.batch.id, doc_id + "@1"))
        with patch("app.api.knowledge_management.get_settings", return_value=config), patch(
            "app.services.knowledge_index.encode_texts", return_value=None
        ):
            failure = self.admin.post(versions + "2:publish?visibility=public")
        self.assertEqual(failure.status_code, 409)
        self.assertEqual(failure.json()["error"]["code"], "INDEX_NOT_READY")
        self.db.refresh(old)
        self.assertEqual(old.status, "published")
        self.assertEqual(self.db.get(KnowledgeVersion, (self.batch.id, doc_id + "@2")).visibility, "internal")

        for version in self.db.scalars(select(KnowledgeVersion).where(
            KnowledgeVersion.batch_id == self.batch.id, KnowledgeVersion.status == "published",
        )):
            version.embedding = vector
            version.embedding_model = config.embedding_model
        self.db.commit()
        with patch("app.api.knowledge_management.get_settings", return_value=config), patch(
            "app.services.knowledge_index.encode_texts", return_value=[vector, vector]
        ):
            published = self.admin.post(versions + "2:publish?visibility=public")
        self.assertEqual(published.status_code, 200, published.text)
        self.db.refresh(old)
        self.assertEqual(old.status, "disabled")

        def score(_path, _text, candidates, _deadline):
            return Ranking({k: float("复核报告" in v) for k, v in candidates.items()}, "fixture")

        with patch("app.api.demo.get_settings", return_value=config), patch(
            "app.services.knowledge_search.encode_texts", return_value=[vector]
        ), patch("app.services.knowledge_reranker._predict", side_effect=score) as predict:
            response = self.admin.post(base + "/search", json={
                "message_id": "M01", "query": "新样", "product_id": "JX-220",
                "color_code": "007", "top_k": 1, "scope": "public",
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["rerank_status"], "applied")
        result, = response.json()["items"]
        self.assertEqual(result["chunk_id"], doc_id + "@2#1")
        self.assertEqual(result["source_spans"][0]["locator"]["record"], 4)
        self.assertNotIn("新样", result["snippet"])
        candidates = predict.call_args.args[2]
        self.assertIn(doc_id + "@2#0", candidates)
        self.assertNotIn(doc_id + "@1#0", candidates)

    def test_reviewed_spec_fields_are_limited_to_original_text(self):
        base = self.prefix + "/knowledge/documents"
        reply = self.admin.post(base, headers={"Idempotency-Key": "spec"}, json={
            "title": "克重说明", "body": "克重 210 克/平方米。", "product_id": "JX-220",
            "visibility": "public", "action_id": "spec"})
        path = base + "/" + reply.json()["document_id"] + "/versions/1:prepare"
        def approve(field):
            return self.admin.post(path, headers={"Idempotency-Key": field}, json={
                "expected_row_version": 1, "approved_fields": [field], "action_id": field})
        self.assertEqual(approve("width_cm").status_code, 422)
        self.assertEqual(approve("weight_gsm").status_code, 200)
        draft = next(d for d in self.admin.get(self.prefix + "/knowledge/drafts").json()["items"]
                     if d["id"] == reply.json()["document_id"])
        self.assertEqual(draft["facts"]["weight_gsm"]["value"], 210)
        self.assertNotIn("width_cm", draft["facts"])

    def test_manual_knowledge_review_replay_and_atomic_switch(self):
        _, agent = self.member("agent")
        base = self.prefix + "/knowledge/documents"
        data = {"title": "色卡说明", "body": "客服提供色卡。", "visibility": "public"}
        def write(url, fields, method="POST", key=None, client=None):
            k = key or uuid4().hex
            return (client or self.admin).request(method, url, headers={"Idempotency-Key": k},
                                                  json={"action_id": k, **fields})
        self.assertEqual(write(base, data, client=agent).status_code, 403)
        self.assertEqual(write(base, dict(data, body="   ")).status_code, 422)
        create = write(base, data, key="create")
        self.assertEqual(create.status_code, 201, create.text)
        doc = create.json()["document_id"]
        self.assertTrue(write(base, data, key="create").json()["duplicate"])
        self.assertEqual(write(base, dict(data, body="不同"), key="create").status_code, 409)
        path = base + "/" + doc + "/versions"
        draft = path + "/1"
        self.assertEqual(agent.get(path).json()["items"], [])
        self.assertEqual(self.admin.post(draft + ":publish").status_code, 409)
        prep = write(draft + ":prepare", {"expected_row_version": 1}).json()
        self.assertEqual(prep["index_state"], "ready")
        def publish(url, prepared, key):
            return write(url + ":publish", {"expected_row_version": prepared["row_version"],
                "expected_published_version": prepared["expected_published_version"],
                "reason": "已核对", "prepared_hash": prepared["prepared_hash"]}, key=key)
        edited = write(draft, dict(data, expected_row_version=2, body="已修改的色卡说明"), "PATCH")
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(publish(draft, prep, "stale").status_code, 409)
        prep = write(draft + ":prepare", {"expected_row_version": 3}).json()
        first = publish(draft, prep, "first")
        self.assertEqual(first.status_code, 200, first.text)
        new = write(path, dict(data, base_version=1, expected_row_version=5))
        self.assertEqual(new.status_code, 201, new.text)
        self.assertEqual(agent.get(path).json()["items"][0]["body"], "已修改的色卡说明")
        prep = write(path + "/2:prepare", {"expected_row_version": 6}).json()
        self.assertEqual(publish(path + "/2", prep, "second").json()["disabled_version"], 1)
        self.assertTrue(publish(path + "/2", prep, "second").json()["duplicate"])
        self.assertEqual([v["version"] for v in agent.get(path).json()["items"]], [2])
        off = write(path + "/2:disable", {"expected_row_version": 8, "reason": "需要补充"})
        self.assertEqual(off.status_code, 200, off.text)
        self.assertEqual(agent.get(path).json()["items"], [])

    def test_knowledge_publication_requires_manager_and_is_audited(self):
        _, agent = self.member("agent")
        base = self.prefix + "/knowledge"
        self.assertEqual(agent.get(base + "/drafts").status_code, 403)
        drafts = self.admin.get(base + "/drafts").json()["items"]
        doc = drafts[0]
        path = f"{base}/documents/{doc['id']}/versions/{doc['version']}:publish"
        self.assertEqual(agent.post(path).status_code, 403)
        self.assertEqual(self.admin.post(path).status_code, 200)
        self.assertEqual(self.admin.post(path).status_code, 409)
        logs = self.admin.get(self.prefix + "/audit-logs?resource_type=knowledge").json()
        self.assertEqual(logs["items"][0]["action_type"], "knowledge_published")
        versions = self.admin.get(self.prefix + f"/knowledge/documents/{doc['id']}/versions")
        self.assertEqual(versions.status_code, 200, versions.text)
        self.assertEqual(versions.json()["items"][0]["status"], "published")
        disabled = self.admin.post(self.prefix + f"/knowledge/documents/{doc['id']}/versions/{doc['version']}:disable")
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json()["status"], "disabled")
        history = self.admin.get(self.prefix + f"/knowledge/documents/{doc['id']}/versions").json()["items"]
        self.assertEqual(history[0]["status"], "disabled")
        self.assertEqual(self.admin.post(self.prefix + f"/knowledge/documents/{doc['id']}/versions/{doc['version']}:disable").status_code, 409)

    def test_assignee_list_and_evaluation_membership(self):
        client = self.client()
        result = client.post(API + "/auth/demo", json={"role": "agent"}).json()
        client.headers["X-CSRF-Token"] = result["csrf_token"]
        prefix = API + "/batches/" + result["batch_id"]
        targets = client.get(prefix + "/assignees").json()["items"]
        self.assertEqual({row["role"] for row in targets}, {"quality", "sales", "planner"})
        response = client.post(API + "/demo-batches", headers={"Idempotency-Key": str(uuid4())},
                               json={"template_id": "TEXTILE-DEMO-01", "mode": "mock", "purpose": "evaluation"})
        self.assertEqual(response.status_code, 201, response.text)
        new_prefix = API + "/batches/" + response.json()["batch_id"]
        self.assertEqual(client.get(new_prefix + "/conversations").json()["total"], 0)
        self.assertEqual(client.get(API + "/demo-batches/current").json()["batch_id"], result["batch_id"])
        self.assertEqual(self.admin.get(new_prefix + "/conversations").status_code, 403)
