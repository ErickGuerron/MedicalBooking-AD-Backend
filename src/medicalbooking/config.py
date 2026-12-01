"""Validated, environment-driven settings.

Secrets are read from environment variables or a git-ignored ``.env`` file and are
never logged. The same code runs against local SQL Server and Azure SQL; only the
connection settings change between environments.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _odbc_value(value: str) -> str:
    """Escape an ODBC attribute value by wrapping it in braces."""
    return "{" + value.replace("}", "}}") + "}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["local", "test", "production"] = "local"

    # Identifies one replica (for example api-1). Echoed in X-Replica-Id so load
    # balancing across instances can be observed; it carries no secrets.
    replica_id: str = Field(default="local", pattern=r"^[A-Za-z0-9._-]{1,64}$")
    # Name of the machine serving this request, shown by /health/live so the load balancer
    # can be checked. Unset means the local machine name; carries no secrets.
    machine_name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,64}$")

    sqlserver_host: str = "localhost"
    sqlserver_port: int = 1433
    sqlserver_database: str = "MedicalBooking"
    # Empty username means Windows authentication (Trusted_Connection).
    sqlserver_username: str = ""
    sqlserver_password: SecretStr = SecretStr("")
    sqlserver_driver: str = "ODBC Driver 18 for SQL Server"
    sqlserver_encrypt: bool = True
    # Accepted only for local development with a self-signed certificate.
    sqlserver_trust_server_certificate: bool = True

    jwt_signing_key: SecretStr | None = None
    jwt_access_ttl_minutes: int = Field(default=15, ge=1, le=60)

    # How long a pending appointment holds its slot before payment (payment phase, E4).
    appointment_hold_minutes: int = Field(default=15, ge=1, le=120)
    # A slot can be booked and paid only until this many minutes before it starts (0 = until it
    # starts). The payment hold ends by then and a later payment does not reactivate the visit.
    booking_min_lead_minutes: int = Field(default=15, ge=0, le=1440)
    # After Azure SQL fails, requests skip it for this many seconds (GETs with a replica fallback
    # are served from Supabase, the rest answer 503 at once); then it is tried again. 0 = off.
    read_fallback_window_seconds: int = Field(default=20, ge=0, le=600)
    # External knowledge sources (importers only). Secrets never leave Settings in plain text.
    loinc_username: str | None = None
    loinc_password: SecretStr | None = None
    icd11_client_id: str | None = None
    icd11_client_secret: SecretStr | None = None
    # Private PDF storage root (E3), used when DOCUMENT_STORAGE=local (single host only).
    lab_documents_dir: str = Field(default="storage/documents", min_length=1, max_length=260)
    # Where PDFs are kept: "mongo" stores them in GridFS so every VM reads the same documents.
    document_storage: Literal["local", "mongo"] = "local"

    # Transactional email for account verification (Brevo HTTP API). Secrets stay in
    # environment variables or the git-ignored .env file.
    # Stripe signing secret of the webhook endpoint (test or live). Without it the webhook
    # fails closed with 503: no event is trusted without verification.
    stripe_webhook_secret: SecretStr | None = None
    # Stripe secret key for Checkout Sessions (test key locally). Without it checkout answers
    # 503 and creates nothing. Never logged.
    stripe_secret_key: SecretStr | None = None
    # Publishable key (pk_test_... locally). Public by design: the browser mounts the embedded
    # checkout with it. Checkout requires it, so no session is created without it.
    stripe_publishable_key: str | None = None
    brevo_api_key: SecretStr | None = None
    # Owner connection of the Supabase Postgres project (session pooler). Used only by the
    # Alembic chain in migrations_supabase; the runtime uses the reader and writer roles.
    supabase_database_url: SecretStr | None = None
    # Read-only role of the Supabase replica, used by the fallback reads during an outage.
    supabase_reader_database_url: SecretStr | None = None
    # Writer role of the Supabase replica, used only by the consumer and the catalog sync.
    supabase_writer_database_url: SecretStr | None = None
    # Kafka broker of the replication topic. Without it the KAFKA outbox destination stays idle.
    kafka_bootstrap_servers: str | None = None
    kafka_topic: str = Field(default="medicalbooking.events", min_length=1, max_length=249)
    # Insert-only audit role on MongoDB Atlas (replica_auditor) and the database name.
    mongodb_auditor_uri: SecretStr | None = None
    mongodb_database: str | None = None
    # Read-write role that writes the projection collections (outbox destination MONGODB).
    # Unset: the MONGODB deliveries stay PENDIENTE.
    mongodb_projection_uri: SecretStr | None = None
    # Role with readWrite on the GridFS collections (fs.files, fs.chunks) for lab PDFs.
    # Unset: GridFS falls back to the projection role, which must then hold those privileges.
    mongodb_documents_uri: SecretStr | None = None
    mail_from: str | None = None
    mail_from_name: str = Field(default="MedicalBooking", min_length=1, max_length=70)
    # Absolute public URL of the email images (for example a public Supabase Storage folder).
    # Mail clients cannot load relative paths, so the value must start with https://.
    email_assets_base_url: str = Field(default="", max_length=500)
    # Public base URL used to build the verification link. The link points to the API
    # until a front end exists; change APP_PUBLIC_URL when one does.
    app_public_url: str = Field(default="http://localhost:5000", min_length=8, max_length=500)
    email_verification_hours: int = Field(default=24, ge=1, le=168)
    # Front-end URLs for links in emails and notifications. Local development defaults:
    # Flutter patient portal on 8081 (8080 is taken on the development machine), Angular
    # transactional system on 4200 (the Angular dev server default).
    flutter_front_url: str = Field(default="http://localhost:8081", min_length=8, max_length=500)
    angular_front_url: str = Field(default="http://localhost:4200", min_length=8, max_length=500)

    # Serves the OpenAPI document and Scalar page. Unset means on outside production
    # and off in production; set API_DOCS_ENABLED explicitly to override either way.
    api_docs_enabled: bool | None = None

    @model_validator(mode="after")
    def _check_signing_key_strength(self) -> Settings:
        # HS256 needs at least 256 bits of entropy; shorter keys are brute-forceable.
        if self.jwt_signing_key is not None and len(self.jwt_signing_key.get_secret_value()) < 32:
            raise ValueError("JWT_SIGNING_KEY must be at least 32 characters")
        return self

    @model_validator(mode="after")
    def _check_mongo_documents(self) -> Settings:
        if self.document_storage == "mongo" and (
            (self.mongodb_documents_uri is None and self.mongodb_projection_uri is None)
            or not self.mongodb_database
        ):
            raise ValueError(
                "DOCUMENT_STORAGE=mongo needs MONGODB_DOCUMENTS_URI (or MONGODB_PROJECTION_URI) "
                "and MONGODB_DATABASE"
            )
        return self

    @model_validator(mode="after")
    def _check_email_assets_url(self) -> Settings:
        if self.email_assets_base_url and not self.email_assets_base_url.startswith("https://"):
            raise ValueError("EMAIL_ASSETS_BASE_URL must be an absolute https:// URL")
        return self

    @model_validator(mode="after")
    def _check_production_safety(self) -> Settings:
        if self.app_env == "production":
            if self.sqlserver_trust_server_certificate:
                raise ValueError("SQLSERVER_TRUST_SERVER_CERTIFICATE must be 'no' in production")
            if not self.sqlserver_encrypt:
                raise ValueError("SQLSERVER_ENCRYPT must be enabled in production")
            if self.jwt_signing_key is None:
                raise ValueError("JWT_SIGNING_KEY is required in production")
        return self

    @property
    def docs_enabled(self) -> bool:
        if self.api_docs_enabled is None:
            return self.app_env != "production"
        return self.api_docs_enabled

    @property
    def odbc_connection_string(self) -> str:
        parts = [
            f"DRIVER={_odbc_value(self.sqlserver_driver)}",
            f"SERVER={self.sqlserver_host},{self.sqlserver_port}",
            f"DATABASE={_odbc_value(self.sqlserver_database)}",
            f"Encrypt={'yes' if self.sqlserver_encrypt else 'no'}",
            f"TrustServerCertificate={'yes' if self.sqlserver_trust_server_certificate else 'no'}",
        ]
        if self.sqlserver_username:
            parts.append(f"UID={_odbc_value(self.sqlserver_username)}")
            parts.append(f"PWD={_odbc_value(self.sqlserver_password.get_secret_value())}")
        else:
            parts.append("Trusted_Connection=yes")
        return ";".join(parts)

    @property
    def sqlalchemy_url(self) -> str:
        return "mssql+pyodbc:///?odbc_connect=" + quote_plus(self.odbc_connection_string)
