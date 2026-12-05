"""GigaChat v1 adapter; no prompts, credentials or response text are logged."""

import asyncio
import base64
import hashlib
from http.cookiejar import CookieJar, DefaultCookiePolicy
import json
import math
import os
from pathlib import Path
import ssl
from time import monotonic, time
from typing import get_args
from urllib.parse import urlencode
from uuid import uuid4
from weakref import WeakKeyDictionary

import httpx

from .dialogue.intents import Goal, Intent, SCOPE_REPLIES
from .dialogue.routing import RequestSlots

API_URL = "https://api.giga.chat/v1/"
AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
_auth_cache = {}


def setting(name, default=""):
    if name in os.environ:
        return os.environ[name].strip()
    path = Path(__file__).resolve().parents[2] / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return value.strip().strip("\"'")
    return default


class GigaChatAuth(httpx.Auth):
    def __init__(self, credentials, scope):
        self._credentials = credentials
        self.scope = scope
        self._cached = None
        self._locks = WeakKeyDictionary()

    async def async_auth_flow(self, request):
        if (request.url.scheme != "https" or request.url.port not in (None, 443)
                or request.url.host != "api.giga.chat"
                or (request.method, request.url.path) not in (("POST", "/v1/chat/completions"), ("GET", "/v1/models"))):
            raise httpx.RequestError("Unsupported GigaChat destination", request=request)
        loop = asyncio.get_running_loop()
        lock = self._locks.setdefault(loop, asyncio.Lock())
        for attempt in range(2):
            async with lock:
                if self._cached is None or self._cached[1] <= monotonic() + 30:
                    auth_request = httpx.Request("POST", AUTH_URL, headers={
                        "Authorization": "Basic " + self._credentials,
                        "RqUID": str(uuid4()), "Accept": "application/json",
                        "Content-Type": "application/x-www-form-urlencoded",
                    }, content=urlencode({"scope": self.scope}),
                        extensions={"timeout": request.extensions.get("timeout", {
                            "connect": 8, "read": 8, "write": 8, "pool": 8})})
                    auth_response = yield auth_request
                    await auth_response.aread()
                    auth_response.raise_for_status()
                    try:
                        data = auth_response.json()
                        token = data["access_token"]
                        expires = float(data["expires_at"])
                        if expires > 100_000_000_000:
                            expires /= 1000  # API deployments can use milliseconds.
                        remaining = expires - time()
                        if (not isinstance(token, str) or not token or any(c.isspace() for c in token)
                                or not math.isfinite(remaining) or remaining <= 30):
                            raise ValueError()
                    except (ValueError, KeyError, TypeError):
                        raise httpx.ProtocolError("Invalid GigaChat token response", request=request) from None
                    self._cached = (token, monotonic() + min(remaining, 1800))
                token = self._cached[0]
            request.headers["Authorization"] = "Bearer " + token
            response = yield request
            if response.status_code != 401:
                return
            await response.aread()
            if self._cached is not None and self._cached[0] == token:
                self._cached = None
            if attempt == 1:
                return


PARSE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["requests"],
    "properties": {"scope_reply": {"type": "string", "enum": list(SCOPE_REPLIES)},
                   "requests": {"type": "array", "minItems": 1, "maxItems": 3, "items": {
        "type": "object", "additionalProperties": False, "required": ["intent", "goal", "slots"],
        "properties": {
            "intent": {"type": "string", "enum": list(get_args(Intent))},
            "goal": {"type": "string", "enum": list(get_args(Goal))},
            "slots": {"type": "object", "additionalProperties": False, "properties": {
                name: {"type": field["type"], "maxLength": field["maxLength"]}
                for name, field in RequestSlots.model_json_schema()["properties"].items()
            }},
        },
    }}},
}


class GigaChatClient(httpx.AsyncClient):
    async def post(self, url, **kwargs):
        if url != "chat/completions":
            raise ValueError("Only chat completions are supported")
        payload = dict(kwargs.get("json", {}))
        payload.update(temperature=0.01, max_tokens=512, stream=False)
        if self.structured:
            payload["response_format"] = {"type": "json_schema", "schema": PARSE_SCHEMA, "strict": False}
        kwargs["json"] = payload
        return await super().post(url, **kwargs)


def connection():
    credentials = setting("GIGACHAT_CREDENTIALS")
    if credentials.startswith("Basic "):
        credentials = credentials[6:]
    try:
        if not credentials:
            raise ValueError()
        base64.b64decode(credentials, validate=True)
    except (ValueError, base64.binascii.Error):
        raise ValueError("Configure GIGACHAT_CREDENTIALS locally") from None
    scope = setting("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
    if scope not in ("GIGACHAT_API_PERS", "GIGACHAT_API_B2B", "GIGACHAT_API_CORP"):
        raise ValueError("Invalid GigaChat scope")
    name = setting("GIGACHAT_MODEL", "GigaChat-3-Ultra")
    if not name or len(name) > 100:
        raise ValueError("Invalid GigaChat model")
    timeout = float(setting("GIGACHAT_TIMEOUT_SECONDS", "8"))
    if not math.isfinite(timeout) or not 1 <= timeout <= 20:
        raise ValueError("GigaChat timeout must be between 1 and 20 seconds")
    structured = setting("GIGACHAT_STRUCTURED", "1")
    if structured not in ("0", "1"):
        raise ValueError("GIGACHAT_STRUCTURED must be 0 or 1")
    try:
        context = ssl.create_default_context()
        ca_bundle = setting("GIGACHAT_CA_BUNDLE")
        if ca_bundle:
            path = Path(ca_bundle).expanduser()
            if not path.is_absolute():
                path = Path(__file__).resolve().parents[2] / path
            context.load_verify_locations(cafile=path)
    except OSError:
        raise ValueError("Invalid GIGACHAT_CA_BUNDLE") from None
    key = hashlib.sha256((credentials + "\0" + scope).encode()).hexdigest()
    auth = _auth_cache.setdefault(key, GigaChatAuth(credentials, scope))
    metrics = {"chat_calls": 0, "oauth_calls": 0, "usage": {}, "http_status": None}

    async def record_request(request):
        if request.url.path == "/api/v2/oauth":
            metrics["oauth_calls"] += 1
        elif request.url.path == "/v1/chat/completions":
            metrics["chat_calls"] += 1
            metrics["http_status"] = None
            metrics["usage"] = {}
            metrics.pop("returned_model", None)

    async def record(response):
        if response.request.url.path == "/api/v2/oauth":
            metrics["oauth_http_status"] = response.status_code
            return
        if response.request.url.path != "/v1/chat/completions":
            return
        metrics["http_status"] = response.status_code
        await response.aread()
        if response.status_code == 200:
            try:
                data = response.json()
                metrics["usage"] = {k: v for k, v in data.get("usage", {}).items()
                                    if k in ("prompt_tokens", "completion_tokens", "total_tokens", "precached_prompt_tokens")
                                    and type(v) is int and v >= 0}
                metrics["returned_model"] = str(data.get("model", ""))[:100]
            except (ValueError, TypeError, AttributeError):
                pass

    client = GigaChatClient(base_url=API_URL, auth=auth, verify=context, timeout=timeout,
                           follow_redirects=False, event_hooks={"request": [record_request], "response": [record]},
                           cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])))
    client.structured = structured == "1"
    return client, name, metrics
