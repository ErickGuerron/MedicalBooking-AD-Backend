"""Liveness, readiness and dependency probes.

Liveness never touches dependencies. Readiness checks the database and reports
only a status, never connection details or clinical data. Dependencies reports
which backend dependency is reachable, cached for a few seconds so polling does
not open connections on every request.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable

import psycopg
from flask import Blueprint, Response, current_app, jsonify
from pymongo import MongoClient
from sqlalchemy import Engine, text

from medicalbooking.config import Settings

health_bp = Blueprint("health", __name__, url_prefix="/health")

DEPENDENCY_CACHE_SECONDS = 5.0
_DEPENDENCY_CACHE_KEY = "medicalbooking.health_dependencies_cache"


@health_bp.get("/live")
def live() -> tuple[Response, int]:
    settings: Settings = current_app.extensions["medicalbooking.settings"]
    machine = settings.machine_name or socket.gethostname()
    return jsonify(status="ok", machine=machine, api=settings.replica_id), 200


@health_bp.get("/ready")
def ready() -> tuple[Response, int]:
    engine: Engine = current_app.extensions["medicalbooking.engine"]
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - any failure means not ready; details stay in logs
        current_app.logger.exception("readiness database check failed")
        return jsonify(status="unavailable", checks={"database": "down"}), 503
    return jsonify(status="ready", checks={"database": "up"}), 200


@health_bp.get("/dependencies")
def dependencies() -> tuple[Response, int]:
    checks = _cached_dependency_checks()
    status = "degraded" if "down" in checks.values() else "ok"
    return jsonify(status=status, checks=checks), 200


def _cached_dependency_checks() -> dict[str, str]:
    cache = current_app.extensions.setdefault(
        _DEPENDENCY_CACHE_KEY,
        {"lock": threading.Lock(), "expires_at": 0.0, "checks": None},
    )
    with cache["lock"]:
        if cache["checks"] is None or time.monotonic() >= cache["expires_at"]:
            cache["checks"] = _compute_dependency_checks()
            cache["expires_at"] = time.monotonic() + DEPENDENCY_CACHE_SECONDS
        return dict(cache["checks"])


def _compute_dependency_checks() -> dict[str, str]:
    return {
        "sql": _run_check("sql", _check_sql),
        "supabase": _run_check("supabase", _check_supabase),
        "mongo": _run_check("mongo", _check_mongo),
    }


def _run_check(name: str, check: Callable[[], str]) -> str:
    try:
        return check()
    except Exception as exc:  # noqa: BLE001 - any failure means down; only the type is logged
        current_app.logger.warning("dependency check %s failed: %s", name, type(exc).__name__)
        return "down"


def _check_sql() -> str:
    engine: Engine = current_app.extensions["medicalbooking.engine"]
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return "up"


def _check_supabase() -> str:
    settings: Settings = current_app.extensions["medicalbooking.settings"]
    url = settings.supabase_reader_database_url
    if url is None:
        return "not_configured"
    with psycopg.connect(url.get_secret_value(), connect_timeout=2) as connection:
        connection.execute("SELECT 1")
    return "up"


def _check_mongo() -> str:
    settings: Settings = current_app.extensions["medicalbooking.settings"]
    url = (
        settings.mongodb_auditor_uri
        or settings.mongodb_projection_uri
        or settings.mongodb_documents_uri
    )
    if url is None:
        return "not_configured"
    client = MongoClient(url.get_secret_value(), serverSelectionTimeoutMS=2000)
    try:
        client.admin.command("ping")
    finally:
        client.close()
    return "up"
