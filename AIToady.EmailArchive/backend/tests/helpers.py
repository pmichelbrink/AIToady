from email.message import EmailMessage
from pathlib import Path


def make_message(msg_id: str, subject: str, body: str, sender: str = "Alice <alice@example.com>",
                 to: str = "Bob <bob@example.com>", date: str = "Mon, 01 Jan 2024 10:00:00 +0000",
                 in_reply_to: str | None = None, references: str | None = None,
                 attachment: tuple[str, bytes] | None = None, html: str | None = None,
                 labels: str | None = None, headers: dict[str, str] | None = None) -> EmailMessage:
    msg = EmailMessage()
    for name, value in (headers or {}).items():
        msg[name] = value
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = date
    if msg_id:
        msg["Message-ID"] = msg_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    if labels:
        msg["X-Gmail-Labels"] = labels
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    if attachment:
        msg.add_attachment(attachment[1], maintype="application", subtype="pdf", filename=attachment[0])
    return msg


def write_mbox(path: Path, messages: list[EmailMessage]) -> Path:
    with open(path, "wb") as f:
        for m in messages:
            f.write(b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\n")
            data = m.as_bytes().replace(b"\r\n", b"\n")
            # mboxrd escaping of body lines that start with "From "
            lines = [b">" + line if line.lstrip(b">").startswith(b"From ") else line
                     for line in data.split(b"\n")]
            f.write(b"\n".join(lines).rstrip(b"\n") + b"\n\n")
    return path
