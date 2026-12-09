from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterator

from . import StoreError
from .credentials import parse_credential_bytes
from .model import (
    AccountRegistry,
    AppSettings,
    Profile,
    now_utc,
    parse_datetime,
)
from .paths import codex_home, data_home


def _chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    _chmod(path, 0o700)


def atomic_write(path: Path, data: bytes, *, durable: bool = True) -> None:
    """Replace ``path`` atomically with owner-only permissions."""
    if not path.parent.exists():
        path.parent.mkdir(parents=True, mode=0o700)
        _chmod(path.parent, 0o700)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.switcher-", suffix=".tmp", dir=path.parent
    )
    temp_path = Path(temporary)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(data)
            handle.flush()
            if durable:
                os.fsync(handle.fileno())
        os.replace(temp_path, path)
        _chmod(path, 0o600)
        if durable:
            try:
                directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def json_bytes(value: object, *, pretty: bool = True) -> bytes:
    if pretty:
        text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
    else:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return (text + "\n").encode("utf-8")


def _read_bytes(path: Path, maximum: int | None = None) -> bytes:
    try:
        if maximum is not None and path.stat().st_size > maximum:
            raise StoreError("A credential file is unexpectedly large.")
        return path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as error:
        raise StoreError(f"Could not read {path.name}: {error.strerror or error}") from error


