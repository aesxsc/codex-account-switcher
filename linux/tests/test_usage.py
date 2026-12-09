from __future__ import annotations

import json
import unittest
from datetime import timedelta

from helpers import iso

from codex_account_switcher import UsageUnavailableError
from codex_account_switcher.codex_rpc import normalize_usage


def sample_result() -> dict:
    return {
        "rateLimitsByLimitId": {
            "codex": {
                "primary": {
                    "usedPercent": 12,
                    "windowDurationMins": 300,
                    "resetsAt": 1796832434,
                },
                "secondary": {
                    "usedPercent": 47.5,
                    "windowDurationMins": 10080,
                    "resetsAt": 1796907540,
                },
            }
        },
        "rateLimitResetCredits": {
            "availableCount": 2,
            "credits": [
                {
                    "id": "RateLimitResetCredit_a",
                    "status": "available",
                    "resetType": "codexRateLimits",
                    "expiresAt": 1797107320,
                },
                {
                    "id": "RateLimitResetCredit_b",
                    "status": "available",
                    "resetType": "codexRateLimits",
                    "expiresAt": None,
                },
            ],
        },
    }


class UsageNormalizationTests(unittest.TestCase):
    def test_normalizes_weekly_five_hour_and_credits(self):
        usage = normalize_usage(sample_result())
        self.assertEqual(usage["remainingPercent"], 53)  # 100 - 47.5 rounded half up
        self.assertEqual(usage["fiveHourRemainingPercent"], 88)
        self.assertEqual(usage["resetCreditsRemaining"], 2)
        self.assertEqual(len(usage["resetCredits"]), 2)
        self.assertEqual(usage["resetCredits"][0]["id"], "RateLimitResetCredit_a")
        self.assertEqual(usage["resetCredits"][1]["expiresAt"], None)

    def test_accepts_iso_timestamps(self):
        result = sample_result()
        bucket = result["rateLimitsByLimitId"]["codex"]
        bucket["primary"]["resetsAt"] = "2030-01-02T03:04:05Z"
        bucket["secondary"]["resetsAt"] = "2030-01-09T03:04:05Z"
        usage = normalize_usage(result)
        self.assertEqual(usage["fiveHourResetsAt"], "2030-01-02T03:04:05Z")
        self.assertEqual(usage["resetsAt"], "2030-01-09T03:04:05Z")

    def test_falls_back_to_legacy_rate_limits_shape(self):
        result = sample_result()
        result["rateLimits"] = result.pop("rateLimitsByLimitId")["codex"]
        usage = normalize_usage(result)
        self.assertEqual(usage["remainingPercent"], 53)

    def test_missing_weekly_window_is_rejected(self):
        result = sample_result()
        result["rateLimitsByLimitId"]["codex"]["secondary"]["windowDurationMins"] = 60
        with self.assertRaises(UsageUnavailableError):
            normalize_usage(result)

    def test_negative_available_count_is_ignored(self):
        result = sample_result()
        result["rateLimitResetCredits"]["availableCount"] = -1
        usage = normalize_usage(result)
        self.assertNotIn("resetCreditsRemaining", usage)

    def test_malformed_credit_is_rejected(self):
        result = sample_result()
        result["rateLimitResetCredits"]["credits"] = [{"id": "x"}]
        with self.assertRaises(UsageUnavailableError):
            normalize_usage(result)


if __name__ == "__main__":
    unittest.main()
