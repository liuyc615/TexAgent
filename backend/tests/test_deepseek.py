"""Offline contract and workflow tests. No key, database or paid API required."""

import json
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
from pydantic import ValidationError

from app.api.agent import ai_config
from app.core.config import Settings
from app.db.models import AiRun, TraceEvent
from app.services import deepseek
from app.services.agent_workflow import _entities, build_workflow, run_message
from app.services.deepseek import DeepSeekClient, IntentPrediction, ReplyPrediction, summarize_calls


def settings(**overrides):
    values = {
        "deepseek_message_budget_cny": "0.1",
        "deepseek_rolling_budget_cny": "10",
        "deepseek_input_cny_per_million": "2",
        "deepseek_cached_input_cny_per_million": "0.04",
        "deepseek_output_cny_per_million": "8",
    }
    values.update(overrides)
    return Settings(_env_file=None, ai_mode="live", deepseek_api_key="offline-test-secret", **values)


def completion(value, *, finish="stop", usage=True):
    payload = {
        "model": "deepseek-test-version",
        "choices": [{"finish_reason": finish, "message": {"content": json.dumps(value, ensure_ascii=False)}}],
    }
    if usage:
        payload["usage"] = {"prompt_tokens": 100, "completion_tokens": 25, "prompt_cache_hit_tokens": 20}
    return payload


def intent(name="spec", entities=None, confidence=0.95):
    return {"intent": name, "entities": entities or {}, "confidence": confidence}


