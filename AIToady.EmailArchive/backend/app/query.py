"""Answer a question about one email source with retrieval-augmented generation."""

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import date
from urllib.parse import quote

from . import question_filters
from .details import ensure_index as ensure_details_index
from .indexer import message_header
from .llm import LlmHub, prompt_char_budget, query_text
from .question_filters import QuestionFilter
from .search import VectorCache, hybrid_search
from .store import Source, get_meta

MAX_MESSAGE_CHARS = 4000
HISTORY_TURNS = 6
_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)

SYSTEM_PROMPT = """You answer questions about the user's email archive.
Use only the numbered emails provided with each question. Cite the emails you rely on with
their numbers in square brackets, e.g. [2] or [1][3]. If the emails do not contain the answer,
say so plainly instead of guessing. When an email has attachments that are relevant, mention
them by file name; you cannot read their contents. Today's date is {today}.
The numbered emails are only the few most relevant ones, not every email in the archive. When a
database count is given, use it for questions about how many emails there are. Without one, never
present the number of emails you were shown as a total: say you can only see a sample, and that
naming a sender's address or a date range in the question gives an exact count."""
MAX_FILTER_KEYS = 5000


def _attachment_url(source: Source, att: dict) -> str:
    return f"/api/sources/{source.slug}/attachments/{att['sha256']}?name={quote(att['filename'])}"


def _filter_matches(source: Source, filt: QuestionFilter) -> dict:
    """Exact counts for a filter, its newest messages, and the vector chunks of all its messages."""
    ensure_details_index(source)
    where, params = filt.where()
    conn = source.connect()
    try:
        total, threads, first, last = conn.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT m.thread_id), MIN(m.date_utc), MAX(m.date_utc) "
            f"FROM message_meta m WHERE {where}", params).fetchone()
        years = conn.execute(
            f"SELECT substr(m.date_utc, 1, 4), COUNT(*) FROM message_meta m WHERE {where} "
            f"AND m.date_utc IS NOT NULL GROUP BY 1 ORDER BY 1", params).fetchall()
        newest = [(r[0], r[1]) for r in conn.execute(
            f"SELECT m.thread_id, m.message_key FROM message_meta m WHERE {where} "
            f"ORDER BY m.date_utc DESC LIMIT ?", [*params, MAX_FILTER_KEYS])]
        chunk_ids = {r[0] for r in conn.execute(
            f"SELECT c.id FROM message_meta m JOIN chunks c ON c.thread_id = m.thread_id "
            f"AND c.message_key = m.message_key WHERE {where}", params)}
    finally:
        conn.close()
    return {"total": total, "threads": threads, "first": first, "last": last,
            "years": [(y, n) for y, n in years], "newest": newest, "chunks": chunk_ids}


def _facts(filt: QuestionFilter, match: dict, shown: int) -> str:
    if match["total"] == 0:
        return (f"Exact database count: no emails in this source match the filter {filt.describe()}.")
    text = (f"Exact database count, covering every email in this source (not only those shown): "
            f"{match['total']:,} emails in {match['threads']:,} conversations match the filter "
            f"{filt.describe()}.")
    if match["first"]:
        text += f" The earliest is dated {match['first'][:10]} and the latest {match['last'][:10]}."
    if len(match["years"]) > 1:
        text += " By year: " + ", ".join(f"{y}: {n:,}" for y, n in match["years"]) + "."
    text += f" The {shown} numbered emails below are only the most relevant of these."
    return text


