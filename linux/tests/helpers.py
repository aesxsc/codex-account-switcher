from __future__ import annotations

import base64
import json
import os
import stat
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from codex_account_switcher.model import (  # noqa: E402
    AccountRegistry,
    Profile,
    format_datetime,
    iso_now,
    new_uuid,
    now_utc,
)
from codex_account_switcher.store import Store  # noqa: E402


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def make_auth(
    account_id: str,
    email: str,
    *,
    access_token: str | None = None,
    refresh_token: str | None = None,
    plan: str = "plus",
    active_until: str | None = None,
    last_checked: str | None = None,
) -> bytes:
    auth: dict[str, object] = {
        "chatgpt_account_id": account_id,
        "chatgpt_plan_type": plan,
    }
    if active_until:
        auth["chatgpt_subscription_active_until"] = active_until
    if last_checked:
        auth["chatgpt_subscription_last_checked"] = last_checked
    claims = {
        "email": email,
        "sub": f"auth0|{account_id}",
        "https://api.openai.com/auth": auth,
    }
    header = b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    payload = b64url(json.dumps(claims).encode())
    id_token = f"{header}.{payload}.signature"
    value = {
        "OPENAI_API_KEY": None,
        "auth_mode": "chatgpt",
        "last_refresh": iso_now(),
        "tokens": {
            "access_token": access_token or f"access-{account_id}-{os.urandom(4).hex()}",
            "account_id": account_id,
            "id_token": id_token,
            "refresh_token": refresh_token or f"refresh-{account_id}-{os.urandom(4).hex()}",
        },
    }
    return json.dumps(value, separators=(",", ":")).encode()


def make_profile(
    account_id: str,
    email: str,
    *,
    profile_id: str | None = None,
    display_name: str | None = None,
    created_at: str | None = None,
    last_used_at: str | None = None,
    note: str | None = None,
) -> Profile:
    return Profile(
        id=profile_id or new_uuid(),
        display_name=display_name or email.split("@", 1)[0],
        email=email,
        account_id=account_id,
        created_at=created_at or iso_now(),
        last_used_at=last_used_at,
        note=note,
    )


def make_store(root: Path) -> Store:
    return Store(root / "data", root / "codex")


def seed_store(store: Store, profiles: list[Profile], *, active_index: int = 0) -> None:
    store.prepare()
    for profile in profiles:
        store.write_profile_auth(profile.id, make_auth(profile.account_id, profile.email))
    registry = AccountRegistry(
        active_account_id=profiles[active_index].id if profiles else None,
        accounts=profiles,
    )
    store.save_registry(registry)
    if profiles:
        store.write_active_auth(store.read_profile_auth(profiles[active_index].id))


