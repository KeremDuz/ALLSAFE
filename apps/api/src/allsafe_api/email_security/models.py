"""Gateway messages and per-recipient delivery state.

Only metadata and findings live in the database. The original message bytes stay in
the content-addressed store; the panel never renders them as active content.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from allsafe_api.models import Base, new_id, utc_now

# Message processing: accepted -> scanning -> scanned (or failed, then retried).
MESSAGE_STATES = ("received", "scanning", "scanned", "failed")
# Per-recipient delivery:
#   pending -> quarantined -> release_authorized (a human decision) -> sending -> delivered
#   pending -> delivery_queued (clean by policy)                     -> sending -> delivered
# "sending" is claimed before the SMTP transaction. A worker that restarts finds such rows
# and marks them "delivery_uncertain": the final SMTP reply may have been lost, so they are
# never resent automatically. Temporary refusals before data go back to the queue.
RECIPIENT_STATES = (
    "pending",
    "quarantined",
    "release_authorized",
    "delivery_queued",
    "sending",
    "delivered",
    "delivery_failed",
    "delivery_uncertain",
)
VERDICTS = ("clean", "suspicious", "malicious", "incomplete")


class EmailMessage(Base):
    __tablename__ = "email_messages"
    __table_args__ = (Index("ix_email_messages_received_at", "received_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    envelope_from: Mapped[str] = mapped_column(String(320), nullable=False)
    header_from: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    subject: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    message_id_header: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    client_address: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    client_helo: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="received")
    verdict: Mapped[str | None] = mapped_column(String(16))
    policy_version: Mapped[str | None] = mapped_column(String(32))
    analysis: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    scan_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailRecipient(Base):
    __tablename__ = "email_recipients"
    __table_args__ = (UniqueConstraint("message_id", "address"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    message_id: Mapped[str] = mapped_column(
        ForeignKey("email_messages.id"), nullable=False, index=True
    )
    address: Mapped[str] = mapped_column(String(320), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    released_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    release_reason: Mapped[str | None] = mapped_column(String(500))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    delivery_error: Mapped[str | None] = mapped_column(String(64))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
