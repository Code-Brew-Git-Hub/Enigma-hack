"""Read-only stand adapter. The only external operation is GET /profile."""

import hashlib
from http.cookiejar import CookieJar, DefaultCookiePolicy
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, DecimalException

import httpx

from ..contracts import BillingSnapshot

STAND_URL = "https://hackathon.motivtelecom.ru"


class InvalidStandSession(Exception):
    pass


class StandUnavailable(Exception):
    def __init__(self, reason="unavailable"):
        self.reason = reason if reason in {
            "unavailable", "configuration", "timeout", "transport", "upstream_status",
            "response_too_large", "invalid_profile",
        } else "unavailable"
        super().__init__(self.reason)


@dataclass(frozen=True)
class StandSession:
    subscriber: str
    snapshot: BillingSnapshot = field(repr=False)


class NoCookies(DefaultCookiePolicy):
    # A connection pool is shared; subscriber cookies must never be shared.
    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=STAND_URL, timeout=10, follow_redirects=False,
                             cookies=CookieJar(policy=NoCookies()))


def money(value, unit):
    if value is None or isinstance(value, bool) or unit is None:
        return None
    try:
        amount = Decimal(str(value))
        kopecks = amount * (100 if unit == "rub" else 1)
        if not kopecks.is_finite() or kopecks != kopecks.to_integral_value():
            return None
        if abs(kopecks) > 2**53 - 1:
            return None
        return int(kopecks)
    except (ValueError, DecimalException):
        return None


def normalize(profile: dict) -> BillingSnapshot:
    billing = profile.get("billing")
    billing = billing if isinstance(billing, dict) else {}
    balances = billing.get("balance")
    # Participant README: subscriber balance is the sum of ALL balance entries.
    amounts = [money(item.get("sum"), "rub") if isinstance(item, dict) else None
               for item in balances] if isinstance(balances, list) else []
    balance = sum(amounts) if amounts and all(a is not None for a in amounts) else None
    if balance is not None and abs(balance) > 2**53 - 1:
        balance = None
    restriction = profile.get("regional_restriction")
    restriction = restriction if type(restriction) is bool else None
    packs = billing.get("resourcePack")
    internet = [item for item in packs if isinstance(item, dict)
                and item.get("isServMain") is True and item.get("unit_name") == "Гб"] if isinstance(packs, list) else []
    remaining = None
    if len(internet) == 1 and not isinstance(internet[0].get("volume"), bool):
        try:
            # SI gigabytes; only zero vs positive is used by the current rules.
            value = Decimal(str(internet[0].get("volume"))) * 1_000_000_000
            if value.is_finite() and 0 <= value <= 2**53 - 1 and value == value.to_integral_value():
                remaining = int(value)
        except DecimalException:
            pass
    services = billing.get("services")
    codes = []
    complete = isinstance(services, dict)
    if isinstance(services, dict):
        for key in ("service", "ownTariffService"):
            items = services.get(key)
            complete = complete and isinstance(items, list)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and type(item.get("id")) is int and item.get("is_blocked") is False:
                        codes.append(item["id"])
                    elif not isinstance(item, dict) or type(item.get("id")) is not int or type(item.get("is_blocked")) is not bool:
                        complete = False
    roaming = profile.get("roaming")
    next_date = None
    fee = None
    status = None
    if isinstance(roaming, dict):
        tariff = roaming.get("tariff")
        constructor = tariff.get("constructor") if isinstance(tariff, dict) else None
        fee = money(constructor.get("abon"), "rub") if isinstance(constructor, dict) else None
        if fee is not None and fee < 0:
            fee = None
        # README explicitly defines an ABSENT status_id as normal. Explicit null stays unknown.
        status = roaming.get("status_id", 0)
        status = status if type(status) is int else None
    if isinstance(roaming, dict) and isinstance(roaming.get("charge_date"), str):
        try:
            next_date = date.fromisoformat(roaming["charge_date"])
        except ValueError:
            pass
    return BillingSnapshot(
        balance_kopecks=balance, subscription_fee_kopecks=fee, billing_status=status,
        allowlist_restriction_active=restriction,
        remaining_internet_bytes=remaining, service_codes=sorted(set(codes)),
        service_list_complete=complete, next_billing_date=next_date,
    )


async def resolve(authorization: str | None, *, connection: httpx.AsyncClient | None = None) -> StandSession:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token or token.startswith("demo-") or any(c.isspace() for c in token):
        raise InvalidStandSession()
    try:
        if connection is not None:
            response = await connection.get("/profile", headers={"Authorization": "Bearer " + token})
        else:
            async with client() as temporary:
                response = await temporary.get("/profile", headers={"Authorization": "Bearer " + token})
        if response.status_code in (401, 403):
            raise InvalidStandSession()
        if response.status_code != 200:
            raise StandUnavailable("upstream_status")
        if len(response.content) > 2 * 1024 * 1024:
            raise StandUnavailable("response_too_large")
        profile = response.json()
        if not isinstance(profile, dict):
            raise StandUnavailable("invalid_profile")
        owner = profile.get("owner")
        identity = owner.get("msisdn") if isinstance(owner, dict) else None
        if not isinstance(identity, str) or not identity:
            raise StandUnavailable("invalid_profile")
        # Do not keep bearer tokens, raw profiles or phone numbers in session/audit.
        subscriber = hashlib.sha256(identity.encode()).hexdigest()[:16]
        return StandSession(subscriber, normalize(profile))
    except httpx.TimeoutException:
        raise StandUnavailable("timeout") from None
    except httpx.HTTPError:
        raise StandUnavailable("transport") from None
    except (ValueError, TypeError, DecimalException):
        raise StandUnavailable("invalid_profile") from None
