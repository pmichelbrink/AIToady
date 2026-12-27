"""On-disk layout for email sources.

<data_dir>/sources/<slug>/
    source.json                 name and creation time
    index.db                    SQLite: de-duplication keys, thread summaries, vector chunks
    threads/<id[:2]>/<id>.json  one file per conversation (see FORMAT.md)
    attachments/<sha[:2]>/<sha256><ext>   content-addressed attachment files
    raw/<sha[:2]>/<sha256>.eml  original messages (only when saveRawEml is on)
"""

import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .cleaner import CLEAN_VERSION

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
THREAD_ID_RE = re.compile(r"^[0-9a-f]{16,40}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS message_keys (
    key TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    present INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_message_keys_thread ON message_keys(thread_id);
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    subject TEXT,
    subject_norm TEXT,
    participants TEXT,
    first_date TEXT,
    last_date TEXT,
    message_count INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    indexed_hash TEXT
);
CREATE INDEX IF NOT EXISTS ix_threads_subject ON threads(subject_norm);
CREATE TABLE IF NOT EXISTS archives (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    size INTEGER,
    started TEXT,
    finished TEXT,
    status TEXT,
    messages INTEGER DEFAULT 0,
    new_messages INTEGER DEFAULT 0,
    duplicates INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sender_stats (sender TEXT PRIMARY KEY, messages INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sender_lines (
    sender TEXT NOT NULL,
    line TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (sender, line)
);
CREATE TABLE IF NOT EXISTS attachment_refs (
    thread_id TEXT NOT NULL,
    message_key TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    disk_name TEXT NOT NULL,
    content_type TEXT,
    size INTEGER,
    disposition TEXT,
    subject TEXT,
    sender_name TEXT,
    sender_address TEXT,
    date TEXT
);
CREATE INDEX IF NOT EXISTS ix_attachment_refs_thread ON attachment_refs(thread_id);
CREATE INDEX IF NOT EXISTS ix_attachment_refs_sha ON attachment_refs(sha256);
CREATE INDEX IF NOT EXISTS ix_attachment_refs_message ON attachment_refs(thread_id, message_key);
CREATE TABLE IF NOT EXISTS message_meta (
    id INTEGER PRIMARY KEY,
    thread_id TEXT NOT NULL,
    message_key TEXT NOT NULL,
    date TEXT,
    date_utc TEXT,
    sender TEXT,
    sender_name TEXT,
    sender_address TEXT,
    recipients TEXT,
    subject TEXT,
    body TEXT,
    attachment_count INTEGER NOT NULL DEFAULT 0,
    sender_sort TEXT,
    recipients_sort TEXT,
    subject_sort TEXT,
    bulk INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_message_meta_thread ON message_meta(thread_id);
CREATE INDEX IF NOT EXISTS ix_message_meta_date ON message_meta(date_utc);
CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(
    body, content='message_meta', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS message_meta_ai AFTER INSERT ON message_meta BEGIN
    INSERT INTO message_fts(rowid, body) VALUES (new.id, new.body);
END;
CREATE TRIGGER IF NOT EXISTS message_meta_ad AFTER DELETE ON message_meta BEGIN
    INSERT INTO message_fts(message_fts, rowid, body) VALUES ('delete', old.id, old.body);
END;
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    thread_id TEXT NOT NULL,
    message_key TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS ix_chunks_thread ON chunks(thread_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:63]
    return slug or "source"


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Source:
    def __init__(self, root: Path, slug: str, name: str, created: str):
        self.root = root
        self.slug = slug
        self.name = name
        self.created = created
        self.threads_dir = root / "threads"
        self.attachments_dir = root / "attachments"
        self.raw_dir = root / "raw"
        self.db_path = root / "index.db"

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(SCHEMA)
        _migrate(conn)
        return conn

    # Threads ---------------------------------------------------------------------------------
    def thread_rel_path(self, thread_id: str) -> str:
        return f"threads/{thread_id[:2]}/{thread_id}.json"

    def thread_file(self, thread_id: str) -> Path:
        return self.root / self.thread_rel_path(thread_id)

    def load_thread(self, thread_id: str) -> dict | None:
        if not THREAD_ID_RE.match(thread_id):
            return None
        path = self.thread_file(thread_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save_thread(self, doc: dict) -> None:
        data = json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8")
        write_atomic(self.thread_file(doc["threadId"]), data)

    def delete_thread_file(self, thread_id: str) -> None:
        self.thread_file(thread_id).unlink(missing_ok=True)

    # Attachments -----------------------------------------------------------------------------
    def attachment_file(self, sha: str) -> Path | None:
        """Find an attachment by its SHA-256. Returns None for unknown or malformed hashes."""
        if not SHA_RE.match(sha):
            return None
        folder = self.attachments_dir / sha[:2]
        if not folder.is_dir():
            return None
        for candidate in folder.glob(f"{sha}*"):
            if candidate.is_file():
                return candidate
        return None

    # Summary ---------------------------------------------------------------------------------
    def summary(self) -> dict:
        info = {"slug": self.slug, "name": self.name, "created": self.created,
                "path": str(self.root), "threads": 0, "messages": 0, "indexedThreads": 0,
                "pendingThreads": 0, "chunks": 0, "embeddingModel": None, "lastExtraction": None}
        if not self.db_path.exists():
            return info
        conn = self.connect()
        try:
            info["threads"] = conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0]
            info["messages"] = conn.execute(
                "SELECT COUNT(*) FROM message_keys WHERE present = 1").fetchone()[0]
            info["indexedThreads"] = conn.execute(
                "SELECT COUNT(*) FROM threads WHERE indexed_hash = content_hash").fetchone()[0]
            info["pendingThreads"] = info["threads"] - info["indexedThreads"]
            info["chunks"] = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            info["embeddingModel"] = get_meta(conn, "embedding_model")
            row = conn.execute("SELECT MAX(finished) FROM archives WHERE status = 'completed'").fetchone()
            info["lastExtraction"] = row[0]
        finally:
            conn.close()
        return info


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a database was created. Values are filled by re-indexing."""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(message_meta)")}
    for column in ("sender_sort", "recipients_sort", "subject_sort"):
        if column not in columns:
            conn.execute(f"ALTER TABLE message_meta ADD COLUMN {column} TEXT")
    if "bulk" not in columns:
        conn.execute("ALTER TABLE message_meta ADD COLUMN bulk INTEGER NOT NULL DEFAULT 0")
    if "skipped" not in {r[1] for r in conn.execute("PRAGMA table_info(archives)")}:
        conn.execute("ALTER TABLE archives ADD COLUMN skipped INTEGER DEFAULT 0")
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


class SourceStore:
    def __init__(self, data_dir: Path):
        self.root = data_dir / "sources"

    def list(self) -> list[Source]:
        if not self.root.is_dir():
            return []
        sources = []
        for folder in sorted(self.root.iterdir()):
            meta = folder / "source.json"
            if folder.is_dir() and meta.is_file():
                info = json.loads(meta.read_text(encoding="utf-8"))
                sources.append(Source(folder, folder.name, info.get("name", folder.name),
                                      info.get("created", "")))
        return sources

    def get(self, slug: str) -> Source:
        if not SLUG_RE.match(slug):
            raise KeyError(slug)
        folder = self.root / slug
        meta = folder / "source.json"
        if not meta.is_file():
            raise KeyError(slug)
        info = json.loads(meta.read_text(encoding="utf-8"))
        return Source(folder, slug, info.get("name", slug), info.get("created", ""))

    def create(self, name: str) -> Source:
        name = name.strip()
        if not name:
            raise ValueError("A source name is required.")
        base = slugify(name)
        slug, n = base, 2
        while (self.root / slug).exists():
            slug = f"{base[:58]}-{n}"
            n += 1
        folder = self.root / slug
        folder.mkdir(parents=True)
        created = utc_now()
        (folder / "source.json").write_text(
            json.dumps({"name": name, "created": created}, indent=2), encoding="utf-8")
        source = Source(folder, slug, name, created)
        conn = source.connect()
        try:  # a new source is extracted with the current cleaner, so it never needs re-cleaning
            set_meta(conn, "clean_version", CLEAN_VERSION)
            conn.commit()
        finally:
            conn.close()
        return source
