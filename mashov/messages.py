"""Turns raw Mashov records into one child's School Messages for one day."""

from __future__ import annotations

import html
import re
from datetime import date
from typing import Any, Literal, TypedDict

GOOD_WORD_CODE = 4
# Matches real tags only. Math homework has "<" and ">" of its own.
HTML_TAG = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(\s+[a-zA-Z-]+=[^<>]*|\s*/?)>")

Records = list[dict[str, Any]]


class Message(TypedDict):
    """One item on the Afternoon Screen."""

    kind: Literal["homework", "good_word", "event"]
    title: str
    subject: str
    text: str


def clean(text: str | None) -> str:
    """Return one line of plain text. Teachers paste HTML and line breaks."""
    plain = html.unescape(HTML_TAG.sub(" ", text or ""))
    # A straight quote inside Hebrew is a gershayim, as in ש"ב.
    plain = re.sub(r'(?<=[א-ת])"(?=[א-ת])', "״", plain)
    return " ".join(plain.split())


def messages_for(homework: Records, events: Records, day: date) -> list[Message]:
    """Return the day's messages: homework first, then good words, then the rest."""
    found = _homework(_on(homework, day)) + _events(_on(events, day))
    order = {"homework": 0, "good_word": 1, "event": 2}
    return sorted(found, key=lambda message: order[message["kind"]])


def _on(records: Records, day: date) -> Records:
    """Keep the day's lessons, in timetable order."""
    today = [r for r in records if (r.get("lessonDate") or "")[:10] == day.isoformat()]
    return sorted(today, key=lambda record: record.get("lesson") or 0)


def _homework(records: Records) -> list[Message]:
    found: list[Message] = []
    for record in records:
        message = Message(
            kind="homework",
            title=clean(record.get("subjectName")),
            subject="",
            text=clean(record.get("homework")),
        )
        # A double lesson repeats the same homework.
        if message["text"] and message not in found:
            found.append(message)
    return found


def _events(records: Records) -> list[Message]:
    """Build event messages. Events of one type without a remark share one message."""
    found: list[Message] = []
    bare: dict[str, Message] = {}
    for record in records:
        good = record.get("achvaCode") == GOOD_WORD_CODE
        message = Message(
            kind="good_word" if good else "event",
            title=clean(record.get("achvaName")),
            subject=clean(record.get("subject")),
            text=clean(record.get("remark")),
        )
        shared = bare.get(message["title"])
        if shared and not message["text"]:
            subjects = [*shared["subject"].split(", "), message["subject"]]
            shared["subject"] = ", ".join(dict.fromkeys(filter(None, subjects)))
            continue
        if not message["text"]:
            bare[message["title"]] = message
        found.append(message)
    return found
