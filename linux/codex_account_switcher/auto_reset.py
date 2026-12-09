from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, Iterable

from .model import Profile, format_datetime, iso_now, now_utc, parse_datetime

CHECKPOINTS = (10, 5, 1)
MAXIMUM_LOG_ENTRIES = 500
RETAINED_LOG_ENTRIES = 250


def _datetime(value: Any):
    if value is None:
        return None
    if isinstance(value, str):
        return parse_datetime(value)
    return None


class AutoReset:
    """Schedules pre-expiry reads and deduplicates reset consumption across restarts."""

    def __init__(self, history: Iterable[dict[str, Any]] = ()) -> None:
        self.generation = uuid.uuid4().hex
        self.latest_usage: dict[str, dict[str, Any]] = {}
        self.completed: set[str] = set()
        self.stopped_credits: set[str] = set()
        for event in history:
            if not isinstance(event, dict):
                continue
            profile_id = event.get("profileID")
            usage = event.get("usage")
            if isinstance(profile_id, str) and isinstance(usage, dict) and usage.get("resetCredits") is not None:
                self.latest_usage[profile_id.casefold()] = usage
            if event.get("mode", "live") != "live":
                continue
            key = self._checkpoint_key(event)
            if key is not None:
                self.completed.add(key)
            self.record_attempt(event)

    @staticmethod
    def _credit_key(profile_id: str, credit_id: str) -> str:
        return f"{profile_id.casefold()}/{credit_id}"

    @staticmethod
    def _checkpoint_key(event: dict[str, Any]) -> str | None:
        profile_id = event.get("profileID")
        credit_id = event.get("creditID")
        expires_at = _datetime(event.get("expiresAt"))
        minutes = event.get("checkpointMinutes")
        if not isinstance(profile_id, str) or not isinstance(credit_id, str):
            return None
        if expires_at is None or not isinstance(minutes, int):
            return None
        return f"{profile_id.casefold()}/{credit_id}/{int(expires_at.timestamp())}/{minutes}"

    def next_checkpoint(self, account_ids: set[str]) -> Any:
        wanted = {value.casefold() for value in account_ids}
        candidates = []
        for profile_key, usage in self.latest_usage.items():
            if profile_key not in wanted:
                continue
            for credit in usage.get("resetCredits") or []:
                if not isinstance(credit, dict):
                    continue
                if credit.get("status") != "available":
                    continue
                if credit.get("resetType") != "codexRateLimits":
                    continue
                expiry = _datetime(credit.get("expiresAt"))
                credit_id = credit.get("id")
                if expiry is None or not isinstance(credit_id, str):
                    continue
                if self._credit_key(profile_key, credit_id) in self.stopped_credits:
                    continue
                for minutes in CHECKPOINTS:
                    scheduled = expiry - timedelta(minutes=minutes)
                    key = f"{profile_key}/{credit_id}/{int(expiry.timestamp())}/{minutes}"
                    if key not in self.completed:
                        candidates.append(scheduled)
        return min(candidates) if candidates else None

    def observe(
        self,
        profile: Profile,
        usage: dict[str, Any] | None,
        error: str | None = None,
        *,
        now: Any = None,
    ) -> list[dict[str, Any]]:
        current_time = now or now_utc()
        previous_credits = (self.latest_usage.get(profile.id.casefold()) or {}).get("resetCredits") or []
        current_credits = (usage or {}).get("resetCredits") or []
        current_ids = {
            credit.get("id")
            for credit in current_credits
            if isinstance(credit, dict) and isinstance(credit.get("id"), str)
        }
        candidates = list(current_credits) + [
            credit
            for credit in previous_credits
            if isinstance(credit, dict) and credit.get("id") not in current_ids
        ]
        events: list[dict[str, Any]] = []
        for credit in candidates:
            if not isinstance(credit, dict):
                continue
            credit_id = credit.get("id")
            if not isinstance(credit_id, str):
                continue
            if credit.get("resetType") != "codexRateLimits":
                continue
            expiry = _datetime(credit.get("expiresAt"))
            if expiry is None:
                continue
            if self._credit_key(profile.id, credit_id) in self.stopped_credits:
                continue
            for index, minutes in enumerate(CHECKPOINTS):
                scheduled = expiry - timedelta(minutes=minutes)
                event = self._checkpoint(profile, credit, minutes, scheduled, current_time)
                key = self._checkpoint_key(event)
                if key is None or key in self.completed or current_time < scheduled:
                    continue
                next_stage = (
                    expiry - timedelta(minutes=CHECKPOINTS[index + 1])
                    if index + 1 < len(CHECKPOINTS)
                    else expiry
                )
                event["account"] = profile.display_name
                event["usage"] = usage
                event["error"] = error
                if current_time >= next_stage:
                    event["decision"] = "missed"
                elif usage is None:
                    event["decision"] = "read_failed"
                elif usage.get("resetCredits") is None:
                    event["decision"] = "details_unavailable"
                elif credit_id not in current_ids or credit.get("status") != "available":
                    event["decision"] = "credit_unavailable"
                else:
                    event["decision"] = "attempt"
                events.append(event)
                self.completed.add(key)
        if usage is not None:
            self.update_usage(usage, profile.id)
        return events

    def _checkpoint(
        self,
        profile: Profile,
        credit: dict[str, Any],
        minutes: int,
        scheduled: Any,
        now: Any,
    ) -> dict[str, Any]:
        return {
            "mode": "live",
            "resetAttempted": False,
            "timestamp": format_datetime(now),
            "event": "checkpoint",
            "profileID": profile.id,
            "creditID": credit.get("id"),
            "expiresAt": format_datetime(_datetime(credit.get("expiresAt"))),
            "checkpointMinutes": minutes,
            "scheduledAt": format_datetime(scheduled),
            "delaySeconds": max(0.0, (now - scheduled).total_seconds()),
        }

    def update_usage(self, usage: dict[str, Any], profile_id: str) -> None:
        if usage.get("resetCredits") is not None:
            self.latest_usage[profile_id.casefold()] = usage

    def record_attempt(self, event: dict[str, Any]) -> None:
        profile_id = event.get("profileID")
        credit_id = event.get("creditID")
        if not isinstance(profile_id, str) or not isinstance(credit_id, str):
            return
        key = self._credit_key(profile_id, credit_id)
        if event.get("event") == "reset_attempt":
            self.stopped_credits.add(key)
        elif event.get("event") == "reset_result" and event.get("outcome") == "nothingToReset":
            self.stopped_credits.discard(key)

    @staticmethod
    def compacted_history(events: list[dict[str, Any]], now: Any = None) -> list[dict[str, Any]]:
        if len(events) <= MAXIMUM_LOG_ENTRIES:
            return events
        current = now or now_utc()
        cutoff = current - timedelta(days=7)
        keep: set[int] = set()
        for index, event in enumerate(events):
            if event.get("mode", "live") != "live":
                continue
            expiry = _datetime(event.get("expiresAt"))
            if expiry is not None and expiry > cutoff:
                keep.add(index)
            elif expiry is None and event.get("event") in ("reset_attempt", "reset_result"):
                timestamp = _datetime(event.get("timestamp"))
                if timestamp is not None and timestamp > cutoff:
                    keep.add(index)
        for index in range(max(0, len(events) - RETAINED_LOG_ENTRIES), len(events)):
            keep.add(index)
        return [event for index, event in enumerate(events) if index in keep]


def base_event(event: str, **values: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "mode": "live",
        "resetAttempted": False,
        "timestamp": iso_now(),
        "event": event,
    }
    value.update({key: item for key, item in values.items() if item is not None})
    return value
