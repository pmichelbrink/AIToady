"""Ask the LLM a question about a specific list of emails (the Email Details Search results).

Unlike the Ask tab, there is no retrieval: every listed email is read. When they do not fit in
one prompt, the emails are read in batches. For each batch the model writes down only the
facts the question needs, tagged with email numbers, and the final answer comes from those notes.
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from datetime import date
from urllib.parse import quote

from . import orders
from .cleaner import html_to_text, normalize_text
from .indexer import message_header
from .parser import parse_message
from .llm import LLMError, LlmHub, is_context_overflow, prompt_char_budget
from .store import Source

MAX_MESSAGES = 500
MAX_MESSAGE_CHARS = 8000
MAX_ORIGINAL_CHARS = 20000  # forwards and quoted chains make original texts longer
MAX_FORWARD_DEPTH = 3       # forwarded emails attached inside forwarded emails
HISTORY_TURNS = 8           # earlier questions and answers sent with a follow-up
MAX_TURN_CHARS = 3000
NOTES_MAX_TOKENS = 1500     # per batch of notes, including any reasoning
NONE_REPLY = "NONE"
log = logging.getLogger(__name__)
_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
_BLANK_LINES = re.compile(r"\n\s*\n(\s*\n)+")

SYSTEM_PROMPT = """You answer questions about a set of the user's emails. Each email has a number like [3].
Use only these emails. Cite the emails you rely on with their numbers, e.g. [3] or [3][7].
Several emails can be about the same thing, for example the confirmation, shipping and delivery
emails for one order. Count each real-world item once, and say which emails you treated as the same item.
Treat emails as the same order only when they share an order number, or, when there is no number, the same
merchant and amount within a few days of each other. Equal amounts on different dates are usually separate
orders. Leave out cancelled orders, and say so.
Tell apart what actually happened (an order placed, an amount charged, a reply sent) from advertising,
offers, thresholds and examples: "$5 off a $20 order" is a promotion, not an order total.
When you add, count or compare numbers, list each value with its citation, then show the arithmetic.
If the emails do not contain the answer, say so plainly. Today's date is {today}."""

DIRECT_PROMPT = "Emails:\n\n{emails}\n\n---\n\nQuestion: {question}"

EXTRACT_PROMPT = """These are emails {first} to {last} of {total}. The user will ask this question about all {total} emails:

{question}

Do not answer the question yet. List every fact from these emails that is needed to answer it, one line per
fact, each with its email number in brackets. Include details that show when two emails are about the same
thing, such as order or invoice numbers, merchants, dates and amounts. If none of these emails is relevant,
reply with exactly {none}.

Emails:

{emails}"""

MERGE_PROMPT = """Combine these notes into one list. Keep every fact and its email numbers. Remove only lines that
repeat the same fact from the same email.

{notes}"""

FINAL_PROMPT = """Notes taken from {total} emails, with email numbers in brackets:

{notes}

---

Question: {question}"""


def _load(source: Source, refs: list[tuple[str, str]]) -> list[tuple[dict, dict]]:
    docs: dict[str, dict | None] = {}
    found = []
    for thread_id, key in refs:
        if thread_id not in docs:
            docs[thread_id] = source.load_thread(thread_id)
        doc = docs[thread_id]
        message = next((m for m in doc["messages"] if m["key"] == key), None) if doc else None
        if message is not None:
            found.append((doc, message))
    return found


def _forwarded_attachment(data: bytes, depth: int) -> str:
    """The text of an email that was forwarded as an attachment (.eml), with its own forwards."""
    inner = parse_message(data)
    people = ", ".join(p.get("address") or p.get("name") or "" for p in inner.to)
    sender = inner.sender or {}
    header = [f"From: {sender.get('name') or ''} <{sender.get('address') or ''}>", f"Date: {inner.date_header}",
              f"Subject: {inner.subject}", f"To: {people}"]
    body = inner.body_text if inner.body_text and inner.body_text.strip() else html_to_text(inner.body_html or "")
    parts = ["---------- Forwarded message (attached) ----------\n" + "\n".join(header) + "\n\n" + body.strip()]
    if depth < MAX_FORWARD_DEPTH:
        parts += [_forwarded_attachment(a.data, depth + 1) for a in inner.attachments
                  if a.content_type == "message/rfc822" and a.data]
    return "\n\n".join(parts)


def _original_text(message: dict, source: Source | None) -> str:
    """The text as sent, like the viewer's "Show original text": quoted replies, inline forwards and
    signatures included, plus the text of emails forwarded as attachments."""
    if message.get("bodyText") and message["bodyText"].strip():
        text = message["bodyText"]
    elif message.get("bodyHtml"):
        text = html_to_text(message["bodyHtml"])  # HTML-only email: the cleaned text drops forwards
    else:
        text = "\n\n".join(p for p in (message.get("cleanText"), message.get("signature")) if p)
    parts = [normalize_text(text)]
    for a in message.get("attachments", []) if source is not None else []:
        if a.get("contentType") != "message/rfc822":
            continue
        path = (source.root / a.get("path", "")).resolve()
        if not path.is_relative_to(source.attachments_dir.resolve()) or not path.is_file():
            continue
        try:
            parts.append(normalize_text(_forwarded_attachment(path.read_bytes(), 1)))
        except Exception as exc:  # a broken attachment should not stop the summary
            log.warning("Could not read forwarded email %s: %s", path.name, exc)
    return "\n\n".join(p for p in parts if p)


