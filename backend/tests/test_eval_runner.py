import unittest

from app.services.eval_runner import _knowledge_refs, summarize_results


class EvaluationSummaryTests(unittest.TestCase):
    def test_knowledge_refs_collapse_chunks_to_document_versions(self):
        self.assertEqual(
            _knowledge_refs(["K07@3#0", "K07@3#1", "K13@1", "inventory:JX-220"]),
            {"K07@3", "K13@1"},
        )

    def test_null_intent_is_excluded_from_accuracy_denominator(self):
        groups = summarize_results([{
            "split": "regression", "passed": True, "expected": {"intent": None, "route": "human_only"},
            "actual": {"intent": None, "route": "human_only", "created_tickets": 0},
            "trace_ids": ["TR-1"],
        }])
        result = groups["regression"]
        self.assertEqual(result["intent_total"], 0)
        self.assertIsNone(result["intent_accuracy"])
        self.assertEqual(result["route_total"], 1)
        self.assertEqual(result["route_accuracy"], 1)

    def test_unsupported_case_does_not_inflate_accuracy(self):
        result = summarize_results([{
            "split": "validation", "passed": None, "expected": {"intent": "spec", "route": "auto"},
            "actual": {}, "trace_ids": [],
        }])["validation"]
        self.assertEqual(result["evaluated"], 0)
        self.assertIsNone(result["intent_accuracy"])
        self.assertIsNone(result["route_accuracy"])


if __name__ == "__main__":
    unittest.main()
