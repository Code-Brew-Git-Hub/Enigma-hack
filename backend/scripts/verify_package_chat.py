"""Capture package-card-v1 API examples on synthetic sessions, without network."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def verify():
    os.environ.update(BILLING_MODE="simulator", MODEL_PROVIDER="mock")
    from fastapi.testclient import TestClient
    from app import main

    steps = []
    audit = []

    class Capture(logging.Handler):
        def emit(self, record):
            audit.append(record.getMessage())

    handler = Capture()
    old_level = main.audit.level
    main.audit.addHandler(handler)
    main.audit.setLevel(logging.INFO)
    try:
        with TestClient(main.app) as client:
            def post(case, text, token="demo-package-positive", status=200, expected_card=False, value=None):
                response = client.post("/api/chat", json={"text": text},
                                       headers={"Authorization": "Bearer " + token})
                assert response.status_code == status, case
                data = ([json.loads(line) for line in response.text.splitlines()]
                        if status == 200 else response.json())
                if status == 200:
                    assert data[0]["type"] == "accepted", case
                    assert [row["seq"] for row in data] == list(range(1, len(data) + 1)), case
                    assert len({row["turn_id"] for row in data}) == 1, case
                    if expected_card:
                        assert data[-1]["cards"] == [{"type": "package", "title": "Остаток интернет-пакета",
                                                      "remaining_internet_bytes": value}], case
                        assert any("event=package_read " in line and f"turn_id={data[-1]['turn_id']} " in line
                                   for line in audit), case
                steps.append({"case": case, "fixture": token, "request": {"text": text},
                              "http_status": status, "response": data})
                return data

            for case, token, value in [("positive", "demo-package-positive", 2_500_000_000),
                                       ("zero", "demo-package-zero", 0), ("unavailable", "demo-missing", None)]:
                post(case, "Остаток пакета", token, expected_card=True, value=value)
            assert post("clarification", "Сколько осталось?")[-1]["decision"] == "clarify"
            with patch.object(main, "model_connection", side_effect=AssertionError("Follow-up called provider")):
                post("gigabytes", "Гигабайты", expected_card=True, value=2_500_000_000)
            overview = post("account_overview", "Баланс и остаток пакета")[-1]
            assert overview["decision"] == "self"
            assert [card["type"] for card in overview["cards"]] == ["balance", "package"]
            assert overview["cards"][0]["amount_kopecks"] is None
            assert overview["cards"][1]["remaining_internet_bytes"] == 2_500_000_000
            assert any("event=account_overview_read " in line and f"turn_id={overview['turn_id']} " in line
                       for line in audit)
            assert "1. Проверить остаток пакета" in post(
                "mixed_prompt", "Не работает интернет и остаток пакета")[-1]["message"]
            with patch.object(main, "model_connection", side_effect=AssertionError("Ordinal called provider")):
                post("mixed_package", "1", expected_card=True, value=2_500_000_000)
            async def unavailable(session):
                raise OSError("Synthetic source unavailable")
            with patch.object(main, "read_snapshot", unavailable):
                error = post("read_error", "Остаток пакета")[-1]
                assert error["type"] == "error" and error["code"] == "billing_unavailable"
            assert post("invalid_session", "Остаток пакета", "invalid", status=401)["error"]["code"] == "invalid_session"
    finally:
        main.audit.removeHandler(handler)
        main.audit.setLevel(old_level)

    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}
    def git(*args):
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True, env=git_env).strip()
    fingerprint = hashlib.sha256()
    for path in sorted((ROOT / "backend" / "app").rglob("*.py")):
        fingerprint.update(path.relative_to(ROOT).as_posix().encode())
        fingerprint.update(path.read_bytes())
    return {"revision": git("rev-parse", "HEAD"), "working_tree_dirty": bool(git("status", "--porcelain")),
            "backend_source_sha256": fingerprint.hexdigest(), "checked_at": datetime.now(timezone.utc).isoformat(),
            "mode": "simulator", "routing": "mock; clarification for known follow-ups",
            "transport": "FastAPI TestClient", "external_calls": 0, "steps": steps, "audit": audit}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify()
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Passed {len(result['steps'])} synthetic package API steps; report: {args.output}")
