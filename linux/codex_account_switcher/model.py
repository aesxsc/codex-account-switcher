from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .paths import system_language

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso_now() -> str:
    return now_utc().strftime(ISO_FORMAT)


def format_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime(ISO_FORMAT)


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_uuid(value: str | None) -> bool:
    if not value:
        return False
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError):
        return False
    return True


def new_uuid() -> str:
    return str(uuid.uuid4()).upper()


def equal_ignoring_case(left: str | None, right: str | None) -> bool:
    return left is not None and right is not None and left.casefold() == right.casefold()


@dataclass(frozen=True)
class AccountIdentity:
    account_id: str | None
    email: str | None

    @property
    def suggested_display_name(self) -> str:
        if self.email and "@" in self.email:
            local = self.email.split("@", 1)[0]
            if local:
                return local
        return "Codex Account"

    def matches(self, profile: "Profile") -> bool:
        if profile.account_id is not None and self.account_id is not None:
            if profile.account_id != self.account_id:
                return False
            if profile.email is not None and self.email is not None:
                return equal_ignoring_case(profile.email, self.email)
            return True
        if profile.account_id is not None or self.account_id is not None:
            return False
        if profile.email is not None and self.email is not None:
            return equal_ignoring_case(profile.email, self.email)
        return False


@dataclass(frozen=True)
class SubscriptionSnapshot:
    active_until: str
    last_checked: str

    def to_json(self) -> dict[str, str]:
        return {"activeUntil": self.active_until, "lastChecked": self.last_checked}


@dataclass
class Profile:
    id: str
    display_name: str
    email: str | None
    account_id: str | None
    created_at: str
    last_used_at: str | None = None
    note: str | None = None

    @property
    def title(self) -> str:
        note = (self.note or "").strip()
        if note:
            return note
        if self.email:
            return self.email
        display = (self.display_name or "").strip()
        return display or "Codex Account"

    @property
    def labeled_email(self) -> str | None:
        if not (self.note or "").strip():
            return None
        return self.email or None

    @property
    def confirmation_title(self) -> str:
        note = (self.note or "").strip()
        return note or self.display_name or self.title

    @property
    def initials(self) -> str:
        result: list[str] = []
        in_word = False
        for character in self.display_name or self.title:
            if character.isspace():
                in_word = False
                continue
            if not in_word:
                result.append(character.upper())
                in_word = True
                if len(result) == 2:
                    break
        return "".join(result) or "?"

    def identity(self) -> AccountIdentity:
        return AccountIdentity(account_id=self.account_id, email=self.email)

    def to_json(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "id": self.id,
            "displayName": self.display_name,
            "createdAt": self.created_at,
        }
        if self.email is not None:
            value["email"] = self.email
        if self.account_id is not None:
            value["accountID"] = self.account_id
        if self.last_used_at is not None:
            value["lastUsedAt"] = self.last_used_at
        if self.note is not None:
            value["note"] = self.note
        return value

    @classmethod
    def from_json(cls, value: object) -> "Profile":
        if not isinstance(value, dict):
            raise ValueError("account profile is not an object")
        profile_id = value.get("id")
        if not isinstance(profile_id, str) or not is_uuid(profile_id):
            raise ValueError("account profile has an invalid id")
        display_name = value.get("displayName")
        if not isinstance(display_name, str):
            raise ValueError("account profile has an invalid displayName")
        email = value.get("email")
        account_id = value.get("accountID")
        created_at = value.get("createdAt")
        last_used_at = value.get("lastUsedAt")
        note = value.get("note")
        if email is not None and not isinstance(email, str):
            raise ValueError("account profile has an invalid email")
        if account_id is not None and not isinstance(account_id, str):
            raise ValueError("account profile has an invalid accountID")
        if not isinstance(created_at, str) or parse_datetime(created_at) is None:
            raise ValueError("account profile has an invalid createdAt")
        if last_used_at is not None and (
            not isinstance(last_used_at, str) or parse_datetime(last_used_at) is None
        ):
            raise ValueError("account profile has an invalid lastUsedAt")
        if note is not None and not isinstance(note, str):
            raise ValueError("account profile has an invalid note")
        return cls(
            id=profile_id,
            display_name=display_name,
            email=email,
            account_id=account_id,
            created_at=created_at,
            last_used_at=last_used_at,
            note=(note.strip() or None) if note is not None else None,
        )


