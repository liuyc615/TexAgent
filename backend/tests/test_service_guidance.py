import unittest

from app.services.service_guidance import make_guidance, select_guidance


class ServiceGuidanceTests(unittest.TestCase):
    def test_report_public_body_becomes_checklist(self):
        item = make_guidance(
            "report",
            "核对订单和检测项目，由技术和质检人员核实报告版本、有效期和可提供范围。",
            "我要一份检测报告，走什么流程？",
            "K08@1", "public",
        )
        self.assertIsNotNone(item)
        self.assertEqual(item.reference, "K08@1")
        self.assertIn("订单号", item.fields)
        self.assertIn("检测项目", item.fields)
        self.assertIn("版本", item.text)

    def test_cert_and_after_sales_templates(self):
        cert = make_guidance(
            "cert", "认证按产品及用途逐项核对。提供面料型号、目标市场和认证名称后交人工确认。",
            "JX-220 能提供哪种欧盟认证？", "K09@1", "public")
        after_sales = make_guidance(
            "after_sales", "记录订单号、问题描述、照片和样布标签，交客服核实。退换货和赔付须另行确认。",
            "我想提交售后申请，需要准备什么？", "K13@1", "public")
        self.assertEqual(cert.reference, "K09@1")
        self.assertIn("面料型号", cert.fields)
        self.assertIn("照片", after_sales.fields)
        self.assertIn("样布标签", after_sales.text)

    def test_internal_or_untrusted_body_is_rejected(self):
        body = "记录订单号、问题描述、照片和样布标签，交客服核实。退换货和赔付须另行确认。"
        self.assertIsNone(make_guidance("after_sales", body, "提交售后", "K13@1", "internal"))
        self.assertIsNone(make_guidance("after_sales", "客服可直接同意赔付。", "提交售后", "K13@1", "public"))
        hit = dict(kind="knowledge", status="ok", visibility="public", reference="K13@1", body=body)
        for change in (dict(degraded=True), dict(visibility="internal"), dict(body=body+"可直接赔付。"),
                       dict(reference="K13@2"), dict(status="not_found")):
            self.assertIsNone(select_guidance("after_sales", "提交售后", [hit | change], ["K13@1"]))
        self.assertIsNone(select_guidance("cert", "申请认证", [hit], ["K13@1"]))

    def test_conflicting_public_candidates_are_not_used(self):
        evidence = [
            {"kind": "knowledge", "status": "ok", "visibility": "public", "reference": "K09@1",
             "body": "认证按产品及用途逐项核对。提供面料型号、目标市场和认证名称后交人工确认。"},
            {"kind": "knowledge", "status": "ok", "visibility": "public", "reference": "K09@2",
             "body": "认证按产品及用途逐项核对。提供型号、目标市场和认证名称后交人工确认。"},
        ]
        self.assertIsNone(select_guidance("cert", "出口认证需要哪些资料？", evidence, ["K09@1", "K09@2"]))


if __name__ == "__main__":
    unittest.main()
