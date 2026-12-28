"""Provision isolated workspaces and bind accounts to batch-local business users."""
from getpass import getpass
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import Field, SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.security import PASSWORDS, now
from app.db.models import Account, LoginSession, Membership, User
from app.db.session import SessionLocal
from app.schemas import CreateBatchRequest, StrictRequest
from app.services.demo_batches import create_batch

DEMO_USERS = {"agent": "CS-01", "manager": "MG-01", "quality": "QA-01", "sales": "SL-01", "planner": "PL-01"}
Role = Literal["agent", "manager", "quality", "sales", "planner"]


class Access(StrictRequest):
    role: Role
    system_access: bool = False
    active: bool = True


class NewAccount(Access):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=50, pattern=r"\S")
    password: SecretStr = Field(min_length=12, max_length=128)


def revoke_all(db: Session, account_id: UUID):
    db.execute(update(LoginSession).where(
        LoginSession.account_id == account_id, LoginSession.revoked_at.is_(None),
    ).values(revoked_at=now()))


def validate_access(body: Access):
    if body.system_access and body.role != "manager":
        raise HTTPException(422, {"code": "INVALID_ACCESS", "message": "仅可向管理层授予系统管理权限"})


def add_account(db: Session, batch_id: UUID, body: NewAccount) -> tuple[Account, User]:
    validate_access(body)
    username = body.username.lower()
    if db.scalar(select(Account.id).where(Account.username == username)):
        raise HTTPException(409, {"code": "USERNAME_USED", "message": "此用户名已被使用"})
    account = Account(username=username, active=body.active, password_hash=PASSWORDS.hash(body.password.get_secret_value()))
    user = User(batch_id=batch_id, id=f"U-{uuid4().hex[:12]}", display_name=body.display_name.strip(),
                active=body.active, role=body.role, system_access=body.system_access)
    db.add_all([account, user])
    db.flush()
    db.add(Membership(account_id=account.id, batch_id=batch_id, user_id=user.id))
    db.flush()
    return account, user


def workspace(db: Session, key: str):
    batch, _ = create_batch(db, CreateBatchRequest(template_id="TEXTILE-DEMO-01", mode="mock", purpose="demo"),
                            key, commit=False)
    return batch


def demo_account(db: Session, role: Role) -> Account:
    username = "demo:" + role
    account = db.scalar(select(Account).where(Account.username == username))
    if account is None:
        # Serialize first use across workers. A demo never joins a password-protected workspace.
        db.execute(select(func.pg_advisory_xact_lock(202612250010)))
        account = db.scalar(select(Account).where(Account.username == username))
        if account is None:
            batch = workspace(db, "auth:local-demo:v1")
            for name, user_id in DEMO_USERS.items():
                entry = Account(id=uuid4(), username="demo:" + name)
                db.add(entry)
                db.flush()
                db.add(Membership(account_id=entry.id, batch_id=batch.id, user_id=user_id))
                if role == name:
                    account = entry
            db.flush()
    if not account or not account.active or account.password_hash is not None:
        raise HTTPException(403, {"code": "DEMO_DISABLED", "message": "快捷登录账号不可用"})
    return account


def bootstrap():
    username = input("首个管理员用户名（3～64 位英文、数字、点、下划线或短横线） ").strip()
    password = getpass("管理员密码（12～128 位） ")
    if password != getpass("请再次输入密码 "):
        raise SystemExit("两次密码不一致")
    try:
        body = NewAccount(username=username, display_name="系统管理员", password=password,
                          role="manager", system_access=True)
    except ValueError:
        raise SystemExit("用户名或密码不符合要求") from None
    with SessionLocal.begin() as db:
        db.execute(select(func.pg_advisory_xact_lock(202612250011)))
        if db.scalar(select(Account.id).where(Account.password_hash.is_not(None)).limit(1)):
            raise SystemExit("已初始化，请由现有管理员创建账号")
        batch = workspace(db, "auth:workspace:v1")
        add_account(db, batch.id, body)
    print("管理员已创建，请登录并在用户管理中创建业务账号。")


if __name__ == "__main__":
    bootstrap()
