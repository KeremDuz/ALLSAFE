"""Add email gateway messages and per-recipient quarantine/delivery state."""

import sqlalchemy as sa

from alembic import op

revision: str = "0009_email_gateway"
down_revision: str | None = "0008_teams"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "email_messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("envelope_from", sa.String(320), nullable=False),
        sa.Column("header_from", sa.String(320), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("message_id_header", sa.String(320), nullable=False),
        sa.Column("client_address", sa.String(64), nullable=False),
        sa.Column("client_helo", sa.String(255), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("verdict", sa.String(16)),
        sa.Column("policy_version", sa.String(32)),
        sa.Column("analysis", sa.JSON(), nullable=False),
        sa.Column("scan_attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(64)),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scanned_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_email_messages_received_at", "email_messages", ["received_at"])
    op.create_index("ix_email_messages_content_sha256", "email_messages", ["content_sha256"])
    op.create_table(
        "email_recipients",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("message_id", sa.String(36), sa.ForeignKey("email_messages.id"), nullable=False),
        sa.Column("address", sa.String(320), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("released_by", sa.String(36), sa.ForeignKey("users.id")),
        sa.Column("release_reason", sa.String(500)),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("delivery_attempts", sa.Integer(), nullable=False),
        sa.Column("delivery_error", sa.String(64)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("message_id", "address"),
    )
    op.create_index("ix_email_recipients_message_id", "email_recipients", ["message_id"])
    op.create_index("ix_email_recipients_state", "email_recipients", ["state"])


def downgrade() -> None:
    op.drop_index("ix_email_recipients_state", table_name="email_recipients")
    op.drop_index("ix_email_recipients_message_id", table_name="email_recipients")
    op.drop_table("email_recipients")
    op.drop_index("ix_email_messages_content_sha256", table_name="email_messages")
    op.drop_index("ix_email_messages_received_at", table_name="email_messages")
    op.drop_table("email_messages")