def email_text(doc: dict, message: dict, original: bool = False, source: Source | None = None) -> str:
    """The email as the model sees it: header plus body, without links (they waste context).

    The body is the cleaned text, or with `original` the full text including quotes, forwards and
    signatures (forwarded .eml attachments are read when `source` is given).
    """
    text = _original_text(message, source) if original else message.get("cleanText")
    body = _URL.sub("[link]", (text or "").strip())
    body = _BLANK_LINES.sub("\n\n", body)
    limit = MAX_ORIGINAL_CHARS if original else MAX_MESSAGE_CHARS
    if len(body) > limit:
        body = body[:limit] + "\n[... email shortened ...]"
    return f"{message_header(doc, message)}\n\n{body}"


def _batches(blocks: list[str], budget: int) -> list[list[int]]:
    """Group block indexes so each group's text fits in the budget."""
    groups: list[list[int]] = []
    size = 0
    for i, block in enumerate(blocks):
        if groups and size + len(block) <= budget:
            groups[-1].append(i)
            size += len(block)
        else:
            groups.append([i])
            size = len(block)
    return groups


async def _complete(hub: LlmHub, model: str, system: str, user: str, num_ctx: int,
                    max_tokens: int) -> str:
    parts = []
    async for event in hub.chat_stream(model, [{"role": "system", "content": system},
                                               {"role": "user", "content": user}],
                                       num_ctx, quick=True, max_tokens=max_tokens):
        if event["type"] == "token":
            parts.append(event["text"])
    return "".join(parts).strip()


def _prior_turns(history: list[dict] | None) -> list[dict]:
    """The last few questions and answers, so a follow-up like "who sent it?" makes sense.

    The emails themselves are sent again with each question, so earlier turns only need the text.
    """
    turns = [{"role": t["role"], "content": t["content"][:MAX_TURN_CHARS]} for t in history or []
             if t.get("role") in ("user", "assistant") and isinstance(t.get("content"), str) and t["content"].strip()]
    return turns[-HISTORY_TURNS:]


def attachment_url(source: Source, att: dict) -> str:
    return f"/api/sources/{source.slug}/attachments/{att['sha256']}?name={quote(att['filename'])}"


def source_ref(source: Source, n: int, doc: dict, m: dict) -> dict:
    """How the Ask tab lists an email the answer can cite as [n]."""
    sender = m.get("from") or {}
    return {
        "n": n, "threadId": doc["threadId"], "messageKey": m["key"],
        "subject": m.get("subject") or doc.get("subject") or "(no subject)",
        "from": sender.get("name") or sender.get("address") or "",
        "fromAddress": sender.get("address") or "",
        "date": m.get("date"),
        "snippet": (m.get("cleanText") or "")[:240],
        "attachments": [{"filename": a["filename"], "size": a["size"], "contentType": a["contentType"],
                         "url": attachment_url(source, a)}
                        for a in m.get("attachments", []) if a.get("disposition") != "inline"],
    }


