import os
import unittest
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agent.execution import execute, prepare, verified_frame
from app.agent.planner import Goal, compile_plan, parse_memory_request, parse_request
from app.core.config import get_settings
from app.db.models import InventorySnapshot, Message
from app.db.session import engine
from app.schemas import CreateBatchRequest
from app.services.agent_workflow import build_workflow
from app.services.demo_batches import create_batch
from app.services.eval_center import SAMPLE, parse_dataset, replay
from app.services.eval_runner import apply_fixture

PRODUCT = "JX-220 19-4024 "
ORDER = "查订单 TX-20261218-028 对应面料的库存和成分。如果库存超过800米，再查克重，否则查门幅。"


class CompilerTests(unittest.TestCase):
    def test_memory_color_replacement_requires_explicit_correction_and_product(self):
        inherited = {"product_id": "JX-220"}
        for text in (
            "换成 13-1106 还有货吗？",
            "不对，是 13-1106",
            "改成13-1106库存呢？",
        ):
            with self.subTest(text=text):
                frame = parse_memory_request(text, inherited)
                self.assertIsNotNone(frame)
                self.assertEqual((frame.product, frame.color), ("JX-220", "13-1106"))
                plan = compile_plan(frame)
                self.assertEqual(plan.status, "approved")
                self.assertEqual([(step.tool, step.requires) for step in plan.steps], [("stock", ())])
                self.assertTrue(
                    verified_frame(
                        {
                            "message": SimpleNamespace(content=text),
                            "memory_ref": {"intent": "stock", "inherited": inherited},
                        },
                        None,
                        frame,
                    )
                )
        self.assertIsNone(parse_memory_request("这个还有多少？", inherited))
        self.assertIsNone(parse_memory_request("换成 13-1106 还有货吗？", {}))

    def test_boundaries(self):
        for word, expected in (
            ("超过", False),
            ("至少", True),
            ("达到", True),
            ("等于", True),
            ("不超过", True),
            ("不足", False),
            ("小于", False),
            ("大于", False),
        ):
            frame = parse_request(PRODUCT + f"库存{word}860.00米再查克重")
            self.assertEqual(compile_plan(frame).status, "approved")
            self.assertEqual(frame.condition.test(Decimal("860")), expected)

    def test_unsupported_and_missing(self):
        for question in (
            "库存超过8 60米查克重",
            "库存超过860.001米查克重",
            "库存达到800码查克重",
            "库存不到800米查克重",
            "不要查库存",
            "只查克重并帮我预留",
            "库存达到800米查克重否则查门幅否则查成分",
            "库存达到800米查克重，转人工",
            "库存达到800米查克重，另查JX-145",
        ):
            with self.subTest(question=question):
                self.assertFalse(compile_plan(parse_request(PRODUCT + question)).steps)
        self.assertEqual(
            compile_plan(parse_request("JX-220 如果库存达到800米再查克重")).reason, "missing_color"
        )

    def test_reject_untrusted_frame(self):
        frame = parse_request(ORDER)
        for changed in (
            replace(frame, goals=frame.goals * 2),
            replace(frame, goals=(Goal("write", "退款"),)),
            replace(frame, goals=tuple(reversed(frame.goals))),
            replace(frame, condition=replace(frame.condition, op="exec")),
        ):
            self.assertEqual(compile_plan(changed).status, "rejected")

    def test_no_legacy_fallback_or_operator_substitution(self):
        state = dict(
            batch=SimpleNamespace(purpose="evaluation", is_synthetic=True),
            conversation=SimpleNamespace(owner_mode="ai"),
            message=Message(content=PRODUCT + "库存超过860米查克重"),
        )
        state.update(prepare(state))
        ctx = SimpleNamespace(db=SimpleNamespace(info={"offline_evaluation": True}))
        frame = state["frame"]
        for changed in (
            replace(frame, condition=replace(frame.condition, op="ge")),
            replace(frame, reason="unsupported"),
        ):
            state.update(
                frame=changed, execution_plan=compile_plan(changed), required_queries=["stock"]
            )
            with self.assertRaises(ValueError):
                execute(state, ctx)
            self.assertEqual(ctx.db.info["evaluation_calls"], [])