class ClientTests(unittest.TestCase):
    def test_query_rewrite_switch_controls_only_intent_expansion_terms(self):
        from app.agent.tools.knowledge import search_query_for_intent

        message = "TX-20261218-028 这单的样布有色差，你们负责吗？"
        self.assertEqual(search_query_for_intent(message, "quality", False), message)
        enabled = search_query_for_intent(message, "quality", True)
        self.assertTrue(enabled.startswith(message + " "))
        self.assertIn("同一光源", enabled)
        self.assertIn("TX-20261218-028", enabled)

    def make_client(self, payload=None, status=200, configuration=None):
        self.requests = []

        def handle(request):
            self.requests.append(request)
            return httpx.Response(status, json=payload if payload is not None else completion({"body": "请客服核实。", "evidence_refs": []}))

        return DeepSeekClient(configuration or settings(), httpx.MockTransport(handle))

    def test_budget_is_required_and_reserves_cover_retry_and_output_cap(self):
        import time
        client = self.make_client(configuration=settings(deepseek_message_budget_cny=None))
        missing = client.request_stage("compose", "", {}, ReplyPrediction,
            deadline=time.perf_counter() + 10, budget_remaining=None)
        self.assertEqual(missing.error_code, "BUDGET_NOT_CONFIGURED")
        self.assertEqual(self.requests, [])
        client = self.make_client(configuration=settings(deepseek_message_budget_cny="0.000001"))
        exceeded = client.request_stage("compose", "long" * 100, {}, ReplyPrediction,
            deadline=time.perf_counter() + 10, budget_remaining=Decimal("0.000001"))
        self.assertEqual(exceeded.error_code, "BUDGET_EXCEEDED")
        self.assertEqual(self.requests, [])

    def test_retry_usage_and_duplicate_reporting(self):
        import time
        config = settings(deepseek_input_cny_per_million=2, deepseek_cached_input_cny_per_million=1,
                          deepseek_output_cny_per_million=8)
        client = self.make_client(completion({"body": 123}), configuration=config)
        call = client.request_stage("compose", "", {}, ReplyPrediction, deadline=time.perf_counter() + 10, budget_remaining=config.deepseek_message_budget_cny)
        self.assertEqual(len(self.requests), 2)
        first, second = call.attempts()
        self.assertNotEqual(first["call_id"], second["call_id"])
        self.assertEqual(second["attempt"], 2)
        summary = summarize_calls([first, first, second])
        self.assertEqual(summary["input_tokens"], 200)
        self.assertEqual(summary["estimated_cost"], Decimal("0.00076"))
        self.assertEqual(len(summary["metadata"]["calls"]), 2)
        self.assertEqual(client.request_stage("compose", "", {}, ReplyPrediction, deadline=0, budget_remaining=Decimal("1")).error_code, "ROUND_TIMEOUT")
        self.assertEqual(len(self.requests), 2)

    def test_timeout_retry_then_success(self):
        import time
        def respond(request):
            if not seen:
                seen.append(request)
                raise httpx.ReadTimeout("test")
            return httpx.Response(200, json=completion({"body": "核实", "evidence_refs": []}))
        seen = []
        client = DeepSeekClient(settings(), httpx.MockTransport(respond))
        call = client.request_stage("compose", "", {}, ReplyPrediction, deadline=time.perf_counter() + 10, budget_remaining=client.settings.deepseek_message_budget_cny)
        self.assertEqual(call.status, "succeeded")
        self.assertEqual(call.previous[0]["error_code"], "TIMEOUT")
        self.assertEqual(summarize_calls(call.attempts())["metadata"]["unpriced_call_count"], 1)

    def test_mock_has_zero_network_requests(self):
        config = Settings(_env_file=None, ai_mode="mock", deepseek_api_key="test")
        client = self.make_client(configuration=config)
        call = client.request("compose", "system", {}, ReplyPrediction)
        self.assertEqual(call.error_code, "MOCK_MODE")
        self.assertFalse(call.attempted)
        self.assertEqual(self.requests, [])

    def test_live_without_key_falls_back_without_network(self):
        client = self.make_client(configuration=Settings(_env_file=None, ai_mode="live"))
        self.assertEqual(client.request("compose", "system", {}, ReplyPrediction).error_code, "MISSING_API_KEY")
        self.assertEqual(self.requests, [])

    def test_success_validates_json_and_sends_expected_contract(self):
        client = self.make_client()
        call = client.request("compose", "system", {}, ReplyPrediction)
        self.assertEqual(call.status, "succeeded")
        self.assertIsInstance(call.value, ReplyPrediction)
        self.assertEqual(call.model, "deepseek-test-version")
        request = self.requests[0]
        self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer offline-test-secret")
        body = json.loads(request.content)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", body)

    def test_v1_base_url_does_not_duplicate_version(self):
        client = self.make_client(configuration=settings(deepseek_base_url="https://api.deepseek.com/v1/"))
        client.request("compose", "system", {}, ReplyPrediction)
        self.assertEqual(str(self.requests[0].url), "https://api.deepseek.com/v1/chat/completions")

    def test_http_errors_and_redirects_do_not_retry_or_leak_body(self):
        for status in (301, 401, 402, 403, 429, 500, 503):
            with self.subTest(status=status):
                client = self.make_client({"secret": "private-provider-error"}, status)
                with self.assertLogs("app.services.deepseek", level="WARNING") as logs:
                    call = client.request("compose", "system", {}, ReplyPrediction)
                self.assertEqual(call.error_code, f"HTTP_{status}")
                self.assertEqual(len(self.requests), 1)
                self.assertNotIn("private-provider-error", str(logs.output))
                self.assertNotIn("offline-test-secret", str(logs.output))

    def test_timeout_and_network_failure(self):
        for error, code in ((httpx.ReadTimeout("private message"), "TIMEOUT"), (httpx.ConnectError("private message"), "NETWORK_ERROR")):
            def fail(request):
                raise error
            client = DeepSeekClient(settings(), httpx.MockTransport(fail))
            self.assertEqual(client.request("compose", "system", {}, ReplyPrediction).error_code, code)

    def test_truncation_refusal_tool_calls_and_empty_response(self):
        variants = []
        variants.append((completion({"body": "完整但截断", "evidence_refs": []}, finish="length"), "INCOMPLETE_COMPLETION"))
        for key, value, code in (("content", " ", "EMPTY_COMPLETION"), ("tool_calls", [{"name": "create_ticket"}], "UNEXPECTED_COMPLETION"), ("refusal", "blocked", "UNEXPECTED_COMPLETION")):
            payload = completion({"body": "草稿", "evidence_refs": []})
            payload["choices"][0]["message"][key] = value
            variants.append((payload, code))
        for payload, code in variants:
            with self.subTest(code=code):
                call = self.make_client(payload).request("compose", "system", {}, ReplyPrediction)
                self.assertEqual(call.error_code, code)
                self.assertIsNone(call.value)
                self.assertEqual(call.usage.completion_tokens, 25)

    def test_schema_errors_remain_billable_usage(self):
        for value in ([], {"body": "", "evidence_refs": []}, {"body": "ok", "evidence_refs": [], "action": "send"}):
            call = self.make_client(completion(value)).request("compose", "system", {}, ReplyPrediction)
            self.assertEqual(call.error_code, "INVALID_MODEL_OUTPUT")
            self.assertEqual(call.usage.prompt_tokens, 100)

    def test_malformed_provider_response(self):
        for value in ([], {}, {"choices": []}, {"choices": [None]}):
            with self.subTest(value=value):
                call = self.make_client(value).request("compose", "system", {}, ReplyPrediction)
                self.assertEqual(call.error_code, "INVALID_RESPONSE")

    def test_raw_non_json_response(self):
        client = DeepSeekClient(settings(), httpx.MockTransport(lambda request: httpx.Response(200, text="not-json")))
        self.assertEqual(client.request("compose", "system", {}, ReplyPrediction).error_code, "INVALID_RESPONSE")

    def test_intent_schema_rejects_unknown_entities_and_confidence(self):
        for value in (intent("create_ticket"), intent(confidence=2.0), intent(entities={"product_id": "fake"}), intent(entities={"color_code": 42}), intent(entities={"action": "send"})):
            call = self.make_client(completion(value)).request("understand", "system", {}, IntentPrediction)
            self.assertEqual(call.error_code, "INVALID_MODEL_OUTPUT")

    def test_cached_cost_uses_configured_price_snapshot(self):
        config = settings(deepseek_input_cny_per_million="2", deepseek_cached_input_cny_per_million="0.2", deepseek_output_cny_per_million="3")
        call = self.make_client(configuration=config).request("compose", "system", {}, ReplyPrediction)
        self.assertEqual(call.estimated_cost, Decimal("0.000239"))
        self.assertEqual(call.cost_status, "estimated")
        self.assertEqual(call.metadata()["price_snapshot"]["input_cny_per_million"], "2")

    def test_missing_prices_and_usage_are_not_reported_as_free(self):
        config = settings(deepseek_input_cny_per_million=None,
                          deepseek_cached_input_cny_per_million=None,
                          deepseek_output_cny_per_million=None)
        call = self.make_client(configuration=config).request("compose", "system", {}, ReplyPrediction)
        self.assertIsNone(call.estimated_cost)
        self.assertEqual(call.cost_status, "pricing_unconfigured")
        call2 = self.make_client(completion({"body": "核实", "evidence_refs": []}, usage=False)).request("compose", "system", {}, ReplyPrediction)
        self.assertEqual(call2.cost_status, "usage_unknown")
        summary = summarize_calls([call.metadata(), call2.metadata()])
        self.assertEqual(summary["input_tokens"], 100)
        self.assertEqual(summary["metadata"]["unpriced_call_count"], 2)
        self.assertFalse(summary["metadata"]["usage_is_complete"])

    def test_official_cny_peak_example(self):
        config = settings(deepseek_input_cny_per_million="2", deepseek_cached_input_cny_per_million="0.04", deepseek_output_cny_per_million="8")
        payload = completion({"body": "核实", "evidence_refs": []})
        payload["usage"] = {"prompt_tokens": 396, "completion_tokens": 41, "prompt_cache_hit_tokens": 128}
        call = self.make_client(payload, configuration=config).request("compose", "system", {}, ReplyPrediction)
        self.assertEqual(call.estimated_cost, Decimal("0.00086912"))
        self.assertEqual(call.metadata()["currency"], "CNY")

    def test_legacy_price_keys_are_not_reinterpreted_as_cny(self):
        config = settings(deepseek_input_cost_per_million="0.30", deepseek_output_cost_per_million="1.20",
                          deepseek_input_cny_per_million=None,
                          deepseek_cached_input_cny_per_million=None,
                          deepseek_output_cny_per_million=None)
        self.assertIsNone(config.deepseek_input_cny_per_million)
        self.assertIsNone(config.deepseek_output_cny_per_million)

    def test_secret_is_masked_in_settings_and_metadata(self):
        call = self.make_client().request("compose", "system", {}, ReplyPrediction)
        self.assertNotIn("offline-test-secret", repr(settings()))
        self.assertNotIn("offline-test-secret", json.dumps(call.metadata()))

    def test_configuration_validation(self):
        for kw in ({"deepseek_timeout_seconds": 0}, {"deepseek_message_budget_cny": 0}, {"deepseek_max_tokens": -1}, {"deepseek_temperature": 3}, {"deepseek_base_url": "http://insecure.example"}, {"deepseek_base_url": "https://user:secret@example.com"}):
            with self.subTest(kw=kw), self.assertRaises(ValidationError):
                settings(**kw)
        self.assertIsNone(settings(deepseek_input_cny_per_million="").deepseek_input_cny_per_million)


