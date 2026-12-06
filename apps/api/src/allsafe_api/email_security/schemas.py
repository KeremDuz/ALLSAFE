"""Panel contracts. Message bodies are never returned; only metadata and findings."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from allsafe_api.schemas import RequestModel


class RecipientResponse(BaseModel):
    id: str
    address: str
    state: str
    released_by: str | None
    release_reason: str | None
    released_at: datetime | None
    delivery_attempts: int
    delivery_error: str | None
    delivered_at: datetime | None


class MessageSummary(BaseModel):
    id: str
    received_at: datetime
    envelope_from: str
    header_from: str
    subject: str
    size_bytes: int
    state: str
    verdict: str | None
    recipient_states: dict[str, int]
    finding_codes: list[str]


class MessageDetail(MessageSummary):
    content_sha256: str
    message_id_header: str
    client_address: str
    client_helo: str
    policy_version: str | None
    scanned_at: datetime | None
    scan_attempts: int
    last_error: str | None
    analysis: dict[str, Any]
    recipients: list[RecipientResponse]


class ReleaseRequest(RequestModel):
    reason: str = Field(min_length=10, max_length=500)
    # Binds the decision to the exact content the reviewer saw.
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class GatewayStatus(BaseModel):
    messages: dict[str, int]
    recipients: dict[str, int]
    engines_configured: dict[str, bool]
