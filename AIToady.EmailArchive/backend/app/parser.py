"""Turn raw RFC 5322 bytes into a structured message: headers, bodies and attachments."""

import hashlib
import mimetypes
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime

_MSGID_RE = re.compile(r"<([^<>\s]+)>")
# Alternative renderings of the message body that some senders add next to text/html.
BODY_ALTERNATIVE_TYPES = {"text/x-amp-html", "text/watch-html"}


def safe_str(value: object) -> str:
    """Make a string JSON/UTF-8 safe (the email package keeps undecodable bytes as surrogates)."""
    text = value if isinstance(value, str) else str(value)
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


@dataclass
class ParsedAttachment:
    filename: str
    content_type: str
    data: bytes
    content_id: str | None
    disposition: str  # "attachment" or "inline"


@dataclass
class ParsedMessage:
    key: str
    message_id: str | None
    in_reply_to: list[str]
    references: list[str]
    gmail_thread_id: str | None
    date: datetime | None
    date_header: str
    sender: dict | None
    to: list[dict]
    cc: list[dict]
    bcc: list[dict]
    reply_to: list[dict]
    subject: str
    labels: list[str]
    headers: list[list[str]]
    body_text: str | None
    body_html: str | None
    attachments: list[ParsedAttachment] = field(default_factory=list)

    @property
    def sender_address(self) -> str:
        return (self.sender or {}).get("address", "").lower()

    def participant_addresses(self) -> set[str]:
        people = ([self.sender] if self.sender else []) + self.to + self.cc
        return {p["address"].lower() for p in people if p.get("address")}


def _header(msg: EmailMessage, name: str) -> str:
    try:
        value = msg.get(name)
        return safe_str(value) if value is not None else ""
    except Exception:  # malformed header: fall back to the raw value
        for key, raw in msg.raw_items():
            if key.lower() == name.lower():
                return safe_str(raw)
        return ""


def _ids(text: str) -> list[str]:
    found = _MSGID_RE.findall(text)
    if not found and text.strip():
        found = [text.strip()]
    return found


def _addresses(msg: EmailMessage, name: str) -> list[dict]:
    raw = _header(msg, name)
    if not raw:
        return []
    try:
        pairs = getaddresses([raw])
    except Exception:
        return [{"name": raw, "address": ""}]
    return [{"name": safe_str(n), "address": safe_str(a)} for n, a in pairs if n or a]


def _parse_date(header: str, from_line: str) -> datetime | None:
    if header:
        try:
            value = parsedate_to_datetime(header)
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError, IndexError):
            pass
    # mbox separator: "From sender Wed Jan 03 21:41:24 +0000 2024" or "... Wed Jan  3 21:41:24 2024"
    parts = from_line.split()
    for fmt, count in (("%a %b %d %H:%M:%S %z %Y", 6), ("%a %b %d %H:%M:%S %Y", 5)):
        if len(parts) >= count + 1:
            try:
                value = datetime.strptime(" ".join(parts[-count:]), fmt)
                return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def _decode_text(part: EmailMessage) -> str:
    try:
        return safe_str(part.get_content())
    except Exception:
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("latin-1")


def _labels(msg: EmailMessage) -> list[str]:
    raw = _header(msg, "X-Gmail-Labels")
    return [label.strip().strip('"') for label in raw.split(",") if label.strip()] if raw else []


def _default_filename(index: int, content_type: str) -> str:
    return f"attachment-{index}{mimetypes.guess_extension(content_type) or '.bin'}"


def _walk(part: EmailMessage, plain: list[str], html: list[str],
          attachments: list[ParsedAttachment]) -> None:
    ctype = part.get_content_type()
    disposition = part.get_content_disposition()
    try:
        filename = part.get_filename()
    except Exception:
        filename = None

    if ctype == "message/rfc822":
        payload = part.get_payload()
        inner = payload[0] if isinstance(payload, list) and payload else None
        data = inner.as_bytes(policy=policy.default.clone(linesep="\r\n")) if inner is not None else b""
        if not filename and inner is not None:
            subject = re.sub(r'[\\/:*?"<>|\r\n]+', " ", _header(inner, "Subject")).strip()[:80]
            filename = f"{subject or 'forwarded message'}.eml"
        attachments.append(ParsedAttachment(safe_str(filename or "message.eml"), ctype, data,
                                            None, disposition or "attachment"))
        return

    if part.is_multipart():
        for sub in part.iter_parts():
            _walk(sub, plain, html, attachments)
        return

    if ctype in ("text/plain", "text/html") and disposition != "attachment" and not filename:
        (plain if ctype == "text/plain" else html).append(_decode_text(part))
        return
    if ctype in BODY_ALTERNATIVE_TYPES and not filename:
        return  # another rendering of the body (AMP email), not an attachment

    try:
        data = part.get_payload(decode=True) or b""
    except Exception:
        data = b""
    content_id = _header(part, "Content-ID").strip("<> ") or None
    attachments.append(ParsedAttachment(
        safe_str(filename) if filename else _default_filename(len(attachments) + 1, ctype),
        ctype, data, content_id, disposition or ("inline" if content_id else "attachment")))


def parse_message(raw: bytes, from_line: str = "") -> ParsedMessage:
    msg: EmailMessage = message_from_bytes(raw, policy=policy.default)  # type: ignore[assignment]

    plain: list[str] = []
    html: list[str] = []
    attachments: list[ParsedAttachment] = []
    _walk(msg, plain, html, attachments)
    body_text = "\n\n".join(t for t in plain if t.strip()) or None
    body_html = "\n".join(h for h in html if h.strip()) or None

    message_ids = _ids(_header(msg, "Message-ID"))
    message_id = message_ids[0] if message_ids else None
    date_header = _header(msg, "Date")
    sender = (_addresses(msg, "From") or [None])[0]
    subject = _header(msg, "Subject")

    if message_id:
        key = message_id
    else:
        fingerprint = "|".join([date_header, (sender or {}).get("address", ""), subject,
                                (body_text or body_html or "")[:4000]])
        key = "sha:" + hashlib.sha256(fingerprint.encode("utf-8", "replace")).hexdigest()[:40]

    return ParsedMessage(
        key=key,
        message_id=message_id,
        in_reply_to=_ids(_header(msg, "In-Reply-To")),
        references=_ids(_header(msg, "References")),
        gmail_thread_id=_header(msg, "X-GM-THRID").strip() or None,
        date=_parse_date(date_header, from_line),
        date_header=date_header,
        sender=sender,
        to=_addresses(msg, "To"),
        cc=_addresses(msg, "Cc"),
        bcc=_addresses(msg, "Bcc"),
        reply_to=_addresses(msg, "Reply-To"),
        subject=subject,
        labels=_labels(msg),
        headers=[[safe_str(k), safe_str(v)] for k, v in msg.raw_items()],
        body_text=body_text,
        body_html=body_html,
        attachments=attachments,
    )
