"""Stream messages out of mbox (and .eml) files without loading the whole archive.

Python's mailbox.mbox scans the whole file to build a table of contents before returning
anything. Archives can be tens of GB, so this reader streams line by line and reports the
byte offset for progress.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

_ESCAPED_FROM = re.compile(rb"^>+From ")
_BLANK = (b"\n", b"\r\n")
MBOX_SUFFIXES = {".mbox", ".mbx", ".mbs"}
EML_SUFFIXES = {".eml"}


@dataclass
class RawMessage:
    data: bytes
    offset: int       # byte offset of the message in the archive
    end: int          # byte offset just past the message
    from_line: str    # the mbox "From " separator line ("" for .eml)


def looks_like_mbox(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(5) == b"From "
    except OSError:
        return False


def archive_kind(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in EML_SUFFIXES:
        return "eml"
    if suffix in MBOX_SUFFIXES or (suffix == "" and looks_like_mbox(path)):
        return "mbox"
    return None


def _finish(lines: list[bytes]) -> bytes:
    # The blank line before the next "From " separator belongs to the mbox format, not the message.
    if lines and lines[-1] in _BLANK:
        lines = lines[:-1]
    return b"".join(lines)


def iter_messages(path: Path) -> Iterator[RawMessage]:
    if archive_kind(path) == "eml":
        data = path.read_bytes()
        yield RawMessage(data, 0, len(data), "")
        return

    with open(path, "rb", buffering=1 << 20) as f:
        lines: list[bytes] = []
        start = 0
        from_line = ""
        position = 0
        previous_blank = True
        for line in f:
            if previous_blank and line.startswith(b"From "):
                if lines:
                    yield RawMessage(_finish(lines), start, position, from_line)
                lines = []
                start = position
                from_line = line.decode("latin-1").rstrip("\r\n")
            elif _ESCAPED_FROM.match(line):
                lines.append(line[1:])  # mboxrd un-escaping: ">From " -> "From "
            else:
                lines.append(line)
            previous_blank = line in _BLANK
            position += len(line)
        if lines and any(line.strip() for line in lines):
            yield RawMessage(_finish(lines), start, position, from_line)