class Store:
    def __init__(
        self,
        base: Path | None = None,
        active_home: Path | None = None,
        *,
        environ: dict[str, str] | None = None,
    ) -> None:
        self.base = Path(base) if base is not None else data_home(environ)
        self.active_home = Path(active_home) if active_home is not None else codex_home(environ)
        self.accounts_path = self.base / "accounts.json"
        self.settings_path = self.base / "settings.json"
        self.usage_cache_path = self.base / "usage-cache.json"
        self.subscription_cache_path = self.base / "subscription-cache.json"
        self.reset_log_path = self.base / "auto-reset.jsonl"
        self.profiles_path = self.base / "accounts"
        self.active_auth_path = self.active_home / "auth.json"
        self._prepared = False

    def prepare(self) -> None:
        if self._prepared:
            return
        _ensure_dir(self.base)
        _ensure_dir(self.profiles_path)
        self._prepared = True

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        self.prepare()
        lock_path = self.base / ".lock"
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    # Registry ---------------------------------------------------------

    def load_registry(self) -> AccountRegistry:
        self.prepare()
        if not self.accounts_path.exists():
            return AccountRegistry()
        try:
            payload = json.loads(_read_bytes(self.accounts_path).decode("utf-8"))
            registry = AccountRegistry.from_json(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            raise StoreError(f"accounts.json could not be decoded: {error}") from error

        changed = False
        for profile in registry.accounts:
            if profile.account_id is not None:
                continue
            auth_path = self.profile_auth_path(profile.id)
            if not auth_path.exists():
                continue
            try:
                parsed = parse_credential_bytes(_read_bytes(auth_path, 1_048_576))
            except StoreError:
                continue
            identity = parsed.local_identity
            if identity is None:
                continue
            if profile.email and identity.email and profile.email.casefold() != identity.email.casefold():
                raise StoreError("A saved account's login does not match its email address.")
            if identity.account_id:
                profile.account_id = identity.account_id
                changed = True
        if changed:
            self.save_registry(registry)
        return registry

    def save_registry(self, registry: AccountRegistry) -> None:
        self.prepare()
        atomic_write(self.accounts_path, json_bytes(registry.to_json()))

    def profile_home(self, profile_id: str) -> Path:
        return self.profiles_path / profile_id

    def profile_auth_path(self, profile_id: str) -> Path:
        return self.profile_home(profile_id) / "auth.json"

    def create_profile_directory(self, profile_id: str) -> Path:
        self.prepare()
        directory = self.profile_home(profile_id)
        directory.mkdir(parents=False, exist_ok=True, mode=0o700)
        _chmod(directory, 0o700)
        return directory

    def discard_unregistered_profile(self, profile_id: str) -> None:
        registry = self.load_registry()
        if registry.find(profile_id) is not None:
            return
        shutil.rmtree(self.profile_home(profile_id), ignore_errors=True)

    def read_profile_auth(self, profile_id: str) -> bytes:
        path = self.profile_auth_path(profile_id)
        try:
            return _read_bytes(path, 1_048_576)
        except FileNotFoundError as error:
            raise StoreError("The saved login for this account is missing.") from error

    def write_profile_auth(self, profile_id: str, data: bytes) -> None:
        self.create_profile_directory(profile_id)
        atomic_write(self.profile_auth_path(profile_id), data)

    def delete_profile_directory(self, profile_id: str) -> None:
        shutil.rmtree(self.profile_home(profile_id), ignore_errors=True)

    def add_profile(self, profile: Profile, auth_bytes: bytes) -> None:
        self.write_profile_auth(profile.id, auth_bytes)
        registry = self.load_registry()
        if registry.find(profile.id) is not None:
            raise StoreError("The account is already saved.")
        if registry.find_identity(profile.identity()) is not None:
            raise StoreError("An account with the same identity is already saved.")
        registry.accounts.append(profile)
        self.save_registry(registry)

    def remove_profile(self, profile_id: str) -> AccountRegistry:
        registry = self.load_registry()
        profile = registry.find(profile_id)
        if profile is None:
            raise StoreError("The saved account was not found.")
        if registry.active_account_id and registry.active_account_id.casefold() == profile.id.casefold():
            raise StoreError("The active account cannot be removed.")
        original = AccountRegistry(
            active_account_id=registry.active_account_id,
            accounts=[Profile.from_json(item.to_json()) for item in registry.accounts],
        )
        registry.accounts = [
            account for account in registry.accounts if account.id.casefold() != profile.id.casefold()
        ]
        self.save_registry(registry)
        try:
            self.delete_profile_directory(profile.id)
        except OSError as error:
            self.save_registry(original)
            raise StoreError(f"The account folder could not be removed: {error}") from error
        self._remove_cache_profile(profile.id)
        return registry

    def set_note(self, profile_id: str, note: str) -> AccountRegistry:
        registry = self.load_registry()
        profile = registry.find(profile_id)
        if profile is None:
            raise StoreError("The saved account was not found.")
        normalized = note.strip() or None
        if profile.note == normalized:
            return registry
        profile.note = normalized
        self.save_registry(registry)
        return registry

    def move_profile(self, profile_id: str, target_id: str) -> AccountRegistry:
        registry = self.load_registry()
        profile = registry.find(profile_id)
        target = registry.find(target_id)
        if profile is None or target is None:
            raise StoreError("The saved account was not found.")
        if profile.id.casefold() == target.id.casefold():
            return registry
        destination = next(
            index
            for index, account in enumerate(registry.accounts)
            if account.id.casefold() == target.id.casefold()
        )
        registry.accounts.remove(profile)
        registry.accounts.insert(min(destination, len(registry.accounts)), profile)
        self.save_registry(registry)
        return registry

    # Settings ---------------------------------------------------------

    def load_settings(self) -> AppSettings:
        self.prepare()
        if not self.settings_path.exists():
            return AppSettings()
        try:
            return AppSettings.from_json(json.loads(_read_bytes(self.settings_path).decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return AppSettings()

    def save_settings(self, settings: AppSettings) -> None:
        self.prepare()
        atomic_write(self.settings_path, json_bytes(settings.to_json()))

    # Active credential -------------------------------------------------

    def read_active_auth(self) -> bytes | None:
        try:
            return _read_bytes(self.active_auth_path, 1_048_576)
        except FileNotFoundError:
            return None

    def write_active_auth(self, data: bytes) -> None:
        self.active_home.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(self.active_auth_path, data)

    def remove_active_auth(self) -> None:
        try:
            self.active_auth_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            raise StoreError(f"The active login could not be removed: {error.strerror or error}") from error

    def restore_active_auth(self, previous: bytes | None) -> None:
        if previous is None:
            self.remove_active_auth()
        else:
            self.write_active_auth(previous)

    # Usage cache -------------------------------------------------------

    def load_usage_cache(self) -> list[dict[str, Any]]:
        self.prepare()
        if not self.usage_cache_path.exists():
            return []
        try:
            payload = json.loads(_read_bytes(self.usage_cache_path).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return []
        entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return []
        result = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if not isinstance(entry.get("profileID"), str):
                continue
            if not isinstance(entry.get("usage"), dict):
                continue
            if parse_datetime(entry.get("fetchedAt")) is None:
                continue
            result.append(entry)
        return result

    def save_usage_cache(self, entries: list[dict[str, Any]]) -> None:
        self.prepare()
        atomic_write(
            self.usage_cache_path,
            json_bytes({"entries": entries}, pretty=False),
            durable=False,
        )

    def merge_usage_cache(self, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        registry = self.load_registry()
        valid_ids = {profile.id.casefold() for profile in registry.accounts}
        current = {entry["profileID"].casefold(): entry for entry in self.load_usage_cache()}
        changed = False
        for entry in entries:
            profile_id = entry.get("profileID")
            if not isinstance(profile_id, str) or profile_id.casefold() not in valid_ids:
                continue
            key = profile_id.casefold()
            previous = current.get(key)
            if previous is None:
                current[key] = entry
                changed = True
                continue
            old_time = parse_datetime(previous.get("fetchedAt"))
            new_time = parse_datetime(entry.get("fetchedAt"))
            if new_time is not None and (old_time is None or new_time >= old_time):
                current[key] = entry
                changed = True
        if changed:
            order = {profile.id.casefold(): index for index, profile in enumerate(registry.accounts)}
            ordered = sorted(
                current.values(),
                key=lambda item: order.get(item["profileID"].casefold(), len(order)),
            )
            self.save_usage_cache(ordered)

    def usage_cache_map(self) -> dict[str, dict[str, Any]]:
        return {entry["profileID"].casefold(): entry for entry in self.load_usage_cache()}

    # Subscription cache ------------------------------------------------

    def load_subscription_cache(self) -> list[dict[str, Any]]:
        self.prepare()
        if not self.subscription_cache_path.exists():
            return []
        try:
            payload = json.loads(_read_bytes(self.subscription_cache_path).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return []
        if not isinstance(payload, list):
            return []
        result = []
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            if not isinstance(entry.get("profileID"), str):
                continue
            if not isinstance(entry.get("accountID"), str):
                continue
            if not isinstance(entry.get("value"), dict):
                continue
            result.append(entry)
        return result

    def save_subscription_cache(self, entries: list[dict[str, Any]]) -> None:
        self.prepare()
        atomic_write(self.subscription_cache_path, json_bytes(entries, pretty=False), durable=False)

    def merge_subscription_cache(self, updates: list[tuple[Profile, dict[str, Any]]]) -> None:
        if not updates:
            return
        registry = self.load_registry()
        valid = {profile.id.casefold(): profile.account_id for profile in registry.accounts}
        current = {
            entry["profileID"].casefold(): entry for entry in self.load_subscription_cache()
        }
        for profile, value in updates:
            if not profile.account_id:
                continue
            if valid.get(profile.id.casefold()) != profile.account_id:
                continue
            key = profile.id.casefold()
            previous = current.get(key)
            if previous is not None:
                old_fetched = parse_datetime(
                    (previous.get("value") or {}).get("fetchedAt")
                    if isinstance(previous.get("value"), dict)
                    else None
                )
                new_fetched = parse_datetime(
                    value.get("fetchedAt") if isinstance(value, dict) else None
                )
                if (
                    old_fetched is not None
                    and new_fetched is not None
                    and new_fetched < old_fetched
                ):
                    continue
            current[key] = {
                "profileID": profile.id,
                "accountID": profile.account_id,
                "value": value,
            }
        ordered = [
            current[profile.id.casefold()]
            for profile in registry.accounts
            if profile.id.casefold() in current
        ]
        self.save_subscription_cache(ordered)

    def subscription_cache_map(self) -> dict[str, dict[str, Any]]:
        return {entry["profileID"].casefold(): entry for entry in self.load_subscription_cache()}

    def remove_cached_profile(self, profile_id: str) -> None:
        self._remove_cache_profile(profile_id)

    def _remove_cache_profile(self, profile_id: str) -> None:
        key = profile_id.casefold()
        usage = self.load_usage_cache()
        remaining_usage = [entry for entry in usage if entry["profileID"].casefold() != key]
        if len(remaining_usage) != len(usage):
            self.save_usage_cache(remaining_usage)
        subscriptions = self.load_subscription_cache()
        remaining_subscriptions = [
            entry for entry in subscriptions if entry["profileID"].casefold() != key
        ]
        if len(remaining_subscriptions) != len(subscriptions):
            self.save_subscription_cache(remaining_subscriptions)

    # Reset log ---------------------------------------------------------

    def load_reset_log(self) -> list[dict[str, Any]]:
        self.prepare()
        if not self.reset_log_path.exists():
            return []
        events: list[dict[str, Any]] = []
        try:
            for line in _read_bytes(self.reset_log_path).splitlines():
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
        except StoreError:
            return []
        return events

    def append_reset_log(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        self.prepare()
        if self.reset_log_path.exists() and self.reset_log_path.stat().st_size > 262_144:
            compacted = self._compact_reset_log(self.load_reset_log() + events)
            atomic_write(
                self.reset_log_path,
                b"".join(json_bytes(event, pretty=False) for event in compacted),
            )
            return
        lines = b"".join(json_bytes(event, pretty=False) for event in events)
        with open(self.reset_log_path, "ab") as handle:
            _chmod(self.reset_log_path, 0o600)
            handle.write(lines)
            handle.flush()
            os.fsync(handle.fileno())

    @staticmethod
    def _compact_reset_log(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(events) <= 500:
            return events
        cutoff = now_utc().timestamp() - 7 * 86_400
        keep: set[int] = set()
        for index, event in enumerate(events):
            if event.get("mode", "live") != "live":
                continue
            expiry = parse_datetime(event.get("expiresAt"))
            if expiry is not None and expiry.timestamp() > cutoff:
                keep.add(index)
            elif expiry is None and event.get("event") in ("reset_attempt", "reset_result"):
                timestamp = parse_datetime(event.get("timestamp"))
                if timestamp is not None and timestamp.timestamp() > cutoff:
                    keep.add(index)
        for index in range(max(0, len(events) - 250), len(events)):
            keep.add(index)
        return [event for index, event in enumerate(events) if index in keep]
