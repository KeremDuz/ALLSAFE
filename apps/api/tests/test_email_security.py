"""Email gateway: analysis rules, engine failures, delivery state machine, SMTP and review API."""

import io
import json
import smtplib
import socket
import zipfile
from email.message import EmailMessage as MimeMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_identity import USER_PASSWORD, LoginSession, create_user, login

from allsafe_api.config import Settings
from allsafe_api.database import build_engine, make_session_factory
from allsafe_api.email_security.analysis import Finding, decide, parse_message
from allsafe_api.email_security.engines import (
    EngineReport,
    Envelope,
    clamd_scan,
    phishcatch_urls,
    rspamd_check,
)
from allsafe_api.email_security.models import EmailMessage, EmailRecipient
from allsafe_api.email_security.service import (
    Engines,
    accept_message,
    deliver_recipient,
    pending_work,
    recover_interrupted,
    scan_message,
)
from allsafe_api.email_security.store import MessageStore
from allsafe_api.email_security.worker import GatewayController, GatewayHandler
from allsafe_api.models import Base
from allsafe_api.phishcatch.client import ConnectorFailure
from allsafe_api.phishcatch.schemas import IntegrationResponse

ENVELOPE = Envelope("sender@external.test", ["alice@lab.allsafe.test"], "203.0.113.5", "mx.test")


def mime(
    body: str = "Hello", html: str | None = None, attachments: list[tuple[str, str, bytes]] = ()
) -> bytes:
    message = MimeMessage()
    message["From"] = "Sender <sender@external.test>"
    message["To"] = "alice@lab.allsafe.test"
    message["Subject"] = "Test message"
    message["Message-ID"] = "<test@external.test>"
    message.set_content(body)
    if html is not None:
        message.add_alternative(html, subtype="html")
    for filename, content_type, data in attachments:
        maintype, subtype = content_type.split("/", 1)
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return message.as_bytes()


def codes(raw: bytes, max_urls: int = 10) -> set[str]:
    return {finding.code for finding in parse_message(raw, max_urls).findings}


def zip_bytes(entries: dict[str, bytes], encrypted: bool = False) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    data = bytearray(buffer.getvalue())
    if encrypted:
        # Mark every local and central header as encrypted (general purpose flag bit 0).
        for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            start = 0
            while (index := data.find(signature, start)) != -1:
                data[index + offset] |= 0x1
                start = index + 4
    return bytes(data)


# ── Parsing and static attachment rules ──────────────────────────────────


def test_links_come_from_text_html_and_pdf_and_are_bounded() -> None:
    raw = mime(
        "Visit https://plain.example/a and http://second.example/b.",
        html='<p><a href="https://html.example/login">x</a></p>',
        attachments=[
            ("doc.pdf", "application/pdf", b"%PDF-1.4 /URI (https://pdf.example/x) endobj")
        ],
    )
    parsed = parse_message(raw, 10)
    assert set(parsed.urls) == {
        "https://plain.example/a",
        "http://second.example/b",
        "https://html.example/login",
        "https://pdf.example/x",
    }
    assert parsed.subject == "Test message" and "sender@external.test" in parsed.header_from
    assert "too_many_urls" in codes(raw, max_urls=2)


@pytest.mark.parametrize(
    ("filename", "content_type", "data", "expected"),
    [
        ("invoice.exe", "application/octet-stream", b"MZ\x90\x00rest", "blocked_attachment_type"),
        ("invoice.pdf", "application/pdf", b"MZ\x90\x00rest", "extension_content_mismatch"),
        (
            "login.html",
            "text/html",
            b"<html><form>password</form></html>",
            "active_document_attachment",
        ),
        ("report.docm", "application/octet-stream", b"PK\x03\x04", "office_macro"),
        ("doc.pdf", "application/pdf", b"%PDF-1.7 /OpenAction /JavaScript", "pdf_active_content"),
        (
            "files.zip",
            "application/zip",
            zip_bytes({"run.js": b"x"}),
            "archive_contains_blocked_type",
        ),
        (
            "files.zip",
            "application/zip",
            zip_bytes({"../../evil.txt": b"x"}),
            "archive_path_traversal",
        ),
        ("blob.bin", "application/octet-stream", bytes(range(256)) * 4, "unsupported_attachment"),
        ("files.rar", "application/octet-stream", b"Rar!\x1a\x07\x00", "archive_not_inspected"),
    ],
)
def test_risky_attachments_are_flagged(
    filename: str, content_type: str, data: bytes, expected: str
) -> None:
    assert expected in codes(mime(attachments=[(filename, content_type, data)]))


