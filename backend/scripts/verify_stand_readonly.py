"""Read-only live acceptance: only POST /oauth/token and GET /profile are allowed."""

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from fastapi.testclient import TestClient
from app import main
from app.billing.stand import STAND_URL


@contextmanager
def capture_audit():
    messages = []

    class Capture(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    handler = Capture()
    old_level = main.audit.level
    main.audit.addHandler(handler)
    main.audit.setLevel(logging.INFO)
    try:
        yield messages
    finally:
        main.audit.removeHandler(handler)
        main.audit.setLevel(old_level)


def settings():
    values = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() in ("MOTIV_CLIENT_ID", "MOTIV_CLIENT_SECRET"):
                values[name.strip()] = value.strip().strip("\"'")
    for name in ("MOTIV_CLIENT_ID", "MOTIV_CLIENT_SECRET"):
        if os.getenv(name):
            values[name] = os.environ[name]
        if not values.get(name):
            raise ValueError("Missing local team credentials")
    return values


def verify(all_eight=False, provider="mock"):
    config = settings()
    # Some managed shells export a partial GIT_CONFIG_* pair to child Python.
    # Read repository metadata without those transient command-line overrides.
    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}
    revision = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True, env=git_env).strip()
    dirty = bool(subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"], text=True, env=git_env).strip())
    fingerprint = hashlib.sha256()
    for path in sorted((ROOT / "backend" / "app").rglob("*.py")):
        fingerprint.update(path.relative_to(ROOT).as_posix().encode())
        fingerprint.update(path.read_bytes())
    rows = []
    logging.getLogger("httpx").setLevel(logging.WARNING)
    env = {"BILLING_MODE": "stand", "MODEL_PROVIDER": provider, "MODEL_BASE_URL": "", "MODEL_NAME": "", "MODEL_API_KEY": ""}
    # Subscriber IDs/password are the public fixtures from the participant kit.
    with httpx.Client(base_url=STAND_URL, timeout=15, follow_redirects=False) as auth, patch.dict(os.environ, env), TestClient(main.app) as app, capture_audit() as logs:
        for index in range(1, 9 if all_eight else 2):
            token_response = auth.post("/oauth/token", auth=(config["MOTIV_CLIENT_ID"], config["MOTIV_CLIENT_SECRET"]),
                                       data={"grant_type": "password", "username": f"900000000{index}", "password": "motiv2026"})
            if token_response.status_code != 200:
                raise RuntimeError("Team/subscriber authentication failed")
            token = token_response.json()["access_token"]
            log_start = len(logs)
            response = app.post("/api/chat", json={"text": "Не работает интернет"},
                                headers={"Authorization": "Bearer " + token})
            if response.status_code != 200:
                raise RuntimeError("Chat profile read failed")
            events = [json.loads(line) for line in response.text.splitlines()]
            result = events[-1]
            diagnosis = result.get("diagnosis", {})
            if result.get("mode") != "stand" or len(result.get("cards", [])) != 1:
                raise RuntimeError("Invalid stand result")
            if diagnosis.get("reason") != index:
                raise RuntimeError(f"Unexpected diagnosis for fixture {index}")
            if any(event["turn_id"] != result["turn_id"] for event in events):
                raise RuntimeError("Turn mismatch")
            if [event["type"] for event in events] != ["accepted", "progress", "result"]:
                raise RuntimeError("Unexpected NDJSON order")
            if [event["seq"] for event in events] != [1, 2, 3]:
                raise RuntimeError("Unexpected NDJSON sequence")
            facts = {fact["field"]: fact["value"] for fact in diagnosis["checked_facts"]}
            expected_amount = None
            if index == 3:
                expected_amount = facts["subscription_fee_kopecks"] - facts["balance_kopecks"] + 1
            elif index == 5:
                expected_amount = -facts["balance_kopecks"] + 1000
            if diagnosis["top_up_kopecks"] != expected_amount:
                raise RuntimeError("Money formula mismatch")
            if result["cards"][0]["top_up_kopecks"] != expected_amount:
                raise RuntimeError("Card amount mismatch")
            audit_events = ["billing_snapshot_read", "diagnosis_calculated"]
            for event in audit_events:
                matches = [line for line in logs[log_start:] if f"event={event} " in line
                           and f"turn_id={result['turn_id']} " in line and "mode=stand" in line
                           and f"routing={provider}" in line]
                if len(matches) != 1:
                    raise RuntimeError("Missing correlated audit event")
            rows.append({"fixture": index, "reason": diagnosis["reason"],
                         "top_up_kopecks": diagnosis["top_up_kopecks"],
                         "missing_fact": diagnosis["missing_fact"], "turn_id": result["turn_id"],
                         "next_step": diagnosis["next_step"], "audit_events": audit_events, "status": "passed"})
    return {"revision": revision, "dirty": dirty, "backend_source_sha256": fingerprint.hexdigest(),
            "checked_at": datetime.now(timezone(timedelta(hours=5))).isoformat(),
            "mode": "stand", "routing": provider, "transport": "FastAPI TestClient + live GET /profile",
            "allowed_external_calls": ["POST /oauth/token", "GET /profile"], "checks": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-eight", action="store_true", help="Read the eight public fixtures from the kit")
    parser.add_argument("--provider", choices=["mock", "gigachat"], default="mock",
                        help="Real GigaChat is opt-in; mock remains the default")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = verify(args.all_eight, args.provider)
    except Exception as error:
        print("Read-only verification failed: " + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
