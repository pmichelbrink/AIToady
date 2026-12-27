"""Re-clean conversations extracted with an older cleaner, so improvements reach existing email.

Each message's cleanText and signature are worked out again from its stored bodies. Only changed
conversations are rewritten; their new content hash marks them for re-indexing on the Index page.
Runs as a background job at startup when a source's clean_version is older than CLEAN_VERSION.
"""

from .cleaner import CLEAN_VERSION, SignatureStats, clean_message
from .details import ensure_index
from .extractor import finalize_doc, update_thread_row
from .jobs import Job
from .store import Source, get_meta, set_meta

META_KEY = "clean_version"
_COMMIT_EVERY = 500


def needs_reclean(source: Source) -> bool:
    if not source.db_path.exists():
        return False
    conn = source.connect()
    try:
        if get_meta(conn, META_KEY) == CLEAN_VERSION:
            return False
        if conn.execute("SELECT 1 FROM threads LIMIT 1").fetchone() is None:
            set_meta(conn, META_KEY, CLEAN_VERSION)  # nothing extracted yet
            conn.commit()
            return False
        return True
    finally:
        conn.close()


def _stats(conn) -> SignatureStats:
    stats = SignatureStats()
    for r in conn.execute("SELECT sender, messages FROM sender_stats"):
        stats.messages[r[0]] = r[1]
    for r in conn.execute("SELECT sender, line, count FROM sender_lines"):
        stats.lines[r[0]][r[1]] = r[2]
    return stats


def reclean_source(job: Job, source: Source, base: float = 0.0, share: float = 1.0) -> None:
    """Re-clean one source; its progress runs from base to base + share."""
    ensure_index(source)
    conn = source.connect()
    try:
        stats = _stats(conn)
        ids = [r[0] for r in conn.execute("SELECT thread_id FROM threads ORDER BY thread_id")]
        job.log(f"Re-cleaning {len(ids):,} conversations in '{source.name}' so forwarded messages are kept")
        job.set(threadsTotal=len(ids), threadsDone=0)
        for i, thread_id in enumerate(ids, 1):
            job.check_cancelled()
            doc = source.load_thread(thread_id)
            changed = False
            for m in doc["messages"] if doc else []:
                sender = ((m.get("from") or {}).get("address") or "").lower()
                cleaned = clean_message(m.get("bodyText"), m.get("bodyHtml"), sender, stats,
                                        subject=m.get("subject") or "")
                if cleaned.text != m.get("cleanText") or cleaned.signature != m.get("signature"):
                    m["cleanText"], m["signature"] = cleaned.text, cleaned.signature
                    m["quotedTextRemoved"] = cleaned.quoted_removed
                    job.add("messagesUpdated")
                    changed = True
            if changed:
                finalize_doc(doc)
                source.save_thread(doc)
                update_thread_row(conn, doc)
                job.add("threadsUpdated")
            job.add("threadsDone")
            job.progress = base + share * i / len(ids)
            if i % _COMMIT_EVERY == 0:
                conn.commit()
                job.current = f"{source.name}: {i:,} of {len(ids):,}"
        set_meta(conn, META_KEY, CLEAN_VERSION)
        conn.commit()
        updated = job.stats.get("threadsUpdated", 0)
        job.log(f"'{source.name}': updated {updated:,} conversations. Run Update index on the Vector Index "
                "tab so the Ask tab sees the new text.")
    finally:
        conn.close()


def run_reclean(job: Job, sources: list[Source]) -> None:
    for n, source in enumerate(sources):
        reclean_source(job, source, n / len(sources), 1 / len(sources))
    job.progress = 1.0
