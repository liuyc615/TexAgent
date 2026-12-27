import unittest
from decimal import Decimal

from app.db.models import AiRun
from app.services.ai_daily import Day, outcome


class DailyMetricsTests(unittest.TestCase):
    def run_record(self, **overrides):
        return AiRun(**dict(dict(intent="spec", route="review", state="waiting_review",
                                 original_reply_draft="审核草稿", conversation_id="V01",
                                 input_tokens=0, output_tokens=0, duration_ms=0,
                                 model_metadata={"currency": "CNY"}, estimated_cost_cny=Decimal(0)),
                            **overrides))

    def test_outcomes_use_evidence_and_distinguish_failed_send(self):
        run = self.run_record()
        self.assertEqual(outcome(run, {"risk_check": {"reason_code": "NO_EVIDENCE"}}), "knowledge")
        fallback = {"compose": {"draft_created": True, "reason_code": "MODEL_FALLBACK"}}
        self.assertEqual(outcome(run, fallback), "normal")
        run.state = "failed"
        self.assertEqual(outcome(run, fallback), "normal")
        run.original_reply_draft = None
        self.assertEqual(outcome(run, {}), "system")
        run.state = "invalidated"
        self.assertEqual(outcome(run, {}), "unknown")

    def test_missing_cost_and_usage_do_not_become_free_calls(self):
        day = Day()
        call = {"attempted": True, "usage_known": False}
        day.add(self.run_record(model_metadata={"currency": "CNY", "calls": [call]},
                                estimated_cost_cny=None), {})
        row = day.export("test")
        self.assertIsNone(row["estimated_cny"])
        self.assertIsNone(row["tokens"])
        self.assertIsNone(row["p95_ms"])
        day.add(self.run_record(model_metadata={"currency": "USD", "calls": [call]}), {})
        row = day.export("test")
        self.assertEqual((row["unpriced"], row["legacy_usd"]), (1, 1))
        self.assertIsNone(row["estimated_cny"])

    def test_p95_uses_timed_messages_and_conversations_are_distinct(self):
        day = Day()
        for ms in range(21):
            day.add(self.run_record(duration_ms=ms), {})
        row = day.export("test")
        self.assertEqual((row["timed"], row["p95_ms"], row["duration_ms"]), (20, 19, 210))
        self.assertEqual((row["messages"], row["conversations"]), (21, 1))
