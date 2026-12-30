import unittest
from types import SimpleNamespace

from app.agent.tools.knowledge import search_query_for_intent
from app.agent.understand import understand


class TextileIntentTests(unittest.TestCase):
    def classify(self, text, memory=None):
        ctx = SimpleNamespace(force_mock=True, settings_for=lambda *_: SimpleNamespace(deepseek_timeout_seconds=5))
        return understand({
            "message": SimpleNamespace(id="test", content=text),
            "batch": SimpleNamespace(),
            "conversation": SimpleNamespace(owner_mode="ai"),
            "memory_ref": memory or {},
        }, ctx=ctx)

    def test_shrinkage_and_rewrite(self):
        for text in ("水洗后尺寸变小", "面料洗过后缩短了", "洗完后，门幅明显变窄"):
            with self.subTest(text=text):
                intent = self.classify(text)["intent"]
                self.assertEqual(intent, "quality")
                self.assertIn("洗涤条件", search_query_for_intent(text, intent))
                self.assertEqual(search_query_for_intent(text, intent, False), text)

    def test_quality_overrides_order_and_pending_stock(self):
        memory = dict(intent="stock", source_message_id="old", inherited={"product_id": "JX-220"})
        result = self.classify("TX-20261218-028 样布颜色不一致", memory)
        self.assertEqual(result["intent"], "quality")
        self.assertEqual(result["entities"], {"order_id": "TX-20261218-028"})
        self.assertIn("quality", self.classify("转人工，洗过后变小了")["additional_intents"])

    def test_exchange_with_and_without_quality_issue(self):
        self.assertEqual(self.classify("需要换货，应该拍什么？")["intent"], "after_sales")
        result = self.classify("颜色对不上，想换货")
        self.assertEqual(result["intent"], "quality")
        self.assertIn("after_sales", result["additional_intents"])

    def test_unrelated_requests(self):
        for text, intent in (("交期能缩短吗", "order"), ("JX-220 门幅尺寸是多少", "spec"),
                             ("水洗后怎么保养", "other"), ("这个颜色还有货吗", "stock")):
            with self.subTest(text=text):
                self.assertEqual(self.classify(text)["intent"], intent)