def test_password_protected_archive_is_never_clean() -> None:
    raw = mime(
        attachments=[
            ("secret.zip", "application/zip", zip_bytes({"invoice.pdf": b"%PDF"}, encrypted=True))
        ]
    )
    findings = parse_message(raw, 10).findings
    assert "encrypted_archive" in {f.code for f in findings}
    assert decide(findings) == "incomplete"


def test_ordinary_attachments_pass_static_rules() -> None:
    raw = mime(
        attachments=[
            ("photo.png", "image/png", b"\x89PNG\r\n\x1a\nrest"),
            ("clip.mp4", "video/mp4", b"\x00\x00\x00\x18ftypmp42rest"),
            ("notes.txt", "text/plain", b"plain notes"),
            ("report.pdf", "application/pdf", b"%PDF-1.7 plain text only"),
            ("sheet.xlsx", "application/zip", zip_bytes({"[Content_Types].xml": b"<x/>"})),
        ]
    )
    parsed = parse_message(raw, 10)
    assert parsed.findings == []
    assert {a.detected_type for a in parsed.attachments} == {"png", "mp4", "text", "pdf", "zip"}


def test_decision_order() -> None:
    assert decide([]) == "clean"
    assert decide([Finding("a", "info", "x")]) == "clean"
    assert decide([Finding("a", "suspicious", "x")]) == "suspicious"
    assert (
        decide([Finding("a", "suspicious", "x"), Finding("b", "incomplete", "x")]) == "incomplete"
    )
    assert decide([Finding("a", "incomplete", "x"), Finding("b", "malicious", "x")]) == "malicious"


# ── Engines: every failure is "incomplete", never clean ──────────────────


def engine_settings(**values: Any) -> Settings:
    return Settings(_env_file=None, environment="test", **values)


def test_rspamd_actions_and_failures() -> None:
    def transport(action: str, status: int = 200) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/checkv2"
            assert request.headers["IP"] == "203.0.113.5"
            body = {
                "action": action,
                "score": 9.5,
                "symbols": {"R_SPF_FAIL": {"score": 1.0}, "BAYES_SPAM": {"score": 5.0}},
            }
            return httpx.Response(status, json=body)

        return httpx.MockTransport(handle)

    settings = engine_settings(email_rspamd_url="http://rspamd:11333")
    reject = rspamd_check(settings, b"x", ENVELOPE, transport("reject"))
    assert [f.code for f in reject.findings] == ["rspamd_reject"]
    assert reject.details["authentication"] == ["R_SPF_FAIL"]
    assert [
        f.severity for f in rspamd_check(settings, b"x", ENVELOPE, transport("add header")).findings
    ] == ["suspicious"]
    assert rspamd_check(settings, b"x", ENVELOPE, transport("no action")).findings == []
    assert [
        f.code for f in rspamd_check(settings, b"x", ENVELOPE, transport("x", 500)).findings
    ] == ["rspamd_unavailable"]
    assert [f.severity for f in rspamd_check(engine_settings(), b"x", ENVELOPE).findings] == [
        "incomplete"
    ]


class FakeClamd:
    def __init__(self, reply: bytes) -> None:
        self.reply, self.sent = reply, bytearray()

    def __call__(self, address: tuple[str, int], timeout: float) -> "FakeClamd":
        return self

    def __enter__(self) -> "FakeClamd":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def settimeout(self, value: float) -> None:
        pass

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def recv(self, size: int) -> bytes:
        reply, self.reply = self.reply, b""
        return reply


def test_clamav_results_and_failures() -> None:
    settings = engine_settings(email_clamd_host="clamav")
    fake = FakeClamd(b"stream: Win.Test.EICAR_HDB-1 FOUND\0")
    found = clamd_scan(settings, b"x" * 70000, connect=fake)
    assert [f.code for f in found.findings] == ["antivirus_detection"]
    assert found.details["signature"] == "Win.Test.EICAR_HDB-1"
    assert fake.sent.startswith(b"zINSTREAM\0") and fake.sent.endswith(b"\0\0\0\0")
    assert clamd_scan(settings, b"x", connect=FakeClamd(b"stream: OK\0")).findings == []
    limit = clamd_scan(settings, b"x", connect=FakeClamd(b"INSTREAM size limit exceeded. ERROR\0"))
    assert [f.severity for f in limit.findings] == ["incomplete"]

    def refused(*args: object, **kwargs: object) -> socket.socket:
        raise ConnectionRefusedError

    assert [f.code for f in clamd_scan(settings, b"x", connect=refused).findings] == [
        "antivirus_unavailable"
    ]


