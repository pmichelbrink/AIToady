"""Access codes for remote browsers.

1. A remote browser asks for access. The server creates a 6-digit code for that request and
   shows it to the host (in the host's browser and in the server console).
2. The remote user types the code. The browser receives a random token in an HttpOnly cookie,
   so it is not asked again. Only a SHA-256 hash of the token is stored.
3. The host can revoke a device at any time.

Limits against guessing: codes expire after 10 minutes, are tied to the requesting IP,
allow 5 attempts each, and each IP gets 10 failed attempts per hour.
"""

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .store import utc_now

COOKIE_NAME = "aitoady_mail_token"
COOKIE_MAX_AGE = 400 * 24 * 3600  # browsers cap cookie lifetimes at 400 days

CODE_TTL_SECONDS = 600
MAX_ATTEMPTS_PER_CODE = 5
MAX_PENDING = 20
MAX_PENDING_PER_IP = 3
MAX_FAILURES_PER_IP_PER_HOUR = 10
LAST_SEEN_INTERVAL = 300

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    ip TEXT,
    user_agent TEXT,
    created TEXT NOT NULL,
    last_seen TEXT
);
"""


class AccessError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class PendingRequest:
    id: str
    code: str
    name: str
    ip: str
    user_agent: str
    created: float
    attempts: int = 0

    @property
    def expires(self) -> float:
        return self.created + CODE_TTL_SECONDS


@dataclass
class Outcome:
    seq: int
    request_id: str
    name: str
    ip: str
    result: str  # "approved", "denied" or "expired"
    at: str = field(default_factory=utc_now)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AccessManager:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._pending: dict[str, PendingRequest] = {}
        self._failures: dict[str, deque[float]] = {}
        self._outcomes: deque[Outcome] = deque(maxlen=50)
        self._seq = 0
        self._tokens: dict[str, int] = {}       # token hash -> device id
        self._last_seen: dict[int, float] = {}
        with self._connect() as conn:
            for row in conn.execute("SELECT id, token_hash FROM devices"):
                self._tokens[row[1]] = row[0]

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open, commit on success, always close."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            conn.row_factory = sqlite3.Row
            conn.executescript(SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _record(self, req: PendingRequest, result: str) -> None:
        self._seq += 1
        self._outcomes.append(Outcome(self._seq, req.id, req.name, req.ip, result))

    def _expire(self) -> None:
        now = time.time()
        for req in [r for r in self._pending.values() if r.expires <= now]:
            del self._pending[req.id]
            self._record(req, "expired")

    def _recent_failures(self, ip: str) -> deque[float]:
        failures = self._failures.setdefault(ip, deque())
        while failures and failures[0] < time.time() - 3600:
            failures.popleft()
        return failures

    # Remote side -------------------------------------------------------------------------------
    def create_request(self, ip: str, user_agent: str, name: str) -> PendingRequest:
        with self._lock:
            self._expire()
            if len(self._recent_failures(ip)) >= MAX_FAILURES_PER_IP_PER_HOUR:
                raise AccessError("Too many wrong codes from this device. Try again in an hour.", 429)
            mine = [r for r in self._pending.values() if r.ip == ip]
            if len(mine) >= MAX_PENDING_PER_IP:
                oldest = min(mine, key=lambda r: r.created)
                del self._pending[oldest.id]
            if len(self._pending) >= MAX_PENDING:
                raise AccessError("Too many pending access requests. Try again later.", 429)
            req = PendingRequest(id=secrets.token_urlsafe(12), code=f"{secrets.randbelow(10**6):06d}",
                                 name=(name.strip() or "Unnamed device")[:80], ip=ip,
                                 user_agent=user_agent[:300], created=time.time())
            self._pending[req.id] = req
            return req

    def verify(self, request_id: str, code: str, ip: str) -> str:
        """Check a code. On success, store the device and return its new token."""
        with self._lock:
            self._expire()
            if len(self._recent_failures(ip)) >= MAX_FAILURES_PER_IP_PER_HOUR:
                raise AccessError("Too many wrong codes from this device. Try again in an hour.", 429)
            req = self._pending.get(request_id)
            if req is None or req.ip != ip:
                raise AccessError("This request has expired or was denied. Request a new code.", 410)
            if not hmac.compare_digest(req.code, code.strip()):
                req.attempts += 1
                self._recent_failures(ip).append(time.time())
                if req.attempts >= MAX_ATTEMPTS_PER_CODE:
                    del self._pending[req.id]
                    self._record(req, "denied")
                    raise AccessError("Too many wrong codes. Request a new code.", 410)
                left = MAX_ATTEMPTS_PER_CODE - req.attempts
                raise AccessError(f"That code is not right. {left} attempt{'s' if left != 1 else ''} left.", 400)
            del self._pending[req.id]
            token = secrets.token_urlsafe(32)
            with self._connect() as conn:
                cur = conn.execute("INSERT INTO devices(token_hash, name, ip, user_agent, created, last_seen) "
                                   "VALUES (?, ?, ?, ?, ?, ?)",
                                   (_hash(token), req.name, req.ip, req.user_agent, utc_now(), utc_now()))
                self._tokens[_hash(token)] = cur.lastrowid  # type: ignore[assignment]
            self._record(req, "approved")
            return token

    def check_token(self, token: str | None, ip: str | None = None) -> bool:
        if not token:
            return False
        device_id = self._tokens.get(_hash(token))
        if device_id is None:
            return False
        now = time.time()
        if now - self._last_seen.get(device_id, 0) > LAST_SEEN_INTERVAL:
            self._last_seen[device_id] = now
            with self._connect() as conn:
                conn.execute("UPDATE devices SET last_seen = ?, ip = COALESCE(?, ip) WHERE id = ?",
                             (utc_now(), ip, device_id))
        return True

    # Host side ---------------------------------------------------------------------------------
    def requests(self) -> dict:
        with self._lock:
            self._expire()
            now = time.time()
            pending = [{"id": r.id, "code": r.code, "name": r.name, "ip": r.ip, "userAgent": r.user_agent,
                        "expiresInSeconds": int(r.expires - now)}
                       for r in sorted(self._pending.values(), key=lambda r: r.created)]
            outcomes = [{"seq": o.seq, "requestId": o.request_id, "name": o.name, "ip": o.ip,
                         "result": o.result, "at": o.at} for o in self._outcomes]
            return {"pending": pending, "outcomes": outcomes, "lastSeq": self._seq}

    def deny(self, request_id: str) -> None:
        with self._lock:
            req = self._pending.pop(request_id, None)
            if req:
                self._record(req, "denied")

    def devices(self) -> list[dict]:
        with self._connect() as conn:
            return [{"id": r["id"], "name": r["name"], "ip": r["ip"], "userAgent": r["user_agent"],
                     "created": r["created"], "lastSeen": r["last_seen"]}
                    for r in conn.execute("SELECT * FROM devices ORDER BY created DESC")]

    def revoke(self, device_id: int) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT token_hash FROM devices WHERE id = ?", (device_id,)).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
            self._tokens.pop(row[0], None)
            return True
