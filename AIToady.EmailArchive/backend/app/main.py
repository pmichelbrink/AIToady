"""FastAPI app: JSON API under /api and the built React UI at /.

Remote browsers need an access code (see remote_access.py) before they can query.
Extraction, indexing, job control and device management are host-only.
"""

import asyncio
import json
import logging
import mimetypes
import os
import re
import socket
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from urllib.parse import quote
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .access import is_local, require_local
from .details import SNIPPET_END, SNIPPET_START, DetailsQuery
from .details import ensure_index as ensure_details_index
from .details import search as search_details
from .config import settings
from .extractor import Extractor
from .indexer import run_index
from .jobs import JobManager
from .llm import LLMError, LlmHub
from .mbox_reader import archive_kind
from .query import answer
from .results_query import MAX_MESSAGES as MAX_RESULT_MESSAGES
from .results_query import answer_results
from .remote_access import COOKIE_MAX_AGE, COOKIE_NAME, AccessError, AccessManager
from .reclean import needs_reclean, run_reclean
from .search import VectorCache
from .sender_filters import count_matching, load_rules, normalize_rule, save_rules
from .sender_filters import suggestions as sender_suggestions
from .sender_purge import preview as purge_preview
from .sender_purge import run_purge
from .store import Source, SourceStore
from .thumbnails import thumbnail as make_thumbnail

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("email-archive")

MAX_SCAN_RESULTS = 5000


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app.state.store = SourceStore(settings.data_dir)
    app.state.jobs = JobManager(settings.data_dir / "logs")
    app.state.hub = LlmHub(settings.providers, settings.request_timeout)
    app.state.vectors = VectorCache()
    app.state.access = AccessManager(settings.data_dir / "access.db")
    log.info("Data directory: %s", settings.data_dir)
    threading.Thread(target=_backfill_details_indexes, args=(app.state.store,),
                     name="details-index", daemon=True).start()
    _start_reclean(app.state.store, app.state.jobs)
    if not settings.require_access_code:
        log.warning("requireAccessCode is off: anyone on the network can read the extracted email.")
    yield
    await app.state.hub.close()


def _start_reclean(store: SourceStore, jobs: JobManager) -> None:
    """Re-clean sources extracted with an older cleaner, as a job so extraction waits for it."""
    try:
        outdated = [s for s in store.list() if needs_reclean(s)]
    except Exception:
        log.exception("Could not check which sources need cleaning again")
        return
    if outdated:
        log.info("Cleaning again: %s", ", ".join(s.name for s in outdated))
        jobs.start("clean", ",".join(s.slug for s in outdated), lambda job: run_reclean(job, outdated))


def _backfill_details_indexes(store: SourceStore) -> None:
    """Index sources extracted before the details search existed (or with an older index)."""
    for source in store.list():
        try:
            ensure_details_index(source)
        except Exception:
            log.exception("Could not build the details search index for '%s'", source.name)


app = FastAPI(title="AIToady Email Archive", version="1.0.0", lifespan=lifespan)
host_only = [Depends(require_local)]

# Remote browsers may call these before they have an access token.
OPEN_PATHS = {"/api/session", "/api/access/request", "/api/access/verify"}


def _authorized(request: Request) -> bool:
    if is_local(request) or not settings.require_access_code:
        return True
    ip = request.client.host if request.client else None
    return request.app.state.access.check_token(request.cookies.get(COOKIE_NAME), ip)


