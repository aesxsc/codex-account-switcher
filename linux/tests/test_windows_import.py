from __future__ import annotations

import json
import unittest
from datetime import timedelta

from helpers import (
    TempDir,
    iso,
    make_auth,
    make_profile,
    make_store,
    mode,
    seed_store,
    subscription_entry,
    usage_entry,
    write_windows_store,
)

from codex_account_switcher.credentials import require_identity
from codex_account_switcher.service import AccountService
from codex_account_switcher.windows_import import find_windows_store, import_windows_store


class WindowsImportTests(unittest.TestCase):
    def test_import_preserves_ids_auth_caches_and_current_login(self):
        with TempDir() as root:
            source_root = root / "windows"
            first = make_profile(
                "acct-1",
                "first@example.com",
                display_name="First Account",
                note="work",
            )
            second = make_profile("acct-2", "second@example.com")
            source = write_windows_store(
                source_root,
                [first, second],
                usage=[usage_entry(first), usage_entry(second)],
                subscriptions=[subscription_entry(first), subscription_entry(second)],
            )
            self.assertEqual(find_windows_store(source), source.resolve())
            self.assertEqual(find_windows_store(source_root), source.resolve())

            store = make_store(root / "linux")
            current = make_profile("acct-live", "live@example.com")
            seed_store(store, [current])
            current_auth = store.read_active_auth()

            report = import_windows_store(store, source)
            self.assertEqual(report.imported, 2)
            self.assertEqual(report.updated, 0)
            self.assertEqual(report.skipped, 0)
            registry = store.load_registry()
            self.assertEqual(len(registry.accounts), 3)
            self.assertEqual(registry.active_account_id, current.id)
            self.assertEqual(store.read_active_auth(), current_auth)
            imported_first = registry.find(first.id)
            self.assertIsNotNone(imported_first)
            self.assertEqual(imported_first.display_name, "First Account")
            self.assertEqual(imported_first.note, "work")
            self.assertEqual(
                require_identity(store.read_profile_auth(first.id)).account_id, "acct-1"
            )
            self.assertNotEqual(store.read_profile_auth(first.id), current_auth)
            self.assertEqual(mode(store.profile_auth_path(first.id)), 0o600)

            usage = store.usage_cache_map()
            self.assertIn(first.id.casefold(), usage)
            self.assertEqual(usage[first.id.casefold()]["usage"]["remainingPercent"], 71)
            subscriptions = store.subscription_cache_map()
            self.assertIn(second.id.casefold(), subscriptions)
            self.assertEqual(subscriptions[second.id.casefold()]["accountID"], "acct-2")

            second_report = import_windows_store(store, source)
            self.assertEqual(second_report.imported, 0)
            self.assertEqual(second_report.updated, 2)
            self.assertEqual(len(store.load_registry().accounts), 3)
            self.assertEqual(store.read_active_auth(), current_auth)

    def test_import_skips_mismatched_or_missing_credentials(self):
        with TempDir() as root:
            source = write_windows_store(root / "windows", [])
            profile = make_profile("acct-1", "a@example.com")
            second = make_profile("acct-2", "b@example.com")
            missing = make_profile("acct-missing", "missing@example.com")
            (source / "accounts.json").write_text(
                json.dumps(
                    {
                        "accounts": [profile.to_json(), second.to_json(), missing.to_json()],
                        "activeAccountID": profile.id,
                    }
                )
            )
            (source / "accounts" / profile.id).mkdir(parents=True)
            (source / "accounts" / profile.id / "auth.json").write_bytes(
                make_auth("acct-other", "a@example.com")
            )
            (source / "accounts" / second.id).mkdir(parents=True)
            (source / "accounts" / second.id / "auth.json").write_bytes(
                make_auth("acct-2", "b@example.com")
            )
            # The third profile has no saved login folder, so it is skipped.
            store = make_store(root / "linux")
            report = import_windows_store(store, source)
            self.assertEqual(report.imported, 1)
            self.assertEqual(report.skipped, 2)
            self.assertTrue(any("different account" in warning for warning in report.warnings))
            self.assertIsNone(store.load_registry().find(profile.id))

    def test_import_into_service_keeps_rows_and_active(self):
        with TempDir() as root:
            first = make_profile("acct-1", "first@example.com")
            second = make_profile("acct-2", "second@example.com")
            source = write_windows_store(root / "windows", [first, second])
            store = make_store(root / "linux")
            current = make_profile("acct-live", "live@example.com")
            seed_store(store, [current])
            service = AccountService(store)
            service.load()
            report = service.import_windows(source)
            self.assertEqual(report.imported, 2)
            rows = service.rows()
            self.assertEqual(len(rows), 3)
            self.assertEqual(service.registry.active_account_id, current.id)
            self.assertEqual(sum(1 for row in rows if row.is_active), 1)


if __name__ == "__main__":
    unittest.main()
