"""Exercise synthetic charge/handoff HTTP scenarios without external services."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import os
import subprocess
import sys

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def verify(client):
    steps = []

    def post(label, body, token="demo-charge", expected=200):
        response = client.post("/api/chat", json=body, headers={"Authorization": "Bearer " + token})
        assert response.status_code == expected, label
        data = [json.loads(line) for line in response.text.splitlines()] if expected == 200 else response.json()
        steps.append({"label": label, "fixture": token, "request": body, "http_status": response.status_code, "response": data})
        if expected != 200:
            assert data["error"]["code"] == "invalid_session"
            return data
        assert data[0]["type"] == "accepted"
        assert [row["seq"] for row in data] == list(range(1, len(data) + 1))
        assert len({row["turn_id"] for row in data}) == 1
        if data[-1]["type"] == "result":
            assert data[-1]["mode"] == "simulator"
        return data[-1]

    def choose(result):
        state = result["charge"]
        return {"charge_selection": {"choice_set_id": state["choice_set_id"], "operation_id": state["choices"][1]["id"]}}

    query = {"text": "Почему списали 79 ₽ вчера?"}
    choices = post("list", query)
    assert choices["charge"]["status"] == "choose_operation"
    picked = post("choose_second", choose(choices))
    assert picked["charge"]["status"] == "matched"
    assert choices["charge"]["choices"][1]["description"] in picked["message"]
    assert picked["turn_id"] != choices["turn_id"]
    assert post("duplicate_click", choose(choices))["charge"]["status"] == "invalid_selection"
    old = post("old_list", query)
    current = post("refreshed_list", query)
    assert old["charge"]["choice_set_id"] != current["charge"]["choice_set_id"]
    assert post("stale_pair", choose(old))["charge"]["status"] == "invalid_selection"
    foreign = post("foreign_session", choose(current), "demo-b")
    assert foreign["charge"] == {"status": "invalid_selection", "choices": []}
    assert post("current_pair", choose(current))["charge"]["status"] == "matched"
    assert post("empty_period", query, "demo-charge-empty")["charge"]["status"] == "empty_period"
    assert post("read_error", query, "demo-charge-error")["code"] == "charge_read_failed"
    for token, status in [("demo-handoff-accepted", "accepted"), ("demo-handoff-rejected", "rejected"), ("demo-handoff-timeout", "unknown")]:
        first = post("handoff_" + status, {"text": "Верните 79 ₽"}, token)
        repeated = post("repeat_" + status, {"text": "Верните 79 ₽"}, token)
        assert first["handoff"]["status"] == status
        assert repeated["handoff"] == first["handoff"]
        assert ("id" in first["handoff"]) == (status == "accepted")
    post("invalid_session", query, "invalid", expected=401)
    return steps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", help="Optional running simulator URL; launch it from this same checkout")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.base_url:
        with httpx.Client(base_url=args.base_url, timeout=10, follow_redirects=False) as client:
            steps = verify(client)
        transport = "HTTP to separately started simulator from this checkout"
    else:
        os.environ["MODEL_PROVIDER"] = "mock"
        os.environ["BILLING_MODE"] = "simulator"
        from app.main import app
        with TestClient(app) as client:
            steps = verify(client)
        transport = "FastAPI TestClient"
    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "runner_revision": subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip(),
        "runner_dirty": bool(subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"], text=True).strip()),
        "transport": transport, "mode": "simulator", "routing": "mock",
        "external_effects": False, "steps": steps,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Passed {len(steps)} synthetic HTTP steps; report: {args.output}")


if __name__ == "__main__":
    main()
