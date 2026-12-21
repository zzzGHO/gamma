"""Custom per-model context windows and output caps on a connection."""

import pytest

from conftest import account_of, login, make_user
from gamma import ai_catalog, ai_settings


@pytest.fixture(scope="module")
def owner():
    make_user("limits_owner", "limpw123")
    return login("limits_owner", "limpw123")


def test_model_limits_are_saved_and_used(owner):
    r = owner.post("/api/ai/providers", json={
        "protocol": "openai", "api_key": "sk-limits-test-1234",
        "base_url": "https://llm.example.org/v1", "models": "m1, m2",
        "model_limits": {
            "m1": {"context_window": 128000, "max_output": 16384},
            "m2": {"context_window": 32000},
        },
    })
    assert r.status_code == 200, r.text
    entry = next(p for p in r.json()["providers"] if p["base_url"] == "https://llm.example.org/v1")
    assert entry["model_limits"] == {
        "m1": {"context_window": 128000, "max_output": 16384},
        "m2": {"context_window": 32000},
    }
    info = owner.get("/api/ai/model-info", params={"model": f"{entry['id']}:m1"}).json()
    assert info["context_window"] == 128000 and info["source"] == "configured"
    rt = ai_settings.ai_runtime(account_of("limits_owner"))
    conf = rt["providers"][entry["id"]]
    assert ai_catalog.reply_cap(conf, "m1") == 16384
    assert ai_catalog.output_limit(conf, "m2") == 0
    # A model removed from the connection takes its overrides with it.
    r = owner.put(f"/api/ai/providers/{entry['id']}", json={"models": "m1"})
    assert r.status_code == 200, r.text
    edited = next(p for p in r.json()["providers"] if p["id"] == entry["id"])
    assert edited["model_limits"] == {"m1": {"context_window": 128000, "max_output": 16384}}
    owner.delete(f"/api/ai/providers/{entry['id']}")


def test_model_limits_are_validated_and_can_be_cleared(owner):
    r = owner.post("/api/ai/providers", json={
        "protocol": "openai", "api_key": "sk-limits-test-5678",
        "base_url": "https://llm.example.org/v2", "models": "m1",
    })
    assert r.status_code == 200, r.text
    pid = next(p["id"] for p in r.json()["providers"] if p["base_url"] == "https://llm.example.org/v2")
    assert owner.put(f"/api/ai/providers/{pid}",
                     json={"model_limits": {"m1": {"max_output": -1}}}).status_code == 400
    assert owner.put(f"/api/ai/providers/{pid}",
                     json={"model_limits": {"m1": {"context_window": 128000}}}).status_code == 200
    cleared = owner.put(f"/api/ai/providers/{pid}", json={"model_limits": {}})
    assert cleared.status_code == 200
    entry = next(p for p in cleared.json()["providers"] if p["id"] == pid)
    assert entry["model_limits"] == {}
    owner.delete(f"/api/ai/providers/{pid}")
