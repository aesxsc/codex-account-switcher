from __future__ import annotations

import json
import unittest

from helpers import TempDir, make_auth, make_profile, make_store, mode, seed_store

from codex_account_switcher import StoreError
from codex_account_switcher.model import AccountRegistry, AppSettings
from codex_account_switcher.store import Store


class StoreTests(unittest.TestCase):
    def test_private_permissions_and_registry_roundtrip(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("acct", "a@example.com")
            seed_store(store, [profile])
            self.assertEqual(mode(store.base), 0o700)
            self.assertEqual(mode(store.profiles_path), 0o700)
            self.assertEqual(mode(store.accounts_path), 0o600)
            self.assertEqual(mode(store.profile_auth_path(profile.id)), 0o600)
            self.assertEqual(mode(store.active_auth_path), 0o600)
            registry = store.load_registry()
            self.assertEqual(registry.active_account_id, profile.id)
            self.assertEqual(registry.accounts[0].email, "a@example.com")

    def test_missing_account_id_is_recovered_from_credential(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("acct-recovered", "a@example.com")
            profile.account_id = None
            store.prepare()
            store.write_profile_auth(profile.id, make_auth("acct-recovered", "a@example.com"))
            store.save_registry(AccountRegistry(None, [profile]))
            loaded = store.load_registry()
            self.assertEqual(loaded.accounts[0].account_id, "acct-recovered")

    def test_remove_active_is_rejected_and_cache_is_cleared(self):
        with TempDir() as root:
            store = make_store(root)
            first = make_profile("acct-1", "a@example.com")
            second = make_profile("acct-2", "b@example.com")
            seed_store(store, [first, second])
            with self.assertRaises(StoreError):
                store.remove_profile(first.id)
            store.merge_usage_cache(
                [{"profileID": second.id, "usage": {"remainingPercent": 50}, "fetchedAt": "2030-01-01T00:00:00Z"}]
            )
            store.remove_profile(second.id)
            self.assertIsNone(store.load_registry().find(second.id))
            self.assertEqual(store.load_usage_cache(), [])

    def test_note_is_trimmed_and_cleared(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("acct", "a@example.com")
            seed_store(store, [profile])
            store.set_note(profile.id, "  Work account  ")
            self.assertEqual(store.load_registry().accounts[0].note, "Work account")
            store.set_note(profile.id, "   ")
            self.assertIsNone(store.load_registry().accounts[0].note)

    def test_move_account(self):
        with TempDir() as root:
            store = make_store(root)
            first = make_profile("acct-1", "a@example.com")
            second = make_profile("acct-2", "b@example.com")
            third = make_profile("acct-3", "c@example.com")
            seed_store(store, [first, second, third])
            store.move_profile(third.id, first.id)
            ids = [profile.id for profile in store.load_registry().accounts]
            self.assertEqual(ids, [third.id, first.id, second.id])

    def test_move_first_account_after_last(self):
        with TempDir() as root:
            store = make_store(root)
            first = make_profile("acct-1", "a@example.com")
            second = make_profile("acct-2", "b@example.com")
            third = make_profile("acct-3", "c@example.com")
            seed_store(store, [first, second, third])
            store.move_profile(first.id, third.id)
            ids = [profile.id for profile in store.load_registry().accounts]
            self.assertEqual(ids, [second.id, third.id, first.id])

    def test_settings_roundtrip_and_unknown_fields(self):
        with TempDir() as root:
            store = make_store(root)
            settings = AppSettings(
                language="italian",
                shows_five_hour_usage=True,
                status_bar_usage_window="weekly",
                low_usage_threshold=12,
            )
            store.save_settings(settings)
            loaded = store.load_settings()
            self.assertEqual(loaded.language, "italian")
            self.assertTrue(loaded.shows_five_hour_usage)
            self.assertEqual(loaded.status_bar_usage_window, "weekly")
            self.assertEqual(loaded.low_usage_threshold, 12)
            payload = json.loads(store.settings_path.read_text())
            payload["unknown"] = 1
            store.settings_path.write_text(json.dumps(payload))
            self.assertEqual(store.load_settings().low_usage_threshold, 12)

    def test_corrupt_registry_is_reported(self):
        with TempDir() as root:
            store = make_store(root)
            store.prepare()
            store.accounts_path.write_text("{bad json")
            with self.assertRaises(StoreError):
                store.load_registry()


if __name__ == "__main__":
    unittest.main()
