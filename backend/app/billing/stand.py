"""Stand profile adapter. Credentials never become dialogue data."""

import hashlib
import json
from http.cookiejar import CookieJar, DefaultCookiePolicy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, DecimalException

import httpx

from ..contracts import BillingSnapshot
from ..dialogue.charges import ChargeOperation

STAND_URL = "https://hackathon.motivtelecom.ru"
BILLING_ZONE = timezone(timedelta(hours=5))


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
    profile: dict = field(default_factory=dict, repr=False)
    authorization: str = field(default="", repr=False)


def today():
    return datetime.now(BILLING_ZONE).date()


def package_gigabytes(profile):
    """Display source decimal GB directly, without inventing a byte base."""
    billing = profile.get("billing")
    packs = billing.get("resourcePack") if isinstance(billing, dict) else None
    if not isinstance(packs, list):
        return None
    main = [p for p in packs if isinstance(p, dict) and p.get("isServMain") is True
            and p.get("unit_name") == "Гб"]
    if len(main) != 1 or isinstance(main[0].get("volume"), bool):
        return None
    try:
        value = Decimal(str(main[0].get("volume")))
        if value.is_finite() and 0 <= value <= 2**53 - 1 and len(value.as_tuple().digits) <= 40 and value.as_tuple().exponent >= -30:
            return format(value, "f")
    except DecimalException:
        pass
    return None


def tariff_name(profile):
    billing = profile.get("billing")
    tariff = billing.get("tariff") if isinstance(billing, dict) else None
    plan = tariff.get("tariffPlan") if isinstance(tariff, dict) else None
    name = plan.get("name") if isinstance(plan, dict) else None
    return name if isinstance(name, str) and 0 < len(name) <= 500 else None


async def read_detail(session):
    detail = session.profile.get("detalization")
    rows = detail.get("operations") if isinstance(detail, dict) else None
    if not isinstance(rows, list) or len(rows) > 5000:
        raise StandUnavailable("invalid_profile")
    operations = []
    seen = {}
    for row in rows:
        if not isinstance(row, dict):
            raise StandUnavailable("invalid_profile")
        amount = money(row.get("price"), "rub")
        if amount is None or amount < 0:
            raise StandUnavailable("invalid_profile")
        if amount == 0:
            continue
        try:
            timestamp = datetime.fromisoformat(row["date"])
            occurred = timestamp.astimezone(BILLING_ZONE).date() if timestamp.tzinfo else timestamp.date()
        except (ValueError, KeyError, TypeError):
            raise StandUnavailable("invalid_profile") from None
        # No phone numbers or unstable array indexes in public operation IDs.
        digest = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        seen[digest] = seen.get(digest, 0) + 1
        description = row.get("name") or {"fee": "Абонентская плата", "call": "Звонок", "sms": "SMS", "internet": "Интернет"}.get(row.get("type"), "Списание")
        if not isinstance(description, str):
            raise StandUnavailable("invalid_profile")
        service_id = row.get("service_id")
        operations.append(ChargeOperation(id=f"{digest}:{seen[digest]}", occurred_on=occurred,
                                         amount_kopecks=amount, description=description,
                                         service_id=service_id if type(service_id) is int and service_id > 0 else None))
    return today(), tuple(operations)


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
        profile = json.loads(response.content, parse_float=Decimal)
        if not isinstance(profile, dict):
            raise StandUnavailable("invalid_profile")
        owner = profile.get("owner")
        identity = owner.get("msisdn") if isinstance(owner, dict) else None
        if not isinstance(identity, str) or not identity:
            raise StandUnavailable("invalid_profile")
        # Do not keep bearer tokens, raw profiles or phone numbers in session/audit.
        subscriber = hashlib.sha256(identity.encode()).hexdigest()[:16]
        return StandSession(subscriber, normalize(profile), profile, authorization)
    except httpx.TimeoutException:
        raise StandUnavailable("timeout") from None
    except httpx.HTTPError:
        raise StandUnavailable("transport") from None
    except (ValueError, TypeError, DecimalException):
        raise StandUnavailable("invalid_profile") from None
