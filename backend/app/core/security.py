from datetime import datetime
from hashlib import sha256
from secrets import compare_digest

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import HTTPException, Request

from app.core.timezone import SHANGHAI
from app.core.config import get_settings

COOKIE = "texagent_session"
PASSWORDS = PasswordHasher()
DUMMY_HASH = PASSWORDS.hash("no matching account")
LOCAL = {"127.0.0.1", "::1", "localhost"}


def now() -> datetime:
    return datetime.now(SHANGHAI)


def digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def password_matches(encoded: str | None, password: str) -> bool:
    try:
        return PASSWORDS.verify(encoded or DUMMY_HASH, password) and encoded is not None
    except VerificationError:
        return False


def local_development(request: Request) -> bool:
    return bool(
        get_settings().app_env == "development" and request.client
        and request.client.host in LOCAL and request.url.hostname in LOCAL
    )


def demo_enabled(request: Request) -> bool:
    return get_settings().demo_login_enabled and local_development(request)


def recruiter_demo_enabled(request: Request) -> bool:
    settings = get_settings()
    return (
        settings.recruiter_demo_enabled
        and settings.app_env == "production"
        and settings.ai_mode == "mock"
        and request.url.scheme == "https"
    )


def check_write(request: Request, token: str | None = None) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = request.headers.get("origin")
    valid = request.headers.get("x-texagent") == "1"
    if origin:
        valid = valid and origin == str(request.base_url).rstrip("/")
    if token is not None:
        valid = valid and compare_digest(token.encode(), request.headers.get("x-csrf-token", "").encode())
    if not valid:
        raise HTTPException(403, {"code": "CSRF_REJECTED", "message": "请求校验失败，请刷新后重试"})
