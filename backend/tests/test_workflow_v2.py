import os
import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.semantic_v2 import Proposal, grounded
from app.api.demo import ingest_message
from app.api.human import send_reply, update_workspace
from app.core.config import get_settings
from app.db.models import (
    Account,
    AiRun,
    Conversation,
    InventorySnapshot,
    KnowledgeVersion,
    Message,
    User,
)
from app.db.session import engine
from app.dependencies.auth import Actor
from app.schemas import (
    ActionConfirmRequest,
    CreateBatchRequest,
    IngestMessageRequest,
    WorkspaceChange,
)
from app.services.agent_workflow import build_workflow
from app.services.deepseek import ModelCall
from app.services.demo_batches import create_batch
from app.services.eval_center import SAMPLE, parse_dataset, replay
from app.services.eval_scoring import evaluate_scores


def action():
    return str(uuid4())


class GroundingTests(unittest.TestCase):
    def test_measurement_spacing_preserves_values_and_evidence(self):
        from app.agent.execution_v2 import verified_reply
        from app.services.deepseek import ReplyPrediction
        draft = "当前可用库存为 860 米。JX-220 的克重为220 克/平方米。"
        def accepts(body, refs=("a", "b")):
            return verified_reply(ReplyPrediction(body=body, evidence_refs=list(refs)), draft, ["a", "b"])
        self.assertTrue(accepts("您好，当前可用库存为860米。JX-220 的克重为 220 克/平方米。"))
        self.assertFalse(accepts(draft, ["a"]))
        self.assertFalse(accepts(draft, ["a", "b", "c"]))
        for old, new in [("860", "8 60"), ("860", "861"), ("米。", "厘米。"),
                         ("JX-220", "JX- 220"), ("为220", "为\n220"), ("库存", "预留库存")]:
            self.assertFalse(accepts(draft.replace(old, new)))

    def test_position_scope_and_confidence(self):
        clause = "仓库里还趴着多少布"
        goal = dict(
            quote=clause,
            start=0,
            end=len(clause),
            topic="stock.available",
            subject="p1",
            relation="independent",
            polarity="positive",
        )
        text = "JX-220 19-4024 " + clause + "？"
        for changes in (
            dict(start=1),
            dict(end=4),
            dict(quote="多少布"),
            dict(polarity="negative"),
            dict(relation="conditional"),
        ):
            self.assertIsNone(
                grounded(
                    text, Proposal(goals=[{**goal, **changes}], confidence=1, unresolved=[]), 0.8
                )
            )
        self.assertIsNone(
            grounded(text, Proposal(goals=[goal], confidence=0.5, unresolved=[]), 0.8)
        )