def write_windows_store(
    root: Path,
    profiles: list[Profile],
    *,
    live_auth: bytes | None = None,
    usage: list[dict] | None = None,
    subscriptions: list[dict] | None = None,
) -> Path:
    source = root / "Users" / "alice" / "AppData" / "Local" / "Codex Account Switcher"
    (source / "accounts").mkdir(parents=True)
    for profile in profiles:
        folder = source / "accounts" / profile.id
        folder.mkdir()
        (folder / "auth.json").write_bytes(
            live_auth
            if live_auth is not None and profile is profiles[0]
            else make_auth(profile.account_id, profile.email)
        )
    (source / "accounts.json").write_text(
        json.dumps(
            {
                "activeAccountID": profiles[0].id if profiles else None,
                "accounts": [profile.to_json() for profile in profiles],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if usage is not None:
        (source / "usage-cache.json").write_text(
            json.dumps({"entries": usage}), encoding="utf-8"
        )
    if subscriptions is not None:
        (source / "subscription-cache.json").write_text(
            json.dumps(subscriptions), encoding="utf-8"
        )
    return source


def iso(delta: timedelta | None = None) -> str:
    return format_datetime(now_utc() + (delta or timedelta()))


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def usage_entry(profile: Profile, **values) -> dict:
    usage = {
        "remainingPercent": 71,
        "resetsAt": iso(timedelta(days=3)),
        "fiveHourRemainingPercent": 100,
        "fiveHourResetsAt": iso(timedelta(hours=2)),
        "resetCreditsRemaining": 1,
        "resetCredits": [
            {
                "id": "RateLimitResetCredit_test",
                "status": "available",
                "resetType": "codexRateLimits",
                "expiresAt": iso(timedelta(days=10)),
            }
        ],
    }
    usage.update(values)
    return {"profileID": profile.id, "usage": usage, "fetchedAt": iso()}


def subscription_entry(profile: Profile, **values) -> dict:
    value = {
        "activeUntil": iso(timedelta(days=20)),
        "planType": "plus",
        "isActive": True,
        "willRenew": True,
        "isDelinquent": False,
        "fetchedAt": iso(),
    }
    value.update(values)
    return {"profileID": profile.id, "accountID": profile.account_id, "value": value}


class TempDir:
    def __enter__(self) -> Path:
        self._temp = tempfile.TemporaryDirectory()
        return Path(self._temp.name)

    def __exit__(self, *args) -> None:
        self._temp.cleanup()


def fake_codex_script(root: Path, *, usage: dict | None = None) -> Path:
    """Create a tiny app-server that answers the requests the port makes."""
    state_path = root / "fake-codex-state.json"
    script = root / "fake-codex-bin" / "codex"
    script.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(usage or {
        "rateLimitsByLimitId": {
            "codex": {
                "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1796832434},
                "secondary": {"usedPercent": 48, "windowDurationMins": 10080, "resetsAt": 1796907540},
            }
        },
        "rateLimitResetCredits": {
            "availableCount": 1,
            "credits": [
                {
                    "id": "RateLimitResetCredit_test",
                    "status": "available",
                    "resetType": "codexRateLimits",
                    "expiresAt": 1797107320,
                }
            ],
        },
        "accountId": "a",
    })
    script.write_text(
        f"""#!/usr/bin/env python3
import json, os, shutil, sys
state_path = {str(state_path)!r}
payload = json.loads({payload!r})
account_id = os.environ.get("CAS_FAKE_ACCOUNT_ID", "a")
def state():
    try:
        with open(state_path) as handle: return json.load(handle)
    except Exception: return {{}}
def save(value):
    with open(state_path, "w") as handle: json.dump(value, handle)
for line in sys.stdin:
    try: message = json.loads(line)
    except Exception: continue
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        print(json.dumps({{"id": request_id, "result": {{"userAgent": "fake"}}}}), flush=True)
    elif method == "initialized":
        continue
    elif method == "account/rateLimits/read":
        current = state()
        result = json.loads(json.dumps(payload))
        result["accountId"] = account_id
        if current.get("consumed"):
            credits = result.get("rateLimitResetCredits")
            if isinstance(credits, dict):
                credits["availableCount"] = 0
                credits["credits"] = []
        print(json.dumps({{"id": request_id, "result": result}}), flush=True)
    elif method == "account/login/start":
        source = os.environ.get("CAS_FAKE_LOGIN_AUTH")
        if source:
            shutil.copyfile(source, os.path.join(os.environ["CODEX_HOME"], "auth.json"))
        print(json.dumps({{"id": request_id, "result": {{"authUrl": "https://example.com/login"}}}}), flush=True)
        print(json.dumps({{"method": "account/login/completed", "params": {{"success": True}}}}), flush=True)
    elif method == "account/read":
        email = os.environ.get("CAS_FAKE_EMAIL", "fake@example.com")
        print(json.dumps({{"id": request_id, "result": {{"account": {{"accountId": account_id, "email": email}}}}}}), flush=True)
    elif method == "account/rateLimitResetCredit/consume":
        current = state(); current["consumed"] = True; save(current)
        print(json.dumps({{"id": request_id, "result": {{"outcome": "reset"}}}}), flush=True)
    else:
        print(json.dumps({{"id": request_id, "error": {{"message": "unsupported"}}}}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script
