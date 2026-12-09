from __future__ import annotations

import concurrent.futures
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from . import (
    CodexUnavailableError,
    CredentialError,
    StoreError,
    SubscriptionError,
    SwitchError,
    UsageUnavailableError,
)
from .auto_reset import AutoReset, base_event
from .codex_rpc import (
    CodexProcess,
    consume_reset_credit_for,
    read_usage_for,
    refresh_credential_for,
)
from .credentials import parse_credential_bytes
from .model import (
    AccountRegistry,
    AppSettings,
    L10n,
    Profile,
    format_day,
    format_timestamp,
    iso_now,
    new_uuid,
    now_utc,
    parse_datetime,
)
from .store import Store
from .subscription import LiveSubscription, read_subscription
from .switch import SwitchResult, Switcher
from .windows_import import ImportReport, import_windows_store

SUBSCRIPTION_RENEWAL_BACKOFF = timedelta(hours=6)


def compact_error(message: object, limit: int = 300) -> str:
    text = " ".join(str(message or "").split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text or "The request failed."


@dataclass
class AccountRow:
    profile: Profile
    is_active: bool
    usage: dict[str, Any] | None
    usage_fetched_at: str | None
    usage_error: str | None
    live_subscription: LiveSubscription | None
    subscription_status: str
    subscription_error: str | None
    subscription_snapshot: dict[str, str] | None


class AccountService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.switcher = Switcher(store)
        self.registry = AccountRegistry()
        self.settings = AppSettings()
        self.usage_entries: dict[str, dict[str, Any]] = {}
        self.subscription_entries: dict[str, dict[str, Any]] = {}
        self.subscription_states: dict[str, dict[str, Any]] = {}
        self.usage_errors: dict[str, str] = {}
        self.last_error: str | None = None
        self.on_low_usage: Callable[[str, str], None] | None = None
        self.on_auto_reset_error: Callable[[str], None] | None = None
        self._subscription_auth_attempts: dict[str, Any] = {}
        self._auto_reset: AutoReset | None = None
        self._auto_reset_generation: str | None = None
        self._mutation_lock = threading.RLock()
        self._started = False

    # Startup ----------------------------------------------------------

    def load(self) -> None:
        already_started = self._started
        with self._mutation_lock:
            self.settings = self.store.load_settings()
            try:
                self.registry, _ = self.switcher.snapshot()
            except SwitchError as error:
                self.registry = self.store.load_registry()
                self.last_error = str(error)
            self.usage_entries = self.store.usage_cache_map()
            self.subscription_entries = self.store.subscription_cache_map()
            self.subscription_states = {
                key: {"status": "cached", "value": entry.get("value"), "error": None}
                for key, entry in self.subscription_entries.items()
            }
            self.usage_errors = {}
            if self.settings.auto_reset_enabled and not already_started:
                self._begin_auto_reset("resumed")
            self._started = True

    def reload(self) -> None:
        with self._mutation_lock:
            self.registry = self.store.load_registry()
            self.usage_entries = self.store.usage_cache_map()
            self.subscription_entries = self.store.subscription_cache_map()
            for key, entry in self.subscription_entries.items():
                state = self.subscription_states.get(key)
                if state is None or (
                    state.get("status") == "idle" and entry.get("value") is not None
                ):
                    self.subscription_states[key] = {
                        "status": "cached",
                        "value": entry.get("value"),
                        "error": None,
                    }

    # Account rows -----------------------------------------------------

    def rows(self) -> list[AccountRow]:
        rows: list[AccountRow] = []
        active = self.registry.active_account_id
        for profile in self.registry.accounts:
            key = profile.id.casefold()
            usage_entry = self.usage_entries.get(key)
            state = self.subscription_states.get(key) or {}
            live_value = state.get("value")
            live = LiveSubscription.from_json(live_value) if isinstance(live_value, dict) else None
            rows.append(
                AccountRow(
                    profile=profile,
                    is_active=active is not None and active.casefold() == key,
                    usage=usage_entry.get("usage") if usage_entry else None,
                    usage_fetched_at=usage_entry.get("fetchedAt") if usage_entry else None,
                    usage_error=self.usage_errors.get(key),
                    live_subscription=live,
                    subscription_status=str(state.get("status") or "idle"),
                    subscription_error=state.get("error"),
                    subscription_snapshot=self.subscription_snapshot(profile),
                )
            )
        return rows

    def active_row(self) -> AccountRow | None:
        for row in self.rows():
            if row.is_active:
                return row
        return None

    def active_remaining_percent(self) -> int | None:
        row = self.active_row()
        if row is None:
            return None
        reading = self.settings.quota_reading(row.usage)
        return reading[1] if reading else None

    def usage_fetched_at(self, profile: Profile) -> str | None:
        entry = self.usage_entries.get(profile.id.casefold())
        return entry.get("fetchedAt") if entry else None

    # Switching and account management --------------------------------

    def switch(self, profile_id: str) -> SwitchResult:
        with self._mutation_lock:
            result = self.switcher.switch_to(profile_id)
            self.registry = self.store.load_registry()
            self.usage_errors.pop(profile_id.casefold(), None)
            self.subscription_states[profile_id.casefold()] = {"status": "cached", "value": None, "error": None}
            self.usage_entries = self.store.usage_cache_map()
            self.subscription_entries = self.store.subscription_cache_map()
            return result

    def register_current(self, display_name: str | None = None) -> Profile:
        with self._mutation_lock:
            profile = self.switcher.register_current(display_name)
            self.registry = self.store.load_registry()
            return profile

    def remove(self, profile_id: str) -> None:
        with self._mutation_lock:
            self.registry = self.switcher.remove(profile_id)
            self.usage_errors.pop(profile_id.casefold(), None)
            self.subscription_states.pop(profile_id.casefold(), None)
            self.usage_entries = self.store.usage_cache_map()
            self.subscription_entries = self.store.subscription_cache_map()

    def set_note(self, profile_id: str, note: str) -> None:
        with self._mutation_lock:
            self.registry = self.switcher.set_note(profile_id, note)

    def move(self, profile_id: str, target_id: str) -> None:
        with self._mutation_lock:
            self.registry = self.switcher.move(profile_id, target_id)

    def move_up(self, profile_id: str) -> bool:
        accounts = self.registry.accounts
        for index, profile in enumerate(accounts):
            if profile.id.casefold() == profile_id.casefold() and index > 0:
                self.move(profile_id, accounts[index - 1].id)
                return True
        return False

    def move_down(self, profile_id: str) -> bool:
        accounts = self.registry.accounts
        for index, profile in enumerate(accounts):
            if profile.id.casefold() == profile_id.casefold() and index + 1 < len(accounts):
                self.move(profile_id, accounts[index + 1].id)
                return True
        return False

    def resolve(self, query: str) -> Profile:
        text = query.strip()
        if not text:
            raise StoreError("Choose an account by number, email, name, or ID.")
        if text.isdigit():
            index = int(text)
            if 1 <= index <= len(self.registry.accounts):
                return self.registry.accounts[index - 1]
            raise StoreError(f"There is no account at position {index}.")
        lowered = text.casefold()
        for profile in self.registry.accounts:
            if profile.id.casefold() == lowered:
                return profile
        for profile in self.registry.accounts:
            if profile.email and profile.email.casefold() == lowered:
                return profile
        for profile in self.registry.accounts:
            if profile.title.casefold() == lowered or profile.display_name.casefold() == lowered:
                return profile
        matches = [profile for profile in self.registry.accounts if profile.id.casefold().startswith(lowered)]
        if len(matches) == 1:
            return matches[0]
        matches = [
            profile
            for profile in self.registry.accounts
            if lowered in profile.title.casefold() or (profile.email and lowered in profile.email.casefold())
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise StoreError("Several accounts match. Use the account number or full email.")
        raise StoreError("No saved account matches.")

    # Settings ---------------------------------------------------------

    def update_settings(self, **values: Any) -> None:
        with self._mutation_lock:
            for key, value in values.items():
                if not hasattr(self.settings, key):
                    raise StoreError(f"Unknown setting: {key}")
                setattr(self.settings, key, value)
            self.store.save_settings(self.settings)

    def set_language(self, language: str) -> None:
        if language not in ("system", "english", "simplifiedChinese", "italian"):
            raise StoreError("Unknown language.")
        self.update_settings(language=language)

    def set_low_usage_threshold(self, threshold: int | None) -> None:
        if threshold is not None and not (1 <= threshold <= 99):
            raise StoreError("The low usage threshold must be between 1 and 99.")
        self.update_settings(low_usage_threshold=threshold)

    def set_auto_reset_enabled(self, enabled: bool) -> None:
        with self._mutation_lock:
            previous = self.settings.auto_reset_enabled
            self.update_settings(auto_reset_enabled=enabled)
            if enabled and not previous:
                self._begin_auto_reset("enabled")
            elif not enabled and previous:
                self.store.append_reset_log([base_event("disabled")])
                self._auto_reset = None
                self._auto_reset_generation = None

    # Login / import ---------------------------------------------------

    def login_new_account(
        self,
        open_browser: Callable[[str], bool],
        *,
        cancel_event: threading.Event | None = None,
    ) -> Profile:
        profile_id = new_uuid()
        home = self.store.create_profile_directory(profile_id)
        try:
            process = CodexProcess(home, cancel_event=cancel_event)
            try:
                identity = process.login(open_browser)
            finally:
                process.close()
            auth_bytes = (home / "auth.json").read_bytes()
            if not auth_bytes:
                raise CredentialError("Codex did not save the new login.")
            parsed = parse_credential_bytes(auth_bytes)
            local = parsed.local_identity
            if local is not None and not local.matches(
                Profile(
                    id=profile_id,
                    display_name="",
                    email=identity.email,
                    account_id=identity.account_id,
                    created_at=iso_now(),
                )
            ):
                raise CredentialError("The new login did not verify as the signed-in account.")
            profile = Profile(
                id=profile_id,
                display_name=identity.suggested_display_name,
                email=identity.email or (local.email if local else None),
                account_id=identity.account_id or (local.account_id if local else None),
                created_at=iso_now(),
                last_used_at=None,
            )
            with self._mutation_lock:
                self.store.add_profile(profile, auth_bytes)
                self.registry = self.store.load_registry()
            return profile
        except BaseException:
            self.store.discard_unregistered_profile(profile_id)
            raise

    def import_windows(self, source: str | Path | None = None, *, import_caches: bool = True) -> ImportReport:
        with self._mutation_lock:
            report = import_windows_store(self.store, source, import_caches=import_caches)
            self.reload()
            return report

    # Usage and subscription refresh -----------------------------------

    def refresh_usage(
        self,
        profile_ids: Iterable[str] | None = None,
        *,
        max_workers: int = 4,
        refresh_subscriptions: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, str]:
        """Refresh usage for saved profiles. Returns per-profile error messages."""
        with self._mutation_lock:
            self.registry, _ = self.switcher.snapshot()
            self.settings = self.store.load_settings()
            wanted = None
            if profile_ids is not None:
                wanted = {value.casefold() for value in profile_ids}
            profiles = [
                profile
                for profile in self.registry.accounts
                if wanted is None or profile.id.casefold() in wanted
            ]
            previous_usage = {key: value.get("usage") for key, value in self.usage_entries.items()}
            active_key = (
                self.registry.active_account_id.casefold()
                if self.registry.active_account_id
                else None
            )

        tasks: list[tuple[Profile, Any]] = []
        errors: dict[str, str] = {}
        for profile in profiles:
            home = self.store.profile_home(profile.id)
            if not (home / "auth.json").exists():
                errors[profile.id.casefold()] = "The saved login for this account is missing."
                continue
            tasks.append((profile, home))

        results: dict[str, dict[str, Any]] = {}
        completed = 0
        if tasks:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {
                    executor.submit(read_usage_for, home, cancel_event=cancel_event): profile
                    for profile, home in tasks
                }
                for future in concurrent.futures.as_completed(futures):
                    profile = futures[future]
                    key = profile.id.casefold()
                    try:
                        usage = future.result()
                        results[key] = usage
                    except (UsageUnavailableError, CodexUnavailableError, CredentialError) as error:
                        errors[key] = compact_error(error)
                    except Exception:
                        errors[key] = "Codex returned an unexpected usage response."
                    completed += 1
                    if progress is not None:
                        progress(profile.title, completed, len(tasks))

        fetched_at = iso_now()
        entries = []
        for key, usage in results.items():
            profile = self.registry.find_any(key)
            if profile is not None:
                entries.append({"profileID": profile.id, "usage": usage, "fetchedAt": fetched_at})
        with self._mutation_lock:
            self.store.merge_usage_cache(entries)
            self.usage_entries = self.store.usage_cache_map()
            self.usage_errors = errors
            for profile in profiles:
                key = profile.id.casefold()
                if key in results:
                    self._notify_if_low_usage(
                        profile,
                        active_key,
                        previous_usage.get(key),
                        results[key],
                    )
                    if self.settings.auto_reset_enabled:
                        self._observe_reset_expiry(profile, results[key], None)
                elif self.settings.auto_reset_enabled:
                    self._observe_reset_expiry(profile, None, errors.get(key))

        if cancel_event is not None and cancel_event.is_set():
            return errors
        if refresh_subscriptions:
            self.refresh_subscriptions(
                profile_ids=profile_ids,
                max_workers=max_workers,
                cancel_event=cancel_event,
            )
        return errors

    def refresh_subscriptions(
        self,
        profile_ids: Iterable[str] | None = None,
        *,
        max_workers: int = 4,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, str]:
        with self._mutation_lock:
            self.registry, _ = self.switcher.snapshot()
            self.settings = self.store.load_settings()
            wanted = None if profile_ids is None else {value.casefold() for value in profile_ids}
            profiles = [
                profile
                for profile in self.registry.accounts
                if wanted is None or profile.id.casefold() in wanted
            ]
            active_key = (
                self.registry.active_account_id.casefold()
                if self.registry.active_account_id
                else None
            )

        errors: dict[str, str] = {}
        outcomes: list[tuple[Profile, dict[str, Any] | None, str | None, str]] = []

        def fetch(profile: Profile) -> tuple[Profile, dict[str, Any] | None, str | None, str]:
            key = profile.id.casefold()
            is_active = active_key == key
            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise SubscriptionError("Refresh cancelled.")
                if is_active:
                    auth_bytes = self.store.read_active_auth()
                else:
                    auth_bytes = self.store.read_profile_auth(profile.id)
                if auth_bytes is None:
                    raise SubscriptionError("No saved login is available for this account.")
                parsed = parse_credential_bytes(auth_bytes)
                identity = parsed.local_identity
                if identity is None or not identity.matches(profile):
                    raise SubscriptionError("The saved login does not match this account.")
                try:
                    value = read_subscription(parsed, profile)
                except SubscriptionError as error:
                    if "renewed login" not in str(error) or is_active:
                        raise
                    value = self._renew_and_fetch(profile, key)
                return profile, value.to_json(), None, "loaded"
            except SubscriptionError as error:
                return profile, None, compact_error(error), "unavailable"
            except (CredentialError, StoreError, CodexUnavailableError) as error:
                return profile, None, compact_error(error), "unavailable"
            except Exception:
                return profile, None, "Subscription information could not be refreshed.", "unavailable"

        if profiles and (cancel_event is None or not cancel_event.is_set()):
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {executor.submit(fetch, profile): profile for profile in profiles}
                for future in concurrent.futures.as_completed(futures):
                    try:
                        outcomes.append(future.result())
                    except Exception:
                        profile = futures[future]
                        outcomes.append(
                            (profile, None, "Subscription information could not be refreshed.", "unavailable")
                        )

        updates: list[tuple[Profile, dict[str, Any]]] = []
        with self._mutation_lock:
            self.registry = self.store.load_registry()
            for profile, value, error, status in outcomes:
                key = profile.id.casefold()
                previous_state = self.subscription_states.get(key) or {}
                if value is not None:
                    self.subscription_states[key] = {"status": "loaded", "value": value, "error": None}
                    updates.append((profile, value))
                else:
                    errors[key] = error or "Subscription information could not be refreshed."
                    previous_value = previous_state.get("value")
                    if isinstance(previous_value, dict):
                        self.subscription_states[key] = {
                            "status": "stale",
                            "value": previous_value,
                            "error": errors[key],
                        }
                    else:
                        self.subscription_states[key] = {
                            "status": "unavailable",
                            "value": None,
                            "error": errors[key],
                        }
            try:
                self.store.merge_subscription_cache(updates)
            except StoreError as error:
                self.last_error = str(error)
            self.subscription_entries = self.store.subscription_cache_map()
        return errors

    def _renew_and_fetch(self, profile: Profile, key: str) -> LiveSubscription:
        last_attempt = self._subscription_auth_attempts.get(key)
        if last_attempt is not None and now_utc() - last_attempt < SUBSCRIPTION_RENEWAL_BACKOFF:
            raise SubscriptionError("The subscription service requires a renewed login.")
        self._subscription_auth_attempts[key] = now_utc()
        active = self.store.read_active_auth()
        if active is not None:
            try:
                active_identity = parse_credential_bytes(active).local_identity
            except CredentialError:
                active_identity = None
            if active_identity is not None and active_identity.matches(profile):
                raise SubscriptionError("The subscription service requires a renewed login.")
        try:
            parsed = refresh_credential_for(self.store.profile_home(profile.id))
        except (CodexUnavailableError, CredentialError) as error:
            raise SubscriptionError("The subscription service requires a renewed login.") from error
        identity = parsed.local_identity
        if identity is None or not identity.matches(profile):
            raise SubscriptionError("The saved login does not match this account.")
        try:
            value = read_subscription(parsed, profile)
        except SubscriptionError:
            raise
        self._subscription_auth_attempts.pop(key, None)
        return value

    # Subscription presentation ---------------------------------------

    def subscription_snapshot(self, profile: Profile) -> dict[str, str] | None:
        def snapshot_of(path) -> dict[str, str] | None:
            try:
                data = path.read_bytes()
            except OSError:
                return None
            try:
                parsed = parse_credential_bytes(data)
            except CredentialError:
                return None
            snapshot = parsed.subscription_snapshot(profile.account_id, profile.email)
            return snapshot.to_json() if snapshot else None

        saved = snapshot_of(self.store.profile_auth_path(profile.id))
        if self.registry.active_account_id and (
            self.registry.active_account_id.casefold() == profile.id.casefold()
        ):
            current = snapshot_of(self.store.active_auth_path)
            if current is None:
                return saved
            if saved is None:
                return current
            saved_time = parse_datetime(saved.get("lastChecked"))
            current_time = parse_datetime(current.get("lastChecked"))
            if saved_time is not None and current_time is not None and saved_time > current_time:
                return saved
            return current
        return saved

    def presentation(self, row: AccountRow) -> dict[str, Any]:
        language = self.settings.resolved_language()
        state = self.subscription_states.get(row.profile.id.casefold()) or {}
        status = state.get("status", "idle")
        error = state.get("error")
        live = row.live_subscription
        snapshot = row.subscription_snapshot
        needs_update = status in ("cached", "stale", "unavailable") or (
            live is not None
            and live.fetched_at
            and parse_datetime(live.fetched_at) is not None
            and (now_utc() - parse_datetime(live.fetched_at)).total_seconds() >= 600
        )
        primary: str
        if live is not None:
            if live.plan_type.casefold() == "free":
                primary = L10n.string("subscription_live_free", language)
            elif not live.is_active:
                primary = L10n.string("subscription_live_inactive", language)
            elif live.active_until:
                primary = L10n.format(
                    "subscription_live_until", language, format_day(live.active_until)
                )
            else:
                primary = L10n.string("subscription_live_active", language)
            if needs_update:
                primary += " · " + L10n.string("subscription_live_needs_update", language)
        else:
            primary = L10n.string("subscription_live_pending", language)
        details: list[str] = [L10n.string("subscription_live_source", language)]
        if live is not None:
            details.append(
                L10n.format(
                    "subscription_live_last_success" if needs_update else "subscription_live_updated",
                    language,
                    format_timestamp(live.fetched_at),
                )
            )
            details.append(L10n.format("subscription_live_plan", language, live.plan_type))
            details.append(
                L10n.string(
                    "subscription_live_status_active" if live.is_active else "subscription_live_status_inactive",
                    language,
                )
            )
            if live.active_until:
                details.append(
                    L10n.format("subscription_live_until", language, format_day(live.active_until))
                )
            details.append(
                L10n.string(
                    {
                        True: "subscription_live_renew_on",
                        False: "subscription_live_renew_off",
                        None: "subscription_live_renew_unknown",
                    }[live.will_renew],
                    language,
                )
            )
            details.append(
                L10n.string(
                    {
                        True: "subscription_live_delinquent_yes",
                        False: "subscription_live_delinquent_no",
                        None: "subscription_live_delinquent_unknown",
                    }[live.is_delinquent],
                    language,
                )
            )
            if status == "cached":
                details.append(L10n.string("subscription_refresh_pending", language))
            elif needs_update:
                details.append(L10n.string("subscription_live_stale_hint", language))
        else:
            details.append(L10n.string("subscription_live_never_succeeded", language))
            details.append(L10n.string("subscription_live_renew_unknown", language))
            details.append(L10n.string("subscription_live_delinquent_unknown", language))
        if error:
            details.append(L10n.format("subscription_live_refresh_failed", language, error))
        if snapshot:
            details.append(
                L10n.format(
                    "subscription_live_history",
                    language,
                    format_day(snapshot.get("activeUntil")),
                    format_timestamp(snapshot.get("lastChecked")),
                )
            )
        return {"primary": primary, "details": "\n".join(details), "needs_update": needs_update}

    # Low usage and auto reset ----------------------------------------

    def _notify_if_low_usage(
        self,
        profile: Profile,
        active_key: str | None,
        previous: dict[str, Any] | None,
        current: dict[str, Any],
    ) -> None:
        if active_key is None or profile.id.casefold() != active_key:
            return
        threshold = self.settings.low_usage_threshold
        if threshold is None:
            return
        before = self.settings.quota_reading(previous)
        after = self.settings.quota_reading(current)
        if before is None or after is None:
            return
        if before[0] != after[0] or not (before[1] > threshold >= after[1]):
            return
        language = self.settings.resolved_language()
        window = L10n.string("five_hour" if after[0] == "fiveHour" else "weekly", language)
        self.last_error = None
        if self.on_low_usage is not None:
            self.on_low_usage(
                L10n.string("low_usage_title", language),
                L10n.format(
                    "low_usage_message", language, profile.title, f"{after[1]}%", window
                ),
            )

    def _begin_auto_reset(self, event: str) -> None:
        history = self.store.load_reset_log()
        self.store.append_reset_log([base_event(event)])
        self._auto_reset = AutoReset(history)
        self._auto_reset_generation = self._auto_reset.generation

    def next_reset_check(self):
        if not self.settings.auto_reset_enabled or self._auto_reset is None:
            return None
        return self._auto_reset.next_checkpoint(
            {profile.id for profile in self.registry.accounts}
        )

    def _observe_reset_expiry(
        self, profile: Profile, usage: dict[str, Any] | None, error: str | None
    ) -> None:
        if not self.settings.auto_reset_enabled:
            return
        if self._auto_reset is None:
            self._auto_reset = AutoReset(self.store.load_reset_log())
            self._auto_reset_generation = self._auto_reset.generation
        tracker = self._auto_reset
        events = tracker.observe(profile, usage, error)
        self.store.append_reset_log(events)
        latest_usage = usage
        for checkpoint in events:
            if checkpoint.get("decision") != "attempt":
                continue
            if not self.settings.auto_reset_enabled or tracker.generation != self._auto_reset_generation:
                return
            credit_id = checkpoint.get("creditID")
            expiry_text = checkpoint.get("expiresAt")
            expiry = parse_datetime(expiry_text)
            if not isinstance(credit_id, str) or expiry is None or expiry <= now_utc():
                continue
            credits = (latest_usage or {}).get("resetCredits") or []
            available = any(
                isinstance(credit, dict)
                and credit.get("id") == credit_id
                and credit.get("status") == "available"
                for credit in credits
            )
            if not available:
                continue
            idempotency_key = str(uuid.uuid4())
            attempt = {
                "mode": "live",
                "resetAttempted": True,
                "timestamp": iso_now(),
                "event": "reset_attempt",
                "profileID": profile.id,
                "account": profile.display_name,
                "usage": latest_usage,
                "creditID": credit_id,
                "expiresAt": expiry_text,
                "checkpointMinutes": checkpoint.get("checkpointMinutes"),
                "scheduledAt": checkpoint.get("scheduledAt"),
                "idempotencyKey": idempotency_key,
            }
            self.store.append_reset_log([attempt])
            tracker.record_attempt(attempt)
            result = {
                "mode": "live",
                "resetAttempted": True,
                "timestamp": iso_now(),
                "event": "reset_result",
                "profileID": profile.id,
                "account": profile.display_name,
                "creditID": credit_id,
                "expiresAt": expiry_text,
                "checkpointMinutes": checkpoint.get("checkpointMinutes"),
                "idempotencyKey": idempotency_key,
            }
            try:
                outcome = consume_reset_credit_for(
                    self.store.profile_home(profile.id), credit_id, idempotency_key
                )
            except Exception as error_value:
                result["timestamp"] = iso_now()
                result["error"] = str(error_value) or "The reset credit could not be used."
                self.store.append_reset_log([result])
                self._auto_reset_problem(
                    f"{profile.display_name} · {credit_id}: {result['error']}"
                )
                continue
            result["timestamp"] = iso_now()
            result["outcome"] = outcome
            self.store.append_reset_log([result])
            tracker.record_attempt(result)
            if outcome == "nothingToReset":
                continue
            readback: dict[str, Any] | None = None
            try:
                refreshed = read_usage_for(self.store.profile_home(profile.id))
                readback = refreshed
                if outcome == "reset":
                    refreshed_credits = refreshed.get("resetCredits")
                    still_available = any(
                        isinstance(credit, dict)
                        and credit.get("id") == credit_id
                        and credit.get("status") == "available"
                        for credit in (refreshed_credits or [])
                    )
                    if still_available:
                        raise UsageUnavailableError(
                            "Reset returned success, but the usage read did not confirm credit consumption."
                        )
                latest_usage = refreshed
                tracker.update_usage(refreshed, profile.id)
                self.store.append_reset_log(
                    [
                        {
                            "mode": "live",
                            "resetAttempted": False,
                            "timestamp": iso_now(),
                            "event": "reset_verified",
                            "profileID": profile.id,
                            "account": profile.display_name,
                            "usage": refreshed,
                            "creditID": credit_id,
                            "expiresAt": expiry_text,
                            "idempotencyKey": idempotency_key,
                            "outcome": outcome,
                        }
                    ]
                )
                with self._mutation_lock:
                    self.store.merge_usage_cache(
                        [{"profileID": profile.id, "usage": refreshed, "fetchedAt": iso_now()}]
                    )
                    self.usage_entries = self.store.usage_cache_map()
            except Exception as error_value:
                self.store.append_reset_log(
                    [
                        {
                            "mode": "live",
                            "resetAttempted": False,
                            "timestamp": iso_now(),
                            "event": "reset_verification_failed",
                            "profileID": profile.id,
                            "account": profile.display_name,
                            "usage": readback,
                            "error": str(error_value) or "The reset could not be verified.",
                            "creditID": credit_id,
                            "expiresAt": expiry_text,
                            "idempotencyKey": idempotency_key,
                            "outcome": outcome,
                        }
                    ]
                )
                self._auto_reset_problem(str(error_value) or "The reset could not be verified.")

    def _auto_reset_problem(self, message: str) -> None:
        self.last_error = message
        if self.on_auto_reset_error is not None:
            self.on_auto_reset_error(message)



def account_row_json(row: AccountRow, presentation: dict[str, Any] | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": row.profile.id,
        "displayName": row.profile.display_name,
        "title": row.profile.title,
        "email": row.profile.email,
        "accountID": row.profile.account_id,
        "createdAt": row.profile.created_at,
        "lastUsedAt": row.profile.last_used_at,
        "note": row.profile.note,
        "active": row.is_active,
        "usage": row.usage,
        "usageFetchedAt": row.usage_fetched_at,
        "usageError": row.usage_error,
        "subscription": row.live_subscription.to_json() if row.live_subscription else None,
        "subscriptionStatus": row.subscription_status,
        "subscriptionError": row.subscription_error,
        "subscriptionSnapshot": row.subscription_snapshot,
    }
    if presentation is not None:
        value["subscriptionPrimary"] = presentation.get("primary")
        value["subscriptionDetails"] = presentation.get("details")
    return value
