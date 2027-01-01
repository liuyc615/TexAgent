import unittest
from types import SimpleNamespace

from app.agent.entities import consultation_topic, extract_entities, is_quality_request
from app.agent.templates import rule_draft
from app.agent.tools.knowledge import search_query_for_intent
from app.agent.validation import customer_body, reply_validation_error
from app.services.service_guidance import select_guidance


class ConsultationTests(unittest.TestCase):
    def test_delivery_stock_requires_current_evidence_and_reference(self):
        stock = dict(kind="stock", status="ok", available_quantity="700.00")
        state = dict(route="review", intent="delivery", additional_intents=["stock"],
                     message=SimpleNamespace(content="能明早到吗，还有多少米？"),
                     evidence=[stock], evidence_refs=["inventory:example"])
        draft = rule_draft(state)
        self.assertIn("700 米", draft.text)
        self.assertEqual(draft.route, "review")
        self.assertEqual(draft.references, state["evidence_refs"])
        for status, refs in (("stale", ["inventory:example"]), ("ok", [])):
            draft = rule_draft(dict(state, evidence=[dict(stock, status=status)], evidence_refs=refs))
            self.assertNotIn("700", draft.text)
            self.assertEqual(draft.references, [])

    def test_order_commitment_requires_production_review(self):
        order = dict(kind="order", order_id="TX-1", status="ok", estimated_date="2026-12-26")
        state = dict(route="review", intent="delivery", additional_intents=[],
                     message=SimpleNamespace(content="确保26日前送达"), evidence=[order],
                     evidence_refs=["order:TX-1"])
        draft = rule_draft(state)
        self.assertEqual(draft.reason, "DELIVERY_COMMITMENT_REVIEW")
        self.assertIn("需生产计划复核", draft.text)
        self.assertIn("2026-12-26", draft.text)
        order["status"] = "unavailable"
        denied = rule_draft(state)
        self.assertIn("核实身份", denied.text)
        self.assertNotIn("2026-12-26", denied.text)
        self.assertEqual(denied.references, [])

    def test_delivery_disclaimers_do_not_allow_later_promises(self):
        state = dict(intent="delivery", message=SimpleNamespace(content="哪天能到？"),
                     evidence_refs=[], evidence=[])
        def check(body):
            return reply_validation_error(SimpleNamespace(body=body, evidence_refs=[]), state, "")
        for text in ("交期需人工确认，我无法承诺。", "到货需要人工核实，我无法保证。",
                     "关于能否确保明天送达，需要人工核实，我无法在此作出送达承诺。"):
            self.assertIsNone(check(text), text)
        for text in ("我无法保证，但我承诺明天到。", "不能不保证到货。", "我保证送到。",
                     "关于能否确保到货，我保证可以。", "不是我无法保证到货。"):
            self.assertEqual(check(text + "需人工核实。"), "UNSUPPORTED_ACTION_OR_PROMISE", text)

    def test_content_terms_do_not_route_unrelated_substances_as_composition(self):
        from app.agent.entities import find_additional_intents
        for question in ("涤纶含量多少", "亚麻的占比", "氨纶占多少"):
            self.assertIn("spec", find_additional_intents(question, "other"))
            self.assertIn("成分", search_query_for_intent(question, "spec"))
        self.assertNotIn("spec", find_additional_intents("甲醛含量超标吗", "other"))

    def test_fiber_order_and_bad_pairs(self):
        from app.services.specifications import supported_claims
        facts = [{"composition": {"value": "65% 涤纶、35% 棉"},
                  "weight_gsm": {"value": 310}}]
        for answer in ("克重为 310 克/平方米，涤纶比例为 65%（另含 35% 棉）。",
                       "棉含量是35％，涤纶占比65%。", "涤纶的含量：65%，棉占35%。",
                       "65% 涤纶、35% 棉", "涤纶比例为65%"):
            self.assertTrue(supported_claims(answer, facts), answer)
        for answer in ("涤纶比例为35%，棉含量65%", "棉占比45%，涤纶比例65%",
                       "涤纶含量是65%，棉含量为65%", "涤纶占比65%，克重350克/平方米",
                       "涤纶占65%，另含35%亚麻", "棉含量为35%，另有20%"):
            self.assertFalse(supported_claims(answer, facts), answer)

    def test_amount_never_becomes_authorized(self):
        from app.services.service_guidance import Guidance, refine_body
        state = dict(intent="after_sales", message=SimpleNamespace(content="能否赔偿 328.50 元？"),
                     evidence_refs=[], evidence=[])
        guide = Guidance("请提供照片", "K13@1", ("照片",))
        safe = "需要人工核实，暂无法确认328.50元。请提供照片。"
        revised, repair = refine_body(safe, state, guide)
        self.assertEqual(repair, "amount")
        self.assertNotIn("328", revised)
        for body in ("已同意赔付328.50元，需核实。", "暂无法确认328元。请人工核实。",
                     "赔偿三百元，需核实。", "赔偿￥328.50，需核实。",
                     safe+"同意赔付。"):
            text, _ = refine_body(body, state, guide)
            self.assertIsNotNone(reply_validation_error(
                SimpleNamespace(body=text, evidence_refs=[]), state, "328.50 328"))
        state["message"].content = "退款328.50元，再赔50元"
        self.assertEqual(refine_body(safe, state, guide), (safe, None))

    def test_known_fields_require_unambiguous_product_or_verified_order(self):
        from app.services.service_guidance import Guidance, tailor_guidance
        state = dict(intent="cert", message=SimpleNamespace(content="JX-220 和 JX-180"),
                     entities=dict(product_id="JX-220", order_id="TX-20261211-008"))
        guide = Guidance("请提供型号、目标市场。", "K09", ("型号", "目标市场"))
        self.assertEqual(tailor_guidance(guide, state, None), guide)
        report = Guidance("请确认订单号和检测项目。", "K08", ("订单号", "检测项目"))
        self.assertEqual(tailor_guidance(report, state, None), report)
        self.assertEqual(tailor_guidance(report, state, dict(order_id="TX-20261211-009")), report)
        tailored = tailor_guidance(report, state, dict(order_id="TX-20261211-008", status="ok"))
        self.assertEqual(tailored.fields, ("检测项目",))
        self.assertNotIn("订单号", tailored.text)

    def test_ratios_need_cited_product_and_matching_fibers(self):
        item = dict(kind="knowledge", reference="K5@1", product_id="JX-260", status="ok",
                    visibility="public", body="70% 棉、30% 亚麻，克重260克/平方米",
                    approved={"composition": {"value": "70% 棉、30% 亚麻"}})
        state = dict(intent="spec", entities=dict(product_id="JX-260"), evidence=[item], evidence_refs=["K5@1"])
        draft = SimpleNamespace(body="JX-260 中棉占70%，亚麻占30%。", evidence_refs=["K5@1"])
        self.assertIsNone(reply_validation_error(draft, state, ""))
        draft.body = "JX-260 中棉占30%，亚麻占70%。"
        self.assertEqual(reply_validation_error(draft, state, ""), "UNSUPPORTED_SPEC_CLAIM")
        state["entities"].clear()
        self.assertEqual(reply_validation_error(draft, state, ""), "UNSUPPORTED_NUMERIC_CLAIM")

    def test_attributed_dimensions_and_promises(self):
        state = dict(intent="quality", message=SimpleNamespace(content="洗后短了两厘米"),
                     evidence_refs=[], evidence=[])
        def check(body):
            return reply_validation_error(SimpleNamespace(body=body+"，需人工核实。", evidence_refs=[]), state, "")
        self.assertIsNone(check("您提到洗后短2厘米，不能保证合格"))
        self.assertIsNone(check("目前无法承诺交期"))
        for text in ("短2厘米", "您提到洗后短2毫米", "您提到洗后长2厘米", "您反馈短2厘米，赔2元"):
            self.assertEqual(check(text), "UNSUPPORTED_NUMERIC_CLAIM")
        for text in ("保证交货", "不保证交期，但保证付款", "不能不保证明天到", "保证已退款"):
            self.assertEqual(check(text), "UNSUPPORTED_ACTION_OR_PROMISE")

    def test_authorized_annotations_only(self):
        state = dict(intent="quality", evidence_refs=["K31@1"], evidence=[
            dict(kind="knowledge", status="ok", visibility="public", reference="K31@1")])
        draft = SimpleNamespace(body="请复核（参考K31@1）尺寸（K32@1）", evidence_refs=["K31@1"])
        self.assertEqual(customer_body(draft, state), "请复核尺寸（K32@1）")
        self.assertEqual(reply_validation_error(draft, state, ""), "INVALID_CUSTOMER_BODY")
        state["evidence"][0]["visibility"] = "internal"
        self.assertEqual(customer_body(draft, state), draft.body)

    def test_notice_requires_verified_informational_guidance(self):
        item = dict(kind="knowledge", status="ok", visibility="public", reference="K1@1",
                    body="透气测试前确认正反面、孔径分布和测试面积。")
        msg = SimpleNamespace(content="透气测试前确认什么？")
        state = dict(intent="quality", message=msg, evidence_refs=["K1@1"], evidence=[item])
        guidance = select_guidance("quality", msg.content, [item], state["evidence_refs"])
        draft = SimpleNamespace(body=item["body"], evidence_refs=["K1@1"])
        self.assertIsNone(reply_validation_error(draft, state, "", guidance))
        self.assertEqual(reply_validation_error(draft, state, ""), "HUMAN_REVIEW_NOTICE_REQUIRED")
        msg.content += "这批合格吗？"
        self.assertEqual(reply_validation_error(draft, state, "", guidance), "HUMAN_REVIEW_NOTICE_REQUIRED")

    def test_topics_and_near_misses(self):
        for question, topic in (
            ("水洗后的尺寸如何测量", "wash_dimensions"),
            ("弹性恢复怎么记录", "elastic"),
            ("透气性检测要准备什么", "air"),
            ("批次之间手感有差异怎么比样", "handfeel"),
            ("印花套印错位怎么对照", "print"),
        ):
            self.assertEqual(consultation_topic(question), topic)
            self.assertTrue(is_quality_request(question))
        for question in ("样品尺寸多少", "JX-180 的成分", "检测报告申请", "系统测试"):
            self.assertFalse(is_quality_request(question))
        question = "检测报告引用要展示什么？"
        self.assertNotIn("申请", search_query_for_intent(question, "cert"))
        self.assertEqual(search_query_for_intent(question, "cert", False), question)

    def test_multiple_distinct_products(self):
        for question in ("JX-180 和 jx220", "纯棉精梳汗布和棉氨弹力汗布"):
            self.assertNotIn("product_id", extract_entities(question))
        self.assertEqual(extract_entities("JX-220 和 jx-220")["product_id"], "JX-220")

    def test_public_instructions_only(self):
        text = "透气测试前确认正反面、孔径分布和测试面积。"
        item = dict(kind="knowledge", status="ok", visibility="public", reference="X@2", body=text)
        def select(**changes):
            return select_guidance("quality", "透气性能测试", [item | changes], ["X@2"])
        self.assertEqual(select().reference, "X@2")
        self.assertIsNone(select(visibility="internal"))
        self.assertIsNone(select(degraded=True))
        self.assertIsNone(select(body=text.replace("确认", "无需确认")))

    def test_identifiers_do_not_authorize_quantities(self):
        state = dict(intent="quality", message=SimpleNamespace(content="JX-220"),
                     evidence_refs=["X"], evidence=[dict(kind="knowledge", visibility="internal",
                     reference="Y", status="ok", body="500 元")])
        def check(text, refs=("X",)):
            draft = SimpleNamespace(body=text+"请人工核实", evidence_refs=refs)
            return reply_validation_error(draft, state, "")
        self.assertIsNone(check("JX-220"))
        for text in ("JX-180", "220克", "500元"):
            self.assertEqual(check(text), "UNSUPPORTED_NUMERIC_CLAIM")
        self.assertEqual(check("JX-220", ["Y"]), "UNKNOWN_EVIDENCE_REFERENCE")