@dataclass
class AccountRegistry:
    active_account_id: str | None = None
    accounts: list[Profile] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        value: dict[str, Any] = {"accounts": [account.to_json() for account in self.accounts]}
        if self.active_account_id is not None:
            value["activeAccountID"] = self.active_account_id
        return value

    @classmethod
    def from_json(cls, value: object) -> "AccountRegistry":
        if not isinstance(value, dict):
            raise ValueError("accounts.json is not an object")
        accounts_value = value.get("accounts")
        if not isinstance(accounts_value, list):
            raise ValueError("accounts.json has no accounts array")
        accounts = [Profile.from_json(item) for item in accounts_value]
        seen: set[str] = set()
        for account in accounts:
            key = account.id.casefold()
            if key in seen:
                raise ValueError("accounts.json contains duplicate profile ids")
            seen.add(key)
        active = value.get("activeAccountID")
        if active is not None and (not isinstance(active, str) or not is_uuid(active)):
            raise ValueError("accounts.json has an invalid activeAccountID")
        return cls(active_account_id=active, accounts=accounts)

    def find(self, profile_id: str) -> Profile | None:
        wanted = profile_id.casefold()
        for account in self.accounts:
            if account.id.casefold() == wanted:
                return account
        return None

    def find_any(self, profile_id: str) -> Profile | None:
        return self.find(profile_id)

    def find_identity(self, identity: AccountIdentity) -> Profile | None:
        for account in self.accounts:
            if identity.matches(account):
                return account
        return None


LANGUAGES = ("system", "english", "simplifiedChinese", "italian")
USAGE_WINDOWS = ("fiveHour", "weekly")


@dataclass
class AppSettings:
    language: str = "system"
    shows_menu_bar_percentage: bool = True
    shows_five_hour_usage: bool = False
    status_bar_usage_window: str = "fiveHour"
    auto_reset_enabled: bool = False
    popover_account_rows: int = 3
    low_usage_threshold: int | None = None

    @classmethod
    def from_json(cls, value: object) -> "AppSettings":
        settings = cls()
        if not isinstance(value, dict):
            return settings
        language = value.get("language")
        if language in LANGUAGES:
            settings.language = language
        for key, attr in (
            ("showsMenuBarPercentage", "shows_menu_bar_percentage"),
            ("showsFiveHourUsage", "shows_five_hour_usage"),
            ("autoResetEnabled", "auto_reset_enabled"),
        ):
            raw = value.get(key)
            if isinstance(raw, bool):
                setattr(settings, attr, raw)
        window = value.get("statusBarUsageWindow")
        if window in USAGE_WINDOWS:
            settings.status_bar_usage_window = window
        rows = value.get("popoverAccountRows")
        if rows in (3, 5, 8):
            settings.popover_account_rows = rows
        threshold = value.get("lowUsageThreshold")
        if isinstance(threshold, int) and 1 <= threshold <= 99:
            settings.low_usage_threshold = threshold
        return settings

    def to_json(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "language": self.language,
            "showsMenuBarPercentage": self.shows_menu_bar_percentage,
            "showsFiveHourUsage": self.shows_five_hour_usage,
            "statusBarUsageWindow": self.status_bar_usage_window,
            "autoResetEnabled": self.auto_reset_enabled,
            "popoverAccountRows": self.popover_account_rows,
        }
        if self.low_usage_threshold is not None:
            value["lowUsageThreshold"] = self.low_usage_threshold
        return value

    def resolved_language(self) -> str:
        return system_language() if self.language == "system" else self.language

    def quota_reading(self, usage: dict[str, Any] | None) -> tuple[str, int] | None:
        if not usage:
            return None
        if self.status_bar_usage_window == "fiveHour":
            percent = usage.get("fiveHourRemainingPercent")
            if isinstance(percent, int):
                return ("fiveHour", percent)
        percent = usage.get("remainingPercent")
        if isinstance(percent, int):
            return ("weekly", percent)
        return None


class L10n:
    _tables: dict[str, dict[str, str]] | None = None

    @classmethod
    def _load(cls) -> dict[str, dict[str, str]]:
        if cls._tables is None:
            path = Path(__file__).with_name("localization.json")
            cls._tables = json.loads(path.read_text(encoding="utf-8"))
        return cls._tables

    @classmethod
    def string(cls, key: str, language: str) -> str:
        resolved = system_language() if language == "system" else language
        table = cls._load().get(resolved) or cls._load()["english"]
        return table.get(key, key)

    @classmethod
    def format(cls, key: str, language: str, *values: object) -> str:
        template = cls.string(key, language)
        for value in values:
            template = template.replace("%@", str(value), 1)
        return template


def format_day(value: str | datetime | None) -> str:
    parsed = value if isinstance(value, datetime) else parse_datetime(value)
    if parsed is None:
        return "—"
    return parsed.strftime("%Y-%m-%d")


def format_timestamp(value: str | datetime | None) -> str:
    parsed = value if isinstance(value, datetime) else parse_datetime(value)
    if parsed is None:
        return "—"
    return parsed.strftime("%Y-%m-%d %H:%M UTC")


