"""Message parsing, static attachment rules and the delivery decision.

Everything here is pure and bounded: no network, no extraction to disk, no execution.
Engine results (Rspamd, ClamAV, PhishCatch) arrive as findings from engines.py.
"""

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import urlsplit

POLICY_VERSION = "email-policy-v1"
Severity = Literal["malicious", "suspicious", "incomplete", "info"]

MAX_PARTS = 200
MAX_ARCHIVE_ENTRIES = 1000
MAX_ARCHIVE_UNCOMPRESSED = 200 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
URL_PATTERN = re.compile(r"\bhttps?://[^\s<>\"'()\[\]{}]{3,2000}", re.IGNORECASE)
PDF_ACTIVE = (b"/JavaScript", b"/JS", b"/Launch", b"/EmbeddedFile", b"/OpenAction", b"/AA")
PDF_URI = re.compile(rb"/URI\s*\(([^)]{4,2000})\)")

# Types that run code when opened, or are common malware containers.
BLOCKED_EXTENSIONS = frozenset(
    {
        "exe",
        "scr",
        "com",
        "pif",
        "bat",
        "cmd",
        "js",
        "jse",
        "vbs",
        "vbe",
        "wsf",
        "wsh",
        "hta",
        "ps1",
        "psm1",
        "msi",
        "msp",
        "lnk",
        "iso",
        "img",
        "vhd",
        "vhdx",
        "jar",
        "dll",
        "cpl",
        "reg",
        "chm",
        "appx",
        "msix",
        "application",
        "gadget",
        "inf",
        "sct",
        "url",
    }
)
# Credential-phishing pages often arrive as local HTML/SVG attachments.
ACTIVE_DOCUMENT_EXTENSIONS = frozenset({"html", "htm", "shtml", "xhtml", "svg", "mht", "mhtml"})
MACRO_EXTENSIONS = frozenset({"docm", "dotm", "xlsm", "xltm", "xlam", "pptm", "potm", "ppam"})
TEXT_TYPES = frozenset({"text/plain", "text/csv", "text/calendar", "text/rfc822-headers"})


@dataclass(frozen=True)
class Finding:
    code: str
    severity: Severity
    source: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "source": self.source,
            "detail": self.detail[:300],
        }


@dataclass
class Attachment:
    filename: str
    declared_type: str
    detected_type: str
    size: int
    sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "declared_type": self.declared_type,
            "detected_type": self.detected_type,
            "size": self.size,
            "sha256": self.sha256,
        }


@dataclass
class ParsedMessage:
    header_from: str
    subject: str
    message_id: str
    urls: list[str]
    attachments: list[Attachment]
    findings: list[Finding] = field(default_factory=list)


class _LinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in {"href", "src", "action", "formaction"} and value:
                self.links.append(value.strip())


