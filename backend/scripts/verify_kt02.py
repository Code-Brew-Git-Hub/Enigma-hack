"""Reproducible server acceptance on synthetic data and a mock model."""

import argparse
import hashlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient
from app import main


class Records(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def verify():
    fingerprint = hashlib.sha256()
    for path in sorted((ROOT / "backend" / "app").rglob("*.py")):
        fingerprint.update(path.relative_to(ROOT).as_posix().encode())
        fingerprint.update(path.read_bytes())
    report = {
        "checked_at": datetime.now(timezone(timedelta(hours=5))).isoformat(),
        "revision": git("rev-parse", "HEAD"),
        "working_tree_dirty": bool(git("status", "--porcelain")),
        "backend_source_sha256": fingerprint.hexdigest(),
        "billing": "simulator", "routing": "mock", "transport": "FastAPI TestClient",
        "scope": "Server only; excludes WebView, external model, stand and Compose",
        "checks": [],
    }
    records = Records()
    old_level = main.audit.level
    main.audit.addHandler(records)
    main.audit.setLevel(logging.INFO)
    model_env = {name: "" for name in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY")}
    model_env["MODEL_PROVIDER"] = "mock"
    try:
        with patch.dict(os.environ, model_env), TestClient(main.app) as client:
            for session, text, amount, diagnosis in [
                ("demo-a", "баланс", 0, False),
                ("demo-b", "баланс", 30000, False),
                ("demo-diag-status-3", "Привет, инет с утра не грузит!", 5001, True),
                ("demo-diag-balance-310", "Привет, инет с утра не грузит!", 4001, True),
                ("demo-diag-status-null", "Привет, инет с утра не грузит!", None, True),
            ]:
                start = len(records.messages)
                response = client.post("/api/chat", json={"text": text},
                                       headers={"Authorization": "Bearer " + session})
                require(response.status_code == 200, "Expected HTTP 200")
                require(response.headers["content-type"].startswith("application/x-ndjson"), "Expected NDJSON")
                events = [json.loads(line) for line in response.text.splitlines()]
                require([e["type"] for e in events] == ["accepted", "progress", "result"], "Unexpected events")
                require([e["seq"] for e in events] == [1, 2, 3], "Unexpected sequence")
                turn_id = events[0]["turn_id"]
                require(all(e["turn_id"] == turn_id for e in events), "Turn mismatch")
                result = events[-1]
                require(len(result["cards"]) == 1, "Expected one card")
                card = result["cards"][0]
                logs = records.messages[start:]
                expected_events = ["balance_read"]
                if diagnosis:
                    expected_events = ["billing_snapshot_read", "diagnosis_calculated"]
                    value = result["diagnosis"]
                    require(value["top_up_kopecks"] == card["top_up_kopecks"] == amount, "Incorrect amount")
                    if amount is None:
                        require(all(key in value and value[key] is None for key in (
                            "reason", "top_up_kopecks", "next_step")), "Expected explicit nulls")
                        require(value["missing_fact"] == "billing_status", "Expected missing status")
                        require(card["reason"] is None, "Unexpected diagnosis card reason")
                    else:
                        require(value["reason"] == card["reason"] == 3, "Incorrect diagnosis")
                        require(value["next_step"] == "top_up_then_toggle_airplane_mode", "Incorrect step")
                        require(value["missing_fact"] is None, "Unexpected missing fact")
                else:
                    require(card["amount_kopecks"] == amount, "Incorrect balance")
                for event in expected_events:
                    matches = [line for line in logs if f"event={event} " in line and f"turn_id={turn_id} " in line]
                    require(len(matches) == 1 and "routing=mock" in matches[0], "Missing correlated mock audit event")
                report["checks"].append({"case": session, "status": "passed", "amount_kopecks": amount,
                                         "turn_id": turn_id, "audit_events": expected_events})
            with patch.object(main, "route_text") as route, patch.object(main, "read_balance") as balance, patch.object(main, "read_snapshot") as snapshot:
                for headers in ({}, {"Authorization": "Bearer invalid"}):
                    response = client.post("/api/chat", json={"text": "баланс"}, headers=headers)
                    require(response.status_code == 401, "Expected HTTP 401")
                    require(response.json()["error"]["code"] == "invalid_session", "Incorrect session error")
                require(not route.called and not balance.called and not snapshot.called, "Invalid session reached model/billing")
                report["checks"].append({"case": "missing_and_invalid_session", "status": "passed", "http": 401})
    finally:
        main.audit.removeHandler(records)
        main.audit.setLevel(old_level)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional local JSON report path")
    args = parser.parse_args()
    try:
        result = verify()
    except Exception as error:
        # Do not dump request objects, environment values or provider responses.
        print("KT-02 verification failed: " + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
    serialized = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
