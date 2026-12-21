"""Search messages by their details: date, sender, recipients, subject, body and attachments.

Two tables in each source's index.db, rewritten whenever a conversation file is saved:
- message_meta: one row per message, with a full-text index (message_fts) on the body.
- attachment_refs: one row per attachment per message.
Sources extracted before these tables existed are indexed from their conversation files.
No LLM is involved.
"""

import logging
import re
import sqlite3
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from .attachments import parse_attachment_query
from .parser import BODY_ALTERNATIVE_TYPES
from .store import Source, get_meta, set_meta
from .subjects import sort_key

log = logging.getLogger(__name__)

INDEX_META_KEY = "details_index_version"
INDEX_VERSION = "4"  # 2: sort keys; 3: AMP body parts excluded; 4: bulk-mail flag

# Headers that mark mail sent to many people or by a machine (newsletters, notifications).
_BULK_PRECEDENCE = {"bulk", "list", "junk"}


def is_bulk(headers: list[list[str]] | None) -> bool:
    for name, value in headers or []:
        key = name.lower()
        if key == "list-unsubscribe":
            return True
        if key == "precedence" and value.strip().lower() in _BULK_PRECEDENCE:
            return True
        if key == "auto-submitted" and value.strip().lower() not in ("", "no"):
            return True
    return False
MAX_LIMIT = 200
SNIPPET_START, SNIPPET_END = "\x02", "\x03"  # highlight markers; the UI turns them into <mark>

_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


# Writing -----------------------------------------------------------------------------------------

def _person(p: dict | None) -> str:
    if not p:
        return ""
    name, address = p.get("name") or "", p.get("address") or ""
    return f"{name} <{address}>" if name and address else name or address


