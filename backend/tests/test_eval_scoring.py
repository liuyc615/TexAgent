import unittest

from app.services.eval_center import SAMPLE, parse_dataset
from app.services.eval_runner import _contains_all
from app.services.eval_scoring import capture, evaluate_scores, summarize


class ScoringTests(unittest.TestCase):
    def test_labels(self):
        cases = parse_dataset(SAMPLE.with_name("eval-quality.jsonl").read_text("utf8"))
        self.assertEqual(len(cases), 21)
        self.assertEqual(sum(bool(c["expected"].get("live")) for c in cases), 4)
        self.assertTrue(all(c["expected"]["reference_answer"] for c in cases))

    def test_units(self):
        self.assertFalse(_contains_all("155cm、65％涤纶、310g/m²", ["155 厘米", "65% 涤纶", "310 克/平方米"]))
        self.assertTrue(_contains_all("1155 厘米", ["155 厘米"]))

    def test_private_sources_excluded(self):
        from types import SimpleNamespace
        prediction = SimpleNamespace(body="测试", evidence_refs=[])
        state = dict(evidence_refs=["A@1"], evidence=[
            dict(kind="knowledge", status="ok", reference="A@1", body="保密", visibility="internal"),
            dict(kind="knowledge", status="ok", reference="B@1", body="未选", visibility="public")])
        self.assertFalse(capture(state, prediction)["sources"])

    def test_claims_and_fallback(self):
        raw = dict(body="全棉，已认证", refs=["A@1", "B@1"], sources={"A@1":"全棉"}, accepted=False)
        result = dict(turns=[dict(model_draft=raw)], live=True, compose_attempted=True,
                      business_passed=True, expected=dict(required_points=["全棉"]),
                      judge=dict(expression=2, relevancy=2, correctness=None, completeness=2,
                                 covered=[0], claims=[dict(text="全棉", support={"A@1":"全棉"}),
                                                      dict(text="已认证", support={})]))
        evaluate_scores(result)
        metrics = summarize([result])["metrics"]
        for key in ("faithfulness","hallucination","citation_precision","citation_recall"):
            self.assertEqual(metrics[key]["mean"], .5)
        self.assertEqual(metrics["business"]["mean"], 1)
        self.assertEqual(metrics["model_acceptance"]["mean"], 0)
        result["judge"]["claims"][0]["support"] = {"B@1":"全棉"}
        evaluate_scores(result)
        self.assertIn("judge_error", result)
        self.assertNotIn("faithfulness", result["scores"])
