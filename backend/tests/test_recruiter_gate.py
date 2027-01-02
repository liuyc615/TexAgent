from unittest.mock import patch

from starlette.requests import Request

from app.core.config import Settings
from app.core.security import recruiter_demo_enabled


def make_request(scheme: str) -> Request:
    return Request({
        "type": "http",
        "scheme": scheme,
        "server": ("demo.example", 443 if scheme == "https" else 80),
        "client": ("127.0.0.1", 12345),
        "method": "GET",
        "path": "/",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"demo.example")],
    })


def test_public_recruiter_gate_does_not_depend_on_model_environment():
    settings = Settings(
        _env_file=None,
        app_env="production",
        recruiter_demo_enabled=True,
        ai_mode="live",
        deepseek_input_cny_per_million=3,
        deepseek_cached_input_cny_per_million="0.05",
        deepseek_output_cny_per_million=10,
        deepseek_message_budget_cny="0.05",
        deepseek_rolling_budget_cny=100,
    )
    assert not settings.deepseek_api_key.get_secret_value()

    with patch("app.core.security.get_settings", return_value=settings):
        assert recruiter_demo_enabled(make_request("https"))
        assert not recruiter_demo_enabled(make_request("http"))
        settings.deepseek_rolling_budget_cny = None
        assert recruiter_demo_enabled(make_request("https"))
        settings.recruiter_demo_enabled = False
        assert not recruiter_demo_enabled(make_request("https"))
