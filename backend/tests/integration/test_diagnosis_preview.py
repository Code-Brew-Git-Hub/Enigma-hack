import json

from fastapi.testclient import TestClient

from app import main
from app.billing.simulator import diagnosis_preview_for
from app.session import resolve_demo_session


def test_preview_is_selected_by_session_and_labeled(caplog):
    client = TestClient(main.app)
    caplog.set_level("INFO", logger=main.audit.name)
    snapshots = []

    for token, status, reason, amount in (
        ("demo-diag-status-3", 3, 3, 5001),
        ("demo-diag-status-null", None, None, None),
    ):
        authorization = f"Bearer {token}"
        session = resolve_demo_session(authorization)
        assert session is not None
        preview = diagnosis_preview_for(session)
        assert preview is not None
        assert preview.snapshot.billing_status == status
        snapshots.append(preview.snapshot.model_dump(exclude={"billing_status"}))

        response = client.post(
            "/api/chat",
            headers={"Authorization": authorization},
            json={"text": "Не работает интернет"},
        )
        assert response.status_code == 200
        accepted, result = [json.loads(line) for line in response.text.splitlines()]
        assert result["mode"] == "diagnosis_preview"
        assert accepted["turn_id"] == result["turn_id"]
        card = result["cards"][0]
        diagnosis = result["diagnosis"]
        assert diagnosis == {
            "reason": reason,
            "checked_facts": (
                [{"field": "remaining_internet_bytes", "value": 0}]
                if status is None
                else [{"field": "billing_status", "value": 3}]
            ),
            "top_up_kopecks": amount,
            "next_step": None if status is None else "top_up_then_toggle_airplane_mode",
            "missing_fact": "billing_status" if status is None else None,
        }
        assert card["type"] == "diagnosis"
        assert card["reason"] == reason
        assert card["top_up_kopecks"] == amount
        if amount is None:
            assert "Статус списания недоступен" in card["next_step_text"]
            assert "₽" not in card["next_step_text"]
        else:
            assert "50,01 ₽" in card["next_step_text"]
            assert "авиарежим" in card["next_step_text"]
        assert f"event=diagnosis_preview turn_id={result['turn_id']}" in caplog.text
        assert token not in caplog.text

    assert snapshots[0] == snapshots[1]


def test_regular_balance_session_cannot_open_diagnosis_preview():
    response = TestClient(main.app).post(
        "/api/chat",
        headers={"Authorization": "Bearer demo-a"},
        json={"text": "Не работает интернет"},
    )
    assert response.status_code == 200
    result = json.loads(response.text.splitlines()[-1])
    assert result["type"] == "result"
    assert "mode" not in result
    assert "diagnosis" not in result
    assert not result["cards"]
