"""Runs the client against a local fake portal. Run with: pytest mashov"""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Callable, Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from client import (
    Client,
    Forbidden,
    LoginRejected,
    MashovError,
    SessionExpired,
    school_year,
)

CHILD = {"childGuid": "child-1", "classCode": "ב", "classNum": 1}
DEVICE_PASS = '{"pass":"device-secret"}'


class FakePortal(HTTPServer):
    """Accepts the password "right" and the device pass it handed out."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), FakePortalHandler)
        self.posts: list[str] = []
        self.login_error: tuple[int, dict[str, str]] | None = None


class FakePortalHandler(BaseHTTPRequestHandler):
    server: FakePortal

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append(self.path)

        if self.server.login_error:
            self.answer(*self.server.login_error)
        elif self.accepts(body):
            self.answer(
                200,
                {"accessToken": {"children": [CHILD]}},
                ("X-Csrf-Token", "csrf"),
                ("devicePass", DEVICE_PASS),
                ("Set-Cookie", "uniquId=device; Path=/"),
                ("Set-Cookie", "session=open; Path=/"),
            )
        else:
            self.answer(401, {"message": "no"})

    def accepts(self, body: dict[str, Any]) -> bool:
        if self.path == "/api/login":
            return body["password"] == "right" and body["isPrivateDevice"]
        return (
            self.headers.get("devicePass") == DEVICE_PASS
            and "uniquId=device" in self.headers.get("Cookie", "")
            and "password" not in body
        )

    def do_GET(self) -> None:
        cookies = self.headers.get("Cookie", "")
        if self.headers.get("X-Csrf-Token") != "csrf" or "session=open" not in cookies:
            self.answer(401, {})
        elif self.path == "/api/students/child-1/homework":
            self.answer(200, [{"homework": "עמוד 12"}])
        elif self.path.startswith("/api/students/child-1/behave?start=2026-09-01T"):
            self.answer(200, [{"achvaName": "מילה טובה"}])
        else:
            self.answer(403, {})

    def answer(self, status: int, body: Any, *headers: tuple[str, str]) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the test output quiet."""


@pytest.fixture
def portal() -> Iterator[FakePortal]:
    server = FakePortal()
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture
def new_client(portal: FakePortal, state_dir: Path) -> Callable[[], Client]:
    url = f"http://127.0.0.1:{portal.server_port}/api/"
    return lambda: Client(state_dir, url)


def test_password_login_reads_messages(new_client: Callable[[], Client]) -> None:
    client = new_client()

    client.login(1, "parent", "right")

    assert client.children == [CHILD]
    assert client.homework("child-1") == [{"homework": "עמוד 12"}]
    events = client.behavior("child-1", date(2026, 9, 1))
    assert events == [{"achvaName": "מילה טובה"}]


def test_new_client_renews_without_password(new_client: Callable[[], Client]) -> None:
    new_client().login(1, "parent", "right")
    client = new_client()

    client.renew()

    assert client.homework("child-1") == [{"homework": "עמוד 12"}]


def test_saved_files_are_private_and_hold_no_password(
    new_client: Callable[[], Client],
    state_dir: Path,
) -> None:
    new_client().login(1, "parent", "right")

    files = list(state_dir.iterdir())
    assert len(files) == 2
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert "right" not in path.read_text()


def test_wrong_password_makes_one_attempt(
    new_client: Callable[[], Client],
    portal: FakePortal,
    state_dir: Path,
) -> None:
    with pytest.raises(LoginRejected):
        new_client().login(1, "parent", "wrong")

    assert portal.posts == ["/api/login"]
    assert not state_dir.exists()


def test_second_factor_is_reported(
    new_client: Callable[[], Client],
    portal: FakePortal,
) -> None:
    portal.login_error = (403, {"message": "MfaRequired"})

    with pytest.raises(LoginRejected, match="MFA"):
        new_client().login(1, "parent", "right")


def test_outage_is_not_a_rejected_login(
    new_client: Callable[[], Client],
    portal: FakePortal,
) -> None:
    portal.login_error = (503, {})

    with pytest.raises(MashovError) as caught:
        new_client().login(1, "parent", "right")

    assert not isinstance(caught.value, LoginRejected)


def test_rejected_pass_is_remembered_until_a_password_login(
    new_client: Callable[[], Client],
    portal: FakePortal,
) -> None:
    new_client().login(1, "parent", "right")
    portal.login_error = (401, {})
    with pytest.raises(LoginRejected):
        new_client().renew()
    portal.login_error = None

    assert not new_client().can_renew
    with pytest.raises(LoginRejected):
        new_client().renew()
    assert portal.posts == ["/api/login", "/api/loginDevice"]

    new_client().login(1, "parent", "right")
    assert new_client().can_renew


def test_outage_does_not_reject_the_pass(
    new_client: Callable[[], Client],
    portal: FakePortal,
) -> None:
    new_client().login(1, "parent", "right")
    portal.login_error = (503, {})

    with pytest.raises(MashovError):
        new_client().renew()

    assert new_client().can_renew


def test_ended_session_is_reported(new_client: Callable[[], Client]) -> None:
    client = new_client()
    client.login(1, "parent", "right")
    client.cookies.clear()

    with pytest.raises(SessionExpired):
        client.homework("child-1")


def test_hidden_data_is_forbidden(new_client: Callable[[], Client]) -> None:
    client = new_client()
    client.login(1, "parent", "right")

    with pytest.raises(Forbidden):
        client.get("students/child-1/grades")


@pytest.mark.parametrize(
    ("today", "expected"),
    [(date(2026, 7, 31), 2026), (date(2026, 8, 1), 2027)],
)
def test_school_year_rolls_over_in_august(today: date, expected: int) -> None:
    assert school_year(today) == expected
