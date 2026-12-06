import json
import re

import httpx

from .billing import stand
from .dialogue.routing import ParsedRequest


_SEARCH_LIMIT = 5
_APN = re.compile(r"\bapn\b|\bточк\w*\s+доступа\b", re.IGNORECASE)
_MODEM = re.compile(r"\bмодем\w*\b|\bразда[чт]\w*\b", re.IGNORECASE)
_COUNTRY_HEADING = re.compile(
    r"(?:(?:международный )?роуминг(?: в| на)?[ :—-]+|(?:тарифы|условия)(?: в| на)[ :—-]+)?"
    r"(?P<place>[а-яa-z]+(?:[ -][а-яa-z]+)*)"
)
_COUNTRY_ENDING = re.compile(r"(?<=[а-я]{3})(?:иями|иях|ии|ия|ию|ой|ая|ою|а|е|у|ы|й)$")


def _country_key(value: str) -> str:
    words = re.sub(r"[^а-яa-z -]", "", value.casefold().replace("ё", "е")).split()
    if words and words[0] in {"в", "на"}:
        words.pop(0)
    return " ".join(_COUNTRY_ENDING.sub("", word) for word in words)


def _for_country(title: str, section: str, country: str) -> bool:
    expected = _country_key(country)
    for heading in (section, title):
        heading = heading.casefold().replace("ё", "е").strip()
        match = _COUNTRY_HEADING.fullmatch(heading)
        if match and expected and _country_key(match["place"]) == expected:
            return True
    return False


async def reply(
    request: ParsedRequest,
    text: str,
    session: stand.StandSession,
    connection: httpx.AsyncClient,
) -> tuple[str, str, int]:
    country = request.slots.country_text
    roaming = request.intent == "roaming"
    modem = not roaming and not _APN.search(text) and _MODEM.search(text)
    topic = "режим модема" if modem else "настройка APN"
    query = " ".join(("роуминг", country) if roaming else (topic, request.slots.device_text)).strip()
    unavailable = "Справочник Мотива временно недоступен. Попробуйте позже."
    try:
        async with connection.stream(
            "GET", "/kb/search", params={"q": query, "limit": _SEARCH_LIMIT},
            headers={"Authorization": session.authorization},
        ) as response:
            if response.status_code != 200:
                return unavailable, "unavailable", 0
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > 256 * 1024:
                    return unavailable, "unavailable", 0
                data.extend(chunk)
        body = json.loads(data)
    except (httpx.HTTPError, ValueError):
        return unavailable, "unavailable", 0

    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        return unavailable, "unavailable", 0

    excerpts = []
    for hit in results[:_SEARCH_LIMIT]:
        if not isinstance(hit, dict):
            continue
        title, section, excerpt = (hit.get(field) for field in ("title", "section", "text"))
        if not all(isinstance(value, str) for value in (title, section, excerpt)):
            continue
        title, section, excerpt = title.strip(), section.strip(), excerpt.strip()
        if not title or not excerpt or len(title) > 250 or len(section) > 250 or len(excerpt) > 3000:
            continue
        if roaming:
            relevant = _for_country(title, section, country)
        else:
            relevant = (_MODEM if modem else _APN).search(excerpt)
        if relevant:
            if not roaming and not modem and not _APN.search(section):
                lines = [line.strip() for line in excerpt.splitlines() if line.strip()]
                selected = []
                for index, line in enumerate(lines):
                    if _APN.search(line):
                        selected.append(line)
                        if line.endswith(":") and index + 1 < len(lines):
                            selected.append(lines[index + 1])
                excerpt = "\n".join(dict.fromkeys(selected))
            source = " · ".join(dict.fromkeys(part for part in (title, section) if part))
            block = f"Из справочника Мотива «{source}»\n{excerpt}"
            if block not in excerpts:
                excerpts.append(block)

    if excerpts:
        return "\n\n".join(excerpts[:2]), "found", min(len(excerpts), 2)
    if roaming:
        return f"В справочнике Мотива не нашлось подтверждённых условий роуминга для страны «{country}».", "no_match", 0
    return "В справочнике Мотива не нашлось подходящей инструкции по этим настройкам.", "no_match", 0
