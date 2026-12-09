from __future__ import annotations

import unittest
from datetime import timedelta

from helpers import iso, make_profile

from codex_account_switcher.auto_reset import AutoReset
from codex_account_switcher.model import now_utc


def usage_with_credit(expires_in: timedelta, *, status: str = "available", credits: bool = True) -> dict:
    value = {
        "remainingPercent": 50,
        "resetsAt": iso(timedelta(days=3)),
        "resetCreditsRemaining": 1 if status == "available" else 0,
    }
    if credits:
        value["resetCredits"] = [
            {
                "id": "credit-1",
                "status": status,
                "resetType": "codexRateLimits",
                "expiresAt": iso(expires_in),
            }
        ]
    return value


class AutoResetTests(unittest.TestCase):
    def test_ten_minute_checkpoint_becomes_attempt_once(self):
        profile = make_profile("acct", "a@example.com")
        tracker = AutoReset()
        usage = usage_with_credit(timedelta(minutes=8))
        events = tracker.observe(profile, usage, now=now_utc())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["decision"], "attempt")
        self.assertEqual(events[0]["checkpointMinutes"], 10)
        again = tracker.observe(profile, usage, now=now_utc())
        self.assertEqual(again, [])
        next_check = tracker.next_checkpoint({profile.id})
        self.assertIsNotNone(next_check)
        remaining = (next_check - now_utc()).total_seconds()
        self.assertGreater(remaining, 120)
        self.assertLess(remaining, 240)

    def test_future_checkpoint_is_scheduled(self):
        profile = make_profile("acct", "a@example.com")
        tracker = AutoReset()
        usage = usage_with_credit(timedelta(minutes=30))
        events = tracker.observe(profile, usage, now=now_utc())
        self.assertEqual(events, [])
        next_check = tracker.next_checkpoint({profile.id})
        self.assertIsNotNone(next_check)
        remaining = (next_check - now_utc()).total_seconds()
        self.assertGreater(remaining, 18 * 60)
        self.assertLess(remaining, 21 * 60)

    def test_missed_checkpoint_is_recorded_without_attempt(self):
        profile = make_profile("acct", "a@example.com")
        tracker = AutoReset()
        usage = usage_with_credit(timedelta(minutes=3))
        events = tracker.observe(profile, usage, now=now_utc())
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["decision"], "missed")
        self.assertEqual(events[1]["decision"], "attempt")
        next_check = tracker.next_checkpoint({profile.id})
        self.assertIsNotNone(next_check)

    def test_history_deduplicates_and_nothing_to_reset_resumes(self):
        profile = make_profile("acct", "a@example.com")
        usage = usage_with_credit(timedelta(minutes=8))
        first = AutoReset()
        event = first.observe(profile, usage, now=now_utc())[0]
        attempt = dict(event)
        attempt["event"] = "reset_attempt"
        attempt["resetAttempted"] = True
        loaded = AutoReset([event, attempt])
        self.assertEqual(loaded.observe(profile, usage, now=now_utc()), [])
        result = dict(event)
        result["event"] = "reset_result"
        result["outcome"] = "nothingToReset"
        loaded.record_attempt(result)
        self.assertNotIn(
            f"{profile.id.casefold()}/credit-1", loaded.stopped_credits
        )

    def test_unavailable_credit_is_not_attempted(self):
        profile = make_profile("acct", "a@example.com")
        tracker = AutoReset()
        events = tracker.observe(
            profile,
            usage_with_credit(timedelta(minutes=8), status="redeemed"),
            now=now_utc(),
        )
        self.assertEqual(events[0]["decision"], "credit_unavailable")
        self.assertIsNone(tracker.next_checkpoint({profile.id}))

    def test_compaction_keeps_recent_tail(self):
        events = [
            {"mode": "live", "event": "checkpoint", "timestamp": iso(timedelta(days=-30))}
            for _ in range(600)
        ]
        compacted = AutoReset.compacted_history(events)
        self.assertLessEqual(len(compacted), 250)


if __name__ == "__main__":
    unittest.main()
