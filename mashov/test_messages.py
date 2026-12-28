"""Which Mashov records become School Messages, and how they read."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from messages import clean, messages_for

TODAY = date(2026, 12, 28)


def homework(subject: str, text: str, **fields: Any) -> dict[str, Any]:
    record = {"lessonDate": "2026-12-28T00:00:00", "lesson": 1}
    return {**record, "subjectName": subject, "homework": text, **fields}


def event(name: str, code: int, subject: str, **fields: Any) -> dict[str, Any]:
    record = {"lessonDate": "2026-12-28T00:00:00", "lesson": 1}
    return {
        **record,
        "achvaName": name,
        "achvaCode": code,
        "subject": subject,
        **fields,
    }


def test_homework_comes_first_then_good_words_then_other_events() -> None:
    events = [event("איחור", 2, "שפה"), event("מילה טובה", 4, "חשבון")]

    found = messages_for([homework("מדעים", "עמוד 12")], events, TODAY)

    assert [message["kind"] for message in found] == ["homework", "good_word", "event"]


def test_other_days_are_left_out() -> None:
    yesterday = "2026-12-27T00:00:00"

    found = messages_for(
        [homework("שפה", "עמוד 3", lessonDate=yesterday)],
        [event("מילה טובה", 4, "שפה", lessonDate=yesterday)],
        TODAY,
    )

    assert found == []


def test_lessons_keep_the_timetable_order() -> None:
    records = [homework("שפה", "ב", lesson=4), homework("חשבון", "א", lesson=2)]

    found = messages_for(records, [], TODAY)

    assert [message["title"] for message in found] == ["חשבון", "שפה"]


def test_double_lesson_shows_its_homework_once() -> None:
    records = [homework("שפה", "עמוד 3", lesson=1), homework("שפה", "עמוד 3", lesson=2)]

    assert len(messages_for(records, [], TODAY)) == 1


def test_lesson_without_homework_text_is_left_out() -> None:
    records = [homework("שפה", "  "), homework("שפה", None)]  # type: ignore[arg-type]

    assert messages_for(records, [], TODAY) == []


def test_good_words_without_a_remark_share_one_message() -> None:
    events = [
        event("מילה טובה", 4, "שפה", lesson=1),
        event("מילה טובה", 4, "שפה", lesson=2),
        event("מילה טובה", 4, "חשבון", lesson=3),
        event("מילה טובה", 4, "מדעים", lesson=4, remark="עזרה לחבר"),
    ]

    found = messages_for([], events, TODAY)

    assert [(message["subject"], message["text"]) for message in found] == [
        ("שפה, חשבון", ""),
        ("מדעים", "עזרה לחבר"),
    ]


def test_text_is_one_plain_line() -> None:
    records = [homework("שפה", "<p>עמוד&nbsp;12</p>\r\n שאלות 1-3")]

    assert messages_for(records, [], TODAY)[0]["text"] == "עמוד 12 שאלות 1-3"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("השלימו: 3 < 5, 9 > 4", "השלימו: 3 < 5, 9 > 4"),
        ("a<b ו-c>d", "a<b ו-c>d"),
        ('<p dir="rtl">עמוד 5<br/>שאלה 2</p>', "עמוד 5 שאלה 2"),
    ],
)
def test_only_real_tags_are_removed(text: str, expected: str) -> None:
    assert clean(text) == expected


def test_straight_quote_becomes_gershayim() -> None:
    found = messages_for([], [event('אי הכנת ש"ב', 7, "שפה")], TODAY)

    assert found[0]["title"] == "אי הכנת ש״ב"
