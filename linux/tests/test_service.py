from __future__ import annotations

import json
import os
import unittest
from datetime import timedelta
from unittest import mock

from helpers import TempDir, fake_codex_script, iso, make_auth, make_profile, make_store, seed_store

from codex_account_switcher.credentials import parse_credential_bytes
from codex_account_switcher.model import AppSettings, format_datetime, now_utc
from codex_account_switcher.service import AccountService


def fake_payload(account_id: str = "a", *, credit_minutes: int | None = None) -> dict:
    payload = {
        "rateLimitsByLimitId": {
            "codex": {
                "primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1796832434},
                "secondary": {"usedPercent": 40, "windowDurationMins": 10080, "resetsAt": 1796907540},
            }
        },
        "rateLimitResetCredits": {"availableCount": 0, "credits": []},
        "accountId": account_id,
    }
    if credit_minutes is not None:
        expires = int((now_utc() + timedelta(minutes=credit_minutes)).timestamp())
        payload["rateLimitResetCredits"] = {
            "availableCount": 1,
            "credits": [
                {
                    "id": "RateLimitResetCredit_test",
                    "status": "available",
                    "resetType": "codexRateLimits",
                    "expiresAt": expires,
                }
            ],
        }
    return payload


class ServiceRefreshTests(unittest.TestCase):
    def test_usage_refresh_caches_results_and_reports_errors(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("a", "a@example.com")
            seed_store(store, [profile])
            script = fake_codex_script(root, usage=fake_payload())
            service = AccountService(store)
            service.load()
            with mock.patch.dict(os.environ, {"CODEX_CLI_PATH": str(script)}):
                errors = service.refresh_usage(refresh_subscriptions=False)
            self.assertEqual(errors, {})
            entry = service.usage_entries[profile.id.casefold()]
            self.assertEqual(entry["usage"]["remainingPercent"], 60)
            self.assertEqual(entry["usage"]["fiveHourRemainingPercent"], 75)
            self.assertEqual(service.rows()[0].usage["remainingPercent"], 60)

    def test_usage_error_is_preserved_without_dropping_cached_data(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("a", "a@example.com")
            seed_store(store, [profile])
            store.merge_usage_cache(
                [
                    {
                        "profileID": profile.id,
                        "usage": {"remainingPercent": 55, "resetsAt": iso(timedelta(days=1))},
                        "fetchedAt": iso(),
                    }
                ]
            )
            script = root / "fake-codex-bin" / "codex"
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_text("#!/bin/sh\nexit 1\n")
            script.chmod(0o755)
            service = AccountService(store)
            service.load()
            with mock.patch.dict(os.environ, {"CODEX_CLI_PATH": str(script)}):
                errors = service.refresh_usage(refresh_subscriptions=False)
            self.assertIn(profile.id.casefold(), errors)
            row = service.rows()[0]
            self.assertEqual(row.usage["remainingPercent"], 55)
            self.assertIsNotNone(row.usage_error)

    def test_auto_reset_consumes_expiring_credit_and_verifies(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("a", "a@example.com")
            seed_store(store, [profile])
            service = AccountService(store)
            service.load()
            service.set_auto_reset_enabled(True)
            script = fake_codex_script(root, usage=fake_payload(credit_minutes=8))
            service.registry = store.load_registry()
            with mock.patch.dict(os.environ, {"CODEX_CLI_PATH": str(script)}):
                errors = service.refresh_usage(refresh_subscriptions=False)
            self.assertEqual(errors, {})
            events = [entry.get("event") for entry in store.load_reset_log()]
            self.assertIn("reset_attempt", events)
            self.assertIn("reset_result", events)
            self.assertIn("reset_verified", events)
            self.assertNotIn("reset_verification_failed", events)
            self.assertTrue((root / "fake-codex-state.json").exists())
            self.assertIsNone(service.next_reset_check())

    def test_browser_login_saves_a_new_profile(self):
        with TempDir() as root:
            store = make_store(root)
            service = AccountService(store)
            service.load()
            script = fake_codex_script(root)
            login_auth = root / "login-auth.json"
            login_auth.write_bytes(make_auth("login-acct", "login@example.com"))
            opened = []
            with mock.patch.dict(
                os.environ,
                {
                    "CODEX_CLI_PATH": str(script),
                    "CAS_FAKE_ACCOUNT_ID": "login-acct",
                    "CAS_FAKE_EMAIL": "login@example.com",
                    "CAS_FAKE_LOGIN_AUTH": str(login_auth),
                },
            ):
                profile = service.login_new_account(
                    lambda url: opened.append(url) or True
                )
            self.assertEqual(opened, ["https://example.com/login"])
            self.assertEqual(profile.account_id, "login-acct")
            self.assertEqual(profile.email, "login@example.com")
            self.assertEqual(store.load_registry().find(profile.id).account_id, "login-acct")
            self.assertEqual(
                parse_credential_bytes(store.read_profile_auth(profile.id)).local_identity.account_id,
                "login-acct",
            )

    def test_low_usage_callback_fires_for_active_account(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("a", "a@example.com")
            seed_store(store, [profile])
            service = AccountService(store)
            service.load()
            service.update_settings(low_usage_threshold=50, status_bar_usage_window="weekly")
            notifications = []
            service.on_low_usage = lambda title, message: notifications.append((title, message))
            service._notify_if_low_usage(
                profile,
                profile.id.casefold(),
                {"remainingPercent": 60, "resetsAt": iso(timedelta(days=2))},
                {"remainingPercent": 45, "resetsAt": iso(timedelta(days=2))},
            )
            self.assertEqual(len(notifications), 1)
            self.assertIn("45%", notifications[0][1])
            service._notify_if_low_usage(
                profile,
                profile.id.casefold(),
                {"remainingPercent": 40, "resetsAt": iso(timedelta(days=2))},
                {"remainingPercent": 35, "resetsAt": iso(timedelta(days=2))},
            )
            self.assertEqual(len(notifications), 1)

    def test_refresh_credential_updates_identity(self):
        from codex_account_switcher.codex_rpc import refresh_credential_for

        with TempDir() as root:
            profile = make_profile("a", "a@example.com")
            home = root / "profile"
            home.mkdir()
            (home / "auth.json").write_bytes(make_auth("a", "a@example.com"))
            script = fake_codex_script(root)
            with mock.patch.dict(os.environ, {"CODEX_CLI_PATH": str(script)}):
                parsed = refresh_credential_for(home)
            self.assertEqual(parsed.local_identity.account_id, "a")


class ServicePresentationTests(unittest.TestCase):
    def test_subscription_presentation_uses_live_and_history(self):
        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("a", "a@example.com")
            seed_store(store, [profile])
            service = AccountService(store)
            service.load()
            service.subscription_states[profile.id.casefold()] = {
                "status": "loaded",
                "value": {
                    "activeUntil": iso(timedelta(days=30)),
                    "planType": "plus",
                    "isActive": True,
                    "willRenew": True,
                    "isDelinquent": False,
                    "fetchedAt": iso(),
                },
                "error": None,
            }
            row = service.rows()[0]
            presentation = service.presentation(row)
            self.assertIn("Valid until", presentation["primary"])
            self.assertIn("Plan: plus", presentation["details"])

    def test_language_and_threshold_validation(self):
        with TempDir() as root:
            store = make_store(root)
            service = AccountService(store)
            service.load()
            service.set_language("italian")
            self.assertEqual(service.settings.language, "italian")
            service.set_low_usage_threshold(15)
            self.assertEqual(service.settings.low_usage_threshold, 15)
            with self.assertRaises(Exception):
                service.set_low_usage_threshold(100)


if __name__ == "__main__":
    unittest.main()
