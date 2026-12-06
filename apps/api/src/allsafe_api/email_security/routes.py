"""Quarantine review and per-recipient release for authorized humans."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from allsafe_api.database import get_session
from allsafe_api.email_security.models import EmailMessage, EmailRecipient
from allsafe_api.email_security.schemas import (
    GatewayStatus,
    MessageDetail,
    MessageSummary,
    RecipientResponse,
    ReleaseRequest,
)
from allsafe_api.models import AuditEvent, utc_now
from allsafe_api.schemas import as_utc
from allsafe_api.security import Actor, CurrentActor, unauthorized

router = APIRouter(prefix="/api/v1/email-security", tags=["Email security"])
Database = Annotated[Session, Depends(get_session)]
MessageFilter = Literal["all", "quarantined", "delivered", "attention"]


def human(actor: Actor, permission: str) -> None:
    if actor.user is None and permission == "email:release":
        # A release is a human decision; the bootstrap token is not a person.
        raise unauthorized()
    if permission not in actor.permissions:
        raise HTTPException(status_code=403, detail="Permission denied")


def recipient_counts(database: Session, message_ids: list[str]) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {message_id: {} for message_id in message_ids}
    if not message_ids:
        return counts
    rows = database.execute(
        select(EmailRecipient.message_id, EmailRecipient.state, func.count())
        .where(EmailRecipient.message_id.in_(message_ids))
        .group_by(EmailRecipient.message_id, EmailRecipient.state)
    )
    for message_id, state, count in rows:
        counts[message_id][state] = count
    return counts


def summary(message: EmailMessage, states: dict[str, int]) -> MessageSummary:
    findings = (message.analysis or {}).get("findings") or []
    return MessageSummary(
        id=message.id,
        received_at=as_utc(message.received_at),
        envelope_from=message.envelope_from,
        header_from=message.header_from,
        subject=message.subject,
        size_bytes=message.size_bytes,
        state=message.state,
        verdict=message.verdict,
        recipient_states=states,
        finding_codes=sorted({str(item.get("code")) for item in findings if item.get("code")}),
    )


@router.get("/status", response_model=GatewayStatus)
def gateway_status(actor: CurrentActor, database: Database, request: Request) -> GatewayStatus:
    human(actor, "email:read")
    settings = request.app.state.settings
    return GatewayStatus(
        messages=dict(
            database.execute(
                select(EmailMessage.state, func.count()).group_by(EmailMessage.state)
            ).all()
        ),
        recipients=dict(
            database.execute(
                select(EmailRecipient.state, func.count()).group_by(EmailRecipient.state)
            ).all()
        ),
        engines_configured={
            "rspamd": bool(settings.email_rspamd_url),
            "clamav": bool(settings.email_clamd_host),
            "phishcatch": bool(settings.phishcatch_url and settings.phishcatch_integration_key),
        },
    )


@router.get("/messages", response_model=list[MessageSummary])
def list_messages(
    actor: CurrentActor,
    database: Database,
    view: MessageFilter = "attention",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[MessageSummary]:
    human(actor, "email:read")
    query = select(EmailMessage).order_by(EmailMessage.received_at.desc()).limit(limit)
    if view != "all":
        states = {
            "quarantined": ("quarantined",),
            "delivered": ("delivered",),
            # Everything a person should look at: held, failed or uncertain deliveries.
            "attention": ("quarantined", "delivery_failed", "delivery_uncertain"),
        }[view]
        query = query.where(
            EmailMessage.id.in_(
                select(EmailRecipient.message_id).where(EmailRecipient.state.in_(states))
            )
        )
    messages = list(database.scalars(query))
    counts = recipient_counts(database, [message.id for message in messages])
    return [summary(message, counts[message.id]) for message in messages]


@router.get("/messages/{message_id}", response_model=MessageDetail)
def message_detail(message_id: str, actor: CurrentActor, database: Database) -> MessageDetail:
    human(actor, "email:read")
    message = database.get(EmailMessage, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found")
    recipients = list(
        database.scalars(
            select(EmailRecipient)
            .where(EmailRecipient.message_id == message.id)
            .order_by(EmailRecipient.address)
        )
    )
    base = summary(message, recipient_counts(database, [message.id])[message.id])
    return MessageDetail(
        **base.model_dump(),
        content_sha256=message.content_sha256,
        message_id_header=message.message_id_header,
        client_address=message.client_address,
        client_helo=message.client_helo,
        policy_version=message.policy_version,
        scanned_at=as_utc(message.scanned_at),
        scan_attempts=message.scan_attempts,
        last_error=message.last_error,
        analysis=message.analysis or {},
        recipients=[
            RecipientResponse(
                id=r.id,
                address=r.address,
                state=r.state,
                released_by=r.released_by,
                release_reason=r.release_reason,
                released_at=as_utc(r.released_at),
                delivery_attempts=r.delivery_attempts,
                delivery_error=r.delivery_error,
                delivered_at=as_utc(r.delivered_at),
            )
            for r in recipients
        ],
    )


@router.post(
    "/messages/{message_id}/recipients/{recipient_id}/release", response_model=RecipientResponse
)
def release_recipient(
    message_id: str,
    recipient_id: str,
    payload: ReleaseRequest,
    actor: CurrentActor,
    database: Database,
) -> RecipientResponse:
    """Authorize delivery of this exact content to this one original recipient."""
    human(actor, "email:release")
    with database.begin():
        message = database.get(EmailMessage, message_id)
        recipient = database.get(EmailRecipient, recipient_id)
        if message is None or recipient is None or recipient.message_id != message.id:
            raise HTTPException(status_code=404, detail="Recipient not found")
        if message.content_sha256 != payload.content_sha256:
            raise HTTPException(status_code=409, detail="Content changed since it was reviewed")
        # Atomic: only one release can move a recipient out of quarantine.
        released = database.execute(
            update(EmailRecipient)
            .where(EmailRecipient.id == recipient.id, EmailRecipient.state == "quarantined")
            .values(
                state="release_authorized",
                released_by=actor.id,
                release_reason=payload.reason,
                released_at=utc_now(),
                updated_at=utc_now(),
            )
        ).rowcount
        if not released:
            raise HTTPException(status_code=409, detail="Recipient is not in quarantine")
        database.add(
            AuditEvent(
                event_type="email.release_authorized",
                actor=actor.id,
                target_id=recipient.id,
                details={
                    "message_id": message.id,
                    "verdict": message.verdict,
                    "content_sha256": message.content_sha256,
                },
            )
        )
    database.refresh(recipient)
    return RecipientResponse(
        id=recipient.id,
        address=recipient.address,
        state=recipient.state,
        released_by=recipient.released_by,
        release_reason=recipient.release_reason,
        released_at=as_utc(recipient.released_at),
        delivery_attempts=recipient.delivery_attempts,
        delivery_error=recipient.delivery_error,
        delivered_at=as_utc(recipient.delivered_at),
    )
