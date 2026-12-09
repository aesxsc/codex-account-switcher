from __future__ import annotations

import json
import math
import os
import select
import shutil
import signal
import subprocess
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import CodexUnavailableError, CredentialError, UsageUnavailableError, __version__
from .credentials import ParsedCredential, parse_credential_bytes
from .model import AccountIdentity, format_datetime, parse_datetime

PROFILE_ENVIRONMENT_BLOCKLIST = {
    "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_FEDERATION_RULE_ID",
    "OPENAI_IDENTITY_TOKEN_FILE",
    "CODEX_SQLITE_HOME",
    "CODEX_REFRESH_TOKEN_URL_OVERRIDE",
    "CODEX_REVOKE_TOKEN_URL_OVERRIDE",
}

MAX_LINE_BYTES = 4 * 1024 * 1024


class CodexRPCError(CodexUnavailableError):
    pass


def find_codex() -> Path:
    configured = os.environ.get("CODEX_CLI_PATH")
    if configured:
        path = Path(configured).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return path
        raise CodexUnavailableError("CODEX_CLI_PATH does not point to an executable file.")
    found = shutil.which("codex")
    candidates = [
        Path(found) if found else None,
        Path.home() / ".local" / "bin" / "codex",
        Path("/usr/local/bin/codex"),
        Path("/usr/bin/codex"),
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise CodexUnavailableError(
        "The Codex CLI was not found. Install it or set CODEX_CLI_PATH."
    )


def profile_environment(profile_home: Path) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in PROFILE_ENVIRONMENT_BLOCKLIST
    }
    environment["CODEX_HOME"] = str(profile_home)
    return environment


