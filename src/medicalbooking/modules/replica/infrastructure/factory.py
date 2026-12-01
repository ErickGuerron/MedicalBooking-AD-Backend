"""Composition of the fallback read path from settings (spec 8.3, S8/S9).

Connections are created lazily: building the service never opens a socket, so a
misconfigured replica fails on first use, and the process still starts when the
replicas are not needed. Missing settings are reported by name only, never by value.
"""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
from pymongo import MongoClient

from medicalbooking.config import Settings
from medicalbooking.modules.replica.application.fallback_read import FallbackReadService
from medicalbooking.modules.replica.infrastructure.mongo_audit import MongoAuditSink
from medicalbooking.modules.replica.infrastructure.mongo_fallback_reader import MongoFallbackReader
from medicalbooking.modules.replica.infrastructure.mongo_schedules_reader import MongoScheduleReader
from medicalbooking.modules.replica.infrastructure.supabase_reader import SupabaseReplicaReader

AUDIT_COLLECTION = "auditoria_accesos"


class ReplicaConfigError(Exception):
    """A required replica setting is missing. The message names variables, never values."""


def build_fallback_read_service(settings: Settings) -> FallbackReadService:
    reader_secret = settings.supabase_reader_database_url
    audit_secret = settings.mongodb_auditor_uri
    database = settings.mongodb_database

    missing = []
    if reader_secret is None:
        missing.append("SUPABASE_READER_DATABASE_URL")
    if audit_secret is None:
        missing.append("MONGODB_AUDITOR_URI")
    if not database:
        missing.append("MONGODB_DATABASE")
    if reader_secret is None or audit_secret is None or not database:
        raise ReplicaConfigError("missing replica settings: " + ", ".join(missing))

    reader_url = reader_secret.get_secret_value()
    audit_uri = audit_secret.get_secret_value()

    # connect=False defers the connection, including the SRV DNS lookup, to first use.
    audit_collection = MongoClient(audit_uri, connect=False)[database][AUDIT_COLLECTION]
    reader = SupabaseReplicaReader(lambda: psycopg.connect(reader_url, connect_timeout=15))

    # The MongoDB fallbacks (schedules, catalog, own appointments) read the snapshot with the
    # projection role, the one that writes it: the audit role is insert-only. Without it, a
    # Supabase outage stays a 503.
    fallback_schedules = None
    fallback_screens = None
    projection_secret = settings.mongodb_projection_uri
    if projection_secret is not None:
        projection_client = MongoClient(
            projection_secret.get_secret_value(), connect=False, serverSelectionTimeoutMS=5000
        )
        fallback_schedules = MongoScheduleReader(projection_client[database])
        fallback_screens = MongoFallbackReader(projection_client[database])
    return FallbackReadService(
        sink=MongoAuditSink(audit_collection),
        reader=reader,
        resolver=reader,
        clock=lambda: datetime.now(UTC),
        fallback_schedules=fallback_schedules,
        fallback_screens=fallback_screens,
    )
