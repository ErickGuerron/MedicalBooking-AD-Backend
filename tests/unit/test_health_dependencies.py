"""/health/dependencies always answers 200 and reports each backend dependency as up, down or
not_configured. Results are cached for 5 seconds and never carry driver messages or secrets.
"""

from __future__ import annotations

import pytest

from medicalbooking.app import create_app
from medicalbooking.config import Settings
from medicalbooking.shared.presentation import health

FAKE_HOST = "fake-sql-host.internal"
FAKE_PASSWORD = "p4ss-FAKE-value"


def _client(**overrides):
    settings = Settings(_env_file=None, sqlserver_port=1, sqlserver_database="unused", **overrides)
    return create_app(settings).test_client()


def _all_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "_check_sql", lambda: "up")
    monkeypatch.setattr(health, "_check_supabase", lambda: "up")
    monkeypatch.setattr(health, "_check_mongo", lambda: "up")


def test_unconfigured_replicas_are_reported_and_sql_down_degrades() -> None:
    response = _client().get("/health/dependencies")

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "degraded",
        "checks": {"sql": "down", "supabase": "not_configured", "mongo": "not_configured"},
    }


def test_all_dependencies_up_is_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _all_up(monkeypatch)

    response = _client().get("/health/dependencies")

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "ok",
        "checks": {"sql": "up", "supabase": "up", "mongo": "up"},
    }


def test_one_failing_check_is_down_and_the_others_are_unaffected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _all_up(monkeypatch)

    def _broken() -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(health, "_check_mongo", _broken)

    response = _client().get("/health/dependencies")

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "degraded",
        "checks": {"sql": "up", "supabase": "up", "mongo": "down"},
    }


def test_not_configured_does_not_degrade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "_check_sql", lambda: "up")
    monkeypatch.setattr(health, "_check_supabase", lambda: "not_configured")
    monkeypatch.setattr(health, "_check_mongo", lambda: "not_configured")

    response = _client().get("/health/dependencies")

    assert response.get_json() == {
        "status": "ok",
        "checks": {"sql": "up", "supabase": "not_configured", "mongo": "not_configured"},
    }


def test_repeated_calls_within_five_seconds_use_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"sql": 0, "supabase": 0, "mongo": 0}

    def _counting(name: str):
        def _check() -> str:
            calls[name] += 1
            return "up"

        return _check

    monkeypatch.setattr(health, "_check_sql", _counting("sql"))
    monkeypatch.setattr(health, "_check_supabase", _counting("supabase"))
    monkeypatch.setattr(health, "_check_mongo", _counting("mongo"))
    client = _client()

    for _ in range(3):
        assert client.get("/health/dependencies").status_code == 200

    assert calls == {"sql": 1, "supabase": 1, "mongo": 1}


def test_cache_expires_after_five_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"count": 0}
    clock = {"now": 1000.0}

    def _check() -> str:
        calls["count"] += 1
        return "up"

    monkeypatch.setattr(health, "_check_sql", _check)
    monkeypatch.setattr(health, "_check_supabase", lambda: "up")
    monkeypatch.setattr(health, "_check_mongo", lambda: "up")
    monkeypatch.setattr(health.time, "monotonic", lambda: clock["now"])
    client = _client()

    client.get("/health/dependencies")
    clock["now"] += 4.0
    client.get("/health/dependencies")
    clock["now"] += 2.0
    client.get("/health/dependencies")

    assert calls["count"] == 2


def test_driver_messages_never_reach_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_message = f"login failed for user sa at {FAKE_HOST} password={FAKE_PASSWORD}"

    def _leaky() -> str:
        raise ConnectionError(secret_message)

    monkeypatch.setattr(health, "_check_sql", _leaky)
    monkeypatch.setattr(health, "_check_supabase", lambda: "up")
    monkeypatch.setattr(health, "_check_mongo", lambda: "up")

    response = _client().get("/health/dependencies")
    text = response.get_data(as_text=True)

    assert response.status_code == 200
    assert response.get_json()["checks"]["sql"] == "down"
    assert FAKE_HOST not in text
    assert FAKE_PASSWORD not in text
    assert "ConnectionError" not in text


def test_dependencies_endpoint_needs_no_authentication() -> None:
    response = _client().get("/health/dependencies")

    assert response.status_code == 200
