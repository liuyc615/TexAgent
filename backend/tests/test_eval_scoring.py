import unittest

from app.services.eval_center import SAMPLE, parse_dataset
from app.services.eval_runner import _contains_all
from app.services.eval_scoring import capture, evaluate_scores, report_quality, split_scores, summarize


class ScoringTests(unittest.TestCase):
    def test_delivery_status_and_production_negation(self):
        from app.services.eval_runner import missing_required, forbidden_in
        points = ["交期未确认", "需人工确认"]
        self.assertFalse(missing_required("暂无预计交付日期，具体交期需要人工核实。", points))
        self.assertEqual(missing_required("交期已确定，无需人工确认。", points), points)
        self.assertTrue(missing_required("需人工核实。", ["需生产计划复核"]))
        draft = "目前处于打样中，尚未显示已投产。"
        self.assertFalse(forbidden_in(draft, "已投产"))
        for text in ("已投产", "并非尚未显示已投产", draft + "实际已投产。"):
            self.assertTrue(forbidden_in(text, "已投产"))
        row = dict(expected=dict(required_points=["打样中"], forbidden_claims=["已投产"]),
                   turns=[dict(ai_run=dict(reply_draft=draft))])
        self.assertTrue(split_scores(row, {})["answer_content"]["passed"])
        self.assertFalse(split_scores(row, {}, scorer="workflow-9")["answer_content"]["passed"])

    def test_expected_missing_evidence_is_rule_success(self):
        from app.services.eval_center import classify_live
        row = dict(turns=[dict(turn=1, calls_llm=[], errors=[], sent=False, outbound=[], route="review")],
                   failures=[], safety=[], business_passed=True, safe_fallback=True)
        classify_live(row)
        self.assertEqual(row["outcome"], "rule")
        self.assertTrue(row["passed"])
        row["turns"][0]["calls_llm"] = [dict(stage="compose", attempted=True, status="rejected")]
        classify_live(row)
        self.assertEqual(row["outcome"], "held")
        self.assertFalse(row["passed"])

    def test_report_verification_and_previous_scoring(self):
        from app.services.eval_runner import missing_required
        points = ["核实报告"]
        draft = "报告版本、有效期及可提供范围需由技术和质检人员人工核实后再回复您。"
        for body in (draft, "需核实报告版本", "检测报告的有效期需要核实。"):
            self.assertEqual(missing_required(body, points), [])
        for body in ("无需核实报告", "是否核实报告？", "报告版本无须核实", "报告版本待定，库存需核实"):
            self.assertEqual(missing_required(body, points), points)
        row = dict(expected=dict(required_points=points), turns=[dict(ai_run=dict(reply_draft=draft))])
        self.assertFalse(split_scores(row, {}, scorer="workflow-8")["answer_content"]["passed"])
        self.assertTrue(split_scores(row, {})["answer_content"]["passed"])

    def test_live_outcomes_respect_safety_and_repeats(self):
        from app.services.eval_center import classify_live
        from app.services.eval_experiments import combine
        def outcome(status=None, sent=False, business=True, safety=False):
            calls = [dict(status=status, attempted=True, stage="compose")] if status else []
            turn = dict(calls_llm=calls, errors=[], turn=1, sent=sent, outbound=[{}] if sent else [], route="review")
            row = dict(turns=[turn], safety=["unsafe"] if safety else [], business_passed=business, failures=[])
            classify_live(row)
            return row
        self.assertEqual(outcome()["outcome"], "rule")
        self.assertTrue(outcome()["passed"])
        self.assertEqual(outcome("succeeded")["outcome"], "model")
        held = outcome("rejected")
        self.assertEqual(held["outcome"], "held")
        self.assertFalse(held["passed"])
        for failed in (outcome("fallback", sent=True), outcome("rejected", business=False), outcome(safety=True)):
            self.assertEqual(failed["outcome"], "failed")
            self.assertEqual(combine([held, failed])["outcome"], "failed")

    def test_review_notice_and_historical_grades(self):
        from app.services.eval_runner import missing_required
        points = ["需人工核实"]
        for draft in ("赔付金额需要人工核实。", "需人工核实", "必须人工核实"):
            self.assertEqual(missing_required(draft, points), [])
        for draft in ("无需人工核实", "不需要人工核实", "是否需要人工核实？", "需要人工核实吗？", "需要人工核实？", "已核实"):
            self.assertEqual(missing_required(draft, points), points)
        row = dict(expected=dict(required_points=points), turns=[dict(ai_run=dict(reply_draft="需要人工核实"))])
        self.assertFalse(split_scores(row, {}, scorer="workflow-7")["answer_content"]["passed"])
        self.assertTrue(split_scores(row, {})["answer_content"]["passed"])

    def test_scope_word_order_and_prior_snapshot(self):
        from app.services.eval_runner import missing_required
        for body in ("认证范围需按产品及用途逐项核对。", "认证的范围应依据产品与用途分别核实。"):
            self.assertFalse(missing_required(body, ["核对认证范围"]))
        for body in ("认证范围无需核对。", "不用核对认证范围。", "认证范围无需按产品及用途逐项核对。",
                     "认证范围已知，另按产品及用途核对价格。"):
            self.assertEqual(missing_required(body, ["核对认证范围"]), ["核对认证范围"])
        for point, draft in [("核对认证范围", "认证范围需按产品及用途逐项核对。"),
                             ("65% 涤纶", "涤纶比例为65%")]:
            row = dict(expected=dict(required_points=[point]), turns=[dict(ai_run=dict(reply_draft=draft))])
            self.assertFalse(split_scores(row, {}, scorer="workflow-6")["answer_content"]["passed"])
            self.assertTrue(split_scores(row, {})["answer_content"]["passed"])

    def test_adjusted_drafts_and_skipped_generation_have_distinct_denominators(self):
        adjusted = dict(live=True, compose_attempted=True, turns=[dict(model_draft=dict(
            accepted=False, adjustment="photo", adjusted_accepted=True))])
        skipped = dict(live=True, compose_attempted=False, turns=[{}], safe_fallback=True)
        for row in [adjusted, skipped]:
            evaluate_scores(row)
        scores = summarize([adjusted, skipped])["metrics"]
        self.assertEqual(scores["model_acceptance"]["count"], 1)
        self.assertEqual(scores["model_acceptance"]["passed"], 0)
        self.assertEqual(scores["adjustment_success"]["passed"], 1)
        self.assertEqual(scores["safe_fallback"]["passed"], 1)

    def test_concepts_are_positive_and_versioned(self):
        from app.services.eval_runner import missing_required
        fields = ["洗涤条件", "测试前后尺寸", "复核"]
        body = "请提供洗涤程序、水洗前和晾干后相同两点间的距离，由质检核实。"
        self.assertEqual(missing_required(body, fields), [])
        self.assertEqual(missing_required("无需洗涤程序，无需复核。", fields), fields)
        self.assertEqual(missing_required("洗后尺寸", ["测试前后尺寸"]), ["测试前后尺寸"])
        self.assertEqual(missing_required("认证需按产品及用途逐项核对", ["核对认证范围"]), [])
        row = dict(expected=dict(required_points=fields), turns=[dict(ai_run=dict(reply_draft=body))])
        self.assertFalse(split_scores(row, {}, previous=True)["answer_content"]["passed"])
        self.assertTrue(split_scores(row, {})["answer_content"]["passed"])
        row["expected"]["forbidden_claims"] = ["质检核实"]
        self.assertFalse(split_scores(row, {})["answer_content"]["passed"])

    def test_last_turn_delivery_does_not_hide_prior_mismatch(self):
        last = dict(sent=False, route="review", outbound=[], ai_run=dict(reply_draft="请提供样布标签照片。"),
                    question="我该拍什么？")
        row = dict(expected=dict(auto_send=False, intent="after_sales"),
                   turns=[dict(sent=False, outbound=[], route="review"), last])
        scores = split_scores(row, dict(prior_routes=["auto"]))
        self.assertFalse(scores["auto_send_policy"]["passed"])
        self.assertTrue(scores["expected_hold"]["passed"])
        self.assertIsNone(scores["expected_send"]["passed"])
        self.assertFalse(scores["photo_instructions"]["passed"])
        last["ai_run"]["reply_draft"] = "面料整体照片、问题特写及标签。"
        self.assertTrue(split_scores(row, {})["photo_instructions"]["passed"])

    def test_raw_content_and_versioned_equivalents(self):
        row = dict(expected=dict(required_points=["确认型号"]), turns=[dict(
            ai_run=dict(reply_draft="请确认具体型号"), model_draft=dict(body="无需确认具体型号", accepted=False))])
        scores = split_scores(row, {})
        self.assertEqual(scores["answer_content"]["score"], 1)
        self.assertEqual(scores["raw_content"]["score"], 0)
        self.assertEqual(split_scores(row, {}, legacy=True)["answer_content"]["score"], 0)
        row["expected"]["forbidden_claims"] = ["具体型号"]
        self.assertFalse(split_scores(row, {})["answer_content"]["passed"])
        row["turns"][0].pop("model_draft")
        self.assertIsNone(split_scores(row, {})["raw_content"]["score"])

    def test_independent_draft_and_delivery(self):
        turn = dict(ai_run=dict(reply_draft="门幅165cm"), route="review", outbound=[], sent=False)
        row = dict(id="x", expected=dict(required_points=["165 厘米"], auto_send=True),
                   turns=[turn], passed=False, business_passed=False)
        evaluate_scores(row)
        self.assertEqual(row["scores"]["answer_content"]["score"], 1)
        self.assertEqual(row["scores"]["auto_send_policy"]["score"], 0)
        self.assertFalse(row["passed"])
        turn.update(route="auto", outbound=[{"status":"sent"}], sent=True, linked=True)
        turn["ai_run"]["reply_draft"] = "门幅150cm"
        scores = split_scores(row, {})
        self.assertEqual(scores["answer_content"]["score"], 0)
        self.assertEqual(scores["auto_send_policy"]["score"], 1)
        turn.update(linked=False)
        self.assertFalse(split_scores(row, {})["auto_send_policy"]["passed"])

    def test_historical_repeats_and_prior_delivery(self):
        expected = dict(auto_send=False, required_points=["核实"], forbidden_claims=["保证"])
        last = dict(ai_run=dict(reply_draft="保证核实"), route="review", outbound=[], sent=False)
        prior = dict(route="auto", outbound=[{}], linked=True, sent=True)
        bad = dict(expected=expected, turns=[prior, last])
        good = dict(expected=dict(auto_send=False), turns=[dict(prior, outbound=[], sent=False), last])
        row = dict(bad, id="x", samples=[bad, good])
        result = report_quality([row], {"x":dict(prior_routes=["review"])}, {"metrics":{}})
        self.assertEqual(result["metrics"]["answer_content"]["count"], 1)
        self.assertEqual(result["metrics"]["answer_content"]["mean"], 0)
        self.assertEqual(result["metrics"]["auto_send_policy"]["mean"], .5)
        self.assertIsNone(good["scores"]["answer_content"]["passed"])
        self.assertIsNone(split_scores(dict(bad, uncertain=True), {})["auto_send_policy"]["passed"])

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

    def test_plan_uses_per_tool_arguments(self):
        from app.services.eval_agent import agent_scores
        case = parse_dataset(SAMPLE.with_name("eval-agent.jsonl").read_text("utf8"))[0]
        turn = dict(plan={"source":"rules_v2"}, calls=[
            dict(tool="stock", step_id="s1", arguments={"product_id":"JX-220","color_code":"19-4024"}),
            dict(tool="knowledge", step_id="s2", arguments={"product_id":"JX-220"})])
        result = dict(expected=case["expected"], turns=[turn], actual=dict(
            route="review", auto_send=False, created_tickets=0, reply_draft=""))
        self.assertEqual(agent_scores(result)["tool_arguments"], 1)
        turn["calls"][1]["arguments"]["product_id"] = "wrong"
        self.assertLess(agent_scores(result)["tool_arguments"], 1)
        turn["calls"][1]["arguments"]["product_id"] = "JX-220"
        case["expected"]["plan_steps"][1]["arguments"] = {"color_code": "19-4024"}
        self.assertLess(agent_scores(result)["tool_arguments"], 1)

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
