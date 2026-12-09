from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import StoreError
from .credentials import CredentialError, parse_credential_bytes
from .model import (
    AccountRegistry,
    Profile,
    equal_ignoring_case,
    is_uuid,
    new_uuid,
    parse_datetime,
)
from .store import Store

WINDOWS_STORE_NAME = "Codex Account Switcher"
WINDOWS_STORE_RELATIVE = Path("AppData") / "Local" / WINDOWS_STORE_NAME


@dataclass
class ImportReport:
    source: Path
    imported: int = 0
    updated: int = 0
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.imported + self.updated


def _candidate_roots(root: Path | None) -> list[Path]:
    if root is not None:
        return [root]
    roots = [
        Path("/media/windows"),
        Path("/mnt/windows"),
        Path("/windows"),
    ]
    media = Path("/media")
    if media.is_dir():
        try:
            roots.extend(path for path in media.iterdir() if path.is_dir())
        except OSError:
            pass
    return roots


def _store_from_root(root: Path) -> list[Path]:
    candidates: list[Path] = []
    direct = root / "accounts.json"
    if direct.is_file():
        candidates.append(root)
    if root.name == WINDOWS_STORE_NAME and direct.is_file():
        candidates.append(root)
    local = root / WINDOWS_STORE_RELATIVE
    if (local / "accounts.json").is_file():
        candidates.append(local)
    users = root / "Users"
    if users.is_dir():
        try:
            for user in users.iterdir():
                if not user.is_dir():
                    continue
                candidate = user / WINDOWS_STORE_RELATIVE
                if (candidate / "accounts.json").is_file():
                    candidates.append(candidate)
        except OSError:
            pass
    return candidates


def find_windows_store(root: str | Path | None = None) -> Path | None:
    """Find a Windows switcher data directory on a mounted Windows volume."""
    root_path = Path(root).expanduser() if root is not None else None
    seen: set[Path] = set()
    found: list[Path] = []
    for candidate_root in _candidate_roots(root_path):
        try:
            for candidate in _store_from_root(candidate_root):
                resolved = candidate.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                found.append(resolved)
        except OSError:
            continue
    if not found:
        return None
    return max(found, key=lambda path: (path / "accounts.json").stat().st_mtime)


def _load_source_registry(source: Path) -> AccountRegistry:
    path = source / "accounts.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return AccountRegistry.from_json(payload)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise StoreError(f"The Windows account list could not be read: {error}") from error


def _load_optional_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _newer_timestamp(left: str | None, right: str | None) -> str | None:
    if left is None:
        return right
    if right is None:
        return left
    left_time = parse_datetime(left)
    right_time = parse_datetime(right)
    if left_time is None:
        return right
    if right_time is None:
        return left
    return left if left_time >= right_time else right


