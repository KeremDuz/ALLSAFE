"""Gateway state machine: accept, scan, decide, deliver. Shared by the worker and tests."""

import smtplib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from allsafe_api.config import Settings
from allsafe_api.email_security.analysis import POLICY_VERSION, Finding, decide, parse_message
from allsafe_api.email_security.engines import (
    EngineReport,
    Envelope,
    clamd_scan,
    phishcatch_urls,
    rspamd_check,
)
from allsafe_api.email_security.models import EmailMessage, EmailRecipient
from allsafe_api.email_security.store import MessageStore
from allsafe_api.models import AuditEvent, utc_now
from allsafe_api.phishcatch.client import PhishCatchClient

MAX_SCAN_ATTEMPTS = 5
MAX_DELIVERY_ATTEMPTS = 5


@dataclass
class Engines:
    """Injectable engine calls, so tests and the lab can replace any of them."""

    rspamd: Callable[[bytes, Envelope], EngineReport]
    clamd: Callable[[bytes], EngineReport]
    phishcatch: Callable[[list[str]], EngineReport]

    @classmethod
    def from_settings(cls, settings: Settings) -> "Engines":
        client = PhishCatchClient(settings)
        return cls(
            rspamd=lambda raw, envelope: rspamd_check(settings, raw, envelope),
            clamd=lambda raw: clamd_scan(settings, raw),
            phishcatch=lambda urls: phishcatch_urls(
                client, urls, settings.email_quarantine_unknown_urls
            ),
        )


def accept_message(
    session_factory: sessionmaker[Session], store: MessageStore, raw: bytes, envelope: Envelope
) -> str:
    """Persist bytes and records; only after this may the SMTP side answer 250."""
    digest = store.put(raw)
    with session_factory() as database, database.begin():
        message = EmailMessage(
            content_sha256=digest,
            size_bytes=len(raw),
            envelope_from=envelope.sender[:320],
            client_address=envelope.client_address[:64],
            client_helo=envelope.client_helo[:255],
            state="received",
            analysis={},
        )
        database.add(message)
        database.flush()
        for address in dict.fromkeys(r.lower()[:320] for r in envelope.recipients):
            database.add(EmailRecipient(message_id=message.id, address=address, state="pending"))
        return message.id


def scan_message(
    session_factory: sessionmaker[Session],
    store: MessageStore,
    settings: Settings,
    engines: Engines,
    message_id: str,
) -> str | None:
    """Scan one received message; returns the verdict, or None if another worker has it."""
    with session_factory() as database, database.begin():
        claimed = database.execute(
            update(EmailMessage)
            .where(EmailMessage.id == message_id, EmailMessage.state.in_(("received", "failed")))
            .values(state="scanning", scan_attempts=EmailMessage.scan_attempts + 1)
        ).rowcount
        if not claimed:
            return None
        message = database.get(EmailMessage, message_id)
        assert message is not None
        recipients = list(
            database.scalars(
                select(EmailRecipient.address).where(EmailRecipient.message_id == message_id)
            )
        )
        envelope = Envelope(
            message.envelope_from, recipients, message.client_address, message.client_helo
        )
        digest, attempts = message.content_sha256, message.scan_attempts
    try:
        raw = store.get(digest)
        parsed = parse_message(raw, settings.email_max_urls)
        reports = {
            "rspamd": engines.rspamd(raw, envelope),
            "clamav": engines.clamd(raw),
            "phishcatch": engines.phishcatch(parsed.urls),
        }
    except Exception:  # noqa: BLE001 - keep the message; a later attempt or a human decides.
        with session_factory() as database, database.begin():
            database.execute(
                update(EmailMessage)
                .where(EmailMessage.id == message_id)
                .values(
                    state="failed" if attempts < MAX_SCAN_ATTEMPTS else "scanned",
                    verdict=None if attempts < MAX_SCAN_ATTEMPTS else "incomplete",
                    last_error="scan_failed",
                )
            )
            if attempts >= MAX_SCAN_ATTEMPTS:
                _set_recipients(database, message_id, "quarantined")
        return None if attempts < MAX_SCAN_ATTEMPTS else "incomplete"

    findings: list[Finding] = [*parsed.findings]
    for report in reports.values():
        findings.extend(report.findings)
    verdict = decide(findings)
    analysis: dict[str, Any] = {
        "findings": [finding.as_dict() for finding in findings],
        "urls": parsed.urls,
        "attachments": [attachment.as_dict() for attachment in parsed.attachments],
        "engines": {name: report.details for name, report in reports.items()},
    }
    with session_factory() as database, database.begin():
        database.execute(
            update(EmailMessage)
            .where(EmailMessage.id == message_id)
            .values(
                state="scanned",
                verdict=verdict,
                policy_version=POLICY_VERSION,
                analysis=analysis,
                header_from=parsed.header_from,
                subject=parsed.subject,
                message_id_header=parsed.message_id,
                last_error=None,
                scanned_at=utc_now(),
            )
        )
        _set_recipients(
            database, message_id, "delivery_queued" if verdict == "clean" else "quarantined"
        )
        database.add(
            AuditEvent(
                event_type="email.scanned",
                actor="email-gateway",
                target_id=message_id,
                details={
                    "verdict": verdict,
                    "policy_version": POLICY_VERSION,
                    "finding_codes": sorted({finding.code for finding in findings}),
                },
            )
        )
    return verdict