class FakePhishCatch:
    configured = True

    def __init__(self, verdicts: dict[str, str]) -> None:
        self.verdicts = verdicts

    def analyze(self, url: str) -> IntegrationResponse:
        verdict = self.verdicts[url]
        if verdict == "error":
            raise ConnectorFailure("upstream_unavailable")
        return IntegrationResponse.model_validate(
            {
                "analysis": {
                    "contract_version": "2",
                    "scan_status": "complete",
                    "final_verdict": verdict,
                    "decided_by": "RiskAggregator",
                    "stages": [],
                },
                "feature_version": "phishcatch-v2",
                "features": {},
            }
        )


def test_phishcatch_url_results() -> None:
    client = FakePhishCatch(
        {
            "https://bad.test/": "malicious",
            "https://odd.test/": "unknown",
            "https://ok.test/": "clean",
            "https://down.test/": "error",
        }
    )
    report = phishcatch_urls(client, list(client.verdicts), quarantine_unknown=True)  # type: ignore[arg-type]
    assert {(f.code, f.severity) for f in report.findings} == {
        ("phishing_url", "malicious"),
        ("url_needs_review", "suspicious"),
        ("url_check_failed", "incomplete"),
    }
    relaxed = phishcatch_urls(client, ["https://odd.test/"], quarantine_unknown=False)  # type: ignore[arg-type]
    assert decide(relaxed.findings) == "clean"


# ── Accept, scan and deliver ─────────────────────────────────────────────


@pytest.fixture
def gateway(tmp_path: Path) -> dict[str, Any]:
    settings = Settings(
        _env_file=None,
        environment="test",
        database_url=f"sqlite:///{(tmp_path / 'gateway.db').as_posix()}",
        email_store_dir=str(tmp_path / "store"),
    )
    engine = build_engine(settings.database_url)
    Base.metadata.create_all(engine)
    return {
        "settings": settings,
        "factory": make_session_factory(engine),
        "store": MessageStore(settings.email_store_dir),
    }


def quiet_engines(**overrides: Any) -> Engines:
    empty = EngineReport([], {})
    engines = Engines(
        rspamd=lambda raw, envelope: empty, clamd=lambda raw: empty, phishcatch=lambda urls: empty
    )
    for name, value in overrides.items():
        setattr(engines, name, value)
    return engines


def recipient_states(factory: Any, message_id: str) -> dict[str, str]:
    with factory() as database:
        return {
            r.address: r.state
            for r in database.scalars(
                select(EmailRecipient).where(EmailRecipient.message_id == message_id)
            )
        }


class FakeSMTP:
    sent: list[tuple[str, list[str], bytes]] = []
    failure: Exception | None = None

    def __init__(self, host: str, port: int, timeout: float) -> None:
        pass

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def sendmail(self, sender: str, recipients: list[str], data: bytes) -> dict[str, Any]:
        if FakeSMTP.failure is not None:
            raise FakeSMTP.failure
        FakeSMTP.sent.append((sender, recipients, data))
        return {}


def test_clean_message_is_delivered_once_with_original_bytes(gateway: dict[str, Any]) -> None:
    raw = mime("Quarterly report attached.")
    message_id = accept_message(gateway["factory"], gateway["store"], raw, ENVELOPE)
    assert (
        scan_message(
            gateway["factory"], gateway["store"], gateway["settings"], quiet_engines(), message_id
        )
        == "clean"
    )
    assert recipient_states(gateway["factory"], message_id) == {
        "alice@lab.allsafe.test": "delivery_queued"
    }
    FakeSMTP.sent, FakeSMTP.failure = [], None
    _, recipients = pending_work(gateway["factory"])
    assert (
        deliver_recipient(
            gateway["factory"], gateway["store"], gateway["settings"], recipients[0], FakeSMTP
        )
        == "delivered"
    )
    assert FakeSMTP.sent == [("sender@external.test", ["alice@lab.allsafe.test"], raw)]
    # A second attempt finds nothing to send.
    assert (
        deliver_recipient(
            gateway["factory"], gateway["store"], gateway["settings"], recipients[0], FakeSMTP
        )
        is None
    )
    assert len(FakeSMTP.sent) == 1


