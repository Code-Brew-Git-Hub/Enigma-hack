import re


PHONE_NUMBER = re.compile(r"(?<!\d)(?:\+?[78][\s().-]*)?(?:\d[ ().-]*){9}\d(?!\d)")
_SENSITIVE_VALUE = re.compile(
    r"\b(?:bearer\s+|(?:access_token|refresh_token|client_secret|verify_code)[\"']?\s*[:=]\s*"
    r"|(?:смс|sms)[ -]*код\s*[:=]?\s*|код из (?:смс|sms)\s*[:=]?\s*)[^\s,;]+",
    re.IGNORECASE,
)


def redact_sensitive_values(text: str, *, replacement: str = "[скрыто]") -> str:
    return _SENSITIVE_VALUE.sub(replacement, text)
