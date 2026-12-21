"""Hybrid retrieval: vector similarity plus SQLite FTS5 keyword search, fused by rank.

Embeddings find messages by meaning; keywords catch names, numbers and exact phrases that
embeddings often miss. Reciprocal rank fusion combines both lists.
"""

import re
import sqlite3
import threading

import numpy as np

from .store import Source, get_meta

RRF_K = 60
CANDIDATES = 50
_STOPWORDS = set("""a an and are as at be but by can could did do does for from had has have how i if in
into is it its me my of on or our so that the their them then there these they this to was we were what
when where which who whom why will with would you your about any all also been email emails mail message
messages tell find show""".split())


class VectorCache:
    """Keeps each source's embedding matrix in memory until the index version changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, tuple[str, np.ndarray, np.ndarray]] = {}

    def get(self, source: Source, conn: sqlite3.Connection) -> tuple[np.ndarray, np.ndarray]:
        version = f"{get_meta(conn, 'index_version')}:{get_meta(conn, 'embedding_model')}"
        with self._lock:
            cached = self._data.get(source.slug)
            if cached and cached[0] == version:
                return cached[1], cached[2]
        rows = conn.execute("SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL").fetchall()
        if rows:
            ids = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
            matrix = np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
        else:
            ids, matrix = np.zeros(0, dtype=np.int64), np.zeros((0, 1), dtype=np.float32)
        with self._lock:
            self._data[source.slug] = (version, ids, matrix)
        return ids, matrix


def fts_query(question: str) -> str | None:
    words = re.findall(r"[\w][\w.@'-]*[\w]|[\w]", question.lower())
    terms = [w for w in dict.fromkeys(words) if w not in _STOPWORDS and len(w) > 1][:16]
    if not terms:
        return None
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


def hybrid_search(conn: sqlite3.Connection, ids: np.ndarray, matrix: np.ndarray,
                  query_vector: list[float], question: str, limit: int,
                  allowed: set[int] | None = None) -> list[sqlite3.Row]:
    """Best chunks for the question. `allowed` limits the search to those chunk ids."""
    scores: dict[int, float] = {}
    if allowed is not None and not allowed:
        return []

    if len(ids):
        q = np.asarray(query_vector, dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        if q.shape[0] == matrix.shape[1]:
            sims = matrix @ q
            if allowed is not None:
                sims = np.where(np.isin(ids, np.fromiter(allowed, dtype=np.int64, count=len(allowed))),
                                sims, -np.inf)
            top = [i for i in np.argsort(-sims)[:CANDIDATES] if np.isfinite(sims[i])]
            for rank, i in enumerate(top):
                scores[int(ids[i])] = scores.get(int(ids[i]), 0.0) + 1.0 / (RRF_K + rank + 1)

    match = fts_query(question)
    if match:
        # With a filter, look further down the keyword ranking and keep only allowed chunks.
        depth = CANDIDATES if allowed is None else 5000
        try:
            rows = conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? "
                                "ORDER BY bm25(chunks_fts) LIMIT ?", (match, depth)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        if allowed is not None:
            rows = [r for r in rows if r[0] in allowed][:CANDIDATES]
        for rank, r in enumerate(rows):
            scores[r[0]] = scores.get(r[0], 0.0) + 1.0 / (RRF_K + rank + 1)

    best = sorted(scores, key=lambda cid: -scores[cid])[:limit]
    if not best:
        return []
    marks = ",".join("?" * len(best))
    rows = {r["id"]: r for r in conn.execute(
        f"SELECT id, thread_id, message_key, ordinal, text FROM chunks WHERE id IN ({marks})", best)}
    return [rows[cid] for cid in best if cid in rows]
