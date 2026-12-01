"""Flask application factory.

Each replica is stateless: no in-memory locks or caches hold business state.
Concurrency is enforced by the database.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from flask import Flask, Response, current_app, g, jsonify, request
from werkzeug.exceptions import HTTPException

from medicalbooking.config import Settings
from medicalbooking.modules.catalog.application.use_cases import CatalogService
from medicalbooking.modules.catalog.infrastructure.repositories import SqlCatalogStore
from medicalbooking.modules.catalog.presentation.openapi import catalog_fragment
from medicalbooking.modules.catalog.presentation.routes import catalog_bp
from medicalbooking.modules.clinical.application.clinical_profile import PatientProfileService
from medicalbooking.modules.clinical.application.knowledge import KnowledgeService
from medicalbooking.modules.clinical.application.proposals import ProposalService
from medicalbooking.modules.clinical.application.shadow_findings import ShadowFindingsService
from medicalbooking.modules.clinical.infrastructure.knowledge_snapshot import digest_provider
from medicalbooking.modules.clinical.infrastructure.repositories import SqlClinicalStore
from medicalbooking.modules.clinical.presentation.openapi import clinical_fragment
from medicalbooking.modules.clinical.presentation.routes import clinical_bp
from medicalbooking.modules.history.application.history_service import HistoryService
from medicalbooking.modules.history.infrastructure.repositories import SqlHistoryStore
from medicalbooking.modules.history.presentation.openapi import history_fragment
from medicalbooking.modules.history.presentation.routes import history_bp
from medicalbooking.modules.identity.application.use_cases import IdentityService
from medicalbooking.modules.identity.infrastructure.email import BrevoActivationMailer
from medicalbooking.modules.identity.infrastructure.repositories import SqlUserDirectory
from medicalbooking.modules.identity.infrastructure.security import (
    Argon2PasswordHasher,
    JwtTokenIssuer,
)
from medicalbooking.modules.identity.presentation.openapi import identity_fragment
from medicalbooking.modules.identity.presentation.routes import identity_bp
from medicalbooking.modules.interoperability.application.laboratory_status import (
    LaboratoryStatusService,
)
from medicalbooking.modules.interoperability.presentation.soap import soap_bp
from medicalbooking.modules.laboratory.application.use_cases import LabService
from medicalbooking.modules.laboratory.infrastructure.mongo_storage import document_storage_for
from medicalbooking.modules.laboratory.infrastructure.repositories import SqlLabStore
from medicalbooking.modules.laboratory.presentation.openapi import laboratory_fragment
from medicalbooking.modules.laboratory.presentation.routes import lab_bp
from medicalbooking.modules.payments.application.billing_service import BillingService
from medicalbooking.modules.payments.application.customers import CustomerDirectory
from medicalbooking.modules.payments.application.payment_methods import PaymentMethodService
from medicalbooking.modules.payments.application.webhook_service import StripeWebhookService
from medicalbooking.modules.payments.infrastructure.billing_repositories import SqlBillingStore
from medicalbooking.modules.payments.infrastructure.customer_repositories import (
    SqlStripeCustomerStore,
)
from medicalbooking.modules.payments.infrastructure.repositories import SqlPaymentsStore
from medicalbooking.modules.payments.infrastructure.stripe_checkout import StripeCheckoutGateway
from medicalbooking.modules.payments.presentation.openapi import payments_fragment
from medicalbooking.modules.payments.presentation.routes import (
    auto_refund_after_cancel,
    payments_bp,
    reconcile_patient_refunds,
    refund_eligibility_for_patient,
    refund_unusable_visit,
)
from medicalbooking.modules.replica.infrastructure.factory import (
    ReplicaConfigError,
    build_fallback_read_service,
)
from medicalbooking.modules.replica.presentation.read_fallbacks import register_read_fallbacks
from medicalbooking.modules.replica.presentation.routes import replica_bp
from medicalbooking.modules.reporting.application.use_cases import ReportingService
from medicalbooking.modules.reporting.infrastructure.repositories import SqlReportingStore
from medicalbooking.modules.reporting.presentation.openapi import reporting_fragment
from medicalbooking.modules.reporting.presentation.routes import reporting_bp
from medicalbooking.modules.scheduling.application.office_admin import OfficeAdminService
from medicalbooking.modules.scheduling.application.use_cases import SchedulingService
from medicalbooking.modules.scheduling.application.work_hours import WorkHoursService
from medicalbooking.modules.scheduling.infrastructure.repositories import SqlSchedulingStore
from medicalbooking.modules.scheduling.presentation.office_openapi import office_admin_fragment
from medicalbooking.modules.scheduling.presentation.openapi import scheduling_fragment
from medicalbooking.modules.scheduling.presentation.routes import scheduling_bp
from medicalbooking.modules.treatments.application.use_cases import TreatmentService
from medicalbooking.modules.treatments.infrastructure.repositories import SqlTreatmentStore
from medicalbooking.modules.treatments.presentation.openapi import treatments_fragment
from medicalbooking.modules.treatments.presentation.routes import treatments_bp
from medicalbooking.shared.domain.errors import AppError
from medicalbooking.shared.infrastructure.database import create_database_engine
from medicalbooking.shared.infrastructure.read_fallback import PrimaryBreaker, handler_for
from medicalbooking.shared.infrastructure.read_only import (
    DEPENDENCY_CODE,
    DEPENDENCY_DETAIL,
    READ_ONLY_CODE,
    is_database_unavailable,
    is_dependency_unavailable,
    read_only_detail,
)
from medicalbooking.shared.presentation.api_docs import register_api_docs
from medicalbooking.shared.presentation.health import health_bp

_CORRELATION_HEADER = "X-Correlation-ID"


def create_app(
    settings: Settings | None = None,
    *,
    knowledge_digest: Callable[[], str] | None = None,
) -> Flask:
    """``knowledge_digest`` reports the digest of the clinical knowledge the database holds.

    By default it is read from the database. Tests may pass another provider.
    """
    settings = settings or Settings()
    app = Flask("medicalbooking")
    app.extensions["medicalbooking.settings"] = settings
    # Rejects oversized bodies before Werkzeug spools them to disk (PDF limit is 10 MB).
    app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
    engine = create_database_engine(settings)
    app.extensions["medicalbooking.engine"] = engine
    app.extensions["medicalbooking.identity"] = _build_identity(settings, engine)
    app.extensions["medicalbooking.scheduling"] = _build_scheduling(settings, engine)
    app.extensions["medicalbooking.work_hours"] = WorkHoursService(
        store=SqlSchedulingStore(engine), clock=lambda: datetime.now(UTC)
    )
    app.extensions["medicalbooking.offices"] = OfficeAdminService(
        store=SqlSchedulingStore(engine), clock=lambda: datetime.now(UTC)
    )
    app.extensions["medicalbooking.catalog"] = CatalogService(SqlCatalogStore(engine))
    app.extensions["medicalbooking.laboratory"] = _build_laboratory(settings, engine)
    app.extensions["medicalbooking.treatments"] = _build_treatments(engine)
    app.extensions["medicalbooking.history"] = HistoryService(
        store=SqlHistoryStore(engine),
        clock=lambda: datetime.now(UTC),
        correlation_id=lambda: g.get("correlation_id"),
    )
    app.extensions["medicalbooking.reporting"] = ReportingService(
        SqlReportingStore(engine), clock=_utc_now
    )
    app.extensions["medicalbooking.laboratory_status"] = LaboratoryStatusService(
        orders=app.extensions["medicalbooking.laboratory"], clock=_utc_now
    )
    app.extensions["medicalbooking.fallback_read"] = _build_fallback_read(settings)
    app.extensions["medicalbooking.token_verifier"] = JwtTokenIssuer(
        settings.jwt_signing_key.get_secret_value() if settings.jwt_signing_key else None,
        settings.jwt_access_ttl_minutes,
    )
    knowledge, proposals, shadow, patient_profile = _build_clinical(
        engine, knowledge_digest or digest_provider(engine)
    )
    app.extensions["medicalbooking.knowledge"] = knowledge
    app.extensions["medicalbooking.proposals"] = proposals
    app.extensions["medicalbooking.shadow"] = shadow
    app.extensions["medicalbooking.patient_profile"] = patient_profile
    app.extensions["medicalbooking.payments_webhook"] = _build_payments_webhook(settings, engine)
    app.extensions["medicalbooking.billing"] = build_billing(settings, engine)
    app.extensions["medicalbooking.payment_methods"] = _build_payment_methods(settings, engine)
    # Signs the invoice download links in payment emails; the same key the worker uses.
    app.extensions["medicalbooking.invoice_link_key"] = (
        settings.jwt_signing_key.get_secret_value() if settings.jwt_signing_key else None
    )

    app.register_blueprint(health_bp)
    app.register_blueprint(payments_bp)
    app.register_blueprint(identity_bp)
    app.register_blueprint(scheduling_bp)
    app.register_blueprint(catalog_bp)
    app.register_blueprint(lab_bp)
    app.register_blueprint(treatments_bp)
    app.register_blueprint(history_bp)
    app.register_blueprint(soap_bp)
    app.register_blueprint(clinical_bp)
    app.extensions["medicalbooking.after_appointment_cancelled"] = auto_refund_after_cancel
    app.extensions["medicalbooking.after_payment_confirmed"] = refund_unusable_visit
    app.extensions["medicalbooking.before_patient_listing"] = reconcile_patient_refunds
    app.extensions["medicalbooking.refund_eligibility_for_patient"] = refund_eligibility_for_patient
    app.register_blueprint(replica_bp)
    app.register_blueprint(reporting_bp)
    if settings.docs_enabled:
        register_api_docs(
            app,
            [
                identity_fragment(),
                scheduling_fragment(),
                office_admin_fragment(),
                history_fragment(),
                catalog_fragment(),
                laboratory_fragment(),
                treatments_fragment(),
                clinical_fragment(),
                payments_fragment(),
                reporting_fragment(),
            ],
        )
    app.extensions["medicalbooking.primary_breaker"] = PrimaryBreaker(
        settings.read_fallback_window_seconds
    )
    register_read_fallbacks()
    _register_error_handlers(app)
    _register_correlation_id(app)
    _register_primary_breaker(app)
    _register_replica_header(app, settings.replica_id)
    return app


def _build_identity(settings: Settings, engine: Any) -> IdentityService:
    """Composition root for identity: wires adapters into the use cases."""
    signing_key = settings.jwt_signing_key.get_secret_value() if settings.jwt_signing_key else None
    return IdentityService(
        directory=SqlUserDirectory(engine),
        hasher=Argon2PasswordHasher(),
        tokens=JwtTokenIssuer(signing_key, settings.jwt_access_ttl_minutes),
        mailer=_build_mailer(settings),
        public_base_url=settings.app_public_url,
        verification_hours=settings.email_verification_hours,
        staff_activation_url=settings.angular_front_url,
        patient_verification_url=settings.flutter_front_url,
    )


def _build_mailer(settings: Settings) -> BrevoActivationMailer | None:
    """Brevo is optional: without a key or sender, registration answers but sends nothing."""
    if settings.brevo_api_key is None or not settings.mail_from:
        return None
    return BrevoActivationMailer(
        api_key=settings.brevo_api_key.get_secret_value(),
        sender_email=settings.mail_from,
        sender_name=settings.mail_from_name,
        asset_base_url=settings.email_assets_base_url,
    )


def _build_scheduling(settings: Settings, engine: Any) -> SchedulingService:
    """Composition root for scheduling: the clock is injected so rules stay testable."""
    return SchedulingService(
        store=SqlSchedulingStore(engine),
        clock=lambda: datetime.now(UTC),
        hold_minutes=settings.appointment_hold_minutes,
        min_lead_minutes=settings.booking_min_lead_minutes,
    )


def _build_laboratory(settings: Settings, engine: Any) -> LabService:
    """Composition root for laboratory: SQL store plus private local document storage."""
    return LabService(
        store=SqlLabStore(engine),
        storage=document_storage_for(settings),
        clock=lambda: datetime.now(UTC),
        correlation_id=lambda: g.get("correlation_id"),
    )


def _build_treatments(engine: Any) -> TreatmentService:
    """Composition root for treatments (S4-S6): SQL store and the request's correlation id."""
    return TreatmentService(
        store=SqlTreatmentStore(engine),
        clock=lambda: datetime.now(UTC),
        correlation_id=lambda: g.get("correlation_id"),
    )