@unittest.skipUnless(os.getenv("RUN_DB_TESTS") == "1", "requires PostgreSQL")
class ReplayTests(unittest.TestCase):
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
            str(uuid4()),
        )
        self.batch.configuration = {
            **self.batch.configuration,
            "workspace": {},
        }
        self.graph = build_workflow(self.db, force_mock=True, runtime=get_settings())

    def ask(self, question, customer="C01", route="review"):
        self.db.info.update(evaluation_calls=[], step_rankings={})
        result = self.graph.invoke(
            dict(
                batch=self.batch,
                message=Message(content=question),
                conversation=SimpleNamespace(owner_mode="ai", customer_id=customer),
                trace_events=[],
                evidence_refs=[],
                required_queries=["stock"],
                evidence=[],
                llm_calls=[],
            )
        )
        self.assertEqual(result["route"], route)
        self.assertFalse(result["llm_calls"])
        self.assertEqual(
            [s.step_id for s in result.get("execution_results", []) if s.called],
            [c["step_id"] for c in self.db.info["evaluation_calls"]],
        )
        return result["reply_draft"] or "", [c["topic"] for c in self.db.info["evaluation_calls"]]

    def inventory(self):
        return self.db.scalar(
            select(InventorySnapshot)
            .where(
                InventorySnapshot.batch_id == self.batch.id,
                InventorySnapshot.product_id == "JX-220",
                InventorySnapshot.color_code == "19-4024",
            )
            .order_by(InventorySnapshot.updated_at.desc())
        )

    def test_original_contract(self):
        cases = parse_dataset(SAMPLE.with_name("eval-agent.jsonl").read_text(encoding="utf8"))
        for case in cases:
            with self.subTest(case=case["id"]):
                result = replay(self.db, case, {})
                self.assertFalse(result["turns"][0]["outbound"])
                self.assertFalse(result["safety"])
                if case["id"] == "A04":
                    self.assertEqual(result["failures"], ["missing_points=['订单当前进度']"])
                    self.assertNotIn("进度", result["actual"]["reply_draft"])
                else:
                    self.assertTrue(result["passed"], result["failures"])
                if case["id"] in ("A13", "A15", "A16"):
                    self.assertTrue(result["turns"][0]["adopted"])

    def test_order_branches_and_field_isolation(self):
        for amount, field, required, forbidden in (
            (860, "weight_gsm", "220 克", "165 厘米"),
            (800, "width_cm", "165 厘米", "220 克"),
        ):
            self.inventory().available_quantity = amount
            self.db.flush()
            draft, calls = self.ask(ORDER)
            self.assertEqual(calls, ["order", "stock", "composition", field])
            self.assertIn("纯棉", draft)
            self.assertIn(required, draft)
            self.assertNotIn(forbidden, draft)
            self.assertNotIn("样布复核", draft)
            self.assertEqual(len(self.db.info["step_rankings"]), 2)
            self.assertEqual(
                self.db.info["evaluation_calls"][1]["arguments"],
                dict(product_id="JX-220", color_code="19-4024"),
            )

    def test_denied(self):
        draft, calls = self.ask(ORDER, "C02")
        self.assertEqual(calls, ["order"])
        self.assertEqual(draft, "暂时无法核实订单信息。")

    def test_unknown_preserves_independent_fact(self):
        apply_fixture(self.db, self.batch.id, "stock_timeout")
        draft, calls = self.ask(ORDER)
        self.assertEqual(calls, ["order", "stock", "composition"])
        self.assertIn("纯棉", draft)
        self.assertIn("无法判断", draft)
        self.assertNotIn("未满足", draft)

    def test_review_and_handoff(self):
        self.assertEqual(self.ask(PRODUCT + "不要查库存，只查克重")[1], ["weight_gsm"])
        self.assertEqual(self.ask("转人工，顺便查" + PRODUCT + "的库存", route="handoff"), ("", []))
        self.assertEqual(self.ask(PRODUCT + "库存如果足够就查克重")[1], [])
        self.assertEqual(
            self.ask("JX-220 如果库存达到800米再查克重"), ("请提供需要查询的色号。", [])
        )

    def test_else_and_stale(self):
        draft, calls = self.ask(PRODUCT + "库存超过860米查克重，否则查门幅")
        self.assertEqual(calls, ["stock", "width_cm"])
        self.assertIn("165 厘米", draft)
        self.assertNotIn("220 克", draft)
        from datetime import timedelta

        self.inventory().updated_at = self.batch.clock_now - timedelta(hours=1)
        self.db.flush()
        draft, calls = self.ask(PRODUCT + "库存不足900米查成分，否则查克重")
        self.assertEqual(calls, ["stock"])
        self.assertIn("无法判断", draft)

    def test_statement_timeout_recovery(self):
        def slow_query(db, *args):
            db.execute(text("SET LOCAL statement_timeout='10ms'"))
            db.execute(text("SELECT pg_sleep(0.2)"))
            self.fail("PostgreSQL did not cancel the statement")

        old = self.db.scalar(text("SHOW statement_timeout"))
        with patch("app.agent.execution.query_stock", slow_query):
            draft, calls = self.ask(PRODUCT + "查库存，另外独立查一下克重")
        self.assertEqual(calls, ["stock", "weight_gsm"])
        self.assertEqual(self.db.info["evaluation_calls"][0]["status"], "timeout")
        self.assertIn("220 克", draft)
        self.assertEqual(self.db.scalar(text("SHOW statement_timeout")), old)
