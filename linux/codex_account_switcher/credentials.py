from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any

from . import CredentialError
from .model import AccountIdentity, Profile, SubscriptionSnapshot, equal_ignoring_case, parse_datetime

MAX_CREDENTIAL_BYTES = 1_048_576


def _nonempty(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    if value.strip() == "":
        return None
    return value


def _decode_base64url(segment: str) -> bytes:
    padded = segment + "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _decode_claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise CredentialError("The saved login has an invalid identity token.")
    try:
        payload = json.loads(_decode_base64url(parts[1]))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CredentialError("The saved login has an invalid identity token.") from error
    if not isinstance(payload, dict):
        raise CredentialError("The saved login has an invalid identity token.")
    return payload


@dataclass
class ParsedCredential:
    has_tokens: bool = False
    selected_account_id: str | None = None
    token_account_id: str | None = None
    email: str | None = None
    plan_type: str | None = None
    subscription_active_until: str | None = None
    subscription_last_checked: str | None = None
    access_token: str | None = field(default=None, repr=False)
    refresh_token: str | None = field(default=None, repr=False)

    @property
    def local_identity(self) -> AccountIdentity | None:
        if not self.has_tokens:
            return None
        account_id = self.selected_account_id or self.token_account_id
        if account_id is None:
            return None
        return AccountIdentity(account_id=account_id, email=self.email)

    def matches_profile(self, profile: Profile) -> bool:
        identity = self.local_identity
        return identity is not None and identity.matches(profile)

    def subscription_snapshot(
        self, expected_account_id: str | None, expected_email: str | None
    ) -> SubscriptionSnapshot | None:
        if not self.has_tokens:
            return None
        if expected_account_id:
            if self.token_account_id != expected_account_id:
                return None
        elif expected_email:
            if not equal_ignoring_case(self.email, expected_email):
                return None
        else:
            return None
        if expected_email and self.email and not equal_ignoring_case(self.email, expected_email):
            return None
        if self.plan_type and self.plan_type.casefold() == "free":
            return None
        if not self.subscription_active_until or not self.subscription_last_checked:
            return None
        if parse_datetime(self.subscription_active_until) is None:
            return None
        if parse_datetime(self.subscription_last_checked) is None:
            return None
        return SubscriptionSnapshot(
            active_until=self.subscription_active_until,
            last_checked=self.subscription_last_checked,
        )

    def validated_subscription_login(
        self, expected_account_id: str | None, expected_email: str | None
    ) -> tuple[str, str]:
        if not expected_account_id or not _header_safe(expected_account_id):
            raise CredentialError("The saved login does not match this account.")
        if not self.access_token or not _header_safe(self.access_token):
            raise CredentialError("The saved login cannot be used for subscription lookup.")
        identity = self.local_identity
        if identity is None or identity.account_id != expected_account_id:
            raise CredentialError("The saved login does not match this account.")
        if expected_email and identity.email and not equal_ignoring_case(identity.email, expected_email):
            raise CredentialError("The saved login does not match this account.")
        return expected_account_id, self.access_token


def _header_safe(value: str) -> bool:
    return bool(value) and all(32 < ord(character) < 127 for character in value)


def parse_credential_bytes(data: bytes) -> ParsedCredential:
    if len(data) > MAX_CREDENTIAL_BYTES:
        raise CredentialError("The saved login is unexpectedly large.")
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CredentialError("The saved login is not valid JSON.") from error
    if not isinstance(payload, dict):
        raise CredentialError("The saved login is not a JSON object.")

    tokens = payload.get("tokens")
    if tokens is None:
        return ParsedCredential()
    if not isinstance(tokens, dict):
        raise CredentialError("The saved login has an invalid token section.")

    selected = _nonempty(tokens.get("account_id"))
    id_token = _nonempty(tokens.get("id_token"))
    access_token = _nonempty(tokens.get("access_token"))
    refresh_token = _nonempty(tokens.get("refresh_token"))

    email = None
    token_account_id = None
    plan_type = None
    active_until = None
    last_checked = None
    if id_token:
        claims = _decode_claims(id_token)
        email = _nonempty(claims.get("email"))
        auth = claims.get("https://api.openai.com/auth")
        if isinstance(auth, dict):
            token_account_id = _nonempty(auth.get("chatgpt_account_id"))
            plan_type = _nonempty(auth.get("chatgpt_plan_type"))
            active_until = _nonempty(auth.get("chatgpt_subscription_active_until"))
            last_checked = _nonempty(auth.get("chatgpt_subscription_last_checked"))

    return ParsedCredential(
        has_tokens=True,
        selected_account_id=selected,
        token_account_id=token_account_id,
        email=email,
        plan_type=plan_type,
        subscription_active_until=active_until,
        subscription_last_checked=last_checked,
        access_token=access_token,
        refresh_token=refresh_token,
    )



def require_identity(data: bytes) -> AccountIdentity:
    parsed = parse_credential_bytes(data)
    identity = parsed.local_identity
    if identity is None:
        raise CredentialError("The saved login has no recognizable account identity.")
    return identity
