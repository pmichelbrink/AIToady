"""Turn the filters in a question ("from bob@example.com", "in 2019") into exact database filters.

Vector search only hands the model the few most relevant emails, so it cannot count. With a
filter, the database counts every matching email and the model gets that number.

Text rules read email addresses, domains, years, months and simple relative dates instantly.
One short LLM call runs only when the question still has filter words the rules could not read
("from my dentist", "last spring") or asks for a count without a filter. Other questions skip it.
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import date, timedelta

from .details import _like
from .orders import is_order_sum_question

log = logging.getLogger(__name__)

LLM_TIMEOUT_SECONDS = 60
LLM_MAX_TOKENS = 400
MAX_FIELD_CHARS = 120

_MONTHS = {name: i for i, names in enumerate(
    [("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",), ("june", "jun"),
     ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"), ("october", "oct"),
     ("november", "nov"), ("december", "dec")], 1) for name in names}
_MONTH = r"(january|february|march|april|may|june|july|august|september|october|november|december|" \
         r"jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?"
_YEAR = r"((?:19|20)\d{2})"
_SPAN = "\x00"  # stands in for text the rules have read

_ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", re.I)
_DOMAIN = re.compile(r"\b(from|by|to|at)\s+(?:anyone\s+(?:at\s+)?)?@?((?:[a-z0-9-]+\.)+(?:com|net|org|edu|gov|io|co|us|"
                     r"uk|ca|de|info|biz|me|app|ai)(?:\.[a-z]{2})?)\b", re.I)
_TO_BEFORE = re.compile(r"(\b(to|for|cc|bcc|cc'd|emailed|wrote|written|sent)\s*)$", re.I)
_FROM_BEFORE = re.compile(r"(\b(from|by|of)\s*)$", re.I)
_ROLE_WORDS = re.compile(r"\b(?:(?:sent|received|wrote|written|emailed|emails?|mail)\s+)?"
                         r"(?:from|by|to|with|of|for|cc|at|in|during|since|after|before|between|on)?\s*" + _SPAN)

_FILTER_CUE = re.compile(
    r"\b(from|sent by|sent to|emails? to|mail to|wrote to|written to|emailed|received from|cc'?d|between|since|"
    r"before|after|during|ago|yesterday|today|recent|recently|newest|oldest|earliest|latest|"
    r"(last|past|this|next|previous) (week|month|year|spring|summer|fall|autumn|winter|\d+ \w+)|"
    r"spring|summer|autumn|winter|christmas|thanksgiving|january|february|march|april|june|july|august|"
    r"september|october|november|december)\b", re.I)  # not "may": too often a verb
# Questions about every matching email, which the few most relevant emails cannot answer.
_EVERY_CUE = re.compile(r"\b(sum|total|totals|add (?:up|together)|how much|spent|spend|spending|average|"
                        r"(?:list|summari[sz]e|find|show) (?:all|every|each)|every (?:one|email|order|time)|"
                        r"each (?:email|order|one))\b", re.I)
_COUNT_CUE = re.compile(r"\b(how many|how much (e-?)?mail|number of|count|how often|total number)\b", re.I)


@dataclass
class QuestionFilter:
    sender: str = ""
    recipients: str = ""
    participant: str = ""  # either sender or recipient
    subject: str = ""
    after: str = ""        # YYYY-MM-DD, included
    before: str = ""       # YYYY-MM-DD, not included
    origin: str = "rules"  # "rules" or "llm"

    def is_empty(self) -> bool:
        return not any((self.sender, self.recipients, self.participant, self.subject, self.after, self.before))

    def describe(self) -> str:
        parts = []
        if self.sender:
            parts.append(f'from "{self.sender}"')
        if self.recipients:
            parts.append(f'to "{self.recipients}"')
        if self.participant:
            parts.append(f'from or to "{self.participant}"')
        if self.subject:
            parts.append(f'subject contains "{self.subject}"')
        if self.after and self.before:
            last = date.fromisoformat(self.before) - timedelta(days=1)
            parts.append(f"dated {self.after}" if last.isoformat() == self.after
                         else f"dated {self.after} to {last.isoformat()}")
        elif self.after:
            parts.append(f"dated {self.after} or later")
        elif self.before:
            parts.append(f"dated before {self.before}")
        return ", ".join(parts)

    def where(self) -> tuple[str, list[str]]:
        """SQL condition on message_meta (aliased m) and its parameters."""
        clauses, params = [], []
        for column, value in (("m.sender", self.sender), ("m.recipients", self.recipients),
                              ("m.subject", self.subject)):
            if value:
                clauses.append(f"{column} LIKE ? ESCAPE '\\'")
                params.append(_like(value))
        if self.participant:
            clauses.append("(m.sender LIKE ? ESCAPE '\\' OR m.recipients LIKE ? ESCAPE '\\')")
            params += [_like(self.participant)] * 2
        if self.after:
            clauses.append("m.date_utc >= ?")
            params.append(self.after)
        if self.before:
            clauses.append("m.date_utc < ?")
            params.append(self.before)
        return " AND ".join(clauses) or "1", params

    def merged_with(self, other: "QuestionFilter") -> "QuestionFilter":
        """Fields this filter has win; the other fills the gaps."""
        mine = {k: v for k, v in vars(self).items() if v and k != "origin"}
        merged = replace(other, **mine)
        added = any(v and k not in mine for k, v in vars(other).items() if k != "origin")
        merged.origin = other.origin if added else self.origin
        return merged


# Rules ------------------------------------------------------------------------------------------

def _month_range(year: int, month: int) -> tuple[str, str]:
    end = date(year + (month == 12), month % 12 + 1, 1)
    return date(year, month, 1).isoformat(), end.isoformat()


def _year_range(year: int) -> tuple[str, str]:
    return f"{year}-01-01", f"{year + 1}-01-01"


def _read_dates(text: str, today: date) -> tuple[str, str, str]:
    """(after, before, text with the date phrases replaced)."""
    after = before = ""

    def take(match: re.Match, a: str, b: str) -> str:
        nonlocal after, before
        after, before = a or after, b or before
        return f" {_SPAN} "

    rules: list[tuple[str, object]] = [
        (rf"\bbetween\s+{_MONTH}\s+{_YEAR}\s+and\s+{_MONTH}\s+{_YEAR}\b",
         lambda m: (_month_range(int(m[2]), _MONTHS[m[1]])[0], _month_range(int(m[4]), _MONTHS[m[3]])[1])),
        (rf"\bbetween\s+{_YEAR}\s+and\s+{_YEAR}\b",
         lambda m: (_year_range(int(m[1]))[0], _year_range(int(m[2]))[1])),
        (rf"\b(?:from\s+)?{_YEAR}\s*(?:-|to|through|until)\s*{_YEAR}\b",
         lambda m: (_year_range(int(m[1]))[0], _year_range(int(m[2]))[1])),
        (rf"\b(?:since|after|from)\s+{_MONTH}\s+{_YEAR}\b",
         lambda m: (_month_range(int(m[2]), _MONTHS[m[1]])[0 if m[0].startswith(("since", "from")) else 1], "")),
        (rf"\bbefore\s+{_MONTH}\s+{_YEAR}\b", lambda m: ("", _month_range(int(m[2]), _MONTHS[m[1]])[0])),
        (rf"\b(?:in|during|of|on)?\s*{_MONTH}\s+{_YEAR}\b", lambda m: _month_range(int(m[2]), _MONTHS[m[1]])),
        (rf"\bsince\s+{_YEAR}\b", lambda m: (_year_range(int(m[1]))[0], "")),
        (rf"\bafter\s+{_YEAR}\b", lambda m: (_year_range(int(m[1]))[1], "")),
        (rf"\bbefore\s+{_YEAR}\b", lambda m: ("", _year_range(int(m[1]))[0])),
        (rf"\b(?:in|during|of|from)\s+{_YEAR}\b", lambda m: _year_range(int(m[1]))),
        (r"\b(?:in\s+|during\s+)?last\s+year\b", lambda m: _year_range(today.year - 1)),
        (r"\b(?:in\s+|during\s+)?this\s+year\b", lambda m: _year_range(today.year)),
        (r"\b(?:in\s+|during\s+)?last\s+month\b",
         lambda m: _month_range(today.year - (today.month == 1), (today.month - 2) % 12 + 1)),
        (r"\b(?:in\s+|during\s+)?this\s+month\b", lambda m: _month_range(today.year, today.month)),
        (r"\b(?:in\s+)?the\s+(?:past|last)\s+(?:12\s+months|year)\b",
         lambda m: ((today - timedelta(days=365)).isoformat(), "")),
        (r"\b(?:in\s+)?the\s+(?:past|last)\s+(?:7\s+days|week)\b",
         lambda m: ((today - timedelta(days=7)).isoformat(), "")),
        (r"\byesterday\b", lambda m: ((today - timedelta(days=1)).isoformat(), today.isoformat())),
        (r"\btoday\b", lambda m: (today.isoformat(), (today + timedelta(days=1)).isoformat())),
    ]
    for pattern, dates in rules:
        regex = re.compile(pattern, re.I)
        match = regex.search(text)
        if match:
            a, b = dates(match)  # type: ignore[operator]
            text = text[:match.start()] + take(match, a, b) + text[match.end():]
            if after and before:
                break
    return after, before, text


def read_rules(question: str, today: date | None = None) -> tuple[QuestionFilter, str]:
    """Filters the text rules can read, and the rest of the question with those parts removed."""
    today = today or date.today()
    text = " " + question.lower() + " "
    found = QuestionFilter()

    def assign(role: str, value: str) -> None:
        if not getattr(found, role):
            setattr(found, role, value)

    while (match := _ADDRESS.search(text)) is not None:
        address = match.group(0).strip(".'")
        before = text[:match.start()]
        role = "recipients" if _TO_BEFORE.search(before) else "sender" if _FROM_BEFORE.search(before) else "participant"
        assign(role, address)
        text = before + f" {_SPAN} " + text[match.end():]
    while (match := _DOMAIN.search(text)) is not None:
        assign("recipients" if match.group(1).lower() == "to" else "sender", match.group(2).lower())
        text = text[:match.start()] + f" {match.group(1)} {_SPAN} " + text[match.end():]
    found.after, found.before, text = _read_dates(text, today)

    # Drop the words that introduced what was read ("sent from <address>") so they are not
    # mistaken for filters the rules missed.
    rest = _ROLE_WORDS.sub(" ", text).replace(_SPAN, " ")
    return found, re.sub(r"\s+", " ", rest).strip()


def needs_every_email(question: str) -> bool:
    if is_order_sum_question(question):
        return True
    if _COUNT_CUE.search(question):  # "how many in total" is answered by the exact count
        return False
    return bool(_EVERY_CUE.search(question))


def needs_llm(rest: str, found: QuestionFilter, has_history: bool) -> bool:
    if _FILTER_CUE.search(rest):
        return True
    return bool(_COUNT_CUE.search(rest)) and (found.is_empty() or has_history)


# LLM --------------------------------------------------------------------------------------------

LLM_PROMPT = """You turn a question about an email archive into search filters. Today is {today}.
Reply with one JSON object and nothing else. Keys (use "" when the question does not say):
"sender": text in the From field: a person's name, an email address or a domain
"recipients": text in the To or Cc field
"participant": a person who is either the sender or a recipient, when the question does not say which
"subject": only words the question says are in the subject line
"after": first day included, YYYY-MM-DD
"before": first day NOT included, YYYY-MM-DD
Use the shortest distinctive text for a name, such as a surname or company name. When a sender is
described instead of named ("my dentist", "the bank"), use one word likely to appear in their
name or address ("dental", "bank"). Never put the topic of the question in any field.
If the question is a follow-up, carry over filters from the earlier questions it refers to.

