"""Allow human takeover with AI copilot assistance."""

from alembic import op

revision = "20261225_0008"
down_revision = "20261225_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_conversations_owner_mode", "conversations", type_="check")
    op.create_check_constraint(
        "ck_conversations_owner_mode",
        "conversations",
        "owner_mode IN ('ai', 'pending_takeover', 'human_copilot', 'human')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_conversations_owner_mode", "conversations", type_="check")
    op.create_check_constraint(
        "ck_conversations_owner_mode",
        "conversations",
        "owner_mode IN ('ai', 'pending_takeover', 'human')",
    )
