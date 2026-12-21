"""Background jobs (extraction, indexing) with live stats and a log the UI polls."""

import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .store import utc_now

log = logging.getLogger(__name__)


class JobCancelled(Exception):
    pass


class Job:
    LOG_LIMIT = 2000

    def __init__(self, kind: str, source: str, log_dir: Path):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.source = source
        self.status = "running"
        self.started = utc_now()
        self.finished: str | None = None
        self.error: str | None = None
        self.stats: dict[str, object] = {}
        self.progress = 0.0           # 0..1
        self.rate_key: str | None = None  # stat used for the items/second figure
        self.current = ""
        self._t0 = time.monotonic()
        self._t1: float | None = None
        self._lock = threading.Lock()
        self._log: deque[dict] = deque(maxlen=self.LOG_LIMIT)
        self._seq = 0
        self._cancel = threading.Event()
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._file = open(log_dir / f"{stamp}-{kind}-{source}.log", "a", encoding="utf-8")

    # Called from the worker thread ---------------------------------------------------------
    def log(self, message: str, level: str = "info") -> None:
        with self._lock:
            self._seq += 1
            entry = {"seq": self._seq, "time": utc_now(), "level": level, "message": message}
            self._log.append(entry)
        self._file.write(f"{entry['time']} {level.upper():7} {message}\n")
        self._file.flush()

    def add(self, key: str, amount: int = 1) -> None:
        with self._lock:
            self.stats[key] = int(self.stats.get(key, 0)) + amount  # type: ignore[arg-type]

    def set(self, **values: object) -> None:
        with self._lock:
            self.stats.update(values)

    def check_cancelled(self) -> None:
        if self._cancel.is_set():
            raise JobCancelled()

    def cancel(self) -> None:
        self._cancel.set()

    def _finish(self, status: str, error: str | None = None) -> None:
        self.status = status
        self.error = error
        self.finished = utc_now()
        self._t1 = time.monotonic()
        self._file.close()

    # Called from the API ---------------------------------------------------------------------
    def snapshot(self, since: int = 0) -> dict:
        with self._lock:
            elapsed = (self._t1 or time.monotonic()) - self._t0
            rate = None
            if self.rate_key and elapsed > 0:
                rate = float(self.stats.get(self.rate_key, 0)) / elapsed  # type: ignore[arg-type]
            eta = None
            if self.status == "running" and 0.001 < self.progress < 1:
                eta = elapsed * (1 - self.progress) / self.progress
            return {
                "id": self.id, "kind": self.kind, "source": self.source, "status": self.status,
                "started": self.started, "finished": self.finished, "error": self.error,
                "elapsedSeconds": round(elapsed, 1), "etaSeconds": round(eta, 1) if eta else None,
                "progress": round(self.progress, 4), "rate": round(rate, 2) if rate else None,
                "rateUnit": self.rate_key, "current": self.current, "stats": dict(self.stats),
                "log": [e for e in self._log if e["seq"] > since], "lastSeq": self._seq,
            }


class JobManager:
    """Runs one job at a time so extraction and indexing never write the same source at once."""

    def __init__(self, log_dir: Path):
        self.log_dir = log_dir
        self._lock = threading.Lock()
        self.current: Job | None = None

    def start(self, kind: str, source: str, work: Callable[[Job], None]) -> Job:
        with self._lock:
            if self.current and self.current.status == "running":
                raise RuntimeError(f"A {self.current.kind} job is already running.")
            job = Job(kind, source, self.log_dir)
            self.current = job

        def runner() -> None:
            try:
                work(job)
                job.log("Finished.")
                job._finish("completed")
            except JobCancelled:
                job.log("Cancelled by user.", "warning")
                job._finish("cancelled")
            except Exception as exc:  # report every failure to the UI
                log.exception("Job %s failed", job.id)
                job.log(f"Failed: {exc}", "error")
                job._finish("failed", str(exc))

        threading.Thread(target=runner, name=f"job-{kind}", daemon=True).start()
        return job
