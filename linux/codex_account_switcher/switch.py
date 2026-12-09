from __future__ import annotations

from dataclasses import dataclass

from . import CredentialError, StoreError, SwitchError
from .credentials import parse_credential_bytes
from .model import AccountRegistry, Profile, iso_now, new_uuid
from .store import Store


@dataclass(frozen=True)
class SwitchResult:
    profile: Profile


class Switcher:
    def __init__(self, store: Store) -> None:
        self.store = store

    def sync_active_credential(self) -> AccountRegistry:
        with self.store.lock():
            return self._sync_active_locked()

    def _sync_active_locked(self) -> AccountRegistry:
        registry = self.store.load_registry()
        previous = self.store.read_active_auth()
        if previous is None:
            if registry.active_account_id is not None:
                registry.active_account_id = None
                self.store.save_registry(registry)
            return registry
        try:
            identity = parse_credential_bytes(previous).local_identity
        except CredentialError as error:
            raise SwitchError(
                "The active ~/.codex/auth.json could not be read. "
                "It was left untouched; sign in again or repair the file before switching."
            ) from error
        if identity is None:
            raise SwitchError(
                "The active ~/.codex/auth.json has no recognizable account. "
                "It was left untouched to avoid losing the current login."
            )

        matching = registry.find_identity(identity)
        if matching is None:
            profile = Profile(
                id=new_uuid(),
                display_name=identity.suggested_display_name,
                email=identity.email,
                account_id=identity.account_id,
                created_at=iso_now(),
                last_used_at=iso_now(),
            )
            self.store.write_profile_auth(profile.id, previous)
            registry.accounts.append(profile)
            registry.active_account_id = profile.id
            self.store.save_registry(registry)
            return registry

        changed = False
        try:
            saved = self.store.read_profile_auth(matching.id)
        except StoreError:
            saved = None
        if saved != previous:
            self.store.write_profile_auth(matching.id, previous)
        if registry.active_account_id is None or (
            registry.active_account_id.casefold() != matching.id.casefold()
        ):
            registry.active_account_id = matching.id
            changed = True
        if changed:
            self.store.save_registry(registry)
        return registry

    def register_current(self, display_name: str | None = None) -> Profile:
        with self.store.lock():
            registry = self._sync_active_locked()
            if registry.active_account_id is None:
                raise SwitchError(
                    "No active Codex login was found. Sign in with the Codex CLI first."
                )
            profile = registry.find(registry.active_account_id)
            if profile is None:
                raise SwitchError("The active account is missing from the saved account list.")
            if display_name:
                cleaned = display_name.strip()
                if cleaned and cleaned != profile.display_name:
                    profile.display_name = cleaned
                    self.store.save_registry(registry)
            return profile

    def switch_to(self, profile_id: str) -> SwitchResult:
        with self.store.lock():
            registry = self._sync_active_locked()
            target = registry.find(profile_id)
            if target is None:
                raise SwitchError("The saved account was not found.")
            if registry.active_account_id and registry.active_account_id.casefold() == target.id.casefold():
                # Already active, but keep the stored snapshot current.
                return SwitchResult(profile=target)

            target_bytes = self.store.read_profile_auth(target.id)
            try:
                target_identity = parse_credential_bytes(target_bytes).local_identity
            except CredentialError as error:
                raise SwitchError(
                    f"The saved login for {target.title} could not be read."
                ) from error
            if target_identity is None or not target_identity.matches(target):
                raise SwitchError(
                    f"The saved login for {target.title} does not match its saved identity. "
                    "Remove the account or sign in again."
                )

            previous = self.store.read_active_auth()
            try:
                self.store.write_active_auth(target_bytes)
                installed = self.store.read_active_auth()
                if installed is None:
                    raise SwitchError("The new login was not installed correctly.")
                installed_identity = parse_credential_bytes(installed).local_identity
                if installed_identity is None or not installed_identity.matches(target):
                    raise SwitchError(
                        "The installed login did not verify as the selected account."
                    )
                reloaded = self.store.load_registry()
                updated = reloaded.find(target.id)
                if updated is None:
                    raise SwitchError("The saved account disappeared during the switch.")
                updated.last_used_at = iso_now()
                reloaded.active_account_id = updated.id
                self.store.save_registry(reloaded)
                return SwitchResult(profile=updated)
            except Exception as error:
                restore_error: Exception | None = None
                try:
                    self.store.restore_active_auth(previous)
                except Exception as caught:  # pragma: no cover - hard to force
                    restore_error = caught
                message = str(error) or "The account switch failed."
                if restore_error is not None:
                    message += f" Restoring the previous login also failed: {restore_error}"
                raise SwitchError(message) from error

    def remove(self, profile_id: str) -> AccountRegistry:
        with self.store.lock():
            self._sync_active_locked()
            return self.store.remove_profile(profile_id)

    def set_note(self, profile_id: str, note: str) -> AccountRegistry:
        with self.store.lock():
            return self.store.set_note(profile_id, note)

    def move(self, profile_id: str, target_id: str) -> AccountRegistry:
        with self.store.lock():
            return self.store.move_profile(profile_id, target_id)

    def snapshot(self) -> tuple[AccountRegistry, bytes | None]:
        with self.store.lock():
            registry = self._sync_active_locked()
            return registry, self.store.read_active_auth()