async def _batch_requests(hub: LlmHub, model: str, system: str, prompts, groups: list[list[int]],
                          blocks: list[str], num_ctx: int):
    """Run one prompt per batch, splitting batches the model says are too long.

    `prompts(group)` builds a batch's prompt. Yields ("progress", event) and ("reply", group, text).
    """
    pending = list(groups)
    done = 0
    total = len(blocks)
    while pending:
        group = pending.pop(0)
        first, last = group[0] + 1, group[-1] + 1
        yield ("progress", {"type": "progress", "message": f"Reading emails {first}–{last} of {total}",
                            "step": done + 1, "steps": done + len(pending) + 2})
        try:
            text = await _complete(hub, model, system, prompts(group), num_ctx, NOTES_MAX_TOKENS)
        except LLMError as exc:
            # The model counted more tokens than estimated: retry with smaller batches.
            if is_context_overflow(exc) and len(group) > 1:
                half = len(group) // 2
                pending[:0] = [group[:half], group[half:]]
                continue
            if is_context_overflow(exc) and len(blocks[group[0]]) > 2000:
                blocks[group[0]] = blocks[group[0]][:len(blocks[group[0]]) // 2] + "\n[... email shortened ...]"
                pending.insert(0, group)
                continue
            raise
        done += 1
        yield ("reply", group, text)


async def _answer_orders(hub: LlmHub, model: str, system: str, question: str, items: list[tuple[dict, dict]],
                         blocks: list[str], budget: int, num_ctx: int) -> AsyncIterator[dict]:
    """Sum order totals: the model copies each order into a JSON line, code does the rest."""
    total = len(blocks)
    lines: list[orders.OrderLine] = []
    groups = _batches(blocks, budget - len(orders.EXTRACT_PROMPT))

    def prompt(group: list[int]) -> str:
        return orders.EXTRACT_PROMPT.format(first=group[0] + 1, last=group[-1] + 1, total=total, question=question,
                                            none=NONE_REPLY, emails="\n\n---\n\n".join(blocks[i] for i in group))

    passes = 0
    async for step in _batch_requests(hub, model, system, prompt, groups, blocks, num_ctx):
        if step[0] == "progress":
            yield step[1]
            continue
        _, group, text = step
        passes += 1
        lines.extend(orders.parse_lines(text, range(group[0] + 1, group[-1] + 2), items))
    yield {"type": "progress", "message": "Adding up the orders", "step": passes + 1, "steps": passes + 1}
    yield {"type": "token", "text": orders.summarize(lines, total)}
    yield {"type": "done", "emails": total, "passes": passes}


async def answer_results(source: Source, hub: LlmHub, model: str, question: str,
                         refs: list[tuple[str, str]], num_ctx: int,
                         with_sources: bool = False, original: bool = False,
                         history: list[dict] | None = None) -> AsyncIterator[dict]:
    """Answer from every listed email. with_sources also yields the numbered list (for the Ask tab);
    original gives the model the full text with quotes and signatures instead of the cleaned text;
    history holds earlier questions and answers about the same emails, for follow-up questions."""
    prior = _prior_turns(history)
    items = await asyncio.to_thread(_load, source, refs[:MAX_MESSAGES])
    if not items:
        yield {"type": "error", "message": "None of the listed emails could be found."}
        return
    if with_sources:
        yield {"type": "sources", "sources": [source_ref(source, n, doc, m) for n, (doc, m) in enumerate(items, 1)]}

    system = SYSTEM_PROMPT.format(today=date.today().isoformat())
    budget = max(3000, prompt_char_budget(num_ctx) - len(system) - len(question) - len(EXTRACT_PROMPT)
                 - sum(len(t["content"]) for t in prior))
    texts = await asyncio.to_thread(lambda: [email_text(doc, m, original, source) for doc, m in items])
    blocks = [f"[{n}]\n{text}"[:budget] for n, text in enumerate(texts, 1)]
    total = len(blocks)
    if orders.is_order_sum_question(question):
        async for event in _answer_orders(hub, model, system, question, items, blocks, budget, num_ctx):
            yield event
        return
    groups = _batches(blocks, budget)

    if len(groups) == 1:
        yield {"type": "progress", "message": f"Reading {total} email{'s' if total != 1 else ''}", "step": 1, "steps": 1}
        user = DIRECT_PROMPT.format(emails="\n\n---\n\n".join(blocks), question=question)
        try:
            async for event in hub.chat_stream(model, [{"role": "system", "content": system}, *prior,
                                                       {"role": "user", "content": user}],
                                               num_ctx, max_tokens=num_ctx // 2):
                yield event
            yield {"type": "done", "emails": total, "passes": 1}
            return
        except LLMError as exc:
            # Longer than estimated: fall back to reading in batches (the error comes before any text).
            if not is_context_overflow(exc):
                raise
            groups = _batches(blocks, budget // 2)
            if len(groups) == 1 and total > 1:
                groups = [list(range(total // 2)), list(range(total // 2, total))]

    # Too many emails for one prompt: take notes batch by batch, then answer from the notes.
    notes: list[str] = []
    done_batches = 0

    def notes_prompt(group: list[int]) -> str:
        return EXTRACT_PROMPT.format(first=group[0] + 1, last=group[-1] + 1, total=total, question=question,
                                     none=NONE_REPLY, emails="\n\n---\n\n".join(blocks[i] for i in group))

    async for step in _batch_requests(hub, model, system, notes_prompt, groups, blocks, num_ctx):
        if step[0] == "progress":
            yield step[1]
            continue
        text = step[2]
        done_batches += 1
        if text and text.strip().strip(".").upper() != NONE_REPLY:
            notes.append(text)

    # If the notes themselves are too long, merge them in rounds until they fit.
    steps = done_batches + 1
    while len("\n\n".join(notes)) > budget and len(notes) > 1:
        merged = []
        for group in _batches(notes, budget):
            yield {"type": "progress", "message": "Combining notes", "step": steps, "steps": steps}
            merged.append(await _complete(hub, model, system, MERGE_PROMPT.format(
                notes="\n\n".join(notes[i] for i in group)), num_ctx, NOTES_MAX_TOKENS * 2))
        if len(merged) >= len(notes):
            break
        notes = merged

    yield {"type": "progress", "message": "Writing the answer", "step": steps, "steps": steps}
    joined = "\n\n".join(notes)[:budget] if notes else "(No relevant facts were found in any email.)"
    user = FINAL_PROMPT.format(total=total, notes=joined, question=question)
    async for event in hub.chat_stream(model, [{"role": "system", "content": system}, *prior,
                                               {"role": "user", "content": user}],
                                       num_ctx, max_tokens=num_ctx // 2):
        yield event
    yield {"type": "done", "emails": total, "passes": done_batches}