def _utc(value: str | None) -> str | None:
    """Normalize to UTC so dates with different offsets sort and compare correctly."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def write_thread_details(conn: sqlite3.Connection, doc: dict) -> None:
    thread_id = doc["threadId"]
    delete_thread_details(conn, thread_id)
    messages, attachments = [], []
    for m in doc["messages"]:
        sender = m.get("from") or {}
        recipients = ", ".join(_person(p) for p in (m.get("to") or []) + (m.get("cc") or []) + (m.get("bcc") or []))
        subject = m.get("subject") or ""
        # Sources extracted before the parser skipped AMP body parts may still list them.
        files = [a for a in m.get("attachments", []) if (a.get("contentType") or "") not in BODY_ALTERNATIVE_TYPES]
        messages.append((thread_id, m["key"], m.get("date"), _utc(m.get("date")), _person(sender),
                         sender.get("name") or "", (sender.get("address") or "").lower(), recipients,
                         subject, m.get("cleanText") or "", len(files),
                         sort_key(_person(sender)), sort_key(recipients),
                         sort_key(subject, strip_reply_prefix=True), int(is_bulk(m.get("headers")))))
        for a in files:
            attachments.append((thread_id, m["key"], a["sha256"], a["filename"], a["path"].rsplit("/", 1)[-1],
                                a.get("contentType"), a.get("size"), a.get("disposition"),
                                m.get("subject") or doc.get("subject") or "", sender.get("name") or "",
                                (sender.get("address") or "").lower(), m.get("date")))
    conn.executemany("INSERT INTO message_meta(thread_id, message_key, date, date_utc, sender, sender_name, "
                     "sender_address, recipients, subject, body, attachment_count, sender_sort, "
                     "recipients_sort, subject_sort, bulk) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     messages)
    conn.executemany("INSERT INTO attachment_refs(thread_id, message_key, sha256, filename, disk_name, "
                     "content_type, size, disposition, subject, sender_name, sender_address, date) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", attachments)


def delete_thread_details(conn: sqlite3.Connection, thread_id: str) -> None:
    conn.execute("DELETE FROM message_meta WHERE thread_id = ?", (thread_id,))
    conn.execute("DELETE FROM attachment_refs WHERE thread_id = ?", (thread_id,))


def ensure_index(source: Source) -> bool:
    """Build the details tables from the conversation files if they are missing or outdated.

    Returns True if a rebuild ran. Safe to call from several threads; later callers wait.
    """
    with _locks[source.slug]:
        conn = source.connect()
        try:
            if get_meta(conn, INDEX_META_KEY) == INDEX_VERSION:
                return False
            ids = [r[0] for r in conn.execute("SELECT thread_id FROM threads")]
            log.info("Building the details search index for '%s' (%d conversations)", source.name, len(ids))
            conn.execute("DELETE FROM message_meta")
            conn.execute("DELETE FROM attachment_refs")
            for i, thread_id in enumerate(ids, 1):
                doc = source.load_thread(thread_id)
                if doc is not None:
                    write_thread_details(conn, doc)
                if i % 2000 == 0:
                    conn.commit()
            set_meta(conn, INDEX_META_KEY, INDEX_VERSION)
            conn.commit()
            log.info("Details search index for '%s' is ready", source.name)
            return True
        finally:
            conn.close()


# Searching ---------------------------------------------------------------------------------------

@dataclass
class DetailsQuery:
    sender: str = ""
    recipients: str = ""
    subject: str = ""
    body: str = ""
    attachment: str = ""
    after: str = ""      # ISO 8601 instant; messages at or after it
    before: str = ""     # ISO 8601 instant; messages before it
    has_attachments: bool = False
    sort: str = "date"   # one of SORT_COLUMNS
    descending: bool = True
    offset: int = 0
    limit: int = 100


# Text columns sort on keys from subjects.sort_key (case-insensitive, leading punctuation and
# emoji ignored, "Re:"/"Fwd:" ignored for subjects), empty values last, ties newest first.
_TEXT_ORDER = "({col} IS NULL OR {col} = ''), {col} {dir}, m.date_utc DESC, m.id"
SORT_COLUMNS = {
    "date": "m.date_utc IS NULL, m.date_utc {dir}, m.id",
    "from": _TEXT_ORDER.replace("{col}", "m.sender_sort"),
    "to": _TEXT_ORDER.replace("{col}", "m.recipients_sort"),
    "subject": _TEXT_ORDER.replace("{col}", "m.subject_sort"),
    "attachments": "m.attachment_count {dir}, m.date_utc DESC, m.id",
}


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like(text: str) -> str:
    return f"%{_escape_like(text.strip())}%"


def fts_match(text: str) -> str | None:
    """Every word (or "quoted phrase") must appear. Matching ignores case and word endings."""
    terms = []
    for phrase, word in re.findall(r'"([^"]+)"|(\S+)', text):
        tokens = re.findall(r"\w+", phrase or word)
        if tokens:
            terms.append('"' + " ".join(tokens) + '"')
    return " AND ".join(terms) or None


def _instant(value: str, name: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    result = _utc(value.replace("Z", "+00:00"))
    if result is None:
        raise ValueError(f"'{value}' is not a valid date for {name}.")
    return result


def search(conn: sqlite3.Connection, q: DetailsQuery) -> dict:
    where: list[str] = []
    params: list[object] = []
    for column, text in (("m.sender", q.sender), ("m.recipients", q.recipients), ("m.subject", q.subject)):
        if text.strip():
            where.append(f"{column} LIKE ? ESCAPE '\\'")
            params.append(_like(text))
    after, before = _instant(q.after, "From date"), _instant(q.before, "To date")
    if after:
        where.append("m.date_utc >= ?")
        params.append(after)
    if before:
        where.append("m.date_utc < ?")
        params.append(before)
    if q.has_attachments:
        where.append("m.attachment_count > 0")

    attachment_term, sha_prefix = parse_attachment_query(q.attachment) if q.attachment.strip() else ("", None)
    attachment_where = ""
    attachment_params: list[object] = []
    if attachment_term:
        attachment_where = "a.filename LIKE ? ESCAPE '\\'"
        attachment_params = [_like(attachment_term)]
        if sha_prefix:
            attachment_where = f"({attachment_where} OR a.sha256 LIKE ?)"
            attachment_params.append(f"{sha_prefix}%")
        where.append(f"EXISTS (SELECT 1 FROM attachment_refs a WHERE a.thread_id = m.thread_id "
                     f"AND a.message_key = m.message_key AND {attachment_where})")
        params.extend(attachment_params)

    match = fts_match(q.body) if q.body.strip() else None
    if q.body.strip() and not match:
        return {"total": 0, "results": []}
    if match:
        source_sql = "message_meta m JOIN message_fts f ON f.rowid = m.id"
        where.insert(0, "message_fts MATCH ?")
        params.insert(0, match)
        snippet_sql = f"snippet(message_fts, 0, '{SNIPPET_START}', '{SNIPPET_END}', '…', 24)"
    else:
        source_sql = "message_meta m"
        snippet_sql = "substr(m.body, 1, 240)"

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    if q.sort not in SORT_COLUMNS:
        raise ValueError(f"Cannot sort by '{q.sort}'. Use one of: {', '.join(SORT_COLUMNS)}.")
    order_sql = SORT_COLUMNS[q.sort].format(dir="DESC" if q.descending else "ASC")
    limit = max(1, min(q.limit, MAX_LIMIT))
    total = conn.execute(f"SELECT COUNT(*) FROM {source_sql} {where_sql}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT m.thread_id, m.message_key, m.date, m.sender, m.sender_address, m.recipients, m.subject, "
        f"m.attachment_count, {snippet_sql} AS snippet FROM {source_sql} {where_sql} "
        f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
        [*params, limit, max(0, q.offset)]).fetchall()

    results = [dict(r) for r in rows]
    if results:
        keys = {(r["thread_id"], r["message_key"]) for r in results}
        marks = ",".join("?" * len({k[0] for k in keys}))
        by_message: defaultdict[tuple[str, str], list[dict]] = defaultdict(list)
        matching_sql = f", ({attachment_where}) AS matched" if attachment_where else ", 0 AS matched"
        for a in conn.execute(f"SELECT a.*{matching_sql} FROM attachment_refs a WHERE a.thread_id IN ({marks})",
                              [*attachment_params, *{k[0] for k in keys}]):
            key = (a["thread_id"], a["message_key"])
            if key in keys:
                by_message[key].append(dict(a))
        for r in results:
            r["attachments"] = by_message.get((r["thread_id"], r["message_key"]), [])
    return {"total": total, "results": results}