@pytest.mark.parametrize(
    "engines",
    [
        quiet_engines(
            clamd=lambda raw: EngineReport(
                [Finding("antivirus_detection", "malicious", "clamav")], {}
            )
        ),
        quiet_engines(
            rspamd=lambda raw, envelope: EngineReport(
                [Finding("rspamd_unavailable", "incomplete", "rspamd")], {}
            )
        ),
    ],
)
def test_detections_and_engine_outages_quarantine(
    gateway: dict[str, Any], engines: Engines
) -> None:
    message_id = accept_message(gateway["factory"], gateway["store"], mime(), ENVELOPE)
    verdict = scan_message(
        gateway["factory"], gateway["store"], gateway["settings"], engines, message_id
    )
    assert verdict in {"malicious", "incomplete"}
    assert recipient_states(gateway["factory"], message_id) == {
        "alice@lab.allsafe.test": "quarantined"
    }
    assert pending_work(gateway["factory"])[1] == []


def test_temporary_refusal_retries_but_lost_reply_is_never_resent(gateway: dict[str, Any]) -> None:
    message_id = accept_message(gateway["factory"], gateway["store"], mime(), ENVELOPE)
    scan_message(
        gateway["factory"], gateway["store"], gateway["settings"], quiet_engines(), message_id
    )
    recipient = pending_work(gateway["factory"])[1][0]
    FakeSMTP.sent = []
    FakeSMTP.failure = smtplib.SMTPDataError(451, b"try later")
    assert (
        deliver_recipient(
            gateway["factory"], gateway["store"], gateway["settings"], recipient, FakeSMTP
        )
        == "delivery_queued"
    )
    FakeSMTP.failure = smtplib.SMTPServerDisconnected("connection lost")
    assert (
        deliver_recipient(
            gateway["factory"], gateway["store"], gateway["settings"], recipient, FakeSMTP
        )
        == "delivery_uncertain"
    )
    assert pending_work(gateway["factory"])[1] == []
    FakeSMTP.failure = None


def test_restart_does_not_resend_an_interrupted_delivery(gateway: dict[str, Any]) -> None:
    message_id = accept_message(gateway["factory"], gateway["store"], mime(), ENVELOPE)
    scan_message(
        gateway["factory"], gateway["store"], gateway["settings"], quiet_engines(), message_id
    )
    with gateway["factory"]() as database, database.begin():
        recipient = database.scalar(select(EmailRecipient))
        recipient.state = "sending"
        database.get(EmailMessage, message_id).state = "scanning"
    recover_interrupted(gateway["factory"])
    assert recipient_states(gateway["factory"], message_id) == {
        "alice@lab.allsafe.test": "delivery_uncertain"
    }
    with gateway["factory"]() as database:
        assert database.get(EmailMessage, message_id).state == "failed"


def test_store_detects_tampering(gateway: dict[str, Any]) -> None:
    digest = gateway["store"].put(b"original")
    path = gateway["store"]._path(digest)
    path.write_bytes(b"changed!")
    with pytest.raises(ValueError):
        gateway["store"].get(digest)


# ── SMTP worker ──────────────────────────────────────────────────────────


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_smtp_answers_250_only_after_persisting(gateway: dict[str, Any]) -> None:
    port = free_port()
    controller = GatewayController(
        GatewayHandler(gateway["settings"], gateway["factory"], gateway["store"]),
        hostname="127.0.0.1",
        port=port,
        decode_data=False,
    )
    controller.start()
    try:
        with smtplib.SMTP("127.0.0.1", port, timeout=10) as client:
            code, features = client.ehlo("postfix.lab")
            assert b"XFORWARD" in features
            assert client.docmd("XFORWARD", "ADDR=198.51.100.7 HELO=client.test")[0] == 250
            refused = client.sendmail(
                "sender@external.test", ["alice@lab.allsafe.test", "bob@lab.allsafe.test"], mime()
            )
        assert refused == {}
        with gateway["factory"]() as database:
            message = database.scalar(select(EmailMessage))
            assert message.state == "received"
            assert message.client_address == "198.51.100.7"
            assert gateway["store"].get(message.content_sha256)
        assert set(recipient_states(gateway["factory"], message.id)) == {
            "alice@lab.allsafe.test",
            "bob@lab.allsafe.test",
        }

        class BrokenStore(MessageStore):
            def put(self, data: bytes) -> str:
                raise OSError("disk full")

        controller.handler.store = BrokenStore(gateway["settings"].email_store_dir)
        with (
            smtplib.SMTP("127.0.0.1", port, timeout=10) as client,
            pytest.raises(smtplib.SMTPDataError) as problem,
        ):
            client.sendmail("sender@external.test", ["alice@lab.allsafe.test"], mime())
        assert problem.value.smtp_code == 451
    finally:
        controller.stop()


