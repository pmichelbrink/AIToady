"""Produce the LLM-facing text of an email: no HTML, no quoted replies, no signature.

Signature detection combines three rules:
1. The standard "-- " delimiter line.
2. Known footers: "Sent from my iPhone", "Get Outlook for ...", confidentiality disclaimers.
3. Learned signatures: lines that keep appearing at the end of one sender's messages.
   SignatureStats counts the trailing lines of every message per sender.
"""

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from html.parser import HTMLParser

# HTML -> text ----------------------------------------------------------------------------------

_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table",
               "ul", "ol", "hr", "pre", "section", "article", "header", "footer", "blockquote"}
_SKIP_TAGS = {"script", "style", "head", "title", "noscript"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.current: list[str] = []
        self.current_quoted = False
        self.quote_depth = 0
        self.skip_depth = 0

    def _flush(self) -> None:
        text = " ".join("".join(self.current).split())
        if text or (self.lines and self.lines[-1] != ""):
            self.lines.append(("> " + text if self.current_quoted and text else text))
        self.current = []
        self.current_quoted = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self._flush()
            if tag == "blockquote":
                self.quote_depth += 1
            elif tag == "li":
                self.current.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self._flush()
            if tag == "blockquote":
                self.quote_depth = max(0, self.quote_depth - 1)

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        if data.strip():
            self.current_quoted = self.current_quoted or self.quote_depth > 0
        self.current.append(data)

    def text(self) -> str:
        self._flush()
        return "\n".join(self.lines).strip()


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return re.sub(r"<[^>]+>", " ", html)
    return parser.text()


# Quoted replies --------------------------------------------------------------------------------

_REPLY_HEADERS = [re.compile(p, re.IGNORECASE) for p in (
    r"^\s*On\b.{0,400}\bwrote:\s*$",
    r"^\s*Le\b.{0,400}a\s+écrit\s*:\s*$",
    r"^\s*Am\b.{0,400}schrieb.{0,120}:\s*$",
    r"^\s*El\b.{0,400}escribió:\s*$",
    r"^\s*Op\b.{0,400}schreef.{0,120}:\s*$",
    r"^\s*Il giorno\b.{0,400}ha scritto:\s*$",
    r"^\s*-{2,}\s*Original Message\s*-{2,}\s*$",
    r"^\s*-{2,}\s*Ursprüngliche Nachricht\s*-{2,}\s*$",
    r"^\s*-{2,}\s*Message d'origine\s*-{2,}\s*$",
    r"^\s*-{2,}\s*Mensaje original\s*-{2,}\s*$",
)]
_OUTLOOK_FROM = re.compile(r"^\s*\*?(From|Von|De|Van)\s*:\*?\s*\S", re.IGNORECASE)
_OUTLOOK_FIELD = re.compile(
    r"^\s*\*?(Sent|Date|To|Subject|Cc|Gesendet|An|Betreff|Envoyé|À|Objet|Enviado|Para|Asunto)\s*:",
    re.IGNORECASE)
_UNDERSCORES = re.compile(r"^\s*_{8,}\s*$")


def _is_reply_header(lines: list[str], i: int) -> bool:
    line = lines[i]
    if any(p.match(line) for p in _REPLY_HEADERS):
        return True
    # "On Tue, Jan 2, 2024 at 10:00 AM Jane Doe <jane@example.com>" is often wrapped onto two lines.
    if i + 1 < len(lines) and line.strip().lower().startswith(("on ", "le ", "am ", "el ", "op ")):
        joined = f"{line.strip()} {lines[i + 1].strip()}"
        if any(p.match(joined) for p in _REPLY_HEADERS[:6]):
            return True
    if _OUTLOOK_FROM.match(line):
        fields = sum(1 for nxt in lines[i + 1:i + 7] if _OUTLOOK_FIELD.match(nxt))
        return fields >= 2
    return False


# Forwards --------------------------------------------------------------------------------------
# A forwarded message is content the sender chose to pass on, often not found anywhere else in the
# archive, so it is kept. Quoted replies are earlier messages of the same conversation and are cut.

_FORWARD_MARKERS = [re.compile(p, re.IGNORECASE) for p in (
    r"^\s*-{2,}\s*(Forwarded|Weitergeleitete|Doorgestuurd)\s+(message|Nachricht|bericht)\s*-{2,}\s*$",
    r"^\s*-{2,}\s*Message transf[ée]r[ée]\s*-{2,}\s*$",
    r"^\s*-{2,}\s*Mensaje reenviado\s*-{2,}\s*$",
    r"^\s*Begin forwarded message\s*:\s*$",
    r"^\s*Start of forwarded message\s*:?\s*$",
    r"^\s*-+\s*Forwarded by\b.*$",
)]
# "Fw:", "Fwd:" and their translations, as the first prefix ("Re: Fwd:" is a reply to a forward).
_FORWARD_SUBJECT = re.compile(r"^\s*(fwd?|wg|tr|rv|enc|doorst)\s*:", re.IGNORECASE)
_DASHED_REPLY_HEADER = re.compile(r"^\s*-{2,}\s*On\b.{0,400}\bwrote:\s*$", re.IGNORECASE)  # Yahoo forwards
_QUOTE_PREFIX = re.compile(r"^\s*(>\s?)+")


def is_forward_subject(subject: str | None) -> bool:
    return bool(_FORWARD_SUBJECT.match(subject or ""))


def split_forward(text: str, forward_subject: bool = False) -> tuple[str, str]:
    """Split a body into (the sender's own text, the forwarded message); the second is "" if none.

    A forward starts at a marker such as "---------- Forwarded message ---------". In an email whose
    subject says it is a forward, an Outlook-style header block or quoted (">") text starts it too.
    Without that subject, a reply header ("On ... wrote:") before any marker means a reply, not a forward.
    """
    lines = text.split("\n")
    for i, line in enumerate(lines):
        unquoted = _QUOTE_PREFIX.sub("", line)
        if forward_subject:
            starts = (any(p.match(unquoted) for p in _FORWARD_MARKERS) or _is_reply_header(lines, i)
                      or bool(_DASHED_REPLY_HEADER.match(line)) or line.lstrip().startswith(">"))
        else:
            if i > 0 and _is_reply_header(lines, i):
                return text, ""
            starts = any(p.match(line) for p in _FORWARD_MARKERS)
        if starts:
            start = i - 1 if i > 0 and _UNDERSCORES.match(lines[i - 1]) else i
            forwarded = "\n".join(_QUOTE_PREFIX.sub("", l) for l in lines[start:]).strip()
            return "\n".join(lines[:start]).strip(), forwarded
    return text, ""


def strip_quoted(text: str) -> tuple[str, bool]:
    """Remove the quoted earlier message from a reply. Returns (text, anything_removed)."""
    lines = text.split("\n")
    removed = False
    for i in range(len(lines)):
        if i > 0 and _is_reply_header(lines, i):
            cut = i - 1 if _UNDERSCORES.match(lines[i - 1]) else i
            lines = lines[:cut]
            removed = True
            break
    kept = [line for line in lines if not line.lstrip().startswith(">")]
    removed = removed or len(kept) != len(lines)
    body = "\n".join(kept).strip()
    if not body:  # the whole message was a quote (e.g. a bare forward): keep it as-is
        return text.strip(), False
    return body, removed


# Signatures ------------------------------------------------------------------------------------

_SIG_DELIMITER = re.compile(r"^--\s?$")
_DEVICE_FOOTER = re.compile(
    r"^\s*(Sent from my \S.*|Sent from (Outlook|Mail|Yahoo Mail|Gmail|my mobile)\b.*|"
    r"Get Outlook for \S.*|Sent via \S.*|Sent with \S+ .*|Envoyé de mon \S.*|"
    r"Von meinem \S.* gesendet\.?|Enviado desde mi \S.*)\s*$", re.IGNORECASE)
_DISCLAIMER = re.compile(
    r"^\s*(CONFIDENTIALITY NOTICE|CONFIDENTIALITY:|DISCLAIMER:|"
    r"This (e-?mail|message)( and any (files|attachments)( transmitted with it)?)? "
    r"(is|are|may be|contains?) (confidential|privileged|intended))", re.IGNORECASE)
_TAIL_LINES = 12
_DISCLAIMER_WINDOW = 25


class SignatureStats:
    """Per-sender counts of the lines that end their messages."""

    MIN_MESSAGES = 3
    MIN_SHARE = 0.3

    def __init__(self) -> None:
        self.messages: Counter[str] = Counter()
        self.lines: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.new_messages: Counter[str] = Counter()
        self.new_lines: defaultdict[str, Counter[str]] = defaultdict(Counter)

    @staticmethod
    def normalize(line: str) -> str | None:
        text = " ".join(line.split()).lower()
        return text if 2 <= len(text) <= 200 else None

    def observe(self, sender: str, body: str) -> None:
        if not sender:
            return
        tail = [line for line in body.split("\n") if line.strip()][-_TAIL_LINES:]
        unique = {n for n in (self.normalize(line) for line in tail) if n}
        self.messages[sender] += 1
        self.new_messages[sender] += 1
        for line in unique:
            self.lines[sender][line] += 1
            self.new_lines[sender][line] += 1

    def is_signature_line(self, sender: str, line: str) -> bool:
        total = self.messages.get(sender, 0)
        if total < self.MIN_MESSAGES:
            return False
        normalized = self.normalize(line)
        if not normalized:
            return False
        return self.lines[sender][normalized] >= max(self.MIN_MESSAGES, math.ceil(total * self.MIN_SHARE))

    def take_deltas(self) -> tuple[Counter[str], dict[str, Counter[str]]]:
        messages, lines = self.new_messages, dict(self.new_lines)
        self.new_messages, self.new_lines = Counter(), defaultdict(Counter)
        return messages, lines


def strip_signature(body: str, sender: str, stats: SignatureStats | None) -> tuple[str, str]:
    """Split a (quote-free) body into (text, signature)."""
    lines = body.split("\n")
    cut = len(lines)
    for i in range(1, len(lines)):
        line = lines[i]
        if _SIG_DELIMITER.match(line) or _DEVICE_FOOTER.match(line):
            cut = i
            break
        if i >= len(lines) - _DISCLAIMER_WINDOW and _DISCLAIMER.match(line):
            cut = i
            break

    if stats is not None and sender:
        j = cut - 1
        while j >= 0 and not lines[j].strip():
            j -= 1
        start = j + 1
        while j >= 0 and (not lines[j].strip() or stats.is_signature_line(sender, lines[j])):
            if lines[j].strip():
                start = j
            j -= 1
        if start < cut:
            cut = start

    text = "\n".join(lines[:cut]).rstrip()
    if not text.strip():
        return body.strip(), ""
    return text, "\n".join(lines[cut:]).strip()


# Whole pipeline --------------------------------------------------------------------------------

# Bump when cleaning changes, so conversations extracted earlier are cleaned again (see reclean.py).
CLEAN_VERSION = "2"  # 2: forwarded messages are kept

_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)