def _build_payments_webhook(settings: Settings, engine: Any) -> StripeWebhookService:
    """Composition root for the Stripe webhook (E4). The secret stays inside the service."""
    secret = (
        settings.stripe_webhook_secret.get_secret_value()
        if settings.stripe_webhook_secret
        else None
    )
    return StripeWebhookService(
        store=SqlPaymentsStore(
            engine,
            clock=lambda: datetime.now(UTC),
            payment_cutoff_minutes=settings.booking_min_lead_minutes,
        ),
        secret=secret,
        clock=lambda: int(datetime.now(UTC).timestamp()),
        after_confirmed=_after_payment_confirmed,
    )


def _after_payment_confirmed(session_id: str) -> None:
    """Runs after a payment confirmation has committed: refunds a visit that could not be
    reactivated. Resolved at call time, so the hook registered by the application applies."""
    hook = current_app.extensions.get("medicalbooking.after_payment_confirmed")
    if hook is not None:
        hook(session_id)


def build_billing(settings: Settings, engine: Any) -> BillingService:
    """Composition root for billing (invoices and checkout). The Stripe key stays in the gateway.

    Return URLs point to the Flutter front end; a payment is confirmed only by the webhook.
    """
    gateway = _build_stripe_gateway(settings)
    return BillingService(
        store=SqlBillingStore(engine, payment_cutoff_minutes=settings.booking_min_lead_minutes),
        gateway=gateway,
        clock=lambda: datetime.now(UTC),
        customers=CustomerDirectory(store=SqlStripeCustomerStore(engine), gateway=gateway),
        after_confirmed=_after_payment_confirmed,
    )


