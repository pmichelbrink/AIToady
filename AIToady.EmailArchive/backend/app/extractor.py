"""Extract messages from archives into one JSON file per conversation.

Threading rules, in order:
1. Message-ID, In-Reply-To and References (plus Gmail's X-GM-THRID) link messages. Every
   referenced ID is recorded, so a reply that arrives before its parent still finds it later.
2. A reply ("Re:", "Fwd:", ...) with no usable references joins a thread with the same
   normalized subject, a shared participant and activity within 120 days.
3. When one message links two existing threads, they are merged into one file.

De-duplication uses the Message-ID (or a content fingerprint when it is missing), so the
same archive, or overlapping archives, can be extracted repeatedly.
"""

import hashlib
import json
import mimetypes
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from .details import delete_thread_details, ensure_index, write_thread_details
from .cleaner import SignatureStats, clean_message
from .jobs import Job
from .mbox_reader import archive_kind, iter_messages
from .sender_filters import SenderFilter, load_rules
from .parser import ParsedAttachment, ParsedMessage, parse_message
from .store import Source, utc_now, write_atomic
from .subjects import is_reply_subject, normalize_subject

FORMAT_NAME = "aitoady-email-thread"
FORMAT_VERSION = 1

_SUBJECT_MATCH_WINDOW = timedelta(days=120)
_FLUSH_EVERY_MESSAGES = 250
_FLUSH_EVERY_SECONDS = 5.0
_CACHE_LIMIT = 2000
_SAFE_EXT = re.compile(r"^\.[A-Za-z0-9]{1,10}$")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _parse_iso(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def content_hash(doc: dict) -> str:
    parts = [[m["key"], m.get("subject"), m.get("date"), m.get("cleanText"),
              [a["filename"] for a in m.get("attachments", [])]] for m in doc["messages"]]
    return hashlib.sha1(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def finalize_doc(doc: dict) -> None:
    """Sort messages and recompute the thread-level summary fields."""
    doc["messages"].sort(key=lambda m: (m.get("date") or "", m["key"]))
    people: dict[str, dict] = {}
    for m in doc["messages"]:
        for person in [m.get("from")] + m.get("to", []) + m.get("cc", []):
            if person and person.get("address"):
                people.setdefault(person["address"].lower(), person)
    dates = [m["date"] for m in doc["messages"] if m.get("date")]
    first = doc["messages"][0] if doc["messages"] else {}
    doc["subject"] = first.get("subject") or doc.get("subject", "")
    doc["participants"] = list(people.values())
    doc["firstDate"] = min(dates) if dates else None
    doc["lastDate"] = max(dates) if dates else None
    doc["messageCount"] = len(doc["messages"])
    doc["updated"] = utc_now()


def update_thread_row(conn: sqlite3.Connection, doc: dict) -> None:
    """Store a saved conversation's summary row and details. A new content hash marks it for re-indexing."""
    people = " ".join(sorted(p["address"].lower() for p in doc["participants"] if p.get("address")))
    conn.execute(
        "UPDATE threads SET subject = ?, subject_norm = ?, participants = ?, first_date = ?, "
        "last_date = ?, message_count = ?, content_hash = ? WHERE thread_id = ?",
        (doc["subject"], normalize_subject(doc["subject"]), people, doc["firstDate"], doc["lastDate"],
         doc["messageCount"], content_hash(doc), doc["threadId"]))
    write_thread_details(conn, doc)


class Extractor:
    def __init__(self, source: Source, job: Job, save_raw_eml: bool = False):
        self.source = source
        self.job = job
        self.save_raw_eml = save_raw_eml
        self.conn: sqlite3.Connection | None = None
        self.cache: dict[str, dict] = {}
        self.dirty: set[str] = set()
        self.touched: set[str] = set()
        self.stats = SignatureStats()
        self.sender_filter = SenderFilter(load_rules(source))
        self.skipped_by_rule: Counter[str] = Counter()
        self._since_flush = 0
        self._last_flush = time.monotonic()

    # Entry point -------------------------------------------------------------------------------
    def run(self, paths: list[Path]) -> None:
        job = self.job
        job.rate_key = "messagesRead"
        sizes = {p: p.stat().st_size for p in paths}
        total = sum(sizes.values()) or 1
        job.set(archivesTotal=len(paths), archivesDone=0, bytesTotal=total, bytesDone=0,
                messagesRead=0, messagesNew=0, duplicates=0, threadsCreated=0, threadsUpdated=0,
                threadsMerged=0, attachmentsSaved=0, attachmentBytes=0, signaturesFound=0,
                skippedSenders=0, errors=0)
        if ensure_index(self.source):
            job.log("Built the details search index for conversations extracted earlier")
        if self.sender_filter:
            rules = len(self.sender_filter.addresses) + len(self.sender_filter.domains)
            job.log(f"Skipping emails from {rules} sender rule{'s' if rules != 1 else ''}")
        self.conn = self.source.connect()
        try:
            self._load_signature_stats()
            done_bytes = 0
            for path in paths:
                job.check_cancelled()
                self._process_archive(path, done_bytes, total)
                done_bytes += sizes[path]
                job.add("archivesDone")
            self._flush()
            self._refine_signatures()
            job.progress = 1.0
            s = job.stats
            job.log(f"Done: {s['messagesNew']} new messages, {s['duplicates']} duplicates, "
                    f"{s['skippedSenders']} skipped senders, "
                    f"{s['threadsCreated']} new conversations, {s['threadsUpdated']} updated.")
            for rule, n in self.skipped_by_rule.most_common(20):
                job.log(f"  skipped {n} from {rule}")
        finally:
            try:
                self._flush()
            finally:
                self.conn.close()

    # Archives ----------------------------------------------------------------------------------
    def _process_archive(self, path: Path, done_bytes: int, total: int) -> None:
        job, conn = self.job, self.conn
        assert conn is not None
        kind = archive_kind(path) or "mbox"
        job.log(f"Reading {path} ({path.stat().st_size / 1e6:,.1f} MB, {kind})")
        job.current = str(path)
        cur = conn.execute("INSERT INTO archives(path, size, started, status) VALUES (?, ?, ?, 'running')",
                           (str(path), path.stat().st_size, utc_now()))
        archive_id = cur.lastrowid
        conn.commit()
        counts = Counter()
        status = "failed"
        try:
            for raw in iter_messages(path):
                job.check_cancelled()
                counts["messages"] += 1
                job.add("messagesRead")
                try:
                    parsed = parse_message(raw.data, raw.from_line)
                    outcome = self._process_message(parsed, path, raw.offset, raw.data)
                    counts[outcome] += 1
                except Exception as exc:
                    counts["errors"] += 1
                    job.add("errors")
                    job.log(f"Message at byte {raw.offset} of {path.name}: {exc}", "error")
                job.set(bytesDone=done_bytes + raw.end)
                job.progress = min(0.99, (done_bytes + raw.end) / total)
                self._since_flush += 1
                if (self._since_flush >= _FLUSH_EVERY_MESSAGES
                        or time.monotonic() - self._last_flush > _FLUSH_EVERY_SECONDS):
                    self._flush()
            status = "completed"
            job.log(f"Finished {path.name}: {counts['messages']} messages, {counts['new']} new, "
                    f"{counts['duplicate']} duplicates, {counts['skipped']} skipped, {counts['errors']} errors.")
        except Exception:
            status = "cancelled" if job._cancel.is_set() else "failed"
            raise
        finally:
            self._flush()
            conn.execute("UPDATE archives SET finished = ?, status = ?, messages = ?, new_messages = ?, "
                         "duplicates = ?, errors = ?, skipped = ? WHERE id = ?",
                         (utc_now(), status, counts["messages"], counts["new"], counts["duplicate"],
                          counts["errors"], counts["skipped"], archive_id))
            conn.commit()

    # One message -------------------------------------------------------------------------------
    def _process_message(self, msg: ParsedMessage, archive: Path, offset: int, raw: bytes) -> str:
        conn = self.conn
        assert conn is not None
        rule = self.sender_filter.match(msg.sender_address)
        if rule:
            # Not recorded anywhere, so unchecking the rule and extracting again picks it up.
            self.job.add("skippedSenders")
            self.skipped_by_rule[rule] += 1
            return "skipped"
        row = conn.execute("SELECT thread_id, present FROM message_keys WHERE key = ?",
                           (msg.key,)).fetchone()
        if row and row["present"]:
            self.job.add("duplicates")
            self._merge_labels(row["thread_id"], msg)
            return "duplicate"

        link_keys = [msg.key] + msg.references + msg.in_reply_to
        if msg.gmail_thread_id:
            link_keys.append(f"gm:{msg.gmail_thread_id}")
        link_keys = list(dict.fromkeys(link_keys))

        thread_ids = self._threads_for_keys(link_keys)
        if not thread_ids and is_reply_subject(msg.subject):
            match = self._subject_match(msg)
            if match:
                thread_ids = [match]

        if thread_ids:
            thread_id = self._choose_target(thread_ids)
            for other in thread_ids:
                if other != thread_id:
                    self._merge(thread_id, other)
            doc = self._load(thread_id)
            if any(m["key"] == msg.key for m in doc["messages"]):  # written before an interrupted run
                outcome = "duplicate"
            else:
                outcome = "new"
                if thread_id not in self.touched:
                    self.job.add("threadsUpdated")
        else:
            thread_id = self._new_thread_id(msg.key)
            doc = self._new_doc(thread_id, msg)
            self.cache[thread_id] = doc
            self.job.add("threadsCreated")
            outcome = "duplicate" if any(m["key"] == msg.key for m in doc["messages"]) else "new"
            if outcome == "duplicate":
                self._mark(thread_id)  # rewrite the file so its summary row is stored

        if outcome == "new":
            doc["messages"].append(self._message_record(msg, archive, offset, raw))
            self.job.add("messagesNew")
            self._mark(thread_id)
        else:
            self.job.add("duplicates")

        conn.executemany(
            "INSERT INTO message_keys(key, thread_id, present) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET thread_id = excluded.thread_id, "
            "present = MAX(present, excluded.present)",
            [(k, thread_id, 1 if k == msg.key else 0) for k in link_keys])
        return outcome

    def _threads_for_keys(self, keys: list[str]) -> list[str]:
        assert self.conn is not None
        found: list[str] = []
        for i in range(0, len(keys), 500):
            batch = keys[i:i + 500]
            marks = ",".join("?" * len(batch))
            for r in self.conn.execute(f"SELECT DISTINCT thread_id FROM message_keys WHERE key IN ({marks})",
                                       batch):
                if r[0] not in found:
                    found.append(r[0])
        return found

    def _subject_match(self, msg: ParsedMessage) -> str | None:
        assert self.conn is not None
        norm = normalize_subject(msg.subject)
        if not norm:
            return None
        people = msg.participant_addresses()
        best: tuple[str, str] | None = None
        for r in self.conn.execute("SELECT thread_id, participants, last_date FROM threads "
                                   "WHERE subject_norm = ?", (norm,)):
            if not people & set((r["participants"] or "").split()):
                continue
            last = _parse_iso(r["last_date"])
            if msg.date and last and abs(msg.date - last) > _SUBJECT_MATCH_WINDOW:
                continue
            if best is None or (r["last_date"] or "") > best[1]:
                best = (r["thread_id"], r["last_date"] or "")
        return best[0] if best else None

    def _choose_target(self, thread_ids: list[str]) -> str:
        """Merge into the largest thread so the fewest messages move."""
        if len(thread_ids) == 1:
            return thread_ids[0]
        assert self.conn is not None
        sizes = {tid: len(self.cache[tid]["messages"]) if tid in self.cache else 0 for tid in thread_ids}
        marks = ",".join("?" * len(thread_ids))
        for r in self.conn.execute(f"SELECT thread_id, message_count FROM threads WHERE thread_id IN ({marks})",
                                   thread_ids):
            sizes[r[0]] = max(sizes[r[0]], r[1] or 0)
        return max(thread_ids, key=lambda tid: (sizes[tid], tid))

    def _merge(self, target_id: str, other_id: str) -> None:
        assert self.conn is not None
        target = self._load(target_id)
        other = self._load(other_id)
        known = {m["key"] for m in target["messages"]}
        target["messages"].extend(m for m in other["messages"] if m["key"] not in known)
        self.conn.execute("UPDATE message_keys SET thread_id = ? WHERE thread_id = ?", (target_id, other_id))
        self.conn.execute("DELETE FROM threads WHERE thread_id = ?", (other_id,))
        self.conn.execute("DELETE FROM chunks WHERE thread_id = ?", (other_id,))
        delete_thread_details(self.conn, other_id)
        self.cache.pop(other_id, None)
        self.dirty.discard(other_id)
        self.touched.discard(other_id)
        self.source.delete_thread_file(other_id)
        self._mark(target_id)
        self.job.add("threadsMerged")
        self.job.log(f"Merged conversation {other_id} into {target_id} ({target.get('subject', '')!r})")

    def _merge_labels(self, thread_id: str, msg: ParsedMessage) -> None:
        if not msg.labels:
            return
        doc = self._load(thread_id)
        for m in doc["messages"]:
            if m["key"] == msg.key:
                merged = sorted(set(m.get("labels", [])) | set(msg.labels))
                if merged != m.get("labels"):
                    m["labels"] = merged
                    self._mark(thread_id)
                return

    # Thread documents --------------------------------------------------------------------------
    def _new_thread_id(self, key: str) -> str:
        assert self.conn is not None
        n = 0
        while True:
            seed = key if n == 0 else f"{key}#{n}"
            thread_id = hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:16]
            exists = self.conn.execute("SELECT 1 FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
            if not exists and thread_id not in self.cache:
                return thread_id
            n += 1

    def _new_doc(self, thread_id: str, msg: ParsedMessage) -> dict:
        assert self.conn is not None
        existing = self.source.load_thread(thread_id)  # left behind by an interrupted run
        doc = existing or {
            "format": FORMAT_NAME, "version": FORMAT_VERSION, "threadId": thread_id,
            "subject": msg.subject, "participants": [], "firstDate": None, "lastDate": None,
            "messageCount": 0, "created": utc_now(), "updated": utc_now(), "messages": [],
        }
        self.conn.execute(
            "INSERT INTO threads(thread_id, path, subject, subject_norm, participants, first_date, "
            "last_date, message_count) VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            (thread_id, self.source.thread_rel_path(thread_id), msg.subject, normalize_subject(msg.subject),
             " ".join(sorted(msg.participant_addresses())), _iso(msg.date), _iso(msg.date)))
        return doc

    def _load(self, thread_id: str) -> dict:
        doc = self.cache.get(thread_id)
        if doc is None:
            doc = self.source.load_thread(thread_id)
            if doc is None:
                raise RuntimeError(f"Conversation file for {thread_id} is missing.")
            self.cache[thread_id] = doc
        return doc

    def _mark(self, thread_id: str) -> None:
        self.dirty.add(thread_id)
        self.touched.add(thread_id)

    # Message records ---------------------------------------------------------------------------
    def _save_attachment(self, att: ParsedAttachment) -> dict:
        sha = hashlib.sha256(att.data).hexdigest()
        ext = Path(att.filename).suffix.lower()
        if not _SAFE_EXT.match(ext):
            ext = mimetypes.guess_extension(att.content_type) or ".bin"
        existing = self.source.attachment_file(sha)
        if existing is None:
            rel = f"attachments/{sha[:2]}/{sha}{ext}"
            write_atomic(self.source.root / rel, att.data)
            self.job.add("attachmentsSaved")
            self.job.add("attachmentBytes", len(att.data))
        else:
            rel = existing.relative_to(self.source.root).as_posix()
        return {"filename": att.filename, "contentType": att.content_type, "size": len(att.data),
                "sha256": sha, "path": rel, "contentId": att.content_id, "disposition": att.disposition}

    def _message_record(self, msg: ParsedMessage, archive: Path, offset: int, raw: bytes) -> dict:
        cleaned = clean_message(msg.body_text, msg.body_html, msg.sender_address, self.stats, observe=True,
                                subject=msg.subject)
        if cleaned.signature:
            self.job.add("signaturesFound")
        record = {
            "key": msg.key,
            "messageId": msg.message_id,
            "inReplyTo": msg.in_reply_to,
            "references": msg.references,
            "date": _iso(msg.date),
            "dateHeader": msg.date_header,
            "from": msg.sender,
            "to": msg.to, "cc": msg.cc, "bcc": msg.bcc, "replyTo": msg.reply_to,
            "subject": msg.subject,
            "labels": msg.labels,
            "headers": msg.headers,
            "bodyText": msg.body_text,
            "bodyHtml": msg.body_html,
            "cleanText": cleaned.text,
            "signature": cleaned.signature,
            "quotedTextRemoved": cleaned.quoted_removed,
            "attachments": [self._save_attachment(a) for a in msg.attachments],
            "archive": {"file": str(archive), "offset": offset},
        }
        if self.save_raw_eml:
            record["rawPath"] = self._save_raw(raw)
        return record

    def _save_raw(self, raw: bytes) -> str:
        sha = hashlib.sha256(raw).hexdigest()
        rel = f"raw/{sha[:2]}/{sha}.eml"
        path = self.source.root / rel
        if not path.exists():
            write_atomic(path, raw)
        return rel

    # Persistence -------------------------------------------------------------------------------
    def _flush(self) -> None:
        conn = self.conn
        if conn is None:
            return
        for thread_id in list(self.dirty):
            doc = self.cache[thread_id]
            finalize_doc(doc)
            self.source.save_thread(doc)
            self._update_thread_row(doc)
        self.dirty.clear()
        self._save_signature_stats()
        conn.commit()
        if len(self.cache) > _CACHE_LIMIT:
            self.cache.clear()
        self._since_flush = 0
        self._last_flush = time.monotonic()

    def _update_thread_row(self, doc: dict) -> None:
        assert self.conn is not None
        update_thread_row(self.conn, doc)

    def _load_signature_stats(self) -> None:
        assert self.conn is not None
        for r in self.conn.execute("SELECT sender, messages FROM sender_stats"):
            self.stats.messages[r[0]] = r[1]
        for r in self.conn.execute("SELECT sender, line, count FROM sender_lines"):
            self.stats.lines[r[0]][r[1]] = r[2]

    def _save_signature_stats(self) -> None:
        assert self.conn is not None
        messages, lines = self.stats.take_deltas()
        self.conn.executemany(
            "INSERT INTO sender_stats(sender, messages) VALUES (?, ?) "
            "ON CONFLICT(sender) DO UPDATE SET messages = messages + excluded.messages",
            messages.items())
        self.conn.executemany(
            "INSERT INTO sender_lines(sender, line, count) VALUES (?, ?, ?) "
            "ON CONFLICT(sender, line) DO UPDATE SET count = count + excluded.count",
            [(sender, line, n) for sender, counter in lines.items() for line, n in counter.items()])

    def _refine_signatures(self) -> None:
        """Re-clean this run's conversations now that every sender's signature stats are known."""
        if not self.touched:
            return
        job = self.job
        job.log(f"Refining signature detection for {len(self.touched)} conversations")
        job.current = "Refining signatures"
        refined = 0
        for i, thread_id in enumerate(sorted(self.touched), 1):
            job.check_cancelled()
            doc = self._load(thread_id)
            changed = False
            for m in doc["messages"]:
                sender = ((m.get("from") or {}).get("address") or "").lower()
                cleaned = clean_message(m.get("bodyText"), m.get("bodyHtml"), sender, self.stats,
                                        subject=m.get("subject") or "")
                if cleaned.text != m.get("cleanText") or cleaned.signature != m.get("signature"):
                    if cleaned.signature and not m.get("signature"):
                        job.add("signaturesFound")
                    m["cleanText"], m["signature"] = cleaned.text, cleaned.signature
                    changed = True
            if changed:
                self.dirty.add(thread_id)
                refined += 1
            if i % _FLUSH_EVERY_MESSAGES == 0:
                self._flush()
        self._flush()
        job.set(threadsRefined=refined)
        job.log(f"Updated signatures in {refined} conversations")
