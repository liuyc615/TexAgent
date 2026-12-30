from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyCookie
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import permissions
from app.core.security import COOKIE, check_write, demo_enabled, digest, now, recruiter_demo_enabled
from app.db.models import Account, DemoBatch, LoginSession, Membership, User
from app.db.session import get_db


@dataclass(frozen=True)
class Actor:
    account: Account
    user: User
    batch: DemoBatch
    session: LoginSession
    recruiter: bool = False

    @property
    def grants(self) -> set[str]:
        grants = permissions(self.user.role, self.user.system_access)
        if self.recruiter:
            return grants - {"user:manage", "batch:create", "batch:restart", "config:write", "knowledge:publish"}
        if self.user.role == "manager" and (self.user.system_access or self.account.password_hash is None):
            grants.add("batch:restart")
        return grants

    def require(self, permission: str) -> None:
        if permission not in self.grants:
            raise HTTPException(403, {"code": "FORBIDDEN", "message": "当前账号没有此操作权限"})


def unauthorized() -> HTTPException:
    return HTTPException(401, {"code": "UNAUTHENTICATED", "message": "请重新登录"})


def identity(db: Session, account: Account, session: LoginSession, batch_id: UUID | None = None,
             *, recruiter: bool = False) -> Actor:
    query = (
        select(User, DemoBatch)
        .join(Membership, (User.batch_id == Membership.batch_id) & (User.id == Membership.user_id))
        .join(DemoBatch, User.batch_id == DemoBatch.id)
        .where(Membership.account_id == account.id, User.active, DemoBatch.status == "active")
    )
    if batch_id is None:
        query = query.where(DemoBatch.purpose == "demo").order_by(
            DemoBatch.configuration.has_key("previous_demo").desc(), DemoBatch.created_at.asc(), DemoBatch.id
        )
    else:
        query = query.where(DemoBatch.id == batch_id)
    row = db.execute(query.limit(1)).first()
    if not row:
        if batch_id is None:
            raise unauthorized()
        raise HTTPException(403, {"code": "BATCH_FORBIDDEN", "message": "无权访问此批次"})
    user, batch = row
    if recruiter:
        from app.services.accounts import DEMO_USERS
        if (batch.purpose != "demo" or account.username != f"demo:{user.role}"
                or DEMO_USERS.get(user.role) != user.id or user.system_access):
            raise unauthorized()
    return Actor(account, user, batch, session, recruiter)


session_cookie = APIKeyCookie(name=COOKIE, scheme_name="Session", auto_error=False)


def current_actor(request: Request, db: Session = Depends(get_db),
                  token: str | None = Depends(session_cookie)) -> Actor:
    if not token:
        raise unauthorized()
    session = db.get(LoginSession, digest(token))
    if not session or session.revoked_at or session.expires_at <= now():
        raise unauthorized()
    account = db.get(Account, session.account_id)
    if not account or not account.active:
        raise unauthorized()
    recruiter = not account.password_hash and not demo_enabled(request)
    if recruiter and not recruiter_demo_enabled(request):
        raise unauthorized()
    check_write(request, session.csrf_token)
    raw = request.path_params.get("batch_id")
    try:
        batch_id = UUID(str(raw)) if raw else None
    except ValueError:
        raise HTTPException(422, {"code": "INVALID_BATCH", "message": "批次格式错误"}) from None
    return identity(db, account, session, batch_id, recruiter=recruiter)


def require(permission: str):
    def authorized(actor: Actor = Depends(current_actor)) -> Actor:
        actor.require(permission)
        return actor
    return authorized
