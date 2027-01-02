from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
import numpy as np
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.core.config import Settings
from app.services.embeddings import _OnnxEncoder, encode_texts
from app.services.model_library import Profile, apply_profile, endpoint_allowed, endpoints, folders, normalize
from app.services.deepseek import DeepSeekClient, ReplyPrediction


class BailianTests(TestCase):
    def test_model_configuration_is_ignored_in_environment_sources(self):
        with patch.dict(os.environ, {
            "AI_MODE": "live", "DEEPSEEK_API_KEY": "must-not-load",
            "EMBEDDING_MODE": "local", "RERANKER_MODE": "local",
            "KNOWLEDGE_TOP_K": "9", "DATABASE_URL": "postgresql://example/db",
        }):
            settings = Settings(_env_file=None)
        self.assertEqual(settings.ai_mode, "mock")
        self.assertFalse(settings.deepseek_api_key.get_secret_value())
        self.assertEqual(settings.embedding_mode, "mock")
        self.assertEqual(settings.reranker_mode, "off")
        self.assertEqual(settings.knowledge_top_k, 5)
        self.assertEqual(settings.database_url, "postgresql://example/db")

    def test_model_configuration_uses_explicit_runtime_values(self):
        settings = Settings(_env_file=None, ai_mode="live", deepseek_api_key="runtime-only")
        self.assertEqual(settings.ai_mode, "live")
        self.assertEqual(settings.deepseek_api_key.get_secret_value(), "runtime-only")

    def test_profile_encrypts_key_and_restricts_endpoint(self):
        base = Settings(_env_file=None, model_encryption_key=Fernet.generate_key().decode())
        url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
        form = Profile(provider="bailian", kind="chat", name="百炼", model="qwen-plus",
                       endpoint=url, key="fixture-bailian-key", input_price=1, cached_price=0.1,
                       output_price=2, message_budget=0.05, rolling_budget=10)
        saved = normalize(base, form, None)
        self.assertNotIn("fixture-bailian-key", str(saved))
        runtime = apply_profile(base, saved)
        self.assertEqual(runtime.chat_provider, "bailian")
        self.assertEqual(runtime.deepseek_base_url, url)
        self.assertEqual(runtime.deepseek_api_key.get_secret_value(), "fixture-bailian-key")
        self.assertEqual(runtime.ai_mode, "live")
        with self.assertRaises(HTTPException):
            normalize(base, form.model_copy(update={"endpoint": "https://other.invalid/v1"}), None)
        with self.assertRaises(HTTPException):
            normalize(base, form.model_copy(update={"kind": "embedding"}), None)
        workspace = "https://llm-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
        self.assertNotIn(workspace, endpoints(base, "bailian"))
        self.assertTrue(endpoint_allowed("bailian", workspace))
        self.assertFalse(endpoint_allowed("bailian", "http://127.0.0.1:8000/compatible-mode/v1"))
        self.assertFalse(endpoint_allowed("bailian", "https://example.invalid/compatible-mode/v1"))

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
        self.base = Settings(_env_file=None, ai_mode="live", model_encryption_key=Fernet.generate_key().decode())
        self.form = Profile(provider="openai", name="test", kind="embedding", model="embed",
                            endpoint="https://api.openai.com/v1", key="fixture", input_price=1,
                            message_budget=1, rolling_budget=100)
        self.saved = normalize(self.base, self.form, None)
        self.runtime = apply_profile(self.base, self.saved)

    def test_endpoint_change_requires_new_secret(self):
        edit = Profile(**{**self.form.model_dump(), "key": "", "endpoint": "https://other.invalid/v1"})
        with self.assertRaises(HTTPException):
            normalize(self.base, edit, self.saved)
        self.assertEqual(apply_profile(self.base.model_copy(update={"ai_mode": "mock"}), self.saved).embedding_endpoint,
                         self.form.endpoint)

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


class LocalOnnxEmbeddingTests(TestCase):
    def test_cls_embedding_is_normalized_without_torch(self):
        class Input:
            def __init__(self, name):
                self.name = name

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            def get_inputs(self):
                return [Input("input_ids"), Input("attention_mask"), Input("token_type_ids")]

            def run(self, _outputs, _feed):
                return [np.asarray([[[3.0, 4.0], [9.0, 9.0]]], dtype=np.float32)]

        def tokenizer(_path, **_kwargs):
            return lambda _texts, **_options: {
                "input_ids": np.asarray([[101, 102]]),
                "attention_mask": np.asarray([[1, 1]]),
                "token_type_ids": np.asarray([[0, 0]]),
            }

        with TemporaryDirectory() as temporary, patch(
            "transformers.BertTokenizer.from_pretrained", side_effect=tokenizer
        ), patch("onnxruntime.InferenceSession", Session):
            encoder = _OnnxEncoder(Path(temporary))
            actual = encoder.encode(["测试"])[0]
            self.assertAlmostEqual(actual[0], 0.6, places=6)
            self.assertAlmostEqual(actual[1], 0.8, places=6)

    def test_model_catalog_accepts_onnx_embedding_assets(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            embedding = root / "bge-small-zh-v1.5"
            embedding.mkdir()
            (embedding / "config.json").touch()
            (embedding / "model.onnx").touch()
            (embedding / "vocab.txt").touch()
            reranker = root / "bge-reranker-base"
            reranker.mkdir()
            (reranker / "model_int8.onnx").touch()
            with patch("app.services.model_library.ROOT", root):
                self.assertEqual(folders("embedding"), ["bge-small-zh-v1.5"])
                self.assertEqual(folders("reranker"), ["bge-reranker-base"])