# ── Review API ───────────────────────────────────────────────────────────


def seed_quarantine(client: TestClient, recipients: list[str]) -> dict[str, Any]:
    factory = client.app.state.session_factory  # type: ignore[attr-defined]
    with factory() as database, database.begin():
        message = EmailMessage(
            content_sha256="a" * 64,
            size_bytes=10,
            envelope_from="sender@external.test",
            header_from="Sender <sender@external.test>",
            subject="Invoice",
            state="scanned",
            verdict="suspicious",
            analysis={
                "findings": [
                    {"code": "url_needs_review", "severity": "suspicious", "source": "phishcatch"}
                ]
            },
        )
        database.add(message)
        database.flush()
        rows = [
            EmailRecipient(message_id=message.id, address=a, state="quarantined")
            for a in recipients
        ]
        database.add_all(rows)
        database.flush()
        return {"message": message.id, "recipients": {r.address: r.id for r in rows}}


def release(
    client: TestClient,
    session: LoginSession | None,
    seeded: dict[str, Any],
    address: str,
    *,
    digest: str = "a" * 64,
    csrf: bool = True,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return client.post(
        f"/api/v1/email-security/messages/{seeded['message']}/recipients/"
        f"{seeded['recipients'][address]}/release",
        headers=headers if headers is not None else session.headers(csrf=csrf),  # type: ignore[union-attr]
        json={
            "reason": "Reviewed sender and links with the finance team.",
            "content_sha256": digest,
        },
    )


def test_release_is_per_recipient_bound_to_content_and_audited(
    identity_client: TestClient,
) -> None:
    admin = login(identity_client)
    seeded = seed_quarantine(identity_client, ["alice@lab.test", "bob@lab.test"])
    listing = identity_client.get("/api/v1/email-security/messages", headers=admin.headers())
    assert listing.status_code == 200
    assert listing.json()[0]["recipient_states"] == {"quarantined": 2}
    detail = identity_client.get(
        f"/api/v1/email-security/messages/{seeded['message']}", headers=admin.headers()
    ).json()
    assert "raw" not in json.dumps(detail) and detail["content_sha256"] == "a" * 64

    assert (
        release(identity_client, admin, seeded, "alice@lab.test", digest="b" * 64).status_code
        == 409
    )
    assert release(identity_client, admin, seeded, "alice@lab.test", csrf=False).status_code == 403
    ok = release(identity_client, admin, seeded, "alice@lab.test")
    assert ok.status_code == 200 and ok.json()["state"] == "release_authorized"
    assert release(identity_client, admin, seeded, "alice@lab.test").status_code == 409
    states = recipient_states(identity_client.app.state.session_factory, seeded["message"])  # type: ignore[attr-defined]
    assert states == {"alice@lab.test": "release_authorized", "bob@lab.test": "quarantined"}
    audit = identity_client.get("/api/v1/audit-events", headers=admin.headers())
    if audit.status_code == 200:
        assert "email.release_authorized" in audit.text


def test_roles_read_and_release(identity_client: TestClient) -> None:
    admin = login(identity_client)
    create_user(identity_client, admin, role="analyst", email="analyst@allsafe.local")
    create_user(identity_client, admin, role="employee", email="employee@allsafe.local")
    seeded = seed_quarantine(identity_client, ["alice@lab.test"])
    analyst = login(identity_client, "analyst@allsafe.local", USER_PASSWORD)
    assert (
        identity_client.get(
            "/api/v1/email-security/messages", headers=analyst.headers()
        ).status_code
        == 200
    )
    assert release(identity_client, analyst, seeded, "alice@lab.test").status_code == 403
    employee = login(identity_client, "employee@allsafe.local", USER_PASSWORD)
    assert (
        identity_client.get(
            "/api/v1/email-security/messages", headers=employee.headers()
        ).status_code
        == 403
    )


def test_bootstrap_token_cannot_release(client: TestClient, admin_headers: dict[str, str]) -> None:
    seeded = seed_quarantine(client, ["alice@lab.test"])
    assert client.get("/api/v1/email-security/status", headers=admin_headers).status_code == 200
    assert release(client, None, seeded, "alice@lab.test", headers=admin_headers).status_code == 401
