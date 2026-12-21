"""Build or update a source's vector index.

Each message becomes one or more chunks: a short header (subject, sender, recipients, date,
attachment names) followed by its cleaned text. Attachment contents are never indexed.
Only conversations whose content changed since the last run are re-embedded.
"""

import re

import httpx
import numpy as np

from .jobs import Job
from .llm import LlmHub, document_prefix
from .store import Source, get_meta, set_meta

CHUNK_CHARS = 1500
CHUNK_OVERLAP = 200
EMBED_BATCH = 32


def _person(p: dict | None) -> str:
    if not p:
        return ""
    name, address = p.get("name") or "", p.get("address") or ""
    return f"{name} <{address}>" if name and address else name or address


def message_header(doc: dict, m: dict) -> str:
    lines = [f"Subject: {m.get('subject') or doc.get('subject') or ''}",
             f"From: {_person(m.get('from'))}"]
    recipients = ", ".join(_person(p) for p in (m.get("to") or []) + (m.get("cc") or []))
    if recipients:
        lines.append(f"To: {recipients}")
    if m.get("date"):
        lines.append(f"Date: {m['date']}")
    names = [a["filename"] for a in m.get("attachments", []) if a.get("disposition") != "inline"]
    if names:
        lines.append(f"Attachments: {', '.join(names)}")
    return "\n".join(lines)


def split_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Split on paragraph, then sentence, boundaries into pieces of about `size` characters."""
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    pieces: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            window = text[start:end]
            cut = max(window.rfind("\n\n"), window.rfind("\n"))
            if cut < size // 2:
                cut = max((m.end() for m in re.finditer(r"[.!?]\s", window)), default=-1)
            if cut >= size // 2:
                end = start + cut
        pieces.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [p for p in pieces if p]


def chunks_for_thread(doc: dict) -> list[tuple[str, int, str]]:
    """(message_key, ordinal, text) for every chunk in a conversation."""
    out = []
    for m in doc["messages"]:
        header = message_header(doc, m)
        body = m.get("cleanText") or ""
        pieces = split_text(body)
        if not pieces and m.get("attachments"):
            pieces = [""]  # still findable by subject, sender and attachment names
        for i, piece in enumerate(pieces):
            out.append((m["key"], i, f"{header}\n\n{piece}".strip()))
    return out


def _to_blob(vector: list[float]) -> bytes:
    v = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(v))
    return (v / norm if norm else v).tobytes()


def run_index(job: Job, source: Source, hub: LlmHub, model_id: str, timeout: float) -> None:
    job.rate_key = "chunksEmbedded"
    conn = source.connect()
    client = httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0))
    try:
        job.log(f"Checking embedding model {model_id}")
        dims = len(hub.embed_sync(client, model_id, ["test"])[0])
        job.log(f"Embedding model ready ({dims} dimensions)")

        previous = get_meta(conn, "embedding_model")
        if previous and (previous != model_id or get_meta(conn, "embedding_dims") != str(dims)):
            job.log(f"Embedding model changed from {previous}: rebuilding the whole index", "warning")
            conn.execute("DELETE FROM chunks")
            conn.execute("UPDATE threads SET indexed_hash = NULL")
        set_meta(conn, "embedding_model", model_id)
        set_meta(conn, "embedding_dims", str(dims))
        removed = conn.execute("DELETE FROM chunks WHERE thread_id NOT IN (SELECT thread_id FROM threads)").rowcount
        if removed:
            job.log(f"Removed {removed} chunks of merged conversations")
        conn.commit()

        pending = [r[0] for r in conn.execute(
            "SELECT thread_id FROM threads WHERE indexed_hash IS NULL OR indexed_hash != content_hash "
            "ORDER BY last_date DESC")]
        total_threads = conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0]
        job.set(threadsTotal=total_threads, threadsPending=len(pending), threadsDone=0,
                chunksEmbedded=0, errors=0)
        job.log(f"{len(pending)} of {total_threads} conversations need indexing")
        prefix = document_prefix(model_id)

        batch: list[tuple[str, dict, list[tuple[str, int, str]]]] = []
        batch_chunks = 0

        def write_batch() -> None:
            nonlocal batch, batch_chunks
            texts = [prefix + text for _, _, chunks in batch for _, _, text in chunks]
            vectors: list[list[float]] = []
            for i in range(0, len(texts), EMBED_BATCH):
                job.check_cancelled()
                vectors.extend(hub.embed_sync(client, model_id, texts[i:i + EMBED_BATCH]))
                job.add("chunksEmbedded", len(texts[i:i + EMBED_BATCH]))
            k = 0
            for thread_id, doc, chunks in batch:
                conn.execute("DELETE FROM chunks WHERE thread_id = ?", (thread_id,))
                rows = []
                for key, ordinal, text in chunks:
                    rows.append((thread_id, key, ordinal, text, _to_blob(vectors[k])))
                    k += 1
                conn.executemany("INSERT INTO chunks(thread_id, message_key, ordinal, text, embedding) "
                                 "VALUES (?, ?, ?, ?, ?)", rows)
                conn.execute("UPDATE threads SET indexed_hash = content_hash WHERE thread_id = ?", (thread_id,))
                job.add("threadsDone")
            conn.commit()
            batch, batch_chunks = [], 0

        for n, thread_id in enumerate(pending, 1):
            job.check_cancelled()
            doc = source.load_thread(thread_id)
            if doc is None:
                job.add("errors")
                job.log(f"Conversation file missing for {thread_id}", "error")
                continue
            job.current = doc.get("subject") or thread_id
            chunks = chunks_for_thread(doc)
            batch.append((thread_id, doc, chunks))
            batch_chunks += len(chunks)
            if batch_chunks >= EMBED_BATCH * 4:
                write_batch()
                job.progress = n / len(pending)
            if n % 500 == 0:
                job.log(f"Indexed {n} of {len(pending)} conversations")
        if batch:
            write_batch()
        job.progress = 1.0
        version = int(get_meta(conn, "index_version") or 0) + 1
        set_meta(conn, "index_version", str(version))
        conn.commit()
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        job.log(f"Index ready: {chunks} chunks across {total_threads} conversations")
    finally:
        client.close()
        conn.close()
