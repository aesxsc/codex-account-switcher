from __future__ import annotations

import unittest

from helpers import TempDir, make_auth, make_profile, make_store, mode, seed_store

from codex_account_switcher import StoreError, SwitchError
from codex_account_switcher.credentials import require_identity
from codex_account_switcher.switch import Switcher


class SwitchTests(unittest.TestCase):
    def test_switch_saves_refreshed_live_credential_and_verifies(self):
        with TempDir() as root:
            store = make_store(root)
            first = make_profile("acct-1", "a@example.com")
            second = make_profile("acct-2", "b@example.com")
            seed_store(store, [first, second])
            refreshed = make_auth("acct-1", "a@example.com", access_token="newer-access")
            store.write_active_auth(refreshed)
            switcher = Switcher(store)
            result = switcher.switch_to(second.id)
            self.assertEqual(result.profile.id, second.id)
            self.assertEqual(store.read_active_auth(), store.read_profile_auth(second.id))
            self.assertEqual(store.read_profile_auth(first.id), refreshed)
            registry = store.load_registry()
            self.assertEqual(registry.active_account_id, second.id)
            self.assertIsNotNone(registry.find(second.id).last_used_at)
            self.assertEqual(mode(store.active_auth_path), 0o600)

            back = switcher.switch_to(first.id)
            self.assertEqual(back.profile.id, first.id)
            self.assertEqual(store.read_active_auth(), refreshed)

    def test_target_identity_mismatch_leaves_live_credential_untouched(self):
        with TempDir() as root:
            store = make_store(root)
            first = make_profile("acct-1", "a@example.com")
            second = make_profile("acct-2", "b@example.com")
            seed_store(store, [first, second])
            before = store.read_active_auth()
            store.write_profile_auth(second.id, make_auth("wrong-account", "b@example.com"))
            with self.assertRaises(SwitchError):
                Switcher(store).switch_to(second.id)
            self.assertEqual(store.read_active_auth(), before)
            self.assertEqual(store.load_registry().active_account_id, first.id)

    def test_unregistered_live_login_is_adopted_before_switching(self):
        with TempDir() as root:
            store = make_store(root)
            saved = make_profile("acct-saved", "saved@example.com")
            seed_store(store, [saved])
            unregistered = make_auth("acct-live", "live@example.com")
            store.write_active_auth(unregistered)
            switcher = Switcher(store)
            switcher.switch_to(saved.id)
            registry = store.load_registry()
            adopted = registry.find_identity(require_identity(unregistered))
            self.assertIsNotNone(adopted)
            self.assertEqual(store.read_profile_auth(adopted.id), unregistered)
            self.assertEqual(registry.active_account_id, saved.id)

    def test_active_registry_syncs_to_live_login(self):
        with TempDir() as root:
            store = make_store(root)
            first = make_profile("acct-1", "a@example.com")
            second = make_profile("acct-2", "b@example.com")
            seed_store(store, [first, second], active_index=0)
            store.write_active_auth(make_auth("acct-2", "b@example.com", access_token="second-live"))
            Switcher(store).sync_active_credential()
            registry = store.load_registry()
            self.assertEqual(registry.active_account_id, second.id)
            self.assertEqual(store.read_profile_auth(second.id), store.read_active_auth())

    def test_register_current_deduplicates(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("acct", "a@example.com")
            seed_store(store, [profile])
            refreshed = make_auth("acct", "a@example.com", access_token="refreshed")
            store.write_active_auth(refreshed)
            result = Switcher(store).register_current()
            self.assertEqual(result.id, profile.id)
            self.assertEqual(len(store.load_registry().accounts), 1)
            self.assertEqual(store.read_profile_auth(profile.id), refreshed)

    def test_remove_active_is_rejected(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("acct", "a@example.com")
            seed_store(store, [profile])
            with self.assertRaises(StoreError):
                Switcher(store).remove(profile.id)


if __name__ == "__main__":
    unittest.main()
