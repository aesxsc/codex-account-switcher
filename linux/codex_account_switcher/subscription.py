from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from . import CredentialError, SubscriptionError, __version__
from .credentials import ParsedCredential
from .model import Profile, iso_now, parse_datetime

ENDPOINT = "https://chatgpt.com/backend-api/subscriptions"
MAX_RESPONSE_BYTES = 1_048_576


@dataclass(frozen=True)
class LiveSubscription:
    active_until: str | None
    plan_type: str
    is_active: bool
    will_renew: bool | None
    is_delinquent: bool | None
    fetched_at: str

    def to_json(self) -> dict[str, Any]:
        return {
            "activeUntil": self.active_until,
            "planType": self.plan_type,
            "isActive": self.is_active,
            "willRenew": self.will_renew,
            "isDelinquent": self.is_delinquent,
            "fetchedAt": self.fetched_at,
        }

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> "LiveSubscription | None":
        plan_type = value.get("planType")
        is_active = value.get("isActive")
        fetched_at = value.get("fetchedAt")
        active_until = value.get("activeUntil")
        will_renew = value.get("willRenew")
        is_delinquent = value.get("isDelinquent")
        if not isinstance(plan_type, str) or not plan_type.strip():
            return None
        if not isinstance(is_active, bool):
            return None
        if parse_datetime(fetched_at) is None:
            return None
        if active_until is not None and parse_datetime(active_until) is None:
            return None
        if will_renew is not None and not isinstance(will_renew, bool):
            return None
        if is_delinquent is not None and not isinstance(is_delinquent, bool):
            return None
        return cls(
            active_until=active_until,
            plan_type=plan_type,
            is_active=is_active,
            will_renew=will_renew,
            is_delinquent=is_delinquent,
            fetched_at=fetched_at,
        )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _request_subscription(account_id: str, access_token: str, timeout: float = 20.0) -> LiveSubscription:
    query = urllib.parse.urlencode({"account_id": account_id})
    url = f"{ENDPOINT}?{query}"
    request = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "ChatGPT-Account-ID": account_id,
            "OpenAI-Beta": "codex-1",
            "Originator": "codex-account-switcher",
            "User-Agent": f"codex-account-switcher/{__version__}",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            final_url = response.geturl()
            if final_url != url:
                raise SubscriptionError("The subscription service returned an unexpected redirect.")
            if status != 200:
                raise SubscriptionError("The subscription service returned an unexpected response.")
            data = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        try:
            error.close()
        except Exception:
            pass
        if error.code == 401:
            raise SubscriptionError("The subscription service requires a renewed login.") from error
        if error.code == 403:
            raise SubscriptionError("The subscription service did not allow this account query.") from error
        if error.code == 429:
            raise SubscriptionError("The subscription service is temporarily rate limited.") from error
        if 500 <= error.code <= 599:
            raise SubscriptionError("The subscription service is temporarily unavailable.") from error
        if 300 <= error.code < 400:
            raise SubscriptionError("The subscription service returned an unexpected redirect.") from error
        raise SubscriptionError("The subscription query could not be completed.") from error
    except TimeoutError as error:
        raise SubscriptionError("The subscription query timed out.") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise SubscriptionError("The subscription query timed out.") from error
        raise SubscriptionError("The subscription query could not be completed.") from error

    if len(data) > MAX_RESPONSE_BYTES:
        raise SubscriptionError("The subscription service response exceeded the size limit.")
    try:
        payload = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SubscriptionError("The subscription service returned incomplete data.") from error
    if not isinstance(payload, dict):
        raise SubscriptionError("The subscription service returned incomplete data.")
    plan_type = payload.get("plan_type")
    is_active = payload.get("is_active")
    active_until = payload.get("active_until")
    will_renew = payload.get("will_renew")
    is_delinquent = payload.get("is_delinquent")
    if not isinstance(plan_type, str) or not plan_type.strip():
        raise SubscriptionError("The subscription service returned incomplete data.")
    if not isinstance(is_active, bool):
        raise SubscriptionError("The subscription service returned incomplete data.")
    if active_until is not None:
        if not isinstance(active_until, str) or parse_datetime(active_until) is None:
            raise SubscriptionError("The subscription service returned incomplete data.")
    if is_active and plan_type.casefold() != "free" and active_until is None:
        raise SubscriptionError("The subscription service returned incomplete data.")
    if will_renew is not None and not isinstance(will_renew, bool):
        raise SubscriptionError("The subscription service returned incomplete data.")
    if is_delinquent is not None and not isinstance(is_delinquent, bool):
        raise SubscriptionError("The subscription service returned incomplete data.")
    return LiveSubscription(
        active_until=active_until,
        plan_type=plan_type,
        is_active=is_active,
        will_renew=will_renew,
        is_delinquent=is_delinquent,
        fetched_at=iso_now(),
    )


def read_subscription(
    parsed: ParsedCredential,
    profile: Profile,
    *,
    expected_email: str | None = None,
    timeout: float = 20.0,
) -> LiveSubscription:
    try:
        account_id, access_token = parsed.validated_subscription_login(
            profile.account_id, expected_email if expected_email is not None else profile.email
        )
    except CredentialError as error:
        raise SubscriptionError(str(error)) from error
    return _request_subscription(account_id, access_token, timeout=timeout)