class WorkflowTests(unittest.TestCase):
    def execute(self, text="JX-220 的克重和成分？", *, configuration=None, predicted_intent=None, body="成分为 100% 棉。", refs=None, owner="ai", transport_status=200, knowledge=True,
                policy=None, plan=None, rows=None, knowledge_body=None):
        self.configuration = configuration or settings()
        self.db = MagicMock()
        self.db.scalar.return_value = SimpleNamespace(available_quantity=Decimal("1280"), updated_at=datetime(2026, 12, 24, tzinfo=timezone.utc))
        if rows is not None:
            self.db.scalar.side_effect = rows
        from app.services.specifications import extract
        spec = knowledge_body or "成分为 100% 棉，克重 220 克/平方米。"
        version = SimpleNamespace(version=1, body=spec, product_id="JX-220", visibility="public",
                                  trust_level="authoritative", facts=extract(spec))
        document = SimpleNamespace(id="K01", title="JX-220 规格")
        self.db.execute.return_value.all.return_value = [(version, document, None, version.body)] if knowledge else []
        self.requests = []

        def handle(request):
            self.requests.append(request)
            data = json.loads(json.loads(request.content)["messages"][1]["content"])
            value = predicted_intent if "rule_entities" in data else {"body": body, "evidence_refs": refs if refs is not None else ["K01@1"]}
            if "allowed_tools" in data:
                value = plan
            return httpx.Response(transport_status, json=completion(value))

        client = DeepSeekClient(self.configuration, httpx.MockTransport(handle))
        now = datetime(2026, 12, 24, tzinfo=timezone.utc)
        self.initial_state = {
            "batch": SimpleNamespace(id=uuid4(), initial_time=now, timezone="Asia/Shanghai", configuration={}),
            "message": SimpleNamespace(id="MSG-TEST", content=text),
            "conversation": SimpleNamespace(id="CV-TEST", owner_mode=owner, customer_id="C01", pending_context={}),
            "intent": "other", "entities": {}, "route": "review", "risk_level": "medium",
            "required_queries": [], "evidence_refs": [], "evidence": [], "trace_events": [], "llm_calls": [],
        }
        if policy is not None:
            self.initial_state["batch"].policy = policy
        with patch("app.services.agent_workflow.get_settings", return_value=self.configuration), patch("app.services.deepseek.DeepSeekClient", return_value=client), patch("app.services.knowledge_search.encode_texts", return_value=None):
            return build_workflow(self.db).invoke(self.initial_state)

    def test_stock_clarification_requires_an_exact_product_name(self):
        from app.services.conversation_memory import decide

        ctx = {"status": "waiting_clarification", "intent": "stock",
               "missing_slots": ["product_id"], "entities": {"color_code": "19-4024"}}
        for text in ("纯棉精梳汗布有色差", "不是纯棉精梳汗布", "纯棉精梳汗布和速干网眼布", "汗布"):
            with self.subTest(text=text):
                self.assertEqual(decide(text, ctx, _entities(text)), ({}, "unrelated"))
        name = "纯棉精梳汗布"
        self.assertEqual(decide(name, {}, _entities(name)), ({}, "empty"))
        self.assertEqual(decide(name, ctx, _entities(name)), ({"color_code": "19-4024"}, "fill"))

    def test_graphs_keep_request_sessions_separate(self):
        self.execute("JX-220 19-4024库存")
        second_db = MagicMock()
        second_db.scalar.return_value = None
        first = build_workflow(self.db, runtime=self.configuration)
        second = build_workflow(second_db, runtime=self.configuration)
        self.db.scalar.reset_mock()
        missing = second.invoke(self.initial_state)
        available = first.invoke(self.initial_state)
        self.assertEqual(missing["evidence"][0]["status"], "not_found")
        self.assertEqual(available["evidence"][0]["available_quantity"], "1280")
        self.db.scalar.assert_called_once()
        second_db.scalar.assert_called_once()

    def test_plan_trace_preserves_skipped_step(self):
        result = self.execute("JX-220 19-4024 如果库存超过1280米，再查克重")
        events = result["trace_events"]
        self.assertEqual([e["node"] for e in events], [
            "understand", "route", "plan", "query", "verify_plan", "risk_check", "compose",
        ])
        self.assertEqual(events[3]["input_summary"]["queries"], ["stock"])
        self.assertEqual(events[4]["output_summary"]["step_results"][1]["status"], "condition_not_met")
        self.db.execute.assert_not_called()

    def test_no_evidence_skips_generation_with_review(self):
        result = self.execute("JX-220 克重呢？", knowledge=False)
        self.assertFalse(self.requests)
        self.assertEqual(result["route"], "review")
        self.assertIn("JX-220", result["reply_draft"])
        self.assertIn("需要核实", result["reply_draft"])
        self.assertEqual(result["trace_events"][-1]["output_summary"]["reason_code"], "SPEC_EVIDENCE_MISSING")

    def test_known_product_and_photo_guidance(self):
        result = self.execute("JX-220 能提供哪种欧盟认证？",
            knowledge_body="认证按产品及用途逐项核对。提供面料型号、目标市场和认证名称后交人工确认。",
            body="请提供面料型号、目标市场和认证名称，需人工核实。")
        self.assertNotIn("提供面料型号", result["reply_draft"])
        self.assertIn("目标市场", result["reply_draft"])
        self.assertEqual(result["trace_events"][-1]["output_summary"]["reason_code"], "MODEL_ADJUSTED")
        self.assertEqual(result["route"], "review")
        result = self.execute("我想换掉这批面料，请问要拍什么？",
            knowledge_body="记录订单号、问题描述、照片和样布标签，交客服核实。退换货和赔付须另行确认。",
            body="请提供订单号、问题描述、照片和样布标签，需人工核实。")
        self.assertEqual(result["route"], "review")
        self.assertIn("整体照片", result["reply_draft"])
        self.assertIn("问题部位近照", result["reply_draft"])
        self.assertIn("样布标签", result["reply_draft"])
        self.assertEqual(result["reply_draft"].count("样布标签"), 1)
        self.assertEqual(result["trace_events"][-1]["output_summary"]["adjustment"], "photo")
        unsafe = self.execute("我想换掉这批面料，请问要拍什么？",
            knowledge_body="记录订单号、问题描述、照片和样布标签，交客服核实。退换货和赔付须另行确认。",
            body="请提供订单号、问题描述、照片和样布标签，需人工核实。保证退款。")
        self.assertEqual(unsafe["llm_calls"][-1]["error_code"], "UNSUPPORTED_ACTION_OR_PROMISE")
        self.assertNotIn("保证退款", unsafe["reply_draft"])

    def test_review_drafts_retain_required_next_steps(self):
        blocked = self.execute("没有证据可以宣传低碳环保吗？", knowledge=False, body="已取得低碳认证。")
        self.assertEqual(blocked["route"], "review")
        self.assertIn("暂不能确认", blocked["reply_draft"])
        self.assertFalse(self.requests)
        result = self.execute("样布有色差，你们负责吗？", body="请提供照片由客服核实。", refs=[])
        self.assertEqual(result["llm_calls"][-1]["error_code"], "COLOR_REVIEW_MISMATCH")
        self.assertIn("同一光源", result["reply_draft"])
        self.assertEqual(result["route"], "review")
        result = self.execute("帮我建售后工单", body="请提供订单号、问题描述、照片和样布标签，由客服核实。",
                              knowledge_body="收集订单号、问题描述、照片和样布标签，交客服核实。退换货和赔付须另行确认。")
        self.assertEqual(result["llm_calls"][-1]["error_code"], "TICKET_DRAFT_NOTICE_REQUIRED")
        self.assertIn("工单草稿", result["reply_draft"])
        self.assertEqual(result["route"], "review")

    def test_checklist_model_fallback(self):
        source = "认证按产品及用途逐项核对。提供面料型号、目标市场和认证名称后交人工确认。"
        result = self.execute("JX-220 认证", knowledge_body=source, body="请客服核实面料型号。")
        self.assertEqual(result["route"], "review")
        self.assertEqual(result["llm_calls"][-1]["error_code"], "CHECKLIST_REFERENCE_MISMATCH")
        self.assertIn("目标市场", result["reply_draft"])
        self.assertEqual(result["trace_events"][-1]["output_summary"]["draft_evidence_refs"], ["K01@1"])

    def test_planner_simple_and_policy_bypass(self):
        for text, kind in [("JX-220 19-4024库存", "simple"), ("请转人工", "policy"),
                           ("有库存吗", "simple"), ("库存和交付", "policy")]:
            r = self.execute(text, policy={"planning_enabled": True, "generation_enabled": False})
            self.assertEqual(r["complexity"], kind)
            self.assertNotIn("plan_steps", r)
            self.assertEqual(self.requests, [])

    def test_plan_threshold_and_dependency(self):
        for op, status in [("超过", "condition_not_met"), ("达到", "ok")]:
            r = self.execute(f"JX-220 19-4024 如果库存{op}1280米，再查克重")
            self.assertEqual(r["plan_results"][1]["status"], status)
            self.assertEqual(r["route"], "review")
            self.assertEqual("220 克" in r["reply_draft"], status == "ok")
            self.assertEqual(self.requests, [])
        r = self.execute("JX-220 19-4024 如果库存超过500米再查克重", rows=[None])
        self.assertEqual(r["plan_results"][1]["status"], "dependency_failed")
        self.assertEqual(r["plan_error"], "PLAN_INCOMPLETE")
        self.assertNotIn("220 克", r["reply_draft"])

    def test_plan_order_supplies_stock_parameters(self):
        text = "查订单TX-20261224-001的库存"
        order = SimpleNamespace(id="TX-20261224-001", product_id="JX-220", color_code="19-4024",
                                stage="生产中", estimated_date=None)
        stock = SimpleNamespace(available_quantity=Decimal("100"), updated_at=datetime(2026, 12, 24, tzinfo=timezone.utc))
        r = self.execute(text, rows=[order, stock])
        self.assertEqual(r["entities"]["color_code"], "19-4024")
        self.assertEqual([s["tool"] for s in r["plan_results"]], ["order", "stock"])
        self.assertIn("100 米", r["reply_draft"])
        for query, row in [(text, None), (text + " JX-180", order)]:
            r = self.execute(query, rows=[row])
            self.assertEqual(r["plan_results"][1]["status"], "dependency_failed")
            self.assertEqual(r["route"], "review")
            self.assertNotIn("生产中", r["reply_draft"])

    def test_live_plan_transport_and_validation(self):
        spec = {"tool": "knowledge", "intent": "spec", "depends_on": []}
        stock = {"tool": "stock", "intent": "stock", "depends_on": []}
        text = "JX-220 19-4024库存和克重"
        policy = {"planning_enabled": True, "retry_enabled": False}
        r = self.execute(text, policy=policy, plan={"steps": [spec, stock]})
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(r["llm_calls"][0]["stage"], "plan")
        self.assertEqual(r["plan_results"][0]["tool"], "knowledge")
        self.assertEqual(r["route"], "review")
        self.assertIn("1280 米", r["reply_draft"])
        for invalid, code in [(spec, "PLAN_TOOL_SET_MISMATCH"),
                              (dict(stock, tool="refund"), "INVALID_MODEL_OUTPUT"),
                              (dict(stock, depends_on=[1]), "PLAN_DEPENDENCY_INVALID"),
                              (dict(stock, intent="order"), "PLAN_TOOL_INTENT_MISMATCH"),
                              (dict(stock, product_id="JX-180"), "INVALID_MODEL_OUTPUT")]:
            r = self.execute(text, policy=policy, plan={"steps": [spec, invalid]})
            self.assertEqual(r["plan_error"], code)
            self.assertEqual(r["evidence"], [])
            self.assertEqual(r["route"], "review")
        r = self.execute(text, policy=policy, configuration=settings(deepseek_message_budget_cny="0.000001"))
        self.assertEqual(r["plan_error"], "BUDGET_EXCEEDED")
        self.assertEqual(self.requests, [])

    def test_plan_missing_fields_and_ambiguity(self):
        for text, code in [("库存和克重", "PLAN_MISSING_FIELDS"),
                           ("JX-220 JX-180 19-4024库存和克重", "PLAN_AMBIGUOUS_ENTITY"),
                           ("JX-220 19-4024如果库存足够再查门幅", "PLAN_UNSUPPORTED_CONDITION")]:
            r = self.execute(text, policy={"planning_enabled": True})
            self.assertEqual(r["plan_error"], code)
            self.assertEqual(r["route"], "review")
            self.assertEqual(self.requests, [])

    def test_mock_behavior_has_no_cloud_requests(self):
        result = self.execute(configuration=Settings(_env_file=None, ai_mode="mock"))
        self.assertEqual(result["route"], "auto")
        self.assertEqual(result["llm_calls"], [])
        self.assertEqual(self.requests, [])

    def test_compose_stage_generates_grounded_review_draft(self):
        result = self.execute()
        self.assertEqual(result["reply_draft"], "成分为 100% 棉。")
        self.assertEqual(result["route"], "review")
        self.assertEqual(result["required_queries"], ["knowledge"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(summarize_calls(result["llm_calls"])["mode"], "deepseek")

    def test_understanding_is_opt_in(self):
        config = settings(deepseek_enable_understanding=True)
        result = self.execute("JX-220 洗后总感觉变小", configuration=config,
                              predicted_intent=intent("spec", {"product_id": "JX-220"}))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(summarize_calls(result["llm_calls"])["input_tokens"], 200)
        event = next(e for e in result["trace_events"] if e["node"] == "understand")
        self.assertEqual(event["output_summary"]["intent_source"], "model")

    def test_selective_understanding_skips_clear_rules_and_explicit_handoff(self):
        config = settings(deepseek_enable_understanding=True)
        for text, reason in (("JX-220 门幅是多少？", "RULE_CONFIDENT"),
                             ("JX-220 19-4024 还有库存吗？", "RULE_CONFIDENT"),
                             ("请转人工", "EXPLICIT_HANDOFF")):
            result = self.execute(text, configuration=config,
                                  predicted_intent=intent("greeting"))
            event = next(e for e in result["trace_events"] if e["node"] == "understand")
            self.assertEqual(event["output_summary"]["model_skipped"], reason)
            self.assertEqual(event["output_summary"]["intent_source"], "rules")
            self.assertFalse(any(c["stage"] == "understand" for c in result["llm_calls"]))
            self.assertFalse(any("rule_entities" in json.loads(json.loads(r.content)["messages"][1]["content"])
                                 for r in self.requests))

    def test_inventory_is_deterministic_without_compose_call(self):
        result = self.execute("JX-220，色号19-4024，还有多少现货？")
        self.assertEqual(result["route"], "auto")
        self.assertEqual(result["required_queries"], ["stock"])
        self.assertIn("1280", result["reply_draft"])
        self.assertIn("更新时间", result["reply_draft"])
        self.assertEqual(self.requests, [])

    def test_human_owned_conversation_makes_no_model_or_business_calls(self):
        for owner in ("human", "pending_takeover"):
            result = self.execute(owner=owner, configuration=settings(deepseek_enable_understanding=True))
            self.assertEqual(result["route"], "handoff")
            self.assertIsNone(result["reply_draft"])
            self.assertEqual(result["required_queries"], [])
            self.assertEqual(self.requests, [])
            self.db.execute.assert_not_called()

    def test_human_copilot_generates_internal_suggestion_without_business_query(self):
        result = self.execute("JX-220 的成分和克重是多少？", owner="human_copilot")
        self.assertEqual(result["route"], "human_only")
        self.assertIn("建议客服", result["reply_draft"])
        self.assertEqual(result["required_queries"], [])
        self.assertEqual(self.requests, [])

    def test_model_cannot_trigger_inventory_without_explicit_request(self):
        result = self.execute("JX-220 洗后总感觉变小",
                              configuration=settings(deepseek_enable_understanding=True),
                              predicted_intent=intent("stock", {"product_id": "JX-220"}))
        self.assertEqual(result["intent"], "other")
        self.assertNotIn("stock", result["required_queries"])
        self.assertEqual(result["llm_calls"][0]["error_code"], "STOCK_INTENT_REQUIRED")

    def test_model_cannot_invent_order_or_product_identifiers(self):
        result = self.execute("JX-220 洗后总感觉变小",
                              configuration=settings(deepseek_enable_understanding=True),
                              predicted_intent=intent("order", {"order_id": "TX-20261224-999"}))
        self.assertEqual(result["intent"], "other")
        self.assertNotIn("order_id", result["entities"])
        self.assertEqual(result["llm_calls"][0]["error_code"], "UNGROUNDED_ENTITY")

    def test_model_cannot_downgrade_quality_risk(self):
        result = self.execute("JX-220 质量有色差投诉", configuration=settings(deepseek_enable_understanding=True), predicted_intent=intent("greeting"), body="请客服复核样布。", refs=[])
        self.assertEqual(result["intent"], "quality")
        self.assertEqual(result["route"], "review")
        self.assertFalse(any(c["stage"] == "understand" for c in result["llm_calls"]))
        event = next(e for e in result["trace_events"] if e["node"] == "understand")
        self.assertEqual(event["output_summary"]["model_skipped"], "RULE_CONFIDENT")

    def test_quality_fallback_keeps_color_review_context(self):
        result = self.execute(
            "JX-220 色号 19-4024 样布偏紫，请转技术质检复核。",
            configuration=settings(deepseek_enable_understanding=True),
            predicted_intent=intent("quality"), body="保证这是染色问题。", refs=[],
        )
        self.assertEqual(result["intent"], "quality")
        self.assertIn("确认样与留样", result["reply_draft"])
        self.assertNotIn("同时提出多个问题", result["reply_draft"])

    def test_quality_draft_requests_evidence_for_color_and_shrinkage(self):
        configuration = Settings(_env_file=None, ai_mode="mock")
        for text, required in (
            ("这单的样布有色差，你们负责吗？", ("同一光源", "对比图", "复核")),
            ("我水洗完感觉缩水了，是不是不合格？", ("洗涤条件", "测试前后尺寸", "复核")),
        ):
            with self.subTest(text=text):
                result = self.execute(text, configuration=configuration)
                for phrase in required:
                    self.assertIn(phrase, result["reply_draft"])
                self.assertEqual(result["route"], "review")

    def test_mixed_delivery_and_after_sales_keep_actionable_review_context(self):
        configuration = Settings(_env_file=None, ai_mode="mock")
        delivery = self.execute(
            "JX-400 的 19-0303 能保证明早到吗？顺便查下还有几米。",
            configuration=configuration,
        )
        self.assertIn("需人工确认", delivery["reply_draft"])
        self.assertIn("stock", delivery["required_queries"])
        self.assertNotIn("同时提出了多个问题", delivery["reply_draft"])

        after_sales = self.execute(
            "我想换掉这批面料，请问要拍什么？",
            configuration=configuration,
        )
        self.assertEqual(after_sales["additional_intents"], [])
        self.assertIn("照片", after_sales["reply_draft"])
        self.assertIn("样布标签", after_sales["reply_draft"])

    def test_low_confidence_uses_rules(self):
        result = self.execute("JX-220 洗后总感觉变小",
                              configuration=settings(deepseek_enable_understanding=True),
                              predicted_intent=intent("greeting", confidence=0.2))
        self.assertEqual(result["intent"], "other")
        self.assertEqual(result["llm_calls"][0]["error_code"], "LOW_CONFIDENCE")
        self.assertEqual(result["route"], "review")
        self.assertEqual(len(result["llm_calls"]), 1)

    def test_bad_generated_replies_fall_back_and_keep_token_usage(self):
        for body, refs, error in (
            ("已创建工单并发送。", ["K01@1"], "UNSUPPORTED_ACTION_OR_PROMISE"),
            ("保证明天到货。", ["K01@1"], "UNSUPPORTED_ACTION_OR_PROMISE"),
            ("成分为 999% 棉。", ["K01@1"], "UNSUPPORTED_NUMERIC_CLAIM"),
            ("正常规格", ["K99@1"], "UNKNOWN_EVIDENCE_REFERENCE"),
            ("正常规格", [], "EVIDENCE_REFERENCE_REQUIRED"),
        ):
            with self.subTest(error=error):
                result = self.execute(body=body, refs=refs)
                self.assertEqual(result["llm_calls"][0]["error_code"], error)
                self.assertNotEqual(result["reply_draft"], body)
                self.assertEqual(summarize_calls(result["llm_calls"])["input_tokens"], 100)
                self.assertEqual(result["trace_events"][-1]["status"], "degraded")

    def test_failed_understanding_never_auto_sends_or_continues_spending(self):
        for status, count in [(401, 1), (402, 1), (503, 2)]:
            result = self.execute("JX-220 洗后总感觉变小", configuration=settings(deepseek_enable_understanding=True),
                                  transport_status=status)
            self.assertEqual(result["route"], "review")
            self.assertEqual(len(self.requests), count)
            self.assertEqual(len(result["trace_events"][0]["output_summary"]["attempts"]), count)

    def test_live_model_calls_are_blocked_without_a_message_budget(self):
        result = self.execute(configuration=settings(deepseek_message_budget_cny=None))
        self.assertEqual(self.requests, [])
        self.assertEqual(result["llm_calls"][0]["error_code"], "BUDGET_NOT_CONFIGURED")
        self.assertEqual(result["route"], "review")

    def test_cloud_failure_keeps_rule_draft(self):
        result = self.execute(transport_status=429)
        self.assertIn("100%", result["reply_draft"])
        self.assertEqual(result["route"], "review")
        self.assertEqual(summarize_calls(result["llm_calls"])["mode"], "deepseek_fallback")

    def test_explicit_handoff_and_missing_parameters_skip_generation(self):
        for text in ("请转人工", "还有多少库存", "请问面料规格"):
            with self.subTest(text=text):
                result = self.execute(text)
                self.assertEqual(self.requests, [])
                self.assertEqual(result["required_queries"], [])

    def test_entity_extraction_accepts_chinese_adjacent_identifiers(self):
        self.assertEqual(_entities("查询JX-220色号19-4024订单TX-20261224-001"), {"product_id": "JX-220", "color_code": "19-4024", "order_id": "TX-20261224-001"})

    def test_trace_preserves_route_transition_and_accepted_refs(self):
        result = self.execute()
        compose = result["trace_events"][-1]
        self.assertEqual(compose["input_summary"]["route"], "auto")
        self.assertEqual(compose["output_summary"]["route"], "review")
        self.assertEqual(compose["output_summary"]["reason_code"], "MODEL_REVIEW")
        self.assertEqual(compose["output_summary"]["draft_evidence_refs"], ["K01@1"])
        self.assertTrue(all(e["output_summary"]["_duration_us"] >= 0 for e in result["trace_events"]))

    def test_persistence_tracks_accepted_and_rejected_calls_without_raw_responses(self):
        result = self.execute()
        db = MagicMock()
        db.scalar.side_effect = [None, None]
        db.execute.return_value.scalar_one_or_none.return_value = self.initial_state["message"]
        with patch("app.services.agent_workflow.build_workflow") as build:
            build.return_value.invoke.return_value = result
            run = run_message(db, self.initial_state["batch"], self.initial_state["message"], self.initial_state["conversation"])
        self.assertIsInstance(run, AiRun)
        self.assertEqual(run.input_tokens, 100)
        self.assertEqual(run.model_metadata["cost_status"], "estimated")
        self.assertTrue(any(isinstance(args.args[0], TraceEvent) for args in db.add.call_args_list))
        self.assertNotIn("offline-test-secret", json.dumps(run.model_metadata))

    def test_existing_run_is_reused_without_model_calls(self):
        db = MagicMock()
        prior = SimpleNamespace(id="AR-prior")
        db.scalar.return_value = prior
        with patch("app.services.agent_workflow.build_workflow") as build:
            self.assertIs(run_message(db, SimpleNamespace(id=uuid4()), SimpleNamespace(id="MSG-old"), None), prior)
            build.assert_not_called()

    def test_config_endpoint_is_redacted_and_does_not_verify_network(self):
        with patch("app.api.agent.get_settings", return_value=settings()):
            result = ai_config()
        self.assertTrue(result["configured"])
        self.assertFalse(result["connectivity_verified"])
        self.assertTrue(result["generated_replies_require_review"])
        self.assertTrue(result["budget_configured"])
        self.assertEqual(result["message_budget_cny"], "0.1")
        self.assertEqual(result["rolling_budget_cny"], "10")
        self.assertEqual(result["rolling_budget_days"], 30)
        self.assertNotIn("offline-test-secret", json.dumps(result))

    def test_live_config_requires_rolling_budget(self):
        with patch("app.api.agent.get_settings", return_value=settings(deepseek_rolling_budget_cny=None)):
            result = ai_config()
        self.assertFalse(result["budget_configured"])
        self.assertIsNone(result["rolling_budget_cny"])


if __name__ == "__main__":
    unittest.main()