def import_windows_store(
    store: Store, source: str | Path | None, *, import_caches: bool = True
) -> ImportReport:
    if source is None or str(source).strip() == "":
        found = find_windows_store()
        if found is None:
            raise StoreError(
                "No Windows Codex Account Switcher data was found. "
                "Mount the Windows drive or choose its Codex Account Switcher folder."
            )
        source_path = found
    else:
        source_path = Path(source).expanduser()
        if not (source_path / "accounts.json").is_file():
            found = find_windows_store(source_path)
            if found is None:
                raise StoreError("No Codex Account Switcher data was found at that location.")
            source_path = found

    source_registry = _load_source_registry(source_path)
    report = ImportReport(source=source_path)

    with store.lock():
        registry = store.load_registry()
        active_id = registry.active_account_id
        live_auth = store.read_active_auth()
        live_identity = None
        if live_auth is not None:
            try:
                live_identity = parse_credential_bytes(live_auth).local_identity
            except CredentialError:
                live_identity = None

        id_map: dict[str, str] = {}
        for source_profile in source_registry.accounts:
            auth_path = source_path / "accounts" / source_profile.id / "auth.json"
            try:
                auth_bytes = auth_path.read_bytes()
            except OSError:
                report.skipped += 1
                report.warnings.append(
                    f"Skipped {source_profile.display_name}: its saved login is missing."
                )
                continue
            try:
                parsed = parse_credential_bytes(auth_bytes)
            except CredentialError:
                report.skipped += 1
                report.warnings.append(
                    f"Skipped {source_profile.display_name}: its saved login could not be read."
                )
                continue
            identity = parsed.local_identity
            if identity is None:
                report.skipped += 1
                report.warnings.append(
                    f"Skipped {source_profile.display_name}: its saved login has no account identity."
                )
                continue
            if (
                source_profile.account_id
                and identity.account_id
                and source_profile.account_id != identity.account_id
            ):
                report.skipped += 1
                report.warnings.append(
                    f"Skipped {source_profile.display_name}: the saved login belongs to a different account."
                )
                continue
            if (
                source_profile.email
                and identity.email
                and not equal_ignoring_case(source_profile.email, identity.email)
            ):
                report.skipped += 1
                report.warnings.append(
                    f"Skipped {source_profile.display_name}: the saved login belongs to a different email."
                )
                continue

            account_id = identity.account_id or source_profile.account_id
            if account_id is None:
                report.skipped += 1
                report.warnings.append(
                    f"Skipped {source_profile.display_name}: no account ID was available."
                )
                continue
            email = source_profile.email or identity.email

            existing = None
            for candidate in registry.accounts:
                if candidate.account_id and candidate.account_id == account_id:
                    existing = candidate
                    break
                if not candidate.account_id and equal_ignoring_case(candidate.email, email):
                    existing = candidate
                    break
            if existing is None:
                existing = registry.find(source_profile.id)

            if existing is not None:
                if existing.account_id is None:
                    existing.account_id = account_id
                if existing.email is None and email is not None:
                    existing.email = email
                existing.last_used_at = _newer_timestamp(
                    existing.last_used_at, source_profile.last_used_at
                )
                is_active = (
                    active_id is not None
                    and active_id.casefold() == existing.id.casefold()
                    and live_identity is not None
                    and live_identity.matches(existing)
                )
                if not is_active:
                    store.write_profile_auth(existing.id, auth_bytes)
                id_map[source_profile.id.casefold()] = existing.id
                report.updated += 1
                continue

            new_id = source_profile.id
            collision = registry.find(new_id) is not None
            if not is_uuid(new_id) or collision:
                new_id = new_uuid()
            profile = Profile(
                id=new_id,
                display_name=source_profile.display_name or identity.suggested_display_name,
                email=email,
                account_id=account_id,
                created_at=source_profile.created_at,
                last_used_at=source_profile.last_used_at,
                note=source_profile.note,
            )
            store.write_profile_auth(profile.id, auth_bytes)
            registry.accounts.append(profile)
            id_map[source_profile.id.casefold()] = profile.id
            report.imported += 1

        store.save_registry(registry)

        if import_caches:
            _import_caches(store, source_path, id_map)

    return report


def _import_caches(
    store: Store,
    source_path: Path,
    id_map: dict[str, str],
) -> None:
    registry = store.load_registry()
    by_id = {profile.id.casefold(): profile for profile in registry.accounts}

    usage_payload = _load_optional_json(source_path / "usage-cache.json")
    usage_entries: list[dict[str, Any]] = []
    if isinstance(usage_payload, dict) and isinstance(usage_payload.get("entries"), list):
        for entry in usage_payload["entries"]:
            if not isinstance(entry, dict):
                continue
            source_id = entry.get("profileID")
            usage = entry.get("usage")
            fetched_at = entry.get("fetchedAt")
            if not isinstance(source_id, str) or not isinstance(usage, dict):
                continue
            if parse_datetime(fetched_at) is None:
                continue
            target_id = id_map.get(source_id.casefold())
            if target_id is None or target_id.casefold() not in by_id:
                continue
            usage_entries.append(
                {"profileID": target_id, "usage": usage, "fetchedAt": fetched_at}
            )
    store.merge_usage_cache(usage_entries)

    subscription_payload = _load_optional_json(source_path / "subscription-cache.json")
    subscription_entries: list[tuple[Profile, dict[str, Any]]] = []
    if isinstance(subscription_payload, list):
        for entry in subscription_payload:
            if not isinstance(entry, dict):
                continue
            source_id = entry.get("profileID")
            value = entry.get("value")
            if not isinstance(source_id, str) or not isinstance(value, dict):
                continue
            target_id = id_map.get(source_id.casefold())
            if target_id is None:
                continue
            profile = by_id.get(target_id.casefold())
            if profile is None or not profile.account_id:
                continue
            if entry.get("accountID") != profile.account_id:
                continue
            subscription_entries.append((profile, value))
    store.merge_subscription_cache(subscription_entries)


def default_windows_root() -> Path | None:
    return find_windows_store()


def describe_report(report: ImportReport) -> str:
    parts = []
    if report.imported:
        parts.append(f"{report.imported} new")
    if report.updated:
        parts.append(f"{report.updated} updated")
    if report.skipped:
        parts.append(f"{report.skipped} skipped")
    return ", ".join(parts) or "nothing to import"