@dataclass
class CleanResult:
    text: str
    signature: str
    quoted_removed: bool


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").translate(_INVISIBLE)
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def prepare_body(body_text: str | None, body_html: str | None, subject: str = "") -> tuple[str, str, bool]:
    """Pick the best body and convert it to text. Returns (the sender's own text with quoted replies
    removed, the forwarded message or "", whether quoted text was removed)."""
    if body_text and body_text.strip():
        text = body_text
    elif body_html:
        text = html_to_text(body_html)
    else:
        text = ""
    own, forwarded = split_forward(normalize_text(text), is_forward_subject(subject))
    if not own.strip():
        return "", forwarded, False
    body, quoted = strip_quoted(own)
    return body, forwarded, quoted


def clean_message(body_text: str | None, body_html: str | None, sender: str,
                  stats: SignatureStats | None, observe: bool = False, subject: str = "") -> CleanResult:
    """The text for search and the LLM: the sender's own words without quotes or signature, followed
    by any forwarded message in full."""
    body, forwarded, quoted = prepare_body(body_text, body_html, subject)
    if observe and stats is not None and body:
        stats.observe(sender, body)
    text, signature = strip_signature(body, sender, stats) if body else ("", "")
    if forwarded:
        text = f"{text}\n\n{forwarded}" if text.strip() else forwarded
    return CleanResult(normalize_text(text), signature, quoted)