def _set_recipients(database: Session, message_id: str, state: str) -> None:
    database.execute(
        update(EmailRecipient)
        .where(EmailRecipient.message_id == message_id, EmailRecipient.state == "pending")
        .values(state=state, updated_at=utc_now())
    )


def deliver_recipient(
    session_factory: sessionmaker[Session],
    store: MessageStore,
    settings: Settings,
    recipient_id: str,
    smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP,
) -> str | None:
    """Send one approved recipient through the reinjection port; returns the new state."""
    with session_factory() as database, database.begin():
        claimed = database.execute(
            update(EmailRecipient)
            .where(
                EmailRecipient.id == recipient_id,
                EmailRecipient.state.in_(("delivery_queued", "release_authorized")),
            )
            .values(
                state="sending",
                delivery_attempts=EmailRecipient.delivery_attempts + 1,
                updated_at=utc_now(),
            )
        ).rowcount
        if not claimed:
            return None
        recipient = database.get(EmailRecipient, recipient_id)
        assert recipient is not None
        message = database.get(EmailMessage, recipient.message_id)
        assert message is not None
        address, sender, digest = recipient.address, message.envelope_from, message.content_sha256
        message_id = message.id
        attempts = recipient.delivery_attempts
    raw = store.get(digest)
    state, error = "delivered", None
    try:
        client = smtp_factory(
            settings.email_reinject_host,
            settings.email_reinject_port,
            timeout=settings.email_engine_timeout_seconds,
        )
    except OSError:
        # Nothing was transmitted: safe to retry later.
        state, error = "delivery_queued", "reinject_unavailable"
    else:
        try:
            with client:
                client.sendmail(sender, [address], raw)
        except smtplib.SMTPResponseException as problem:
            temporary = 400 <= problem.smtp_code < 500
            state = "delivery_queued" if temporary else "delivery_failed"
            error = f"smtp_{problem.smtp_code}"
        except smtplib.SMTPRecipientsRefused as problem:
            code = next(iter(problem.recipients.values()))[0]
            state = "delivery_queued" if 400 <= code < 500 else "delivery_failed"
            error = f"smtp_{code}"
        except (smtplib.SMTPException, OSError):
            # The connection broke during the transaction: the message may have been accepted.
            state, error = "delivery_uncertain", "final_reply_lost"
    if state == "delivery_queued" and attempts >= MAX_DELIVERY_ATTEMPTS:
        state = "delivery_failed"
    with session_factory() as database, database.begin():
        database.execute(
            update(EmailRecipient)
            .where(EmailRecipient.id == recipient_id)
            .values(
                state=state,
                delivery_error=error,
                updated_at=utc_now(),
                delivered_at=utc_now() if state == "delivered" else None,
            )
        )
        database.add(
            AuditEvent(
                event_type=f"email.{state}",
                actor="email-gateway",
                target_id=recipient_id,
                details={"message_id": message_id, "error": error},
            )
        )
    return state


def recover_interrupted(session_factory: sessionmaker[Session]) -> None:
    """After a restart: unfinished scans are retried; unfinished sends are not resent."""
    with session_factory() as database, database.begin():
        database.execute(
            update(EmailMessage)
            .where(EmailMessage.state == "scanning")
            .values(state="failed", last_error="interrupted")
        )
        database.execute(
            update(EmailRecipient)
            .where(EmailRecipient.state == "sending")
            .values(
                state="delivery_uncertain", delivery_error="worker_restarted", updated_at=utc_now()
            )
        )


def pending_work(
    session_factory: sessionmaker[Session], limit: int = 20
) -> tuple[list[str], list[str]]:
    with session_factory() as database:
        messages = list(
            database.scalars(
                select(EmailMessage.id)
                .where(
                    EmailMessage.state.in_(("received", "failed")),
                    EmailMessage.scan_attempts < MAX_SCAN_ATTEMPTS,
                )
                .order_by(EmailMessage.received_at)
                .limit(limit)
            )
        )
        recipients = list(
            database.scalars(
                select(EmailRecipient.id)
                .where(EmailRecipient.state.in_(("delivery_queued", "release_authorized")))
                .order_by(EmailRecipient.updated_at)
                .limit(limit)
            )
        )
    return messages, recipients
