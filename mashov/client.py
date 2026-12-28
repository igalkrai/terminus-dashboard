"""Minimal read-only client for the Mashov parent portal (standard library only).

The API is undocumented. Field and route names come from public unofficial clients:
https://github.com/NirBY/ha-mashov/blob/HEAD/docs/mashov-api-reference.md
"""

from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date
from email.message import Message
from pathlib import Path
from typing import Any

BASE_URL = "https://web.mashov.info/api/"
API_VERSION = "3.20210425"
APP_VERSION = "4.20250101"
TIMEOUT_SECONDS = 20

DEFAULT_STATE_DIR = Path.home() / ".mashov"


class MashovError(Exception):
    """Temporary or unexpected failure. Safe to try again later."""


class LoginRejected(MashovError):
    """Mashov refused the login.

    Never retry on its own: repeated failures lock the account.
    """


class SessionExpired(MashovError):
    """The open session ended. Renew it and read again."""


class Forbidden(MashovError):
    """The school or the parent role does not expose this data."""


def school_year(today: date) -> int:
    """Return the calendar year the school year ends in. Mashov rolls over in August."""
    return today.year + 1 if today.month >= 8 else today.year


class Client:
    """One parent account at one school.

    Args:
        state_dir: Folder for the device pass and cookies, readable by the owner only.
        base_url: API root. Tests point it at a local server.
    """

    def __init__(self, state_dir: Path, base_url: str = BASE_URL) -> None:
        self.base_url = base_url
        self.state_path = state_dir / "device.json"
        self.cookie_path = state_dir / "cookies.txt"
        self.csrf: str | None = None
        self.children: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {}
        self._new_cookies()

        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text())
        if self.cookie_path.exists():
            self.cookies.load(str(self.cookie_path), ignore_discard=True)

    @property
    def can_renew(self) -> bool:
        """False when only a password login can help."""
        return bool(self.state.get("device_pass")) and not self.state.get("rejected")

    def schools(self) -> list[dict[str, Any]]:
        return self.get("schools")

    def login(self, semel: int, username: str, password: str) -> None:
        """Log in with the password, in exactly one attempt.

        Raises:
            LoginRejected: If Mashov refuses the login.
            MashovError: If Mashov cannot be reached.
        """
        self._new_cookies()
        self.state = {"device_uuid": self.state.get("device_uuid") or str(uuid.uuid4())}
        body = {
            "semel": semel,
            "year": school_year(date.today()),
            "username": username,
            "password": password,
            "IsBiometric": False,
            # Asks for a device pass, so later logins need no password.
            "isPrivateDevice": True,
            **self._device(),
        }
        self._start_session("login", body)

    def renew(self) -> None:
        """Open a new session with the saved device pass, without the password.

        Raises:
            LoginRejected: If there is no usable pass, or Mashov refuses it.
            MashovError: If Mashov cannot be reached.
        """
        if not self.can_renew:
            raise LoginRejected("No usable device pass. A password login is needed.")

        headers = {"devicePass": self.state["device_pass"]}
        try:
            self._start_session("loginDevice", self._device(), headers)
        except LoginRejected:
            # Saved, so that a restarted service does not try this pass again.
            self.state["rejected"] = True
            self._save()
            raise

    def get(self, path: str, **query: str) -> Any:
        """Read one API path.

        Raises:
            Forbidden: If the school hides this data.
            SessionExpired: If a new session is needed.
            MashovError: If the request fails.
        """
        url = f"{path}?{urllib.parse.urlencode(query)}" if query else path
        try:
            return self._request("GET", url)[0]
        except urllib.error.HTTPError as error:
            if error.code == 401:
                raise SessionExpired("The session ended.") from None
            if error.code == 403:
                raise Forbidden(path) from None
            raise MashovError(f"HTTP {error.code} for {path}") from None

    def homework(self, child_guid: str) -> list[dict[str, Any]]:
        return self.get(f"students/{child_guid}/homework") or []

    def behavior(self, child_guid: str, start: date) -> list[dict[str, Any]]:
        path = f"students/{child_guid}/behave"
        return self.get(path, start=f"{start.isoformat()}T00:00:00") or []

    def _new_cookies(self) -> None:
        self.cookies = http.cookiejar.MozillaCookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies)
        )

    def _device(self) -> dict[str, str]:
        return {
            "appName": "com.mashov.main",
            "apiVersion": API_VERSION,
            "appVersion": APP_VERSION,
            "appBuild": APP_VERSION,
            "deviceUuid": self.state["device_uuid"],
            "devicePlatform": "chrome",
            "deviceManufacturer": "home",
            "deviceModel": "server",
            "deviceVersion": "1.0",
        }

    def _start_session(
        self,
        path: str,
        body: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> None:
        self.csrf = None
        try:
            data, response_headers = self._request("POST", path, body, headers)
        except urllib.error.HTTPError as error:
            raise self._login_error(error) from None

        self.csrf = response_headers.get("X-Csrf-Token")
        if not self.csrf:
            raise MashovError("Login answered without a session token.")

        self.children = (data.get("accessToken") or {}).get("children") or []
        if device_pass := response_headers.get("devicePass"):
            self.state["device_pass"] = device_pass
        self._save()

    @staticmethod
    def _login_error(error: urllib.error.HTTPError) -> MashovError:
        text = error.read().decode("utf-8", "replace")
        reason = f"{error.headers.get('reason', '')} {text}".lower()

        if "mfa" in reason:
            return LoginRejected("The account needs a second login code (MFA).")
        if "changepass" in reason or "change password" in reason:
            return LoginRejected("Mashov asks for a password change first.")
        if "captcha" in reason:
            return LoginRejected("Mashov asks for a captcha. Log in once in a browser.")
        if error.code in (408, 429) or error.code >= 500:
            return MashovError(f"Mashov is unavailable (HTTP {error.code}).")
        return LoginRejected(f"Mashov rejected the login (HTTP {error.code}).")

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[Any, Message]:
        request = urllib.request.Request(
            urllib.parse.urljoin(self.base_url, path),
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json;charset=UTF-8",
                "User-Agent": "Mozilla/5.0 (mashov-client)",
                **({"X-Csrf-Token": self.csrf} if self.csrf else {}),
                **(headers or {}),
            },
        )
        try:
            with self.opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read() or b"null"), response.headers
        except urllib.error.HTTPError:
            # The caller translates it: a 401 login is not a 401 read.
            raise
        except (OSError, ValueError) as error:
            raise MashovError(f"Request failed: {type(error).__name__}") from None

    def _save(self) -> None:
        """The device pass and cookies are secrets, so only the owner may read them."""
        self.state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in (self.state_path, self.cookie_path):
            path.touch(mode=0o600)
            path.chmod(0o600)
        self.state_path.write_text(json.dumps(self.state))
        self.cookies.save(str(self.cookie_path), ignore_discard=True)
