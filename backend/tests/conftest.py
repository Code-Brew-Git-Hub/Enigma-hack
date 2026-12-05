"""Tests never pick up live provider settings from the user's shell."""

import pytest


@pytest.fixture(autouse=True)
def isolated_provider_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("MODEL_PROVIDER", "auto")
    monkeypatch.setenv("BILLING_MODE", "simulator")
    monkeypatch.setenv("ENIGMA_STATE_DB", str(tmp_path / "operations.sqlite3"))
    for key in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY"):
        monkeypatch.delenv(key, raising=False)
