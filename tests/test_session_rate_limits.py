import json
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


def test_startup_check_switches_off_limited_and_dead_routes_only(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "_STATE_FILE", tmp_path / "limits.json")
    monkeypatch.setattr(health, "_loaded", False)
    monkeypatch.setattr(health, "_disabled", set())
    monkeypatch.setattr(health, "_resets", {})
    monkeypatch.setattr(health, "_dead", {})
    monkeypatch.setattr(health, "_startup_checked", False)

    def model(name):
        return SimpleNamespace(base_url=f"https://{name}.invalid/v1", rate_limit_group="", model=name,
                               name=name, provider="openai_compatible", api_key_env="", api_key="")

    models = {"fast": model("fast"), "gemini": model("gemini"), "heavy": model("heavy"), "cf": model("cf")}
    outcomes = {"fast": ("limited", "429 tokens per day", 600.0), "gemini": ("dead", "HTTP 401", 0.0),
                "heavy": ("transient", "timeout", 0.0), "cf": ("ok", "", 0.0)}
    monkeypatch.setattr(health, "_probe_outcome", lambda m, budget: outcomes[m.model])
    config = SimpleNamespace(model_for=lambda role: models.get(role))
    lines = []
    states = health.startup_health_check(config, ["fast", "gemini", "heavy", "cf"], log=lines.append)

    assert states == {"fast": "limited", "gemini": "dead", "heavy": "transient", "cf": "ok"}
    assert health.rate_limited_for_run(models["fast"]) and health.rate_limited_for_run(models["gemini"])
    assert not health.rate_limited_for_run(models["heavy"]) and not health.rate_limited_for_run(models["cf"])
    # Only the rate limit carries a clock worth keeping for the next process.
    assert list(json.loads((tmp_path / "limits.json").read_text()).keys()) == ["https://fast.invalid/v1|fast"]
    assert "heavy -> cf" in lines[-1]