def _build_payment_methods(settings: Settings, engine: Any) -> PaymentMethodService:
    """Composition root for saved payment methods (/me/payment-methods). One Stripe gateway and
    the same per-user customer mapping that checkout uses."""
    gateway = _build_stripe_gateway(settings)
    return PaymentMethodService(
        gateway=gateway,
        customers=CustomerDirectory(store=SqlStripeCustomerStore(engine), gateway=gateway),
    )


def _build_stripe_gateway(settings: Settings) -> StripeCheckoutGateway:
    key = settings.stripe_secret_key.get_secret_value() if settings.stripe_secret_key else None
    return StripeCheckoutGateway(
        secret_key=key,
        return_url=f"{settings.flutter_front_url}/pago/retorno?session_id={{CHECKOUT_SESSION_ID}}",
        publishable_key=settings.stripe_publishable_key,
    )


def _build_clinical(
    engine: Any,
    knowledge_digest: Callable[[], str],
) -> tuple[KnowledgeService, ProposalService, ShadowFindingsService, PatientProfileService]:
    """Composition root for clinical knowledge (E5), shadow findings (S13) and the patient profile
    (S12): one shared store."""
    store = SqlClinicalStore(engine)
    return (
        KnowledgeService(store=store, clock=_utc_now),
        ProposalService(store=store, clock=_utc_now),
        ShadowFindingsService(store=store, clock=_utc_now, knowledge_digest=knowledge_digest),
        PatientProfileService(store=store, clock=_utc_now),
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _register_replica_header(app: Flask, replica_id: str) -> None:
    @app.after_request
    def _echo_replica_id(response: Response) -> Response:
        response.headers["X-Replica-Id"] = replica_id
        return response


def _register_correlation_id(app: Flask) -> None:
    @app.before_request
    def _set_correlation_id() -> None:
        incoming = request.headers.get(_CORRELATION_HEADER, "")
        try:
            g.correlation_id = str(uuid.UUID(incoming))
        except ValueError:
            g.correlation_id = str(uuid.uuid4())

    @app.after_request
    def _echo_correlation_id(response: Response) -> Response:
        response.headers[_CORRELATION_HEADER] = g.get("correlation_id", "")
        return response


def _problem(status: int, title: str, detail: str, code: str | None = None) -> tuple[Response, int]:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": title,
        "status": status,
        "detail": detail,
        "correlation_id": g.get("correlation_id", ""),
    }
    if code is not None:
        body["code"] = code
    response = jsonify(body)
    response.mimetype = "application/problem+json"
    return response, status


