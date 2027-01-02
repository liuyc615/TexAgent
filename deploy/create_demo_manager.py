from getpass import getpass

from sqlalchemy import select

from app.db.models import Account, Membership, DemoBatch
from app.db.session import SessionLocal
from app.services.accounts import NewAccount, add_account


def main():
    username = input("Manager username: ").strip()
    password = getpass("Password (12-128 characters): ")
    if password != getpass("Repeat password: "):
        raise SystemExit("Passwords do not match")

    with SessionLocal.begin() as db:
        batch = db.scalar(
            select(DemoBatch)
            .join(Membership, Membership.batch_id == DemoBatch.id)
            .join(Account, Membership.account_id == Account.id)
            .where(
                Account.username == "demo:manager",
                DemoBatch.purpose == "demo",
                DemoBatch.status == "active",
            )
            .order_by(
                DemoBatch.configuration.has_key("previous_demo").desc(),
                DemoBatch.created_at.asc(),
                DemoBatch.id,
            )
            .limit(1)
        )
        if batch is None:
            raise SystemExit("Recruiter demo workspace is not active")
        if db.scalar(select(Account.id).where(Account.username == username)):
            raise SystemExit("Username is already in use")
        body = NewAccount(
            username=username,
            display_name="TexAgent Model Manager",
            password=password,
            role="manager",
            system_access=False,
        )
        add_account(db, batch.id, body)

    print("Recruiter demo manager created")


if __name__ == "__main__":
    main()
