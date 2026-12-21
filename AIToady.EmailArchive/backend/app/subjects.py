"""Subject-line helpers shared by threading (extractor) and sorting (details search)."""

import re

# "Re:", "RE:", "Fwd:", "AW:", "Re[2]:" ... repeated any number of times.
SUBJECT_PREFIX = re.compile(
    r"^\s*((re|fw|fwd|aw|sv|vs|wg|tr|rif|antw|ref|r)\s*(\[\d+\])?\s*[:：]\s*)+", re.IGNORECASE)
_LEADING_JUNK = re.compile(r"^[\W_]+")


def normalize_subject(subject: str) -> str:
    return " ".join(SUBJECT_PREFIX.sub("", subject or "").split()).lower()


def is_reply_subject(subject: str) -> bool:
    return bool(SUBJECT_PREFIX.match(subject or ""))


def sort_key(text: str | None, strip_reply_prefix: bool = False) -> str:
    """Case-insensitive key that ignores leading spaces, quotes, symbols and emoji.

    With strip_reply_prefix, "Re: Budget" sorts with "Budget".
    """
    value = text or ""
    if strip_reply_prefix:
        value = SUBJECT_PREFIX.sub("", value)
    value = _LEADING_JUNK.sub("", value.casefold())
    return " ".join(value.split())
