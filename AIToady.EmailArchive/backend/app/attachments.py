"""Recognize what the user typed in the attachment search field.

Attachments are matched by their original file name, or by the stored file on disk, which is
named "<sha256><ext>". The search is done in details.py.
"""

import re
from pathlib import PureWindowsPath

# A stored file name: a hash prefix of 6+ hex characters, with or without the extension.
_DISK_NAME = re.compile(r"^([0-9a-f]{6,64})(\.[a-z0-9]{1,10})?$")


def parse_attachment_query(query: str) -> tuple[str, str | None]:
    """Return (name term, hash prefix or None). Accepts a full path to a stored file too."""
    term = query.strip().strip('"').strip()
    if "\\" in term or "/" in term:
        term = PureWindowsPath(term).name
    match = _DISK_NAME.match(term.lower())
    return term, match.group(1) if match else None