Question: How many emails did Sarah Jones send me last spring?
{{"sender": "Jones", "recipients": "", "participant": "", "subject": "", "after": "{last_year}-03-01", "before": "{last_year}-06-01"}}

Question: What did we decide about the budget?
{{"sender": "", "recipients": "", "participant": "", "subject": "", "after": "", "before": ""}}
"""


def _parse_llm_reply(text: str) -> QuestionFilter | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    result = QuestionFilter(origin="llm")
    for key in ("sender", "recipients", "participant", "subject"):
        value = data.get(key)
        if isinstance(value, str):
            setattr(result, key, value.strip().strip('"')[:MAX_FIELD_CHARS])
    for key in ("after", "before"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            try:
                setattr(result, key, date.fromisoformat(value.strip()[:10]).isoformat())
            except ValueError:
                pass
    if result.after and result.before and result.after >= result.before:
        result.before = ""
    return result


async def _ask_llm(hub, model: str, question: str, history: list[dict], num_ctx: int) -> QuestionFilter | None:
    today = date.today()
    earlier = [t["content"][:500] for t in history if t.get("role") == "user"][-2:]
    user = "".join(f"Earlier question: {q}\n" for q in earlier) + f"Question: {question}"
    messages = [{"role": "system", "content": LLM_PROMPT.format(today=today.isoformat(), last_year=today.year - 1)},
                {"role": "user", "content": user}]

    async def run() -> str:
        parts = []
        async for event in hub.chat_stream(model, messages, min(num_ctx, 4096), quick=True,
                                           max_tokens=LLM_MAX_TOKENS):
            if event.get("type") == "token":
                parts.append(event["text"])
        return "".join(parts)

    try:
        return _parse_llm_reply(await asyncio.wait_for(run(), LLM_TIMEOUT_SECONDS))
    except Exception as exc:  # the filter is optional; answer without it
        log.warning("Could not read filters from the question: %s", exc)
        return None


async def resolve(hub, model: str, question: str, history: list[dict],
                  num_ctx: int) -> tuple[QuestionFilter, QuestionFilter]:
    """(filter to use, filter from the text rules alone).

    The second is the fallback when the LLM's guess (a name, say) matches no emails.
    """
    found, rest = read_rules(question)
    if not needs_llm(rest, found, bool(history)):
        return found, found
    guessed = await _ask_llm(hub, model, question, history, num_ctx)
    if guessed is None or guessed.is_empty():
        return found, found
    return found.merged_with(guessed), found
