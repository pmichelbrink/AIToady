"""Remove already-extracted emails from senders on the skip list.

Each matching message is taken out of its conversation file. A conversation left with no
messages is deleted. The message's de-duplication key is kept but marked not present, so if
the sender is unchecked later, extracting the same archive again puts the email back in its
conversation. Attachments and thumbnails that no remaining email uses are deleted.
Changed conversations lose their vector chunks and show as pending on the Index page.
"""

import sqlite3
from collections import defaultdict

from .details import delete_thread_details, ensure_index, write_thread_details
from .extractor import content_hash, finalize_doc
from .jobs import Job
from .sender_filters import SenderFilter, load_rules
from .store import SHA_RE, Source, get_meta, set_meta
from .subjects import normalize_subject
from .thumbnails import _paths as thumbnail_paths

_COMMIT_EVERY = 200


def _matches(conn: sqlite3.Connection, sender_filter: SenderFilter) -> dict[str, set[str]]:
    """Thread id -> keys of its messages sent by a skipped sender."""
    found: dict[str, set[str]] = defaultdict(set)
    if not sender_filter:
        return found
    for r in conn.execute("SELECT thread_id, message_key, sender_address FROM message_meta"):
        if sender_filter.match(r["sender_address"]):
            found[r["thread_id"]].add(r["message_key"])
    return found


def preview(source: Source) -> dict:
    """What removing would do with the saved rules, without changing anything."""
    ensure_index(source)
    conn = source.connect()
    try:
        found = _matches(conn, SenderFilter(load_rules(source)))
        counts = {r[0]: r[1] for r in conn.execute("SELECT thread_id, message_count FROM threads")}
    finally:
        conn.close()
    messages = sum(len(keys) for keys in found.values())
    emptied = sum(1 for tid, keys in found.items() if counts.get(tid, 0) <= len(keys))
    return {"messages": messages, "threads": len(found), "threadsDeleted": emptied}


def _update_thread_row(conn: sqlite3.Connection, doc: dict) -> None:
    people = " ".join(sorted(p["address"].lower() for p in doc["participants"] if p.get("address")))
    conn.execute(
        "UPDATE threads SET subject = ?, subject_norm = ?, participants = ?, first_date = ?, last_date = ?, "
        "message_count = ?, content_hash = ? WHERE thread_id = ?",
        (doc["subject"], normalize_subject(doc["subject"]), people, doc["firstDate"], doc["lastDate"],
         doc["messageCount"], content_hash(doc), doc["threadId"]))
    write_thread_details(conn, doc)


def _delete_thread(conn: sqlite3.Connection, source: Source, thread_id: str) -> None:
    conn.execute("DELETE FROM threads WHERE thread_id = ?", (thread_id,))
    conn.execute("DELETE FROM chunks WHERE thread_id = ?", (thread_id,))
    # Keys pointing at a deleted conversation would send later replies to a missing file.
    conn.execute("DELETE FROM message_keys WHERE thread_id = ?", (thread_id,))
    delete_thread_details(conn, thread_id)
    source.delete_thread_file(thread_id)


def run_purge(job: Job, source: Source) -> None:
    job.set(messagesRemoved=0, threadsUpdated=0, threadsDeleted=0, attachmentsDeleted=0, bytesFreed=0,
            threadsTotal=0, threadsDone=0)
    ensure_index(source)
    sender_filter = SenderFilter(load_rules(source))
    if not sender_filter:
        job.log("No senders are checked, so there is nothing to remove.")
        job.progress = 1.0
        return
    rules = len(sender_filter.addresses) + len(sender_filter.domains)
    conn = source.connect()
    try:
        found = _matches(conn, sender_filter)
        total = sum(len(k) for k in found.values())
        job.log(f"Removing {total} emails in {len(found)} conversations from {rules} checked sender rule"
                f"{'s' if rules != 1 else ''}")
        job.set(threadsTotal=len(found))
        removed_files: set[str] = set()   # attachment hashes and raw paths of removed emails
        removed_raw: set[str] = set()
        kept_files: set[str] = set()      # hashes still used by emails kept in the same conversations
        for i, (thread_id, keys) in enumerate(sorted(found.items()), 1):
            job.check_cancelled()
            job.current = thread_id
            doc = source.load_thread(thread_id)
            if doc is None:
                _delete_thread(conn, source, thread_id)
                continue
            gone = [m for m in doc["messages"] if m["key"] in keys]
            doc["messages"] = [m for m in doc["messages"] if m["key"] not in keys]
            for m in gone:
                removed_files.update(a["sha256"] for a in m.get("attachments", []) if a.get("sha256"))
                if m.get("rawPath"):
                    removed_raw.add(m["rawPath"])
            if doc["messages"]:
                for m in doc["messages"]:
                    kept_files.update(a["sha256"] for a in m.get("attachments", []) if a.get("sha256"))
                finalize_doc(doc)
                source.save_thread(doc)
                _update_thread_row(conn, doc)
                conn.execute("DELETE FROM chunks WHERE thread_id = ?", (thread_id,))
                conn.executemany("UPDATE message_keys SET present = 0 WHERE key = ?", [(m["key"],) for m in gone])
                job.add("threadsUpdated")
            else:
                _delete_thread(conn, source, thread_id)
                job.add("threadsDeleted")
            job.add("messagesRemoved", len(gone))
            job.add("threadsDone")
            job.progress = 0.95 * i / max(1, len(found))
            if i % _COMMIT_EVERY == 0:
                conn.commit()
        # The in-memory vector matrix reloads when the index version changes.
        set_meta(conn, "index_version", str(int(get_meta(conn, "index_version") or 0) + 1))
        conn.commit()

        job.current = "Deleting unused attachments"
        for sha in sorted(removed_files - kept_files):
            if not SHA_RE.match(sha):
                continue
            if conn.execute("SELECT 1 FROM attachment_refs WHERE sha256 = ? LIMIT 1", (sha,)).fetchone():
                continue
            path = source.attachment_file(sha)
            if path is not None:
                job.add("bytesFreed", path.stat().st_size)
                path.unlink(missing_ok=True)
                job.add("attachmentsDeleted")
            for thumb in thumbnail_paths(source, sha):
                thumb.unlink(missing_ok=True)
        for rel in removed_raw:
            path = (source.root / rel).resolve()
            if path.is_relative_to(source.raw_dir.resolve()):
                path.unlink(missing_ok=True)
        job.progress = 1.0
        s = job.stats
        job.log(f"Removed {s['messagesRemoved']} emails: {s['threadsDeleted']} conversations deleted, "
                f"{s['threadsUpdated']} updated, {s['attachmentsDeleted']} unused attachments deleted.")
        if s["threadsUpdated"]:
            job.log("Updated conversations need indexing again on the Index page.")
    finally:
        conn.commit()
        conn.close()