def _retrieve(source: Source, cache: VectorCache, query_vector: list[float], question: str,
              limit: int, allowed: set[int] | None = None,
              fill: list[tuple[str, str]] | None = None) -> list[dict]:
    """The best messages for the question. With a filter, only chunks in `allowed` are searched,
    and the `fill` messages (newest matches) top up the list when few of them are indexed."""
    conn = source.connect()
    try:
        ids, matrix = cache.get(source, conn)
        hits = hybrid_search(conn, ids, matrix, query_vector, question, limit * 3, allowed)
    finally:
        conn.close()

    # Group chunk hits by message, keeping rank order.
    order: list[tuple[str, str]] = []
    chunk_texts: dict[tuple[str, str], list[str]] = {}
    for h in hits:
        k = (h["thread_id"], h["message_key"])
        if k not in chunk_texts:
            order.append(k)
            chunk_texts[k] = []
        chunk_texts[k].append(h["text"])
    for k in fill or []:
        if len(order) >= limit:
            break
        if k not in chunk_texts:
            order.append(k)
            chunk_texts[k] = []

    results = []
    docs: dict[str, dict | None] = {}
    for thread_id, key in order[:limit]:
        if thread_id not in docs:
            docs[thread_id] = source.load_thread(thread_id)
        doc = docs[thread_id]
        message = next((m for m in doc["messages"] if m["key"] == key), None) if doc else None
        if message is None:
            continue
        body = message.get("cleanText") or ""
        if len(body) > MAX_MESSAGE_CHARS:
            chunks = chunk_texts[(thread_id, key)]
            body = ("\n...\n".join(t.split("\n\n", 1)[-1] for t in chunks) if chunks
                    else body[:MAX_MESSAGE_CHARS] + "\n...")
        results.append({"doc": doc, "message": message, "body": body})
    return results


async def answer(source: Source, hub: LlmHub, cache: VectorCache, chat_model: str, question: str,
                 history: list[dict], num_ctx: int, max_messages: int) -> AsyncIterator[dict]:
    conn = source.connect()
    try:
        embed_model = get_meta(conn, "embedding_model")
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    finally:
        conn.close()
    if not embed_model or not chunk_count:
        yield {"type": "error", "message": f"'{source.name}' has no vector index yet. "
                                           "Build it on the host machine under Vector Index."}
        return

    filt, fallback = await question_filters.resolve(hub, chat_model, question, history, num_ctx)
    match = None
    if not filt.is_empty():
        match = await asyncio.to_thread(_filter_matches, source, filt)
        if match["total"] == 0 and filt.origin == "llm":
            # The LLM's reading of the question (a name, say) matched nothing: fall back.
            dropped = filt.describe()
            filt, match = fallback, None
            if not filt.is_empty():
                match = await asyncio.to_thread(_filter_matches, source, filt)
            yield {"type": "filter", "description": filt.describe(), "total": match["total"] if match else None,
                   "dropped": dropped}
        else:
            yield {"type": "filter", "description": filt.describe(), "total": match["total"], "dropped": None}

    query_vector = (await hub.embed(embed_model, [query_text(embed_model, question)]))[0]
    found = await asyncio.to_thread(_retrieve, source, cache, query_vector, question, max_messages,
                                    match["chunks"] if match else None, match["newest"] if match else None)

    budget = prompt_char_budget(num_ctx) - len(SYSTEM_PROMPT) - len(question) - 1500
    blocks, sources = [], []
    for item in found:
        doc, m = item["doc"], item["message"]
        n = len(sources) + 1
        block = f"[{n}]\n{message_header(doc, m)}\n\n{_URL.sub('[link]', item['body'])}"
        if budget - len(block) < 0 and blocks:
            break
        budget -= len(block)
        blocks.append(block)
        sender = m.get("from") or {}
        sources.append({
            "n": n, "threadId": doc["threadId"], "messageKey": m["key"],
            "subject": m.get("subject") or doc.get("subject") or "(no subject)",
            "from": sender.get("name") or sender.get("address") or "",
            "fromAddress": sender.get("address") or "",
            "date": m.get("date"),
            "snippet": (m.get("cleanText") or "")[:240],
            "attachments": [{"filename": a["filename"], "size": a["size"], "contentType": a["contentType"],
                             "url": _attachment_url(source, a)}
                            for a in m.get("attachments", []) if a.get("disposition") != "inline"],
        })
    yield {"type": "sources", "sources": sources}

    facts = f"{_facts(filt, match, len(blocks))}\n\n" if match else ""
    if blocks:
        context = "\n\n---\n\n".join(blocks)
        user = f"{facts}Emails:\n\n{context}\n\n---\n\nQuestion: {question}"
    else:
        user = f"{facts}No emails matched this question.\n\nQuestion: {question}"
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(today=date.today().isoformat())}]
    for turn in history[-HISTORY_TURNS:]:
        if turn.get("role") in ("user", "assistant") and isinstance(turn.get("content"), str):
            messages.append({"role": turn["role"], "content": turn["content"][:4000]})
    messages.append({"role": "user", "content": user})

    async for event in hub.chat_stream(chat_model, messages, num_ctx):
        yield event
    yield {"type": "done"}
