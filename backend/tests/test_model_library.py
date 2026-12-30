from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import httpx
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.core.config import Settings
from app.services.embeddings import encode_texts
from app.services.model_library import Profile, apply_profile, endpoints, normalize
from app.services.deepseek import DeepSeekClient, ReplyPrediction


class BailianTests(TestCase):
    def test_profile_encrypts_key_and_restricts_endpoint(self):
        base = Settings(_env_file=None, model_encryption_key=Fernet.generate_key().decode())
        url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
        form = Profile(provider="bailian", kind="chat", name="百炼", model="qwen-plus",
                       endpoint=url, key="fixture-bailian-key")
        saved = normalize(base, form, None)
        self.assertNotIn("fixture-bailian-key", str(saved))
        runtime = apply_profile(base, saved)
        self.assertEqual(runtime.chat_provider, "bailian")
        self.assertEqual(runtime.deepseek_base_url, url)
        self.assertEqual(runtime.deepseek_api_key.get_secret_value(), "fixture-bailian-key")
        self.assertEqual(runtime.ai_mode, "mock")
        with self.assertRaises(HTTPException):
            normalize(base, form.model_copy(update={"endpoint": "https://other.invalid/v1"}), None)
        with self.assertRaises(HTTPException):
            normalize(base, form.model_copy(update={"kind": "embedding"}), None)
        workspace = "https://llm-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
        self.assertNotIn(workspace, endpoints(base, "bailian"))
        self.assertIn(workspace, endpoints(base.model_copy(update={"model_endpoints": workspace}), "bailian"))

    def test_non_thinking_json_request(self):
        import json

        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={
                "model": "qwen-plus", "choices": [{"finish_reason": "stop", "message": {
                    "content": '{"body":"请客服核实。","evidence_refs":[]}'}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 10},
            })

        settings = Settings(_env_file=None, ai_mode="live", chat_provider="bailian",
                            deepseek_model="qwen-plus", deepseek_api_key="fixture-key",
                            deepseek_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1")
        call = DeepSeekClient(settings, httpx.MockTransport(handle)).request(
            "compose", "返回 JSON", {}, ReplyPrediction)
        self.assertEqual(call.status, "succeeded")
        self.assertEqual(call.provider, "bailian")
        body = json.loads(requests[0].content)
        self.assertFalse(body["enable_thinking"])
        self.assertNotIn("thinking", body)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(str(requests[0].url), settings.deepseek_base_url + "/chat/completions")


class CloudEmbeddingTests(TestCase):
    def setUp(self):
        self.base = Settings(_env_file=None, ai_mode="live", model_encryption_key=Fernet.generate_key().decode(),
                             model_endpoints="https://a.invalid/v1,https://b.invalid/v1")
        self.form = Profile(provider="openai", name="test", kind="embedding", model="embed",
                            endpoint="https://a.invalid/v1", key="fixture", input_price=1,
                            message_budget=1, rolling_budget=100)
        self.saved = normalize(self.base, self.form, None)
        self.runtime = apply_profile(self.base, self.saved)

    def test_endpoint_change_requires_new_secret(self):
        edit = Profile(**{**self.form.model_dump(), "key": "", "endpoint": "https://b.invalid/v1"})
        with self.assertRaises(HTTPException):
            normalize(self.base, edit, self.saved)
        with self.assertRaises(HTTPException):
            apply_profile(self.base.model_copy(update={"ai_mode": "mock"}), self.saved)

    @patch("app.services.embeddings.model_budget.finalize")
    @patch("app.services.embeddings.model_budget.reserve")
    @patch("app.services.embeddings.httpx.Client")
    def test_paid_request(self, client, reserve, finalize):
        send = client.return_value.__enter__.return_value.post
        reserve.return_value = (0, "BUDGET_EXCEEDED")
        self.assertIsNone(encode_texts(["test"], self.runtime))
        send.assert_not_called()
        reserve.return_value = (1, None)
        send.return_value = httpx.Response(200, request=httpx.Request("POST", self.form.endpoint),
            json={"data": [{"index": 0, "embedding": [1.] * 512}], "usage": {"prompt_tokens": 4}})
        self.assertEqual(encode_texts(["test"], self.runtime), [[1.] * 512])
        self.assertEqual(send.call_args.kwargs["json"]["dimensions"], 512)
        self.assertEqual(finalize.call_args.args[1][0]["estimated_cost_cny"], Decimal("0.000004"))
