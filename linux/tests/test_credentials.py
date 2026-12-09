from __future__ import annotations

import base64
import json
import unittest

from helpers import make_auth, make_profile

from codex_account_switcher import CredentialError
from codex_account_switcher.credentials import parse_credential_bytes
from codex_account_switcher.model import SubscriptionSnapshot


class CredentialTests(unittest.TestCase):
    def test_identity_and_subscription_snapshot(self):
        data = make_auth(
            "acct-1",
            "person@example.com",
            active_until="2030-01-02T03:04:05Z",
            last_checked="2029-12-03T04:05:06Z",
        )
        parsed = parse_credential_bytes(data)
        identity = parsed.local_identity
        self.assertIsNotNone(identity)
        self.assertEqual(identity.account_id, "acct-1")
        self.assertEqual(identity.email, "person@example.com")
        snapshot = parsed.subscription_snapshot("acct-1", "person@example.com")
        self.assertEqual(
            snapshot,
            SubscriptionSnapshot(
                active_until="2030-01-02T03:04:05Z",
                last_checked="2029-12-03T04:05:06Z",
            ),
        )
        self.assertIsNone(parsed.subscription_snapshot("acct-2", "person@example.com"))

    def test_selected_account_id_wins(self):
        raw = json.loads(make_auth("token-account", "a@example.com"))
        raw["tokens"]["account_id"] = "selected-account"
        parsed = parse_credential_bytes(json.dumps(raw).encode())
        self.assertEqual(parsed.local_identity.account_id, "selected-account")

    def test_free_plan_has_no_subscription_snapshot(self):
        parsed = parse_credential_bytes(
            make_auth(
                "acct",
                "a@example.com",
                plan="free",
                active_until="2030-01-01T00:00:00Z",
                last_checked="2029-01-01T00:00:00Z",
            )
        )
        self.assertIsNone(parsed.subscription_snapshot("acct", "a@example.com"))

    def test_invalid_tokens_raise_safe_error(self):
        with self.assertRaises(CredentialError):
            parse_credential_bytes(b'{"tokens":{"id_token":"not-a-jwt"}}')
        with self.assertRaises(CredentialError):
            parse_credential_bytes(b"not json")

    def test_repr_does_not_leak_tokens(self):
        data = make_auth("acct", "a@example.com", access_token="secret-access-token")
        parsed = parse_credential_bytes(data)
        self.assertNotIn("secret-access-token", repr(parsed))

    def test_profile_title_matches_upstream_semantics(self):
        profile = make_profile("acct", "a@example.com", display_name="Work")
        self.assertEqual(profile.title, "a@example.com")
        self.assertIsNone(profile.labeled_email)
        self.assertEqual(profile.confirmation_title, "Work")
        profile.note = "  Client  "
        self.assertEqual(profile.title, "Client")
        self.assertEqual(profile.labeled_email, "a@example.com")
        self.assertEqual(profile.confirmation_title, "Client")

    def test_matches_profile_requires_email_agreement(self):
        parsed = parse_credential_bytes(make_auth("acct", "a@example.com"))
        profile = make_profile("acct", "A@Example.com")
        self.assertTrue(parsed.matches_profile(profile))
        self.assertFalse(parsed.matches_profile(make_profile("acct", "other@example.com")))
        self.assertFalse(parsed.matches_profile(make_profile("acct-2", "a@example.com")))


if __name__ == "__main__":
    unittest.main()
