"""Append synthetic conversation fixtures to an explicitly selected demo batch.

Run from backend: uv run python scripts/add_customer_conversations.py --batch-id UUID
Existing records are never overwritten. No workflow, model or channel is invoked.
"""

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select

from app.db.models import Contact, ContactIdentity, Conversation, Customer, DemoBatch, Message
from app.db.session import SessionLocal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", required=True, type=UUID)
    args = parser.parse_args()
    fixture = Path(__file__).resolve().parents[2] / "samples/customer-conversations.json"
    payload = json.loads(fixture.read_text(encoding="utf-8"))
    assert payload["synthetic"] is True
    added = skipped = 0
    with SessionLocal.begin() as db:
        batch = db.scalar(select(DemoBatch).where(DemoBatch.id == args.batch_id).with_for_update())
        if not batch or not batch.is_synthetic or batch.purpose != "demo" or batch.status != "active":
            raise ValueError("Target must be an active synthetic demo batch")
        for offset, item in enumerate(payload["customers"]):
            customer_id = item["id"]
            conversation_id = f"DEMO-EXTRA-{customer_id}"
            if db.get(Conversation, (batch.id, conversation_id)):
                skipped += 1
                continue
            # Abort on collisions rather than attach conversations to an unrelated customer.
            if db.get(Customer, (batch.id, customer_id)):
                raise ValueError(f"Customer already exists without matching fixture conversation: {customer_id}")
            contact_id = f"CT-{customer_id}-EXTRA"
            channel = item["channel"]
            account = "WC-DEMO" if channel == "wecom" else "WEB-DEMO"
            db.add(Customer(batch_id=batch.id, id=customer_id, name=item["name"],
                            tier=item["tier"], sales_user_id="SL-01", service_tags=item["tags"]))
            db.flush()
            db.add(Contact(batch_id=batch.id, id=contact_id, customer_id=customer_id,
                           display_name=item["contact"]))
            db.flush()
            identity = ContactIdentity(batch_id=batch.id, contact_id=contact_id, channel=channel,
                                       account=account, external_id=f"{channel}-{customer_id}")
            db.add(identity)
            db.flush()
            # Keep historical fixture messages within the existing business clock.
            start = batch.clock_now - timedelta(minutes=50 - offset * 7)
            messages = item["messages"]
            conversation = Conversation(
                batch_id=batch.id, id=conversation_id, customer_id=customer_id,
                contact_id=contact_id, contact_identity_id=identity.id,
                channel=channel, channel_account=account, status="pending_agent",
                owner_mode="pending_takeover", current_message_version=3,
                created_at=start, last_message_at=start + timedelta(minutes=len(messages) - 1),
            )
            db.add(conversation)
            db.flush()
            inbound_seq = 0
            for index, (direction, content) in enumerate(messages, 1):
                inbound = direction == "inbound"
                inbound_seq += int(inbound)
                message_id = f"{conversation_id}-M{index}"
                db.add(Message(
                    batch_id=batch.id, id=message_id, conversation_id=conversation_id,
                    channel=channel, channel_account=account, direction=direction,
                    inbound_seq=inbound_seq if inbound else None,
                    source_message_id=message_id if inbound else None,
                    status="received" if inbound else "sent", content=content,
                    delivery_context={"synthetic_fixture": True, "source": fixture.name},
                    attachment_refs=[], created_at=start + timedelta(minutes=index - 1),
                ))
            conversation.current_message_version = inbound_seq
            added += 1
        db.flush()
        counts = {model.__tablename__: db.scalar(select(func.count()).select_from(model).where(
            model.batch_id == batch.id)) for model in (Customer, Conversation, Message)}
    print(json.dumps({"added_customers": added, "skipped": skipped, "totals": counts}))


if __name__ == "__main__":
    main()
