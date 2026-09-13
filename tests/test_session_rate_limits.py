from types import SimpleNamespace
from app.external.local_engine.ai import session_health as health


def test_limit_is_run_local_and_only_unexpired_state_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "_STATE_FILE", tmp_path / "limits.json")
    monkeypatch.setattr(health, "_loaded", False)
    monkeypatch.setattr(health, "_disabled", set())
    monkeypatch.setattr(health, "_resets", {})
    now = [1000.0]
    monkeypatch.setattr(health.time, "time", lambda: now[0])
    model = SimpleNamespace(base_url="https://provider.invalid/v1", rate_limit_group="", model="fast", name="fast")
    other = SimpleNamespace(base_url=model.base_url, rate_limit_group="", model="heavy", name="heavy")
    assert not health.rate_limited_for_run(model)
    health.remember_rate_limit(model, 30)
    assert health.rate_limited_for_run(model)
    assert not health.rate_limited_for_run(other)
    now[0] = 1031
    assert health.rate_limited_for_run(model)
    monkeypatch.setattr(health, "_loaded", False)
    monkeypatch.setattr(health, "_disabled", set())
    monkeypatch.setattr(health, "_resets", {})
    assert not health.rate_limited_for_run(model)