def _iso_from_epoch(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return format_datetime(datetime.fromtimestamp(float(value), tz=timezone.utc))
    if isinstance(value, str):
        parsed = parse_datetime(value)
        return format_datetime(parsed) if parsed is not None else None
    return None


def _remaining_percent(used: Any) -> int | None:
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    if not math.isfinite(float(used)):
        return None
    remaining = 100.0 - float(used)
    return int(min(100, max(0, math.floor(remaining + 0.5))))


def normalize_usage(result: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise UsageUnavailableError("Codex returned malformed usage data.")
    bucket = None
    by_limit = result.get("rateLimitsByLimitId")
    if isinstance(by_limit, dict):
        bucket = by_limit.get("codex")
    if not isinstance(bucket, dict):
        bucket = result.get("rateLimits")
    if not isinstance(bucket, dict):
        raise UsageUnavailableError("No Codex Usage window is available.")

    windows: list[dict[str, int | float]] = []
    for key in ("primary", "secondary"):
        value = bucket.get(key)
        if not isinstance(value, dict):
            continue
        used = value.get("usedPercent")
        duration = value.get("windowDurationMins", value.get("durationMinutes"))
        reset = value.get("resetsAt")
        if (
            isinstance(used, bool)
            or not isinstance(used, (int, float))
            or isinstance(duration, bool)
            or not isinstance(duration, int)
            or not isinstance(reset, (int, float, str))
        ):
            continue
        windows.append({"used": float(used), "duration": duration, "reset": reset})

    weekly = [
        window
        for window in windows
        if 6 * 24 * 60 <= int(window["duration"]) <= 8 * 24 * 60
    ]
    if not weekly:
        raise UsageUnavailableError("No weekly Codex Usage window is available.")
    weekly_window = max(weekly, key=lambda window: int(window["duration"]))
    five_hour_window = next(
        (window for window in windows if int(window["duration"]) == 5 * 60), None
    )
    weekly_remaining = _remaining_percent(weekly_window["used"])
    weekly_resets = _iso_from_epoch(weekly_window["reset"])
    if weekly_remaining is None or weekly_resets is None:
        raise UsageUnavailableError("Codex returned malformed weekly usage data.")

    usage: dict[str, Any] = {
        "remainingPercent": weekly_remaining,
        "resetsAt": weekly_resets,
    }
    if five_hour_window is not None:
        five_remaining = _remaining_percent(five_hour_window["used"])
        five_resets = _iso_from_epoch(five_hour_window["reset"])
        if five_remaining is not None and five_resets is not None:
            usage["fiveHourRemainingPercent"] = five_remaining
            usage["fiveHourResetsAt"] = five_resets

    credits_block = result.get("rateLimitResetCredits")
    if isinstance(credits_block, dict):
        available = credits_block.get("availableCount")
        if isinstance(available, int) and not isinstance(available, bool) and available >= 0:
            usage["resetCreditsRemaining"] = available
        credits_value = credits_block.get("credits")
        if credits_value is None:
            pass
        elif isinstance(credits_value, list):
            credits = []
            for row in credits_value:
                if not isinstance(row, dict):
                    raise UsageUnavailableError("Codex returned malformed reset credit data.")
                credit_id = row.get("id")
                status = row.get("status")
                reset_type = row.get("resetType")
                if not isinstance(credit_id, str) or not credit_id:
                    raise UsageUnavailableError("Codex returned malformed reset credit data.")
                if not isinstance(status, str) or not isinstance(reset_type, str):
                    raise UsageUnavailableError("Codex returned malformed reset credit data.")
                expires = row.get("expiresAt")
                if expires is not None:
                    expires = _iso_from_epoch(expires)
                    if expires is None:
                        raise UsageUnavailableError("Codex returned malformed reset credit data.")
                credits.append(
                    {
                        "id": credit_id,
                        "status": status,
                        "resetType": reset_type,
                        "expiresAt": expires,
                    }
                )
            usage["resetCredits"] = credits
        else:
            raise UsageUnavailableError("Codex returned malformed reset credit data.")
    return usage


class CodexProcess:
    """One isolated ``codex app-server`` stdio session."""

    def __init__(
        self,
        profile_home: Path,
        *,
        executable: Path | None = None,
        timeout: float = 25.0,
        cancel_event=None,
    ) -> None:
        self.profile_home = Path(profile_home)
        self.executable = executable or find_codex()
        self.timeout = timeout
        self.cancel_event = cancel_event
        self.process: subprocess.Popen[bytes] | None = None
        self._buffer = b""
        self._next_id = 0
        self._notifications: list[dict[str, Any]] = []

    def __enter__(self) -> "CodexProcess":
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def start(self) -> None:
        if self.process is not None:
            return
        self.profile_home.mkdir(parents=True, exist_ok=True, mode=0o700)
        command = [
            str(self.executable),
            "app-server",
            "-c",
            'cli_auth_credentials_store="file"',
            "-c",
            "features.plugins=false",
            "-c",
            "features.remote_plugin=false",
            "-c",
            "features.apps=false",
            "-c",
            "features.shell_snapshot=false",
        ]
        try:
            self.process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=profile_environment(self.profile_home),
                start_new_session=True,
                bufsize=0,
            )
        except OSError as error:
            raise CodexRPCError(f"Codex app-server could not start: {error}") from error
        self._initialize()

    def close(self) -> None:
        process = self.process
        self.process = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    process.kill()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (process.stdout,):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def _send(self, message: dict[str, Any]) -> None:
        if self.process is None or self.process.stdin is None:
            raise CodexRPCError("Codex app-server is not running.")
        payload = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self.process.stdin.write(payload)
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise CodexRPCError("Codex app-server closed the connection.") from error

    def _read_line(self, deadline: float) -> dict[str, Any] | None:
        if self.process is None or self.process.stdout is None:
            return None
        descriptor = self.process.stdout.fileno()
        while b"\n" not in self._buffer:
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise CodexRPCError("Sign-in was cancelled.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexRPCError("Codex app-server did not respond before the timeout.")
            readable, _, _ = select.select([descriptor], [], [], min(remaining, 0.25))
            if not readable:
                continue
            chunk = os.read(descriptor, 65536)
            if not chunk:
                return None
            self._buffer += chunk
            if len(self._buffer) > MAX_LINE_BYTES:
                raise CodexRPCError("Codex app-server returned an oversized response.")
        line, self._buffer = self._buffer.split(b"\n", 1)
        if not line.strip():
            return self._read_line(deadline)
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            raise CodexRPCError("Codex app-server returned malformed JSON.") from error
        if not isinstance(value, dict):
            raise CodexRPCError("Codex app-server returned malformed JSON.")
        return value

    def _request_id(self) -> int:
        value = self._next_id
        self._next_id += 1
        return value

    def _request(self, method: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        request_id = self._request_id()
        self._send({"method": method, "id": request_id, "params": params})
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        while True:
            message = self._read_line(deadline)
            if message is None:
                raise CodexRPCError("Codex app-server closed the connection.")
            if message.get("id") != request_id:
                if message.get("id") is None and isinstance(message.get("method"), str):
                    self._notifications.append(message)
                    if len(self._notifications) > 64:
                        del self._notifications[:32]
                continue
            if message.get("error") is not None:
                error = message.get("error")
                if isinstance(error, dict):
                    text = error.get("message") or "Codex app-server rejected the request."
                else:
                    text = "Codex app-server rejected the request."
                raise CodexRPCError(str(text))
            result = message.get("result")
            if not isinstance(result, dict):
                raise CodexRPCError("Codex app-server returned malformed data.")
            return result

    def _initialize(self) -> None:
        client_info = {
            "name": "codex_account_switcher",
            "title": "Codex Account Switcher",
            "version": __version__,
        }
        self._request("initialize", {"clientInfo": client_info}, timeout=self.timeout)
        self._send({"method": "initialized", "params": {}})

    def read_usage(self) -> dict[str, Any]:
        result = self._request("account/rateLimits/read", {})
        response_account = result.get("accountId")
        auth_path = self.profile_home / "auth.json"
        if auth_path.exists():
            parsed = parse_credential_bytes(auth_path.read_bytes())
            identity = parsed.local_identity
            if (
                identity is not None
                and identity.account_id
                and isinstance(response_account, str)
                and response_account
                and identity.account_id != response_account
            ):
                raise UsageUnavailableError("Codex reported usage for a different account.")
        return normalize_usage(result)

    def refresh_credential(self) -> ParsedCredential:
        result = self._request("account/read", {"refreshToken": True})
        self._verify_account_result(result)
        auth_path = self.profile_home / "auth.json"
        try:
            data = auth_path.read_bytes()
        except OSError as error:
            raise CredentialError("Codex did not save the renewed login.") from error
        parsed = parse_credential_bytes(data)
        self._verify_account_result(result, parsed.local_identity)
        return parsed

    def read_identity(self) -> AccountIdentity:
        result = self._request("account/read", {"refreshToken": False})
        return self._verify_account_result(result)

    def _verify_account_result(
        self, result: dict[str, Any], fallback: AccountIdentity | None = None
    ) -> AccountIdentity:
        account = result.get("account")
        if not isinstance(account, dict):
            if fallback is not None:
                return fallback
            raise CredentialError("Codex did not return an account identity.")
        account_id = (
            account.get("accountId")
            or account.get("accountID")
            or account.get("chatgptAccountId")
            or account.get("id")
        )
        email = account.get("email")
        if not isinstance(account_id, str):
            account_id = None
        if not isinstance(email, str):
            email = None
        if account_id is None:
            if fallback is None:
                auth_path = self.profile_home / "auth.json"
                if auth_path.exists():
                    fallback = parse_credential_bytes(auth_path.read_bytes()).local_identity
            if fallback is not None:
                if email and fallback.email and email.casefold() != fallback.email.casefold():
                    raise CredentialError("Codex reported a different account email.")
                return AccountIdentity(account_id=fallback.account_id, email=email or fallback.email)
        if account_id is None and email is None:
            raise CredentialError("Codex did not return an account identity.")
        if fallback is not None and fallback.account_id and account_id and fallback.account_id != account_id:
            raise CredentialError("Codex reported a different account identity.")
        return AccountIdentity(account_id=account_id, email=email)

    def consume_reset_credit(self, credit_id: str, idempotency_key: str) -> str:
        result = self._request(
            "account/rateLimitResetCredit/consume",
            {"creditId": credit_id, "idempotencyKey": idempotency_key},
        )
        outcome = result.get("outcome")
        if outcome not in ("reset", "nothingToReset", "noCredit", "alreadyRedeemed"):
            raise CodexRPCError("Codex returned an unknown reset result.")
        return outcome

    def login(
        self,
        open_browser: Callable[[str], bool],
        *,
        completion_timeout: float = 600.0,
    ) -> AccountIdentity:
        result = self._request(
            "account/login/start",
            {"type": "chatgpt", "useHostedLoginSuccessPage": True, "appBrand": "codex"},
        )
        auth_url = result.get("authUrl")
        if not isinstance(auth_url, str) or not _safe_sign_in_url(auth_url):
            raise CodexRPCError("Codex returned an unsafe sign-in URL.")
        if not open_browser(auth_url):
            raise CodexRPCError("The sign-in page could not be opened in a browser.")
        deadline = time.monotonic() + completion_timeout
        while True:
            message = None
            for index, buffered in enumerate(self._notifications):
                if buffered.get("method") == "account/login/completed":
                    message = self._notifications.pop(index)
                    break
            if message is None:
                message = self._read_line(deadline)
                if message is None:
                    raise CodexRPCError("Codex app-server closed the connection.")
                if message.get("method") != "account/login/completed" or message.get("id") is not None:
                    if message.get("id") is None and isinstance(message.get("method"), str):
                        self._notifications.append(message)
                    continue
            params = message.get("params") or {}
            if not isinstance(params, dict) or params.get("success") is not True:
                text = params.get("error") if isinstance(params, dict) else None
                raise CodexRPCError(str(text or "The sign-in did not complete."))
            break
        result = self._request("account/read", {"refreshToken": False})
        return self._verify_account_result(result)


def _safe_sign_in_url(url: str) -> bool:
    from urllib.parse import urlparse

    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if scheme == "https":
        return True
    return scheme == "http" and host in ("localhost", "127.0.0.1", "::1")


def open_sign_in_url(url: str) -> bool:
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def read_usage_for(
    profile_home: Path, *, timeout: float = 25.0, cancel_event=None
) -> dict[str, Any]:
    with CodexProcess(profile_home, timeout=timeout, cancel_event=cancel_event) as process:
        return process.read_usage()


def refresh_credential_for(profile_home: Path, *, timeout: float = 25.0) -> ParsedCredential:
    with CodexProcess(profile_home, timeout=timeout) as process:
        return process.refresh_credential()


def consume_reset_credit_for(
    profile_home: Path, credit_id: str, idempotency_key: str, *, timeout: float = 25.0
) -> str:
    with CodexProcess(profile_home, timeout=timeout) as process:
        return process.consume_reset_credit(credit_id, idempotency_key)


def login_for(
    profile_home: Path,
    open_browser: Callable[[str], bool] = open_sign_in_url,
    *,
    timeout: float = 600.0,
) -> AccountIdentity:
    with CodexProcess(profile_home, timeout=25.0) as process:
        return process.login(open_browser, completion_timeout=timeout)
