import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, SecretStr
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import COOKIE, PASSWORDS, check_write, demo_enabled, digest, local_development, now, password_matches, recruiter_demo_enabled
from app.db.models import Account, LoginSession
from app.db.session import get_db
from app.dependencies.auth import Actor, current_actor, identity
from app.schemas import StrictRequest
from app.services.accounts import Role, demo_account, revoke_all
from app.services.authorization import record

router = APIRouter(tags=["登录与个人账号"])


class Login(StrictRequest):
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=128)


class DemoLogin(StrictRequest):
    role: Role


class ChangePassword(StrictRequest):
    current_password: SecretStr = Field(min_length=1, max_length=128)
    new_password: SecretStr = Field(min_length=12, max_length=128)


@router.get("/auth/options")
def options(request: Request):
    return {"demo_enabled": demo_enabled(request), "recruiter_demo": recruiter_demo_enabled(request)}


@router.get("/me")
def profile(actor: Actor = Depends(current_actor)):
    return {
        "account_id": actor.account.id, "username": actor.account.username,
        "user_id": actor.user.id, "display_name": actor.user.display_name, "role": actor.user.role,
        "system_access": "user:manage" in actor.grants, "permissions": sorted(actor.grants),
        "batch_id": actor.batch.id, "demo": actor.account.password_hash is None,
        "scope": {"agent": "本人及共享队列", "manager": "授权批次"}.get(actor.user.role, "本人获派工单"),
        "expires_at": actor.session.expires_at, "csrf_token": actor.session.csrf_token,
    }


def issue(db: Session, request: Request, response: Response, account: Account):
    token = secrets.token_urlsafe(32)
    lifetime = timedelta(hours=get_settings().session_hours)
    session = LoginSession(token_hash=digest(token), account_id=account.id,
                           csrf_token=secrets.token_urlsafe(32), expires_at=now() + lifetime)
    actor = identity(db, account, session,
                     recruiter=account.password_hash is None and recruiter_demo_enabled(request))
    previous = request.cookies.get(COOKIE)
    if previous:
        old = db.get(LoginSession, digest(previous))
        if old:
            old.revoked_at = now()
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= now()))
    db.add(session)
    account.last_login_at = now()
    db.commit()
    response.set_cookie(COOKIE, token, httponly=True, secure=not local_development(request),
                        samesite="lax", max_age=int(lifetime.total_seconds()))
    return profile(actor)


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response, db: Session = Depends(get_db)):
    check_write(request)
    account = db.scalar(select(Account).where(Account.username == body.username.lower()).with_for_update())
    invalid = HTTPException(401, {"code": "LOGIN_FAILED", "message": "用户名或密码错误，或账号暂不可用"})
    if account and account.locked_until and account.locked_until > now():
        raise invalid
    if not password_matches(account.password_hash if account else None, body.password.get_secret_value()):
        if account and account.password_hash:
            account.failures += 1
            if account.failures >= 5:
                account.locked_until = now() + timedelta(minutes=5)
                account.failures = 0
            db.commit()
        raise invalid
    if not account or not account.active:
        raise invalid
    account.failures = 0
    account.locked_until = None
    return issue(db, request, response, account)


@router.post("/auth/demo")
def demo(body: DemoLogin, request: Request, response: Response, db: Session = Depends(get_db)):
    check_write(request)
    if not (demo_enabled(request) or recruiter_demo_enabled(request)):
        raise HTTPException(403, {"code": "DEMO_DISABLED", "message": "快捷登录入口已关闭"})
    return issue(db, request, response, demo_account(db, body.role))


@router.post("/auth/logout")
def logout(response: Response, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    actor.session.revoked_at = now()
    db.commit()
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.post("/auth/password")
def change_password(body: ChangePassword, response: Response, actor: Actor = Depends(current_actor),
                    db: Session = Depends(get_db)):
    account = db.get(Account, actor.account.id, populate_existing=True, with_for_update=True)
    if not account.password_hash or not password_matches(account.password_hash, body.current_password.get_secret_value()):
        raise HTTPException(403, {"code": "INVALID_PASSWORD", "message": "原密码不正确或该账号不支持修改密码"})
    if body.current_password == body.new_password:
        raise HTTPException(422, {"code": "UNCHANGED_PASSWORD", "message": "请设置与原密码不同的新密码"})
    account.password_hash = PASSWORDS.hash(body.new_password.get_secret_value())
    revoke_all(db, account.id)
    record(db, actor, "password_changed", "account", str(account.id))
    db.commit()
    response.delete_cookie(COOKIE)
    return {"ok": True}