@app.middleware("http")
async def remote_access_gate(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in OPEN_PATHS and not _authorized(request):
        return JSONResponse(status_code=401, content={"detail": "An access code is required."})
    return await call_next(request)


@app.exception_handler(LLMError)
async def _llm_error(_: Request, exc: LLMError):
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(AccessError)
async def _access_error(_: Request, exc: AccessError):
    return JSONResponse(status_code=exc.status, content={"detail": str(exc)})


def _store(request: Request) -> SourceStore:
    return request.app.state.store


def _source(request: Request, slug: str) -> Source:
    try:
        return _store(request).get(slug)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown email source '{slug}'.") from None


# Session and sources -----------------------------------------------------------------------------

@app.get("/api/session")
async def session(request: Request):
    return {"isHost": is_local(request), "authorized": _authorized(request),
            "accessCodeRequired": settings.require_access_code, "hostName": socket.gethostname(),
            "defaultChatModel": settings.default_chat_model,
            "defaultEmbeddingModel": settings.default_embedding_model}


# Remote access -----------------------------------------------------------------------------------

class AccessRequest(BaseModel):
    deviceName: str = Field(default="", max_length=80)


@app.post("/api/access/request")
def request_access(request: Request, body: AccessRequest):
    if is_local(request):
        raise HTTPException(status_code=400, detail="This machine is the host and does not need a code.")
    ip = request.client.host if request.client else "unknown"
    req = request.app.state.access.create_request(ip, request.headers.get("user-agent", ""), body.deviceName)
    log.warning("Access request from %s (%s): code %s", req.name, ip, req.code)
    return {"requestId": req.id, "expiresInSeconds": int(req.expires - req.created)}


class AccessVerify(BaseModel):
    requestId: str = Field(min_length=1, max_length=64)
    code: str = Field(min_length=1, max_length=12)


@app.post("/api/access/verify")
def verify_access(request: Request, body: AccessVerify):
    ip = request.client.host if request.client else "unknown"
    token = request.app.state.access.verify(body.requestId, body.code, ip)
    response = JSONResponse({"ok": True})
    # HttpOnly keeps scripts from reading it; SameSite=Strict keeps other sites from using it.
    response.set_cookie(COOKIE_NAME, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")
    return response


@app.get("/api/access/requests", dependencies=host_only)
def access_requests(request: Request):
    return request.app.state.access.requests()


@app.post("/api/access/requests/{request_id}/deny", dependencies=host_only)
def deny_access(request: Request, request_id: str):
    request.app.state.access.deny(request_id)
    return {"ok": True}


@app.get("/api/access/devices", dependencies=host_only)
def access_devices(request: Request):
    return request.app.state.access.devices()


@app.delete("/api/access/devices/{device_id}", dependencies=host_only)
def revoke_device(request: Request, device_id: int):
    if not request.app.state.access.revoke(device_id):
        raise HTTPException(status_code=404, detail="Device not found.")
    return {"ok": True}


@app.get("/api/sources")
def list_sources(request: Request):
    return [s.summary() for s in _store(request).list()]


class NewSource(BaseModel):
    name: str = Field(min_length=1, max_length=100)


@app.post("/api/sources", dependencies=host_only)
def create_source(request: Request, body: NewSource):
    try:
        return _store(request).create(body.name).summary()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/sources/{slug}/archives", dependencies=host_only)
def list_archives(request: Request, slug: str):
    conn = _source(request, slug).connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM archives ORDER BY id DESC LIMIT 200")]
    finally:
        conn.close()


def open_in_file_manager(path: Path) -> None:
    """Open a folder in File Explorer (or the platform's file manager) on the host's desktop."""
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


@app.post("/api/sources/{slug}/open-folder", dependencies=host_only)
def open_source_folder(request: Request, slug: str):
    source = _source(request, slug)
    try:
        open_in_file_manager(source.root)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not open {source.root}: {exc}") from None
    return {"ok": True, "path": str(source.root)}


def _skip_sender_items(source: Source) -> list[dict]:
    """Saved skip rules merged with fresh suggestions from the source's emails."""
    ensure_details_index(source)
    saved = {r.pattern: r for r in load_rules(source)}
    conn = source.connect()
    try:
        items = []
        for s in sender_suggestions(conn):
            rule = saved.pop(s["pattern"], None)
            items.append({**s, "enabled": bool(rule and rule.enabled), "manual": bool(rule and rule.manual),
                          "suggested": True})
        for rule in saved.values():  # added by hand, or no longer suggested
            messages, last = count_matching(conn, rule)
            items.append({"pattern": rule.pattern, "kind": rule.kind, "messages": messages, "lastDate": last,
                          "reasons": [], "name": "", "addresses": [], "subjects": [],
                          "enabled": rule.enabled, "manual": rule.manual, "suggested": False})
    finally:
        conn.close()
    return items


@app.get("/api/sources/{slug}/skip-senders", dependencies=host_only)
async def get_skip_senders(request: Request, slug: str):
    """Senders to skip during extraction: saved choices plus suggestions (all off unless chosen)."""
    source = _source(request, slug)
    return {"items": await asyncio.to_thread(_skip_sender_items, source)}


class SkipRuleIn(BaseModel):
    pattern: str = Field(min_length=3, max_length=320)
    enabled: bool = False
    manual: bool = False


class SkipRules(BaseModel):
    rules: list[SkipRuleIn] = Field(max_length=5000)


@app.put("/api/sources/{slug}/skip-senders", dependencies=host_only)
def put_skip_senders(request: Request, slug: str, body: SkipRules):
    source = _source(request, slug)
    rules = []
    for item in body.rules:
        rule = normalize_rule(item.pattern)
        if rule is None:
            raise HTTPException(status_code=400, detail=f"'{item.pattern}' is not an email address or domain.")
        rule.enabled, rule.manual = item.enabled, item.manual
        # Only keep what matters: rules that are on, and anything typed in by hand.
        if rule.enabled or rule.manual:
            rules.append(rule)
    save_rules(source, rules)
    enabled = sum(r.enabled for r in rules)
    return {"ok": True, "enabled": enabled}


@app.get("/api/sources/{slug}/skip-senders/remove", dependencies=host_only)
async def preview_remove_skipped(request: Request, slug: str):
    """How many extracted emails the checked senders have, before removing them."""
    source = _source(request, slug)
    return await asyncio.to_thread(purge_preview, source)


@app.post("/api/sources/{slug}/skip-senders/remove", dependencies=host_only)
async def remove_skipped(request: Request, slug: str):
    """Remove emails from checked senders that were extracted before they were checked."""
    source = _source(request, slug)
    return _start(request, "remove", source, lambda job: run_purge(job, source))


@app.get("/api/sources/{slug}/threads/{thread_id}")
def get_thread(request: Request, slug: str, thread_id: str, full: bool = False):
    doc = _source(request, slug).load_thread(thread_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if not full:
        for m in doc["messages"]:
            m.pop("headers", None)
            m.pop("bodyHtml", None)
    return doc


@app.get("/api/sources/{slug}/details-search")
async def details_search(request: Request, slug: str, sender: str = "", recipients: str = "",
                         subject: str = "", body: str = "", attachment: str = "", after: str = "",
                         before: str = "", hasAttachments: bool = False, sort: str = "date",
                         order: str = "desc", offset: int = 0, limit: int = 100):
    """Find messages by date, sender, recipients, subject, body words and attachment names.

    All filled-in fields must match. `attachment` matches the original file name, or the stored
    file's name, path or hash prefix. `sort` is date, from, to, subject or attachments (the
    number of attachments); `order` is asc or desc.
    """
    source = _source(request, slug)
    if order not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="order must be 'asc' or 'desc'.")
    query = DetailsQuery(sender=sender, recipients=recipients, subject=subject, body=body,
                         attachment=attachment, after=after, before=before, has_attachments=hasAttachments,
                         sort=sort, descending=order == "desc", offset=offset, limit=limit)

    def run() -> dict:
        ensure_details_index(source)
        conn = source.connect()
        try:
            return search_details(conn, query)
        finally:
            conn.close()

    try:
        data = await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    def attachment_info(a: dict) -> dict:
        return {"filename": a["filename"], "diskName": a["disk_name"], "sha256": a["sha256"],
                "diskPath": str(source.attachments_dir / a["sha256"][:2] / a["disk_name"]),
                "contentType": a["content_type"], "size": a["size"], "disposition": a["disposition"],
                "matched": bool(a["matched"]),
                "url": f"/api/sources/{source.slug}/attachments/{a['sha256']}?name={quote(a['filename'])}"}

    return {
        "total": data["total"], "offset": offset, "snippetMarkers": [SNIPPET_START, SNIPPET_END],
        "results": [{
            "threadId": r["thread_id"], "messageKey": r["message_key"], "date": r["date"],
            "from": r["sender"], "fromAddress": r["sender_address"], "to": r["recipients"],
            "subject": r["subject"], "snippet": r["snippet"] or "",
            "attachments": [attachment_info(a) for a in r["attachments"]],
        } for r in data["results"]],
    }


_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\r\n\x00-\x1f]+')


# Only these types may open in the browser tab; everything else is always downloaded, so an
# attached HTML or SVG file can never run scripts on this site.
INLINE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp", "application/pdf"}


@app.get("/api/sources/{slug}/attachments/{sha}")
def get_attachment(request: Request, slug: str, sha: str, name: str = "attachment", inline: bool = False,
                         type: str = ""):
    """Download an attachment. With inline=1, images and PDFs open in the browser instead.

    `type` is the attachment's content type from the email, used when the file name has no
    useful extension (e.g. "attachment-1.bin" sent as image/jpg). Only INLINE_TYPES are honoured.
    """
    source = _source(request, slug)
    path = source.attachment_file(sha)
    if path is None or not path.resolve().is_relative_to(source.attachments_dir.resolve()):
        raise HTTPException(status_code=404, detail="Attachment not found.")
    filename = _UNSAFE_NAME.sub("_", name).strip() or path.name
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    declared = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg"}.get(type.lower(), type.lower())
    if media_type not in INLINE_TYPES and declared in INLINE_TYPES:
        media_type = declared
    disposition = "inline" if inline and media_type in INLINE_TYPES else "attachment"
    return FileResponse(path, media_type=media_type, filename=filename, content_disposition_type=disposition,
                        headers={"X-Content-Type-Options": "nosniff"})


@app.get("/api/sources/{slug}/attachments/{sha}/thumbnail")
async def get_thumbnail(request: Request, slug: str, sha: str):
    """A small WebP preview of an image or PDF attachment; 404 when it cannot be previewed."""
    source = _source(request, slug)
    path = await asyncio.to_thread(make_thumbnail, source, sha)
    if path is None:
        raise HTTPException(status_code=404, detail="No preview for this attachment.")
    # Attachments are content-addressed, so a thumbnail never changes.
    return FileResponse(path, media_type="image/webp",
                        headers={"Cache-Control": "private, max-age=31536000, immutable",
                                 "X-Content-Type-Options": "nosniff"})


# Models ------------------------------------------------------------------------------------------

@app.get("/api/models")
async def list_models(request: Request):
    return await request.app.state.hub.list_models()


# Extraction and indexing (host only) -------------------------------------------------------------

class ScanRequest(BaseModel):
    path: str = Field(min_length=1)


def _scan(path: Path) -> list[dict]:
    if path.is_file():
        return [{"path": str(path), "size": path.stat().st_size, "kind": archive_kind(path) or "mbox"}]
    if not path.is_dir():
        raise HTTPException(status_code=400, detail=f"'{path}' does not exist.")
    found = []
    for candidate in sorted(path.rglob("*")):
        if candidate.is_file() and (kind := archive_kind(candidate)):
            found.append({"path": str(candidate), "size": candidate.stat().st_size, "kind": kind})
            if len(found) >= MAX_SCAN_RESULTS:
                break
    return found


MAX_BROWSE_ENTRIES = 3000


def _places() -> list[dict]:
    home = Path.home()
    places = [{"name": n, "path": str(p)} for n, p in
              (("Home", home), ("Desktop", home / "Desktop"), ("Downloads", home / "Downloads"),
               ("Documents", home / "Documents")) if p.is_dir()]
    if os.name == "nt":
        drives = os.listdrives() if hasattr(os, "listdrives") else [f"{c}:\\" for c in "CDEFGH"]
        places += [{"name": d.rstrip("\\"), "path": d} for d in drives if Path(d).exists()]
    else:
        places.append({"name": "/", "path": "/"})
    return places


@app.get("/api/browse", dependencies=host_only)
def browse(path: str = ""):
    """List a folder on the host so the UI can pick an archive file or folder.

    A path that no longer exists opens its nearest existing parent folder instead.
    """
    requested = Path(path.strip().strip('"')) if path.strip() else Path.home()
    folder = requested
    if folder.is_file():
        folder = folder.parent
    while not folder.is_dir() and folder.parent != folder:
        folder = folder.parent
    if not folder.is_dir():
        raise HTTPException(status_code=400, detail=f"'{requested}' is not a folder.")
    missing = str(requested) if folder != requested and not requested.is_file() else None
    folder = folder.resolve()
    entries = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if entry.name.startswith(".") or len(entries) >= MAX_BROWSE_ENTRIES:
                    continue
                try:
                    if entry.is_dir():
                        entries.append({"name": entry.name, "path": entry.path, "kind": "folder", "size": None})
                    elif entry.is_file():
                        kind = archive_kind(Path(entry.path))
                        entries.append({"name": entry.name, "path": entry.path, "kind": kind or "file",
                                        "size": entry.stat().st_size})
                except OSError:
                    continue
    except PermissionError:
        raise HTTPException(status_code=403, detail=f"No permission to read '{folder}'.") from None
    entries.sort(key=lambda e: (e["kind"] != "folder", e["name"].lower()))
    parent = str(folder.parent) if folder.parent != folder else None
    return {"path": str(folder), "parent": parent, "entries": entries, "places": _places(),
            "truncated": len(entries) >= MAX_BROWSE_ENTRIES, "missing": missing}


@app.post("/api/scan", dependencies=host_only)
def scan(body: ScanRequest):
    path = Path(body.path.strip().strip('"'))
    return {"files": _scan(path)}


class ExtractRequest(BaseModel):
    source: str
    paths: list[str] = Field(min_length=1)


@app.post("/api/extract", dependencies=host_only)
async def start_extract(request: Request, body: ExtractRequest):
    source = _source(request, body.source)
    paths = [Path(p) for p in dict.fromkeys(body.paths)]
    missing = [str(p) for p in paths if not p.is_file()]
    if missing:
        raise HTTPException(status_code=400, detail=f"Not found: {', '.join(missing[:5])}")

    def work(job):
        job.log(f"Extracting {len(paths)} archive(s) into '{source.name}'")
        Extractor(source, job, settings.save_raw_eml).run(paths)

    return _start(request, "extract", source, work)


class IndexRequest(BaseModel):
    source: str
    embeddingModel: str


@app.post("/api/index", dependencies=host_only)
async def start_index(request: Request, body: IndexRequest):
    source = _source(request, body.source)
    hub = request.app.state.hub

    def work(job):
        run_index(job, source, hub, body.embeddingModel, settings.request_timeout)

    return _start(request, "index", source, work)


def _start(request: Request, kind: str, source: Source, work) -> dict:
    try:
        job = request.app.state.jobs.start(kind, source.slug, work)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return job.snapshot()


@app.get("/api/jobs/current", dependencies=host_only)
async def current_job(request: Request, since: int = 0):
    job = request.app.state.jobs.current
    return job.snapshot(since) if job else None


@app.post("/api/jobs/cancel", dependencies=host_only)
async def cancel_job(request: Request):
    job = request.app.state.jobs.current
    if job and job.status == "running":
        job.cancel()
        job.log("Cancelling...", "warning")
    return {"ok": True}


# Query -------------------------------------------------------------------------------------------

class ChatTurn(BaseModel):
    role: str
    content: str


class QueryRequest(BaseModel):
    source: str
    model: str
    question: str = Field(min_length=1, max_length=4000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=40)


@app.post("/api/query")
async def query(request: Request, body: QueryRequest):
    source = _source(request, body.source)
    state = request.app.state

    async def stream():
        try:
            async for event in answer(source, state.hub, state.vectors, body.model, body.question,
                                      [t.model_dump() for t in body.history], settings.num_ctx,
                                      settings.max_context_messages):
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except LLMError as exc:
            yield json.dumps({"type": "error", "message": str(exc)}) + "\n"
        except Exception as exc:
            log.exception("Query failed")
            yield json.dumps({"type": "error", "message": f"Query failed: {exc}"}) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class MessageRef(BaseModel):
    threadId: str = Field(min_length=1, max_length=64)
    messageKey: str = Field(min_length=1, max_length=1000)


class ResultsQuestion(BaseModel):
    model: str
    question: str = Field(min_length=1, max_length=4000)
    messages: list[MessageRef] = Field(min_length=1, max_length=MAX_RESULT_MESSAGES)
    original: bool = False  # full text with quotes and signatures, as in the viewer's "Show original text"
    history: list[ChatTurn] = Field(default_factory=list, max_length=40)  # earlier questions and answers


@app.post("/api/sources/{slug}/ask-results")
async def ask_results(request: Request, slug: str, body: ResultsQuestion):
    """Answer a question using exactly the listed emails, numbered in the order given."""
    source = _source(request, slug)
    hub = request.app.state.hub
    refs = [(m.threadId, m.messageKey) for m in body.messages]

    async def stream():
        try:
            async for event in answer_results(source, hub, body.model, body.question, refs, settings.num_ctx,
                                              original=body.original,
                                              history=[t.model_dump() for t in body.history]):
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except LLMError as exc:
            yield json.dumps({"type": "error", "message": str(exc)}) + "\n"
        except Exception as exc:
            log.exception("Question about search results failed")
            yield json.dumps({"type": "error", "message": f"The question failed: {exc}"}) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# Frontend ----------------------------------------------------------------------------------------

if (settings.frontend_dist / "index.html").is_file():
    app.mount("/assets", StaticFiles(directory=settings.frontend_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(status_code=404)
        candidate = (settings.frontend_dist / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(settings.frontend_dist.resolve()):
            return FileResponse(candidate)
        return FileResponse(settings.frontend_dist / "index.html")