# Paths the open breaker never short-circuits: the probes must reach SQL Server (readiness tells
# when it is back) and the contingency routes never use it.
_BREAKER_EXEMPT_PREFIXES = (
    "/health/",
    "/api/v1/me/resultados-contingencia",
    "/api/v1/contingencia/",
)


def _replica_fallback() -> Response | tuple[Response, int] | None:
    """The replica answer for a GET that has one, or None. A replica error is answered as the
    error it is (403, 503 READ_ONLY_MODE...), never as a 500."""
    if request.method != "GET":
        return None
    handler = handler_for(request.endpoint)
    if handler is None:
        return None
    try:
        return handler()
    except AppError as error:
        return _problem(error.status, error.title, error.detail, error.code)
    except Exception as error:  # the replica is down too: the read-only notice stands
        current_app.logger.error("replica fallback failed: %s", type(error).__name__)
        return _problem(503, "Read-only mode", read_only_detail(request.method), READ_ONLY_CODE)


def _register_primary_breaker(app: Flask) -> None:
    """While the breaker is open, skip SQL Server instead of waiting for its connection timeout:
    GETs with a replica fallback are served from it, other requests answer 503 at once. When the
    window ends the next request tries SQL Server again, so the service recovers by itself."""

    @app.before_request
    def _skip_primary_while_down():
        if request.method == "OPTIONS" or request.path.startswith(_BREAKER_EXEMPT_PREFIXES):
            return None
        if not app.extensions["medicalbooking.primary_breaker"].is_open():
            return None
        fallback = _replica_fallback()
        if fallback is not None:
            return fallback
        return _problem(503, "Read-only mode", read_only_detail(request.method), READ_ONLY_CODE)


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(AppError)
    def _domain_error(error: AppError) -> tuple[Response, int]:
        return _problem(error.status, error.title, error.detail, error.code)

    @app.errorhandler(HTTPException)
    def _http_error(error: HTTPException) -> tuple[Response, int]:
        return _problem(error.code or 500, error.name, error.description or "")

    @app.errorhandler(Exception)
    def _unexpected_error(error: Exception) -> tuple[Response, int]:
        if is_database_unavailable(error):
            # Log the exception type only: the driver message carries server and login details.
            app.logger.error("database unavailable: %s", type(error).__name__)
            app.extensions["medicalbooking.primary_breaker"].trip()
            fallback = _replica_fallback()
            if fallback is not None:
                return fallback
            return _problem(
                503,
                "Read-only mode",
                read_only_detail(request.method),
                READ_ONLY_CODE,
            )
        if is_dependency_unavailable(error):
            # Log the exception type only: driver messages carry hosts and credentials.
            app.logger.error("dependency unavailable: %s", type(error).__name__)
            return _problem(503, "Service unavailable", DEPENDENCY_DETAIL, DEPENDENCY_CODE)
        app.logger.exception("unhandled error", extra={"correlation_id": g.get("correlation_id")})
        return _problem(500, "Internal Server Error", "Unexpected error. Use correlation_id.")


def _build_fallback_read(settings: Settings):
    """Fallback reads from the replicas; None when the replica settings are incomplete."""
    try:
        return build_fallback_read_service(settings)
    except ReplicaConfigError:
        return None
