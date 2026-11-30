"""While Supabase or MongoDB is unreachable, the API answers 503 DEPENDENCY_UNAVAILABLE.

The response carries a stable code and a generic detail. Driver messages (hosts, credentials)
never reach the client, and errors that are not connection failures keep their 500 behavior.
"""

from __future__ import annotations

import psycopg
import pymongo.errors
import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError

from medicalbooking.app import create_app
from medicalbooking.config import Settings
from medicalbooking.shared.infrastructure.read_only import DEPENDENCY_DETAIL

FAKE_HOST = "db.fake-supabase-host.internal"
FAKE_PASSWORD = "s3cret-fake-pass"


def _app_raising(error: BaseException) -> Flask:
    settings = Settings(_env_file=None, sqlserver_port=1, sqlserver_database="unused")
    app = create_app(settings)
    app.config["TESTING"] = False

    def _raise() -> None:
        raise error

    app.add_url_rule("/probe", "probe", _raise, methods=["GET"])
    return app


def test_a_supabase_connection_failure_answers_503_dependency_unavailable() -> None:
    error = psycopg.OperationalError(f"connection to {FAKE_HOST} failed: password={FAKE_PASSWORD}")

    response = _app_raising(error).test_client().get("/probe")

    assert response.status_code == 503
    body = response.get_json()
    assert body["code"] == "DEPENDENCY_UNAVAILABLE"
    assert body["detail"] == DEPENDENCY_DETAIL


def test_a_mongodb_server_selection_timeout_answers_503_dependency_unavailable() -> None:
    error = pymongo.errors.ServerSelectionTimeoutError(f"{FAKE_HOST}:27017: timed out")

    response = _app_raising(error).test_client().get("/probe")

    assert response.status_code == 503
    body = response.get_json()
    assert body["code"] == "DEPENDENCY_UNAVAILABLE"
    assert body["detail"] == DEPENDENCY_DETAIL


def test_driver_messages_never_reach_the_client() -> None:
    error = psycopg.OperationalError(f"connection to {FAKE_HOST} failed: password={FAKE_PASSWORD}")

    response = _app_raising(error).test_client().get("/probe")

    text = response.get_data(as_text=True)
    assert FAKE_HOST not in text
    assert FAKE_PASSWORD not in text


def test_a_sql_server_outage_still_answers_read_only_mode() -> None:
    error = OperationalError("SELECT 1", {}, Exception("08S01 connection lost"))

    response = _app_raising(error).test_client().get("/probe")

    assert response.status_code == 503
    assert response.get_json()["code"] == "READ_ONLY_MODE"


def test_a_plain_runtime_error_still_answers_500() -> None:
    response = _app_raising(RuntimeError("boom")).test_client().get("/probe")

    assert response.status_code == 500
    assert response.get_json().get("code") is None


@pytest.mark.parametrize(
    "error",
    [
        psycopg.ProgrammingError("syntax error"),
        pymongo.errors.PyMongoError("generic mongo failure"),
    ],
)
def test_non_connection_driver_errors_still_answer_500(error: BaseException) -> None:
    response = _app_raising(error).test_client().get("/probe")

    assert response.status_code == 500
    assert response.get_json().get("code") is None
