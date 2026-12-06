"""Adapters for Rspamd, ClamAV and PhishCatch. Each failure becomes an "incomplete" finding.

An engine that is down, slow or misconfigured never lets a message pass as clean.
"""

import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from allsafe_api.config import Settings
from allsafe_api.email_security.analysis import Finding
from allsafe_api.phishcatch.client import ConnectorFailure, PhishCatchClient

CLAMD_CHUNK = 64 * 1024
# Rspamd actions that mean "treat as spam". "reject" is the strongest.
RSPAMD_SPAM_ACTIONS = frozenset({"add header", "rewrite subject", "soft reject", "greylist"})
# Authentication results worth showing to the reviewer (from the default rule set).
RSPAMD_AUTH_SYMBOLS = (
    "R_SPF_ALLOW",
    "R_SPF_FAIL",
    "R_SPF_SOFTFAIL",
    "R_SPF_NA",
    "R_DKIM_ALLOW",
    "R_DKIM_REJECT",
    "R_DKIM_NA",
    "DMARC_POLICY_ALLOW",
    "DMARC_POLICY_REJECT",
    "DMARC_POLICY_QUARANTINE",
    "DMARC_NA",
)


@dataclass(frozen=True)
class Envelope:
    sender: str
    recipients: list[str]
    client_address: str = ""
    client_helo: str = ""


@dataclass
class EngineReport:
    findings: list[Finding]
    details: dict[str, Any]


def rspamd_check(
    settings: Settings, raw: bytes, envelope: Envelope, transport: httpx.BaseTransport | None = None
) -> EngineReport:
    if not settings.email_rspamd_url:
        return EngineReport([Finding("rspamd_unconfigured", "incomplete", "rspamd")], {})
    headers = {"From": envelope.sender or "<>"}
    if envelope.client_address:
        headers["IP"] = envelope.client_address
    if envelope.client_helo:
        headers["Helo"] = envelope.client_helo
    try:
        with httpx.Client(
            timeout=settings.email_engine_timeout_seconds,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        ) as client:
            response = client.post(
                settings.email_rspamd_url.rstrip("/") + "/checkv2",
                content=raw,
                headers=[*headers.items(), *(("Rcpt", r) for r in envelope.recipients)],
            )
        if response.status_code != 200:
            raise ValueError("rspamd_http_error")
        data = response.json()
        action = str(data["action"])
        score = float(data.get("score", 0.0))
        symbols = data.get("symbols") or {}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return EngineReport([Finding("rspamd_unavailable", "incomplete", "rspamd")], {})
    auth = sorted(name for name in RSPAMD_AUTH_SYMBOLS if name in symbols)
    top = sorted(
        ((name, float((value or {}).get("score", 0.0))) for name, value in symbols.items()),
        key=lambda item: -item[1],
    )[:8]
    details = {
        "action": action,
        "score": round(score, 2),
        "authentication": auth,
        "top_symbols": [name for name, _ in top],
    }
    findings: list[Finding] = []
    if action == "reject":
        findings.append(Finding("rspamd_reject", "malicious", "rspamd", f"score {score:.1f}"))
    elif action in RSPAMD_SPAM_ACTIONS:
        findings.append(
            Finding("rspamd_spam", "suspicious", "rspamd", f"{action}, score {score:.1f}")
        )
    return EngineReport(findings, details)


def clamd_scan(
    settings: Settings, raw: bytes, connect: Callable[..., socket.socket] = socket.create_connection
) -> EngineReport:
    """Stream the whole message: ClamAV decodes MIME parts and archives itself."""
    if not settings.email_clamd_host:
        return EngineReport([Finding("antivirus_unconfigured", "incomplete", "clamav")], {})
    timeout = settings.email_engine_timeout_seconds
    try:
        with connect(
            (settings.email_clamd_host, settings.email_clamd_port), timeout=timeout
        ) as conn:
            conn.settimeout(timeout)
            conn.sendall(b"zINSTREAM\0")
            for start in range(0, len(raw), CLAMD_CHUNK):
                chunk = raw[start : start + CLAMD_CHUNK]
                conn.sendall(struct.pack("!L", len(chunk)) + chunk)
            conn.sendall(struct.pack("!L", 0))
            reply = bytearray()
            while not reply.endswith(b"\0") and len(reply) < 4096:
                part = conn.recv(1024)
                if not part:
                    break
                reply.extend(part)
    except OSError:
        return EngineReport([Finding("antivirus_unavailable", "incomplete", "clamav")], {})
    text = reply.rstrip(b"\0").decode("utf-8", errors="replace").strip()
    if text.endswith("FOUND"):
        signature = text.split(":", 1)[-1].removesuffix("FOUND").strip()[:120]
        return EngineReport(
            [Finding("antivirus_detection", "malicious", "clamav", signature)],
            {"result": "found", "signature": signature},
        )
    if text.endswith("OK"):
        return EngineReport([], {"result": "no_detection"})
    # "INSTREAM size limit exceeded", engine errors: the message was not fully scanned.
    return EngineReport(
        [Finding("antivirus_incomplete", "incomplete", "clamav", text[:120])], {"result": "error"}
    )


def phishcatch_urls(
    client: PhishCatchClient, urls: list[str], quarantine_unknown: bool
) -> EngineReport:
    findings: list[Finding] = []
    results: list[dict[str, Any]] = []
    if urls and not client.configured:
        return EngineReport([Finding("phishcatch_unconfigured", "incomplete", "phishcatch")], {})
    for url in urls:
        try:
            analysis = client.analyze(url).analysis
        except ConnectorFailure as problem:
            findings.append(Finding("url_check_failed", "incomplete", "phishcatch", problem.code))
            results.append({"url": url, "verdict": "error", "error": problem.code})
            continue
        results.append(
            {
                "url": url,
                "verdict": analysis.final_verdict,
                "risk_score": analysis.risk_score,
                "decided_by": analysis.decided_by,
            }
        )
        if analysis.final_verdict == "malicious":
            findings.append(Finding("phishing_url", "malicious", "phishcatch", url))
        elif analysis.final_verdict == "unknown":
            findings.append(
                Finding(
                    "url_needs_review",
                    "suspicious" if quarantine_unknown else "info",
                    "phishcatch",
                    url,
                )
            )
    return EngineReport(findings, {"urls": results})
