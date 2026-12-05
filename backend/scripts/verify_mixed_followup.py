"""Verify session-bound mixed-request selection using only local adapters."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def verify():
    os.environ.update(BILLING_MODE="simulator", MODEL_PROVIDER="mock")
    from fastapi.testclient import TestClient
    from app.main import app

    steps = []
    audit = []

    class Capture(logging.Handler):
        def emit(self, record):
            audit.append(record.getMessage())

    logger = logging.getLogger("uvicorn.error")
    previous_level = logger.level
    handler = Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        with TestClient(app) as client:
            def post(label, text, token="demo-a", local_choice=False):
                response = client.post("/api/chat", json={"text": text},
                                       headers={"Authorization": "Bearer " + token})
                assert response.status_code == 200, label
                events = [json.loads(line) for line in response.text.splitlines()]
                assert events[0]["type"] == "accepted", label
                assert [row["seq"] for row in events] == list(range(1, len(events) + 1)), label
                assert len({row["turn_id"] for row in events}) == 1, label
                turn_id = events[0]["turn_id"]
                if local_choice:
                    assert any("event=routing_finished " in line and f"turn_id={turn_id} " in line
                               and "routing=clarification" in line for line in audit), label
                steps.append({"case": label, "fixture": token, "text": text,
                              "local_choice": local_choice, "events": events})
                return events[-1]

            mixed = "Баланс и не работает интернет"
            prompt = post("prompt", mixed)
            assert "1. Проверить баланс" in prompt["message"]
            assert "2. Проверить, почему пропал интернет" in prompt["message"]
            assert "diagnosis" in post("choose_second", "2", local_choice=True)
            assert post("choice_consumed", "1")["cards"] == []
            prompt = post("prompt_again", mixed)
            assert post("out_of_range", "3", local_choice=True)["message"] == prompt["message"]
            assert post("foreign_session", "1", "demo-b")["cards"] == []
            assert post("choose_first", "первый", local_choice=True)["cards"][0]["amount_kopecks"] == 0
            post("before_new_topic", mixed)
            assert post("new_topic", "Баланс")["cards"][0]["amount_kopecks"] == 0
            assert post("old_choice_after_new_topic", "2")["cards"] == []
            post("charge_prompt", "Баланс и почему списали 79 ₽ вчера?", "demo-charge")
            result = post("charge_selected", "второй", "demo-charge", local_choice=True)
            assert result["charge"]["status"] == "choose_operation"
            assert {row["amount_kopecks"] for row in result["charge"]["choices"]} == {7900}
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)

    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}
    def git(*args):
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True, env=git_env).strip()
    fingerprint = hashlib.sha256()
    for path in sorted((ROOT / "backend" / "app").rglob("*.py")):
        fingerprint.update(path.relative_to(ROOT).as_posix().encode())
        fingerprint.update(path.read_bytes())
    return {"revision": git("rev-parse", "HEAD"), "working_tree_dirty": bool(git("status", "--porcelain")),
            "backend_source_sha256": fingerprint.hexdigest(), "checked_at": datetime.now(timezone.utc).isoformat(),
            "mode": "simulator", "routing": "mock; clarification for pending ordinal replies",
            "transport": "FastAPI TestClient", "external_calls": 0, "steps": steps, "audit": audit}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify()
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Passed {len(result['steps'])} local API steps; report: {args.output}")
