"""Ask the LLM a question about a specific list of emails (the Email Details Search results).

Unlike the Ask tab, there is no retrieval: every listed email is read. When they do not fit in
one prompt, the emails are read in batches. For each batch the model writes down only the
facts the question needs, tagged with email numbers, and the final answer comes from those notes.
"""

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import date

from .indexer import message_header
from .llm import LLMError, LlmHub, is_context_overflow, prompt_char_budget
from .store import Source

MAX_MESSAGES = 500
MAX_MESSAGE_CHARS = 8000
NOTES_MAX_TOKENS = 1500     # per batch of notes, including any reasoning
NONE_REPLY = "NONE"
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


def email_text(doc: dict, message: dict) -> str:
    """The email as the model sees it: header plus cleaned body, without links (they waste context)."""
    body = _URL.sub("[link]", (message.get("cleanText") or "").strip())
    body = _BLANK_LINES.sub("\n\n", body)
    if len(body) > MAX_MESSAGE_CHARS:
        body = body[:MAX_MESSAGE_CHARS] + "\n[... email shortened ...]"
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


async def answer_results(source: Source, hub: LlmHub, model: str, question: str,
                         refs: list[tuple[str, str]], num_ctx: int) -> AsyncIterator[dict]:
    items = await asyncio.to_thread(_load, source, refs[:MAX_MESSAGES])
    if not items:
        yield {"type": "error", "message": "None of the listed emails could be found."}
        return

    system = SYSTEM_PROMPT.format(today=date.today().isoformat())
    budget = max(3000, prompt_char_budget(num_ctx) - len(system) - len(question) - len(EXTRACT_PROMPT))
    blocks = [f"[{n}]\n{email_text(doc, m)}"[:budget] for n, (doc, m) in enumerate(items, 1)]
    total = len(blocks)
    groups = _batches(blocks, budget)

    if len(groups) == 1:
        yield {"type": "progress", "message": f"Reading {total} email{'s' if total != 1 else ''}", "step": 1, "steps": 1}
        user = DIRECT_PROMPT.format(emails="\n\n---\n\n".join(blocks), question=question)
        try:
            async for event in hub.chat_stream(model, [{"role": "system", "content": system},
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
    pending = list(groups)
    done_batches = 0
    while pending:
        group = pending.pop(0)
        first, last = group[0] + 1, group[-1] + 1
        yield {"type": "progress", "message": f"Reading emails {first}–{last} of {total}",
               "step": done_batches + 1, "steps": done_batches + len(pending) + 2}
        prompt = EXTRACT_PROMPT.format(first=first, last=last, total=total, question=question, none=NONE_REPLY,
                                       emails="\n\n---\n\n".join(blocks[i] for i in group))
        try:
            text = await _complete(hub, model, system, prompt, num_ctx, NOTES_MAX_TOKENS)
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
    async for event in hub.chat_stream(model, [{"role": "system", "content": system},
                                               {"role": "user", "content": user}],
                                       num_ctx, max_tokens=num_ctx // 2):
        yield event
    yield {"type": "done", "emails": total, "passes": done_batches}
