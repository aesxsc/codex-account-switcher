from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from helpers import make_auth, make_profile, iso

from codex_account_switcher import SubscriptionError
from codex_account_switcher.credentials import parse_credential_bytes
from codex_account_switcher import subscription


class _Handler(BaseHTTPRequestHandler):
    status_code = 200
    payload = b"{}"
    location = None

    def do_GET(self) -> None:  # noqa: N802
        if self.location is not None:
            self.send_response(302)
            self.send_header("Location", self.location)
            self.end_headers()
            return
        body = type(self).payload
        self.send_response(type(self).status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/subscriptions"
        self.patch = mock.patch.object(subscription, "ENDPOINT", self.base)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _read(self):
        profile = make_profile("acct", "a@example.com")
        parsed = parse_credential_bytes(make_auth("acct", "a@example.com"))
        return subscription.read_subscription(parsed, profile)

    def test_parses_live_subscription(self):
        _Handler.status_code = 200
        _Handler.location = None
        _Handler.payload = json.dumps(
            {
                "active_until": "2030-01-02T03:04:05Z",
                "plan_type": "plus",
                "is_active": True,
                "will_renew": True,
                "is_delinquent": False,
            }
        ).encode()
        value = self._read()
        self.assertEqual(value.plan_type, "plus")
        self.assertTrue(value.is_active)
        self.assertEqual(value.active_until, "2030-01-02T03:04:05Z")
        self.assertTrue(value.will_renew)

    def test_maps_401_to_renewal_required(self):
        _Handler.status_code = 401
        _Handler.location = None
        _Handler.payload = b"{}"
        with self.assertRaises(SubscriptionError) as caught:
            self._read()
        self.assertIn("renewed login", str(caught.exception))

    def test_rejects_redirects(self):
        _Handler.status_code = 200
        _Handler.location = "https://example.com/"
        with self.assertRaises(SubscriptionError):
            self._read()
        _Handler.location = None

    def test_rejects_incomplete_active_payload(self):
        _Handler.status_code = 200
        _Handler.location = None
        _Handler.payload = json.dumps({"plan_type": "plus", "is_active": True}).encode()
        with self.assertRaises(SubscriptionError):
            self._read()

    def test_credential_must_match_profile(self):
        profile = make_profile("different", "a@example.com")
        parsed = parse_credential_bytes(make_auth("acct", "a@example.com"))
        with self.assertRaises(SubscriptionError):
            subscription.read_subscription(parsed, profile)


if __name__ == "__main__":
    unittest.main()