def _clean_header(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _safe_filename(value: str | None) -> str:
    name = (value or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable() and c not in "\r\n\t")
    return name[:200]


def _extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def detect_type(data: bytes) -> str:
    head = data[:16]
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return "zip"
    if head.startswith(b"MZ"):
        return "pe-executable"
    if head.startswith(b"\x7fELF"):
        return "elf-executable"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole-document"
    if head.startswith(b"Rar!"):
        return "rar"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if head.startswith(b"L\x00\x00\x00\x01\x14\x02\x00"):
        return "windows-shortcut"
    if len(data) > 0x8006 and data[0x8001:0x8006] == b"CD001":
        return "iso-image"
    if data[4:8] == b"ftyp":
        return "mp4"
    if head.startswith(b"\x89PNG"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    sample = data[:2048].lstrip().lower()
    if sample.startswith((b"<!doctype html", b"<html", b"<script", b"<svg", b"<?xml")):
        return "markup"
    try:
        data[:4096].decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "unknown"


def _inspect_zip(name: str, data: bytes, findings: list[Finding]) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            office_open_xml = any(e.filename == "[Content_Types].xml" for e in entries)
            if len(entries) > MAX_ARCHIVE_ENTRIES:
                findings.append(
                    Finding("archive_too_many_entries", "suspicious", "attachment", name)
                )
                return
            total = sum(e.file_size for e in entries)
            packed = max(1, sum(e.compress_size for e in entries))
            if total > MAX_ARCHIVE_UNCOMPRESSED or total / packed > MAX_COMPRESSION_RATIO:
                findings.append(Finding("archive_bomb_risk", "suspicious", "attachment", name))
            for entry in entries:
                inner = entry.filename
                if entry.flag_bits & 0x1:
                    # A password-protected archive cannot be inspected: never clean.
                    findings.append(Finding("encrypted_archive", "incomplete", "attachment", name))
                    break
                if inner.startswith(("/", "\\")) or ".." in inner.replace("\\", "/").split("/"):
                    findings.append(
                        Finding(
                            "archive_path_traversal",
                            "suspicious",
                            "attachment",
                            f"{name}: {inner[:100]}",
                        )
                    )
                extension = _extension(inner)
                if extension in BLOCKED_EXTENSIONS | ACTIVE_DOCUMENT_EXTENSIONS:
                    findings.append(
                        Finding(
                            "archive_contains_blocked_type",
                            "suspicious",
                            "attachment",
                            f"{name}: {inner[:100]}",
                        )
                    )
                if office_open_xml and inner.lower().endswith("vbaproject.bin"):
                    findings.append(Finding("office_macro", "suspicious", "attachment", name))
                if extension in {"zip", "rar", "7z", "gz", "tar"}:
                    findings.append(
                        Finding("nested_archive", "info", "attachment", f"{name}: {inner[:100]}")
                    )
    except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError):
        findings.append(Finding("archive_unreadable", "incomplete", "attachment", name))


def _inspect_attachment(
    name: str, declared: str, data: bytes, findings: list[Finding], urls: list[str]
) -> Attachment:
    detected = detect_type(data)
    extension = _extension(name)
    attachment = Attachment(name, declared, detected, len(data), hashlib.sha256(data).hexdigest())
    label = name or f"({declared})"
    if extension in BLOCKED_EXTENSIONS or detected in {
        "pe-executable",
        "elf-executable",
        "windows-shortcut",
        "iso-image",
    }:
        findings.append(
            Finding("blocked_attachment_type", "suspicious", "attachment", f"{label} [{detected}]")
        )
    if extension in ACTIVE_DOCUMENT_EXTENSIONS or (
        detected == "markup"
        and extension
        not in {
            "xml",
            "txt",
        }
    ):
        findings.append(Finding("active_document_attachment", "suspicious", "attachment", label))
    if extension in MACRO_EXTENSIONS:
        findings.append(Finding("office_macro", "suspicious", "attachment", label))
    expected = {
        "pdf": "pdf",
        "zip": "zip",
        "png": "png",
        "jpg": "jpeg",
        "jpeg": "jpeg",
        "gif": "gif",
        "mp4": "mp4",
        "docx": "zip",
        "xlsx": "zip",
        "pptx": "zip",
        "doc": "ole-document",
        "xls": "ole-document",
        "ppt": "ole-document",
    }
    if extension in expected and detected not in {expected[extension], "unknown"}:
        findings.append(
            Finding(
                "extension_content_mismatch",
                "suspicious",
                "attachment",
                f"{label}: .{extension} is {detected}",
            )
        )
    if detected == "zip":
        _inspect_zip(label, data, findings)
    elif detected == "ole-document" and b"VBA" in data and b"_VBA_PROJECT" in data:
        findings.append(Finding("office_macro", "suspicious", "attachment", label))
    elif detected == "pdf":
        if any(marker in data for marker in PDF_ACTIVE):
            findings.append(Finding("pdf_active_content", "suspicious", "attachment", label))
        for match in PDF_URI.findall(data[: 10 * 1024 * 1024])[:50]:
            urls.append(match.decode("latin-1", errors="ignore"))
    elif detected in {"rar", "7z"}:
        # Archive formats we cannot list statically are left to ClamAV, never assumed clean.
        findings.append(Finding("archive_not_inspected", "incomplete", "attachment", label))
    elif detected == "unknown" and declared not in TEXT_TYPES:
        findings.append(Finding("unsupported_attachment", "incomplete", "attachment", label))
    return attachment


def _normalise_urls(candidates: list[str], limit: int, findings: list[Finding]) -> list[str]:
    seen: list[str] = []
    for candidate in candidates:
        value = candidate.strip().rstrip(".,;:!?")
        try:
            parts = urlsplit(value)
            if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
                continue
        except ValueError:
            continue
        if value not in seen:
            seen.append(value)
    if len(seen) > limit:
        findings.append(
            Finding(
                "too_many_urls",
                "incomplete",
                "urls",
                f"{len(seen)} links; only {limit} were checked",
            )
        )
    return seen[:limit]


def parse_message(raw: bytes, max_urls: int) -> ParsedMessage:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    assert isinstance(message, EmailMessage)
    findings: list[Finding] = []
    url_candidates: list[str] = []
    attachments: list[Attachment] = []
    parts = list(message.walk())
    if len(parts) > MAX_PARTS:
        findings.append(Finding("too_many_parts", "incomplete", "mime", str(len(parts))))
        parts = parts[:MAX_PARTS]
    for part in parts:
        if part.is_multipart():
            continue
        content_type = part.get_content_type()
        disposition = part.get_content_disposition()
        filename = _safe_filename(part.get_filename())
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:  # noqa: BLE001 - malformed transfer encodings are untrusted input.
            findings.append(Finding("undecodable_part", "incomplete", "mime", content_type))
            continue
        is_body_text = content_type in {"text/plain", "text/html"} and disposition != "attachment"
        if is_body_text:
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except LookupError:
                text = payload.decode("utf-8", errors="replace")
            if content_type == "text/html":
                collector = _LinkCollector()
                try:
                    collector.feed(text)
                except Exception:  # noqa: BLE001 - malformed HTML is untrusted input.
                    findings.append(Finding("html_parse_error", "incomplete", "mime", ""))
                url_candidates.extend(collector.links)
            url_candidates.extend(URL_PATTERN.findall(text))
            continue
        attachments.append(
            _inspect_attachment(filename, content_type, payload, findings, url_candidates)
        )
    return ParsedMessage(
        header_from=_clean_header(message.get("From"), 320),
        subject=_clean_header(message.get("Subject"), 300),
        message_id=_clean_header(message.get("Message-ID"), 320),
        urls=_normalise_urls(url_candidates, max_urls, findings),
        attachments=attachments,
        findings=findings,
    )


def decide(findings: list[Finding]) -> str:
    """Malicious > incomplete > suspicious > clean. Only "clean" is delivered automatically."""
    severities = {finding.severity for finding in findings}
    if "malicious" in severities:
        return "malicious"
    if "incomplete" in severities:
        return "incomplete"
    if "suspicious" in severities:
        return "suspicious"
    return "clean"
