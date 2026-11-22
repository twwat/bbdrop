"""Log entries: one short line, details underneath.

Every gallery and host line reads ``Who: mark #number name — short note``,
followed by ``Label: value`` detail lines. Entries are built here with real
newlines; ``log()`` turns them into ``SEP`` so each entry stays one line in
the log file and one row in every log view, which split them again with
``split_entry``.
"""

from __future__ import annotations

import os
import re
from http import HTTPStatus
from typing import Optional, Sequence, Tuple

# Stands in for a line break inside one entry (U+2424 SYMBOL FOR NEWLINE).
# A visible character rather than the two characters "\n", which Windows
# paths contain (G:\EC\ferrett\n).
SEP = "\u2424"

START = "↑"
DONE = "✓"
RETRY = "↻"
WARN = "⚠"
FAIL = "✗"

# A 4xx/5xx status: bracketed at the end of a line ("Access denied (403)"),
# or after HTTP/status/code ("HTTP/1.1 403"). 1xx-3xx are left out, and a
# bracketed number mid-text isn't taken: "(200)" or "Pack (500)" are common
# in set names and paths.
_HTTP_STATUS = re.compile(
    r"\((?P<a>[45]\d\d)\)\s*$"
    r"|\b(?:HTTP(?:/\d(?:\.\d)?)?|status|code)[\s:=]*(?P<b>[45]\d\d)\b",
    re.IGNORECASE | re.MULTILINE,
)
# Only a host asking for one, not any text that mentions a captcha (a file name)
_CAPTCHA = re.compile(r"\b(?:asks? for|wants?|requires?|needs?) an? captcha\b|\bcaptcha required\b",
                      re.IGNORECASE)


def gallery_ref(number: Optional[int], name: Optional[str]) -> str:
    """``#1555 Name``; the number is left out when unknown (None or 0)."""
    if number:
        return f"#{number} {name}" if name else f"#{number}"
    return name or ""


def item_ref(item) -> str:
    """``#N name`` for a gallery queue item; never raises, so a log line can't break anything."""
    number = getattr(item, 'db_id', None)
    name = getattr(item, 'name', None)
    if not isinstance(name, str) or not name:
        path = getattr(item, 'path', '')
        name = os.path.basename(path) if isinstance(path, str) else ''
    return gallery_ref(number if isinstance(number, int) else None, name)


def entry(mark: str, subject: str, *, note: Optional[str] = None,
          details: Sequence[Tuple[str, object]] = (), who: Optional[str] = None) -> str:
    """Build an entry: first line, then one line per detail.

    Details whose value is None or "" are skipped. A value with line breaks
    continues on further lines. A detail with an empty label is a plain line.
    """
    first = f"{mark} {subject}"
    if note:
        first += f" — {note}"
    if who:
        first = f"{who}: {first}"
    lines = [first]
    for label, value in details:
        if value is None or value == "":
            continue
        text_lines = str(value).splitlines() or [""]
        lines.append(f"{label}: {text_lines[0]}" if label else text_lines[0])
        lines.extend(text_lines[1:])
    return "\n".join(lines)


def one_line(text: str) -> str:
    """Join an entry's lines with SEP, so it is one line for every reader."""
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return SEP.join(lines)


def split_entry(text: str) -> Tuple[str, list]:
    """(first line, detail lines) of an entry in either form."""
    parts = []
    for chunk in text.split(SEP):
        parts.extend(chunk.splitlines() or [""])
    return parts[0], parts[1:]


CLOSED = "▸"
OPEN = "▾"


def collapsed(text: str) -> str:
    """The first line, with ▸ when there are details to open."""
    first, details = split_entry(text)
    return f"{first} {CLOSED}" if details else first


def expanded(text: str, indent: str = "") -> str:
    """The first line with ▾, then each detail on its own line after ``indent``."""
    first, details = split_entry(text)
    if not details:
        return first
    return "\n".join([f"{first} {OPEN}"] + [indent + d for d in details])


def has_details(text: str) -> bool:
    return bool(split_entry(text)[1])


def as_text(text: str) -> str:
    """An entry with real line breaks (for Copy and the console)."""
    return text.replace(SEP, "\n")


def short_reason(error: str) -> str:
    """The shortest faithful cause: an HTTP status phrase, else "captcha required"
    when the host asked for one, else the first line in full."""
    text = str(error or "")
    match = _HTTP_STATUS.search(text)
    if match:
        code = int(match.group("a") or match.group("b"))
        try:
            return f"{code} {HTTPStatus(code).phrase}"
        except ValueError:
            pass
    if _CAPTCHA.search(text):
        return "captcha required"
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return "unknown error"
