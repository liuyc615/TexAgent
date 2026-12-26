from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Account, Membership, User
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.services.accounts import Access, NewAccount, add_account, revoke_all, validate_access
from app.services.authorization import record

router = APIRouter(tags=["用户管理"])
admin = require("user:manage")


def directory(actor: Actor):
    return (select(Account, User)
            .join(Membership, Membership.account_id == Account.id)
            .join(User, (User.batch_id == Membership.batch_id) & (User.id == Membership.user_id))
            .where(Membership.batch_id == actor.batch.id, Account.password_hash.is_not(None)))


def summary(account: Account, user: User):
    return {"account_id": account.id, "username": account.username, "user_id": user.id,
            "display_name": user.display_name, "active": account.active and user.active,
            "role": user.role, "system_access": user.system_access, "last_login_at": account.last_login_at}


@router.get("/users")
def users(actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    return {"items": [summary(*row) for row in db.execute(directory(actor).order_by(Account.username))]}


@router.post("/users", status_code=201)
def create_user(body: NewAccount, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        account, user = add_account(db, actor.batch.id, body)
        record(db, actor, "account_created", "account", str(account.id),
               {"role": user.role, "system_access": user.system_access, "active": user.active})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, {"code": "USERNAME_USED", "message": "此用户名已被使用"}) from None
    return summary(account, user)


@router.patch("/users/{account_id}")
def update_user(account_id: UUID, body: Access, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    validate_access(body)
    if account_id == actor.account.id:
        raise HTTPException(403, {"code": "SELF_CHANGE", "message": "不能修改自己的权限或启用状态"})
    row = db.execute(directory(actor).where(Account.id == account_id).with_for_update()).first()
    if not row:
        raise HTTPException(404, {"code": "USER_NOT_FOUND", "message": "账号不存在"})
    account, user = row
    before = {"active": account.active, "role": user.role, "system_access": user.system_access}
    # Role changes also apply to secondary batches provisioned by this account.
    related = db.scalars(select(User).join(
        Membership, (User.batch_id == Membership.batch_id) & (User.id == Membership.user_id)
    ).where(Membership.account_id == account.id, Membership.batch_id != actor.batch.id))
    for member in related:
        member.role, member.active, member.system_access = body.role, body.active, False
    user.role = body.role
    user.system_access = body.system_access
    account.active = user.active = body.active
    revoke_all(db, account.id)
    record(db, actor, "account_updated", "account", str(account.id),
           {"before": before, "after": body.model_dump()})
    db.commit()
    return summary(account, user)
