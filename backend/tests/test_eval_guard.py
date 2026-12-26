import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.main import app, settings
from app.services.eval_runner import ApiClient


class GuardTests(unittest.TestCase):
    def test_no_login_if_live(self):
        with patch.object(ApiClient, "request", return_value={"ai_mode":"live"}) as call:
            with self.assertRaises(RuntimeError):
                ApiClient("http://localhost")
            call.assert_called_once_with("GET", "/health/evaluation")

    def test_recheck_every_request(self):
        with patch.object(settings, "ai_mode", "live"), TestClient(app) as client:
            result = client.post("/api/v1/demo-batches", headers={"X-TexAgent-Evaluation":"mock"})
            self.assertEqual(result.status_code, 409)
