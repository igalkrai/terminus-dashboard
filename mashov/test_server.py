"""When the feed reads Mashov, what it keeps after a failure, and what it serves."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import pytest

from client import Forbidden, LoginRejected, MashovError, SessionExpired
from server import Feed, new_server

CHILDREN = [
    {"childGuid": "older", "privateName": "Dana", "classCode": "ד", "classNum": 2},
    {"childGuid": "younger", "privateName": "Avi", "classCode": "ב", "classNum": 1},
]


class FakeClient:
    """Stands in for Client. Each listed failure is raised once, in order."""

    def __init__(self) -> None:
        self.children = CHILDREN
        self.can_renew = True
        self.renewals = 0
        self.renew_failures: list[Exception] = []
        self.read_failures: list[Exception] = []

    def renew(self) -> None:
        self.renewals += 1
        if self.renew_failures:
            error = self.renew_failures.pop(0)
            self.can_renew = not isinstance(error, LoginRejected)
            raise error

    def homework(self, guid: str) -> list[dict[str, Any]]:
        if self.read_failures:
            raise self.read_failures.pop(0)
        lesson = {"lessonDate": "2026-12-28T00:00:00", "subjectName": "שפה"}
        return [{**lesson, "homework": f"for {guid}"}]

    def behavior(self, guid: str, start: date) -> list[dict[str, Any]]:
        return []


class Setup:
    """A feed with a fake client and a clock the test can move."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 28, 14, 5)
        self.client = FakeClient()
        self.restart()

    def restart(self) -> None:
        """Start a new feed. Only what the client saved on disk survives."""
        self.feed = Feed(
            lambda: self.client,  # type: ignore[arg-type, return-value]
            lambda: self.now,
        )


@pytest.fixture
def setup() -> Setup:
    return Setup()


def test_snapshot_lists_children_youngest_class_first(setup: Setup) -> None:
    setup.feed.poll()

    snapshot = setup.feed.snapshot
    assert snapshot is not None
    assert snapshot["date"] == "2026-12-28"
    assert snapshot["fetched_time"] == "14:05"
    assert [child["name"] for child in snapshot["children"]] == ["Avi", "Dana"]
    assert snapshot["children"][0]["messages"][0]["text"] == "for younger"


@pytest.mark.parametrize(
    ("hour", "minute", "reads"),
    [(12, 59, 0), (13, 0, 1), (15, 59, 1), (16, 0, 0)],
)
def test_reads_only_between_13_and_16(
    setup: Setup,
    hour: int,
    minute: int,
    reads: int,
) -> None:
    setup.now = datetime(2026, 12, 28, hour, minute)

    setup.feed.poll()

    assert setup.client.renewals == reads


def test_messages_stay_after_the_last_read(setup: Setup) -> None:
    setup.feed.poll()
    setup.now = datetime(2026, 12, 28, 21, 0)

    setup.feed.poll()

    assert setup.feed.snapshot is not None
    assert setup.feed.snapshot["fetched_time"] == "14:05"


def test_open_session_is_reused(setup: Setup) -> None:
    setup.feed.poll()
    setup.feed.poll()

    assert setup.client.renewals == 1


def test_ended_session_is_renewed_in_the_same_poll(setup: Setup) -> None:
    setup.feed.poll()
    setup.client.read_failures = [SessionExpired("ended")]
    setup.now = datetime(2026, 12, 28, 14, 20)

    setup.feed.poll()

    assert setup.client.renewals == 2
    assert setup.feed.snapshot is not None
    assert setup.feed.snapshot["fetched_time"] == "14:20"


def test_failed_read_keeps_the_last_snapshot(setup: Setup) -> None:
    setup.feed.poll()
    setup.client.read_failures = [MashovError("down")]
    setup.now = datetime(2026, 12, 28, 14, 20)

    setup.feed.poll()

    assert setup.feed.snapshot is not None
    assert setup.feed.snapshot["fetched_time"] == "14:05"


def test_failed_read_starts_a_new_session_next_time(setup: Setup) -> None:
    setup.feed.poll()
    setup.client.read_failures = [Forbidden("homework")]
    setup.feed.poll()
    setup.now = datetime(2026, 12, 28, 14, 35)

    setup.feed.poll()

    assert setup.client.renewals == 2
    assert setup.feed.snapshot is not None
    assert setup.feed.snapshot["fetched_time"] == "14:35"


def test_rejected_login_waits_for_a_new_device_pass(setup: Setup) -> None:
    setup.client.renew_failures = [LoginRejected("no")]
    setup.feed.poll()
    setup.feed.poll()
    assert setup.client.renewals == 1

    setup.client.can_renew = True
    setup.feed.poll()

    assert setup.client.renewals == 2
    assert setup.feed.snapshot is not None


def test_restart_does_not_try_a_rejected_login_again(setup: Setup) -> None:
    setup.client.renew_failures = [LoginRejected("no")]
    setup.feed.poll()

    setup.restart()
    setup.feed.poll()

    assert setup.client.renewals == 1
    assert setup.feed.answer() == {"login_needed": True}


def test_rejected_login_is_told_until_a_new_device_pass(setup: Setup) -> None:
    setup.client.renew_failures = [LoginRejected("no")]
    setup.feed.poll()
    assert setup.feed.answer() == {"login_needed": True}

    setup.client.can_renew = True

    assert setup.feed.answer() == {"login_needed": False}


def test_rejected_login_keeps_the_messages_already_read(setup: Setup) -> None:
    setup.feed.poll()
    setup.client.read_failures = [SessionExpired("ended")]
    setup.client.renew_failures = [LoginRejected("no")]

    setup.feed.poll()

    assert setup.feed.snapshot is not None
    assert setup.feed.answer() == {**setup.feed.snapshot, "login_needed": True}


@pytest.fixture
def url(setup: Setup) -> Iterator[str]:
    server = new_server(setup.feed, ("127.0.0.1", 0))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_today_is_served_as_json(setup: Setup, url: str) -> None:
    setup.feed.poll()

    with urllib.request.urlopen(f"{url}/today") as response:
        assert response.headers["Content-Type"] == "application/json"
        assert json.loads(response.read()) == setup.feed.snapshot


def test_error_is_served_until_the_first_read(url: str) -> None:
    with pytest.raises(urllib.error.HTTPError, match="503"):
        urllib.request.urlopen(f"{url}/today")
