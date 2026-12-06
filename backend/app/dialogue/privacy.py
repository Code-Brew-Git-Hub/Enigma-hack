import re


PHONE_NUMBER = re.compile(r"(?<!\d)(?:\+?[78][\s().-]*)?(?:\d[ ().-]*){9}\d(?!\d)")
ACCOUNT_SCOPE_REPLY = "Эта информация недоступна. Я могу показать данные только по счёту, открытому в приложении."
_EXPLICIT_SUBSCRIBER = re.compile(
    r"\bабонент(?:а|у|ом|е)?\s*(?:(?:под\s+номером|номер)\s*|[№#]\s*)?\d+\b"
    r"|\b(?:чуж(?:ой|ого|ому|ом)|друг(?:ой|ого|ому|ом))\s+(?:абонент\w*|номер\w*|сч[её]т\w*)\b",
    re.IGNORECASE,
)
_SENSITIVE_VALUE = re.compile(
    r"\b(?:bearer\s+|(?:access_token|refresh_token|client_secret|verify_code)[\"']?\s*[:=]\s*"
    r"|(?:смс|sms)[ -]*код\s*[:=]?\s*|код из (?:смс|sms)\s*[:=]?\s*)[^\s,;]+",
    re.IGNORECASE,
)


def redact_sensitive_values(text: str, *, replacement: str = "[скрыто]") -> str:
    return _SENSITIVE_VALUE.sub(replacement, text)


def names_explicit_subscriber(text: str) -> bool:
    return bool(PHONE_NUMBER.search(text) or _EXPLICIT_SUBSCRIBER.search(text))
