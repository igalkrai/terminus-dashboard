"""Reads Mashov every 15 minutes from 13:00 to 16:00 and serves today's messages.

Terminus polls GET /today on the internal Docker network. Texts are never logged.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from client import (
    DEFAULT_STATE_DIR,
    STATE_FILE,
    Client,
    LoginRejected,
    MashovError,
    SessionExpired,
)
from messages import messages_for

# The screen template assumes the same end hour when it decides that a read is late.
READ_HOURS = range(13, 16)
POLL_SECONDS = 15 * 60
PORT = 8000

logger = logging.getLogger("mashov")


class Feed:
    """Holds the last successful read of today's messages.

    Args:
        new_client: Builds a client from the files saved by check_login.py.
        state_path: The saved device pass. A newer file lifts a rejected login.
        clock: Current local time.
    """

    def __init__(
        self,
        new_client: Callable[[], Client],
        state_path: Path,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.new_client = new_client
        self.state_path = state_path
        self.clock = clock
        self.snapshot: dict[str, Any] | None = None
        self._client: Client | None = None
        self._rejected: float | None = None

    def poll(self) -> None:
        """Read Mashov once if it is time to. A failure keeps the last snapshot."""
        if self.clock().hour not in READ_HOURS or self._is_rejected():
            return

        try:
            self.snapshot = self._read()
            logger.info("Mashov read.")
        except LoginRejected as error:
            # Another attempt could lock the account, so wait for a new device pass.
            self._rejected = self._pass_time()
            logger.error("%s Stopped until check_login.py runs again.", error)
        except MashovError as error:
            logger.warning("Mashov read failed: %s", error)

    def answer(self) -> dict[str, Any] | None:
        """Return what the screen needs, or None when there is nothing to tell yet."""
        if self._rejected is None:
            return self.snapshot
        # Told also when it ends: on an error Terminus would keep showing the alert.
        return {**(self.snapshot or {}), "login_needed": self._is_rejected()}

    def _read(self) -> dict[str, Any]:
        # Kept only after a full read, so any failure starts a new session next time.
        client, self._client = self._client, None
        if client:
            try:
                today = self._today(client)
                self._client = client
                return today
            except SessionExpired:
                logger.info("The session ended. Renewing.")

        client = self.new_client()
        client.renew()
        today = self._today(client)
        self._client = client
        return today

    def _today(self, client: Client) -> dict[str, Any]:
        now = self.clock()
        today = now.date()
        children = sorted(
            client.children,
            key=lambda c: (c.get("classCode") or "", c.get("classNum") or 0),
        )
        return {
            "date": today.isoformat(),
            "fetched_at": int(now.timestamp()),
            "fetched_time": now.strftime("%H:%M"),
            "children": [
                {
                    "name": child.get("privateName") or "",
                    "messages": messages_for(
                        client.homework(child["childGuid"]),
                        client.behavior(child["childGuid"], today),
                        today,
                    ),
                }
                for child in children
            ],
        }

    def _is_rejected(self) -> bool:
        return self._rejected is not None and self._rejected == self._pass_time()

    def _pass_time(self) -> float:
        return self.state_path.stat().st_mtime if self.state_path.exists() else 0.0


def new_server(feed: Feed, address: tuple[str, int]) -> ThreadingHTTPServer:
    """Return a server that answers GET /today with the feed's answer."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/today":
                self._answer(404, {"error": "Not found"})
            elif answer := feed.answer():
                self._answer(200, answer)
            else:
                # An error makes Terminus keep the data it already has.
                self._answer(503, {"error": "Nothing read yet"})

        def _answer(self, status: int, body: dict[str, Any]) -> None:
            content = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: Any) -> None:
            """Skip access logs: Terminus asks every 5 minutes."""

    return ThreadingHTTPServer(address, Handler)


def main() -> None:
    """Serve forever and poll in the main thread."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    state_dir = Path(os.environ.get("MASHOV_STATE_DIR", DEFAULT_STATE_DIR))
    feed = Feed(lambda: Client(state_dir), state_dir / STATE_FILE)

    server = new_server(feed, ("0.0.0.0", PORT))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        try:
            feed.poll()
        except Exception:
            # An unexpected answer must not end the service. The screen shows staleness.
            logger.exception("Unexpected failure.")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