@unittest.skipUnless(os.getenv("RUN_DB_TESTS") == "1", "requires PostgreSQL")
class WorkflowTests(unittest.TestCase):
    def setUp(self):
        conn = engine.connect()
        self.addCleanup(conn.close)
        conn.begin()
        self.db = Session(
            conn, join_transaction_mode="create_savepoint", expire_on_commit=False, autoflush=False
        )
        self.addCleanup(self.db.close)
        self.db.info.update(offline_evaluation=True)
        self.batch, _ = create_batch(
            self.db,
            CreateBatchRequest(template_id="TEXTILE-DEMO-01", mode="mock", purpose="evaluation"),
            action(),
        )
        self.actor = Actor(
            Account(id=uuid4()), self.db.get(User, (self.batch.id, "CS-01")), self.batch, None
        )
        self.conv = None

    def ask(self, text):
        result = ingest_message(
            self.batch.id,
            IngestMessageRequest(
                channel="web",
                channel_account="WEB-DEMO",
                external_contact_id="web-C01",
                source_message_id=action(),
                received_at=self.batch.clock_now,
                content=text,
                conversation_id=self.conv.id if self.conv else None,
            ),
            Response(),
            self.actor,
            self.db,
        )
        self.conv = self.db.get(Conversation, (self.batch.id, result["conversation_id"]))
        return (
            self.db.get(AiRun, (self.batch.id, result["ai_run"]["run_id"]))
            if result["ai_run"]
            else None
        )

    def confirm(self, run, body=None):
        return send_reply(
            self.batch.id,
            run.id,
            ActionConfirmRequest(
                action_id=action(),
                confirm=True,
                expected_draft_version=run.reply_draft_version,
                conversation_version=self.conv.current_message_version,
                body=body,
            ),
            self.actor,
            self.db,
        )

    def test_live_plan_facts_reach_compose_without_raw_rows(self):
        from app.services.deepseek import ReplyPrediction
        case = parse_dataset(SAMPLE.with_name("eval-agent-v2.jsonl").read_text(encoding="utf8"))[1]
        settings = get_settings().model_copy(update=dict(
            ai_mode="live", deepseek_message_budget_cny=Decimal("0.05"),
            embedding_mode="mock", retrieval_mode="keyword", reranker_mode="off",
        ))
        self.db.info.update(experiment_settings=settings, eval_prepaid=True)

        def respond(stage, system, data, schema, **kwargs):
            self.assertEqual(stage, "compose")
            self.assertEqual({e["kind"] for e in data["evidence"]}, {"stock", "knowledge"})
            for item in data["evidence"]:
                self.assertTrue(item["body"])
                self.assertEqual(set(item), {"kind", "status", "product_id", "reference", "body"})
            prediction = ReplyPrediction(body=data["customer_message"].split("事实。")[-1],
                                         evidence_refs=data["allowed_evidence_refs"])
            return ModelCall(stage, "offline", status="succeeded", attempted=True,
                             estimated_cost=Decimal(0), value=prediction)

        with patch("app.services.deepseek.DeepSeekClient.request_stage", side_effect=respond) as call:
            result = replay(self.db, case, {"workflow_version": "v2"})
        call.assert_called_once()
        self.assertTrue(result["passed"], result["failures"])
        self.assertTrue(result["turns"][0]["model_draft"]["sources"])

    def test_all_contracts(self):
        cases = parse_dataset(SAMPLE.with_name("eval-agent-v2.jsonl").read_text(encoding="utf8"))
        self.assertEqual(len(cases), 20)
        for case in cases:
            with self.subTest(case=case["id"]):
                r = replay(self.db, case, {"workflow_version": "v2"})
                evaluate_scores(r, case)
                self.assertTrue(r["passed"], r["failures"])
                last = r["turns"][-1]
                self.assertFalse(any(t["outbound"] for t in r["turns"]))
                if len(r["turns"]) == 2:
                    self.assertEqual(r["turns"][0]["simulated_review"], "sent")
                if case["id"] == "V2-10":
                    self.assertEqual(len(last["adopted"]), 2)
                if case["id"] == "V2-17":
                    self.assertEqual(len(last["rankings_by_step"]), 2)

    def test_no_unconfirmed_inheritance(self):
        self.ask("JX-220 如果库存达到800米再查克重")
        self.assertFalse(self.conv.conversation_context)
        self.assertIsNone(self.ask("19-4024"))

    def test_edited_prompt(self):
        run = self.ask("JX-220 如果库存达到800米再查克重")
        self.confirm(run, "请确认您的问题。")
        self.assertFalse(self.conv.conversation_context)

    def test_retired_controls_rejected(self):
        from pydantic import ValidationError
        from app.services.eval_experiments import Experiment
        for field in ("workflow_version", "shadow_v2", "planning_enabled"):
            with self.assertRaises(ValidationError):
                WorkspaceChange(action_id=action(), expected_version=1, **{field: "v1" if field == "workflow_version" else True})
        for old in (dict(workflow_version="v1"), dict(planning=True)):
            with self.assertRaises(ValidationError):
                Experiment(**old)

    def test_legacy_workspace_cannot_bypass_condition(self):
        self.batch.configuration = {**self.batch.configuration, "workspace": {
            **self.batch.policy, "workflow_version": "v1", "shadow_v2": True,
            "planning_enabled": True, "freeze_conditions": True}}
        self.db.flush()
        self.assertEqual(self.batch.policy["workflow_version"], "v2")
        self.assertNotIn("shadow_v2", self.batch.policy)
        self.db.info["evaluation_calls"] = []
        run = self.ask("JX-220 19-4024 库存超过860米再查洗后尺寸复核需要记录什么")
        self.assertEqual(run.route, "review")
        self.assertEqual([c["tool"] for c in self.db.info["evaluation_calls"]], ["stock"])
        self.assertIn("未满足", run.reply_draft)

    def test_condition_changed(self):
        run = self.ask("JX-220 19-4024 库存超过800米查克重，否则查门幅")
        snapshot = self.db.scalar(
            select(InventorySnapshot)
            .where(
                InventorySnapshot.batch_id == self.batch.id,
                InventorySnapshot.product_id == "JX-220",
                InventorySnapshot.color_code == "19-4024",
            )
            .order_by(InventorySnapshot.updated_at.desc())
        )
        snapshot.available_quantity = 800
        self.db.flush()
        with self.assertRaises(HTTPException) as exc:
            self.confirm(run)
        self.assertEqual(exc.exception.detail["code"], "STOCK_STALE")

    def test_multi_product_confirmation(self):
        run = self.ask("比较 JX-220 和 JX-145 的克重")
        self.assertEqual(self.confirm(run)["outbound_status"], "sent")

    def test_second_reference_revoked(self):
        run = self.ask("比较 JX-220 和 JX-145 的克重")
        subjects = run.model_metadata["v2"]["subjects"]
        ref = next(k for k, v in subjects.items() if v["product_id"] == "JX-145")
        self.db.get(KnowledgeVersion, (self.batch.id, ref.split("#")[0])).status = "disabled"
        self.db.flush()
        with self.assertRaises(HTTPException) as exc:
            self.confirm(run)
        self.assertEqual(exc.exception.detail["code"], "EVIDENCE_STALE")

    def test_color_records_without_stock_claim(self):
        run = self.ask("JX-220 有哪些色号。")
        self.assertEqual((run.intent, run.route, run.required_queries), ("stock", "review", ["stock"]))
        self.assertEqual(run.model_metadata["color_mode"], "recorded")
        self.assertIn("19-4024", run.reply_draft)
        self.assertIn("库存记录", run.reply_draft)
        self.assertNotIn("860", run.reply_draft)
        self.confirm(run)

    def test_color_availability_rechecked(self):
        run = self.ask("JX-220 哪些颜色有现货？")
        self.assertIn("19-4024", run.reply_draft)
        self.assertNotIn("860", run.reply_draft)
        row = self.db.scalar(select(InventorySnapshot).filter_by(
            batch_id=self.batch.id, product_id="JX-220", color_code="19-4024"
        ).order_by(InventorySnapshot.updated_at.desc()))
        row.available_quantity = 0
        self.db.flush()
        with self.assertRaises(HTTPException) as error:
            self.confirm(run)
        self.assertEqual(error.exception.detail["code"], "STOCK_STALE")

    def test_color_latest_only(self):
        from datetime import timedelta
        from app.agent.tools.stock import query_colors
        for code, age, quantity in [
            ("98-0001", 2, 100), ("98-0001", 1, 0), ("98-0002", 120, 99)
        ]:
            self.db.add(InventorySnapshot(batch_id=self.batch.id, product_id="JX-220",
                color_code=code, updated_at=self.batch.clock_now - timedelta(minutes=age),
                available_quantity=quantity))
        self.db.flush()
        current = query_colors(self.db, self.batch, "JX-220", "available")
        self.assertNotIn("98-0001", current["quantities"])
        self.assertNotIn("98-0002", current["quantities"])
        run = self.ask("JX-220 每个颜色分别有多少米？")
        self.assertIn("98-0001 可用 0", run.reply_draft)
        self.assertNotIn("98-0002 可用", run.reply_draft)
        self.assertIn("98-0002", run.reply_draft)
        self.assertIn("860", run.reply_draft)

    def test_color_request_scope(self):
        from app.agent.entities import color_list_mode
        for text in ("不要查JX-220有哪些色号", "JX-220和JX-145有哪些色号",
                     "JX-220 19-4024 库存", "JX-220有哪些色号，顺便查克重"):
            self.assertIsNone(color_list_mode(text))
        self.assertEqual(color_list_mode("请问纯棉精梳汗布有哪些颜色？"), "recorded")
        run = self.ask("JX-999 有哪些色号？")
        self.assertIn("暂未查到", run.reply_draft)
        self.assertFalse(run.evidence_refs)

    def test_low_risk_stock(self):
        self.assertEqual(self.ask("JX-220 19-4024 有多少库存？").route, "auto")

    def test_greeting(self):
        self.assertEqual(self.ask("你好").route, "auto")

    def test_live_adapter_mocked(self):
        clause = "仓库里还趴着多少布"
        goal = dict(
            quote=clause,
            start=0,
            end=len(clause),
            topic="stock.available",
            subject="p1",
            relation="independent",
            polarity="positive",
        )
        prediction = Proposal(goals=[goal], confidence=0.99, unresolved=[])
        call = ModelCall(
            "understand",
            "offline",
            status="succeeded",
            attempted=True,
            value=prediction,
            reserved_cost=Decimal("0.03"),
        )
        settings = get_settings().model_copy(
            update={"ai_mode": "live", "deepseek_enable_understanding": True}
        )
        graph = build_workflow(self.db, runtime=settings)
        state = dict(
            batch=self.batch,
            message=Message(content="JX-220 19-4024 " + clause),
            conversation=Conversation(owner_mode="ai"),
            live_budget_remaining=Decimal("0.1"),
            trace_events=[],
            evidence_refs=[],
        )
        with (
            patch(
                "app.services.deepseek.DeepSeekClient.request_stage", return_value=call
            ) as semantic,
            patch(
                "app.services.deepseek.compose", return_value=ModelCall("compose", "offline")
            ) as compose,
        ):
            result = graph.invoke(state)
            self.assertEqual(result["route"], "review")
            semantic.assert_called_once()
            self.assertNotIn("19-4024", str(semantic.call_args.args[2]))
            self.assertEqual(compose.call_args.kwargs["budget_remaining"], Decimal("0.07"))
            self.assertIn("860 米", result["reply_draft"])
            result = graph.invoke({**state, "live_budget_remaining": Decimal(0)})
            self.assertFalse(result["required_queries"])
            semantic.assert_called_once()

    def test_correction(self):
        run = self.ask("不是 JX-220，是 JX-145，只查克重")
        self.assertIn("145 克", run.reply_draft)
        self.assertNotIn("220 克", run.reply_draft)
        self.assertEqual(run.route, "review")

    def test_expired_epoch_does_not_resume(self):
        self.confirm(self.ask("JX-220 如果库存达到800米再查克重"))
        self.batch.configuration = {**self.batch.configuration, "workspace": {
            **self.batch.policy, "v2_epoch": 99}}
        self.db.flush()
        self.assertFalse(self.ask("19-4024").required_queries)

    def test_unknown_delivery_does_not_activate(self):
        update_workspace(
            self.batch.id,
            WorkspaceChange(
                action_id=action(),
                expected_version=self.batch.policy["version"],
                receipt_mode="unknown",
            ),
            self.actor,
            self.db,
        )
        receipt = self.confirm(self.ask("JX-220 如果库存达到800米再查克重"))
        self.assertEqual(receipt["outbound_status"], "unknown")
        self.assertFalse(self.conv.conversation_context)

    def test_multiple_fields_no_forbidden_width(self):
        run = self.ask("JX-220 19-4024 查询库存和成分、克重")
        self.assertIn("860 米", run.reply_draft)
        self.assertIn("纯棉", run.reply_draft)
        self.assertIn("220 克", run.reply_draft)
        self.assertNotIn("165 厘米", run.reply_draft)
        self.assertEqual(self.confirm(run)["outbound_status"], "sent")

    def test_multi_clause_semantic_review(self):
        clauses = ["仓库里还趴着多少布", "摊开有多宽"]
        start = 0
        goals = []
        for clause, topic in zip(clauses, ("stock.available", "spec.width"), strict=True):
            goals.append(
                dict(
                    topic=topic,
                    subject="p1",
                    quote=clause,
                    start=start,
                    end=start + len(clause),
                    polarity="positive",
                    relation="independent",
                )
            )
            start += len(clause) + 1
        self.db.info["semantic_fixture"] = dict(goals=goals, unresolved=[], confidence=0.95)
        run = self.ask("JX-220 19-4024 " + "，".join(clauses))
        self.assertEqual(run.required_queries, ["stock", "knowledge"])
        self.assertIn("165 厘米", run.reply_draft)
        self.assertNotIn("220 克", run.reply_draft)

    def test_order_rebound_after_planning(self):
        from app.db.models import CustomerOrder

        run = self.ask("查订单 TX-20261218-028 对应的库存")
        order = self.db.get(CustomerOrder, (self.batch.id, "TX-20261218-028"))
        order.customer_id = "C02"
        self.db.flush()
        with self.assertRaises(HTTPException) as err:
            self.confirm(run)
        self.assertEqual(err.exception.detail["code"], "ORDER_STALE")

    def test_cannot_add_skipped_claim_using_same_reference(self):
        from app.db.models import KnowledgeCitation

        run = self.ask("JX-220 19-4024 库存超过800米查克重，否则查门幅")
        citation = self.db.scalar(
            select(KnowledgeCitation).where(
                KnowledgeCitation.batch_id == self.batch.id,
                KnowledgeCitation.run_id == run.id,
                KnowledgeCitation.draft_used.is_(True),
            )
        )
        with self.assertRaises(HTTPException) as err:
            send_reply(
                self.batch.id,
                run.id,
                ActionConfirmRequest(
                    action_id=action(),
                    confirm=True,
                    conversation_version=self.conv.current_message_version,
                    expected_draft_version=run.reply_draft_version,
                    body="门幅为165 厘米。",
                    citation_ids=[citation.id],
                ),
                self.actor,
                self.db,
            )
        self.assertEqual(err.exception.detail["code"], "UNSUPPORTED_SPEC_CLAIM")
