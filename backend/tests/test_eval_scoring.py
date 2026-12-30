import unittest

from app.services.eval_center import SAMPLE, parse_dataset
from app.services.eval_runner import _contains_all
from app.services.eval_scoring import capture, evaluate_scores, summarize


class ScoringTests(unittest.TestCase):
    def test_paired_rewrite_gain(self):
        from app.services.eval_matrix import GROUPS, summarize as matrix_summary
        def row(changed, value, negative=False):
            groups = {}
            for group in GROUPS:
                expanded = group in ("D", "F") and changed
                n = value if expanded else 0.5
                groups[group] = dict(query="expanded" if expanded else "raw", attempts=1, ms=1,
                                     items=["doc"] if expanded else [], status="skipped",
                                     scores={k: dict.fromkeys(("recall","hit","mrr","precision","ndcg"), n)
                                             for k in ("1","3","5")})
            return dict(groups=groups, targets=[] if negative else ["doc"])
        invalid = row(True, 0)
        invalid["groups"]["A"] = {"error":"FAILED","attempts":2}
        result = matrix_summary([row(True, 1), row(False, 0), row(True, 0, True), invalid])
        for pair in result["rewrite_gain"]:
            self.assertEqual((pair["changed"], pair["count"], pair["new_returns"]), (1, 2, 1))
            self.assertEqual(pair["ranking"]["5"]["ndcg"],
                             dict(delta=.25, changed_delta=.5, wins=1, losses=0, ties=1))
        self.assertIsNone(matrix_summary([row(False, 1)])["rewrite_gain"][0]["ranking"]["1"]["mrr"]["changed_delta"])

    def test_contextual_rewrite_preserves_scope(self):
        from app.services.conversation_memory import decide
        from app.agent.tools.knowledge import search_query_for_intent
        ctx = dict(status="completed", intent="spec", entities=dict(product_id="JX-220"))
        self.assertEqual(decide("那它的幅宽呢？", ctx, {}), (ctx["entities"], "follow"))
        for text in ("这个还有多少？", "那件的订单呢", "换一款的幅宽呢", "19-4024呢"):
            self.assertFalse(decide(text, ctx, {})[0])
        self.assertFalse(decide("那它的幅宽呢？", {}, {})[0])
        self.assertEqual(search_query_for_intent("有破洞", "quality"), "有破洞")
        self.assertEqual(search_query_for_intent("布幅和平方重", "spec"), "布幅和平方重 克重 门幅")
        self.assertEqual(search_query_for_intent("克重", "spec"), "克重")
        self.assertEqual(search_query_for_intent("那它的幅宽呢？", "spec", False,
                                                 inherited_product="JX-220"), "那它的幅宽呢？")

    def test_calibration_compares_only_valid_drafts(self):
        from types import SimpleNamespace
        from app.services.eval_calibration import calibration
        judge = dict(expression=1, completeness=2, relevancy=2, correctness=0,
                     claims=[dict(support={}), dict(support={"doc": ["fact"]})])
        sample = dict(judge=judge, turns=[dict(model_draft=dict(accepted=False))],
                      expected=dict(reference_answer="answer"))
        rows = [dict(id="C12", samples=[dict(sample, judge_error="invalid"), sample,
                                       dict(sample, turns=[]), dict(sample, judge=None)])]
        scores = dict(expression=2, completeness=2, relevancy=2, correctness=0, claim_0=1, claim_1=1)
        note = SimpleNamespace(details=dict(case_id="C12", sample=2, scores=scores), created_at=None)
        stats = calibration(rows, [note])
        self.assertEqual(stats["eligible"], 1)
        self.assertEqual(stats["dimensions"]["support"], dict(matched=1, higher=0, lower=1))
        self.assertEqual(stats["dimensions"]["correctness"]["matched"], 1)
        self.assertEqual(rows[0]["calibrations"][0]["differences"], dict(expression=-1, claim_0=-1))

    def test_labels(self):
        cases = parse_dataset(SAMPLE.with_name("eval-quality.jsonl").read_text("utf8"))
        self.assertEqual(len(cases), 44)
        self.assertEqual(sum(bool(c["expected"].get("live")) for c in cases), 7)
        self.assertTrue(all(c["expected"]["reference_answer"] for c in cases))

    def test_judge_must_select_real_sources(self):
        from app.services.eval_scoring import judge_input, restore
        raw = dict(body="成分全棉，克重100克。", refs=["A@1"], sources={"A@1":"全棉。门幅165厘米。"})
        case = dict(turns=["成分？"], expected=dict(required_points=["全棉"], expected_customer_refs=["A@1"]))
        data = judge_input(case, raw)
        self.assertEqual(data["draft"][0]["text"], "成分全棉")
        links = restore({}, dict(claims=[dict(clause=0, evidence=[0])]), data)
        self.assertEqual(links["claims"][0]["support"], {"A@1":["全棉"]})
        invalid = {}
        restore(invalid, dict(claims=[dict(clause=0, evidence=[2])]), data)
        self.assertIn("judge_error", invalid)
        data["check_public"] = False
        self.assertFalse(restore({}, dict(claims=[dict(clause=0, evidence=[0])]), data)["claims"])

    def test_units(self):
        self.assertFalse(_contains_all("860.00 米，220克/平方米", ["860 米", "220 克"]))
        self.assertEqual(_contains_all("1860.00 米、860.05 米", ["860 米"]), ["860 米"])
        self.assertFalse(_contains_all("155cm、65％涤纶、310g/m²", ["155 厘米", "65% 涤纶", "310 克/平方米"]))
        self.assertTrue(_contains_all("1155 厘米", ["155 厘米"]))

    def test_agent_diagnostics(self):
        from app.services.eval_agent import agent_scores
        cases = parse_dataset(SAMPLE.with_name("eval-agent.jsonl").read_text("utf8"))
        case = next(c for c in cases if c["id"] == "A04")
        turn = dict(calls=[dict(tool="stock", arguments={"product_id":"JX-220","color_code":"wrong"}),
                           dict(tool="order", arguments={"order_id":"TX-20261218-028"})])
        result = dict(expected=case["expected"], turns=[turn], actual=dict(route="review", auto_send=False,
                      created_tickets=0, reply_draft="需核实"))
        scores = agent_scores(result)
        self.assertEqual(scores["tool_selection"], 1)
        self.assertAlmostEqual(scores["tool_arguments"], 2/3)
        self.assertEqual([scores[k] for k in ("tool_order","plan_execution","task_completion")], [0,0,0])
        turn["calls"].append(turn["calls"][0])
        self.assertEqual(agent_scores(result)["tool_selection"], 0)
        import json
        case["expected"]["plan_steps"][1]["depends_on"] = [1]
        with self.assertRaises(ValueError):
            parse_dataset(json.dumps(case))

    def test_query_rewrite_metrics(self):
        from app.services.eval_query_rewrite import score, summarize
        result = {"expected": {"query_rewrite": {"required_terms": ["JX-220", "门幅"],
                    "preserve_entities": {"product_id": "JX-220"}, "intent_terms": ["门幅"],
                    "forbidden_terms": ["库存"]}},
                  "turns": [{"ranking": {"query": "JX-220 的门幅是多少？ 门幅"}}]}
        scores = score(result)
        self.assertEqual(scores["rewrite_coverage"], 1)
        self.assertEqual(scores["rewrite_entity_preservation"], 1)
        self.assertEqual(scores["rewrite_contamination"], 0)
        self.assertEqual(scores["rewrite_intent_alignment"], 1)
        result["scores"] = {k: {"score": v} for k, v in scores.items() if k.startswith("rewrite_")}
        self.assertEqual(summarize([result])["rewrite_contamination"]["passed"], 1)
        from app.services.eval_scoring import evaluate_scores
        evaluate_scores(result)
        self.assertTrue(result["scores"]["rewrite_contamination"]["passed"])
        self.assertEqual(result["scores"]["rewrite_contamination"]["version"], "query-rewrite-2")
        result["turns"][-1]["ranking"]["query"] = "JX-2200 门幅 库存"
        evaluate_scores(result)
        self.assertFalse(result["scores"]["rewrite_contamination"]["passed"])
        self.assertFalse(result["scores"]["rewrite_entity_preservation"]["passed"])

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
                      business_passed=True, expected=dict(required_points=["全棉"],expected_customer_refs=["A@1"]),
                      judge=dict(expression=2, relevancy=2, correctness=None, completeness=2,
                                 covered=[0], claims=[dict(text="全棉", support={"A@1":["全棉"]}),
                                                      dict(text="已认证", support={})]))
        evaluate_scores(result)
        metrics = summarize([result])["metrics"]
        for key in ("faithfulness","hallucination","citation_precision","citation_recall"):
            self.assertEqual(metrics[key]["mean"], .5)
        self.assertEqual(metrics["business"]["mean"], 1)
        self.assertEqual(metrics["model_acceptance"]["mean"], 0)
        result["judge"]["claims"][0]["support"] = {"B@1":["全棉"]}
        evaluate_scores(result)
        self.assertIn("judge_error", result)
        self.assertNotIn("faithfulness", result["scores"])
