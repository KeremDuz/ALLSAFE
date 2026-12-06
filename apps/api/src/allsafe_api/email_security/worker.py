"""SMTP content-filter worker: python -m allsafe_api.email_security.worker

Postfix hands every accepted message to this worker (content_filter). The worker answers
250 only after the bytes are fsynced and the records are committed; any failure answers
451 so that Postfix keeps the message in its own queue and retries. A background loop
then scans queued messages and delivers approved recipients through Postfix's
reinjection port, which has no content filter (so no loop) and relays only to the lab
mailbox.
"""

import asyncio
import logging
import signal
import threading
from typing import Any

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, Session, syntax
from aiosmtpd.smtp import Envelope as SmtpEnvelope

from allsafe_api.config import Settings
from allsafe_api.database import build_engine, make_session_factory, prepare_database_directory
from allsafe_api.email_security.engines import Envelope
from allsafe_api.email_security.service import (
    Engines,
    accept_message,
    deliver_recipient,
    pending_work,
    recover_interrupted,
    scan_message,
)
from allsafe_api.email_security.store import MessageStore

LOG = logging.getLogger("allsafe.email")
XFORWARD_ATTRIBUTES = frozenset({"NAME", "ADDR", "PROTO", "HELO"})


class ForwardingSMTP(SMTP):
    """Accept Postfix's XFORWARD so Rspamd sees the original client, not Postfix."""

    @syntax("XFORWARD attribute=value ...")
    async def smtp_XFORWARD(self, arg: str) -> None:
        assert self.session is not None
        forwarded: dict[str, str] = getattr(self.session, "xforward", {})
        for item in arg.split():
            name, _, value = item.partition("=")
            if name.upper() in XFORWARD_ATTRIBUTES and value and value != "[UNAVAILABLE]":
                forwarded[name.upper()] = value[:255]
        self.session.xforward = forwarded  # type: ignore[attr-defined]
        await self.push("250 2.0.0 Ok")


class GatewayController(Controller):
    def factory(self) -> SMTP:
        return ForwardingSMTP(self.handler, **self.SMTP_kwargs)


class GatewayHandler:
    def __init__(self, settings: Settings, session_factory: Any, store: MessageStore) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.store = store

    async def handle_EHLO(
        self,
        server: SMTP,
        session: Session,
        envelope: SmtpEnvelope,
        hostname: str,
        responses: list[str],
    ) -> list[str]:
        session.host_name = hostname
        return [*responses[:-1], "250-XFORWARD NAME ADDR PROTO HELO", responses[-1]]

    async def handle_DATA(self, server: SMTP, session: Session, envelope: SmtpEnvelope) -> str:
        raw = envelope.original_content or b""
        if len(raw) > self.settings.email_max_message_bytes:
            return "552 5.3.4 Message too big"
        forwarded: dict[str, str] = getattr(session, "xforward", {})
        mail_envelope = Envelope(
            sender=str(envelope.mail_from or ""),
            recipients=[str(r) for r in envelope.rcpt_tos],
            client_address=forwarded.get("ADDR", ""),
            client_helo=forwarded.get("HELO", ""),
        )
        try:
            message_id = await asyncio.to_thread(
                accept_message, self.session_factory, self.store, raw, mail_envelope
            )
        except Exception:  # noqa: BLE001 - Postfix keeps the message and retries.
            LOG.exception("could not persist an incoming message")
            return "451 4.3.0 Temporary failure, message kept in the queue"
        return f"250 2.0.0 Ok: queued as {message_id}"


def processing_loop(
    settings: Settings,
    session_factory: Any,
    store: MessageStore,
    engines: Engines,
    stop: threading.Event,
    interval: float = 2.0,
) -> None:
    """One analysis at a time (8 GB laboratory): scan first, then deliver."""
    recover_interrupted(session_factory)
    while not stop.is_set():
        try:
            messages, recipients = pending_work(session_factory)
            for message_id in messages:
                scan_message(session_factory, store, settings, engines, message_id)
            for recipient_id in recipients:
                deliver_recipient(session_factory, store, settings, recipient_id)
        except Exception:  # noqa: BLE001 - keep the loop alive; work stays in the database.
            LOG.exception("email gateway processing failed")
        stop.wait(interval)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = Settings()
    prepare_database_directory(settings.database_url)
    engine = build_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    store = MessageStore(settings.email_store_dir)
    stop = threading.Event()
    worker = threading.Thread(
        target=processing_loop,
        args=(settings, session_factory, store, Engines.from_settings(settings), stop),
        name="email-processing",
        daemon=True,
    )
    controller = GatewayController(
        GatewayHandler(settings, session_factory, store),
        hostname=settings.email_worker_host,
        port=settings.email_worker_port,
        data_size_limit=settings.email_max_message_bytes,
        decode_data=False,
        ident="ALLSAFE email gateway",
    )
    worker.start()
    controller.start()
    LOG.info(
        "email gateway listening on %s:%s", settings.email_worker_host, settings.email_worker_port
    )
    done = threading.Event()
    for name in ("SIGTERM", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: done.set())
    done.wait()
    controller.stop()
    stop.set()
    worker.join(timeout=30)
    engine.dispose()


if __name__ == "__main__":
    main()
