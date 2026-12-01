"""GET /me, the checkout status and the refund status, served from the replica while Azure SQL is
down: same JSON as the regular endpoints, own data only, billing reads audited first."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from flask import Flask

from medicalbooking.modules.replica.application.fallback_read import (
    AccountNotActive,
    AuditUnavailable,
)
from tests.unit.test_read_fallback import AUTH, PATIENT, Clock, FakeReplica, _app

PAGO = uuid4()


class BillingReplica(FakeReplica):
    def __init__(self) -> None:
        super().__init__()
        self.audit_down = False
        self.payment: tuple | None = (PAGO, "CONFIRMADO")
        self.refund: tuple[bool, str | None] = (True, "PROCESADO")
        self.billing_audits = 0

    def own_account(self, actor_id: UUID) -> dict:
        if not self.active:
            raise AccountNotActive("blocked")
        return {
            "roles": ["PACIENTE"],
            "permissions": ["citas.reservar", "pagos.iniciar"],
            "nombre": "Estela",
            "apellido": "Ortega",
        }

    def _audit(self) -> None:
        if not self.active:
            raise AccountNotActive("blocked")
        if self.audit_down:
            raise AuditUnavailable("mongo down")
        self.billing_audits += 1

    def checkout_status_for(self, actor_id, correlation_id, ip, factura_id):
        self._audit()
        return self.payment

    def refund_status_for(self, actor_id, correlation_id, ip, pago_id):
        self._audit()
        return self.refund


@pytest.fixture
def billing() -> tuple[Flask, BillingReplica]:
    replica = BillingReplica()
    app, _ = _app(Clock(), replica)
    app.extensions["medicalbooking.primary_breaker"].trip()
    return app, replica


def test_me_keeps_the_fields_the_portal_reads(billing) -> None:
    app, _ = billing

    response = app.test_client().get("/api/v1/me", headers=AUTH)

    assert response.status_code == 200
    assert response.headers["X-Data-Source"] == "replica"
    body = response.get_json()
    assert body["id"] == str(PATIENT)
    assert body["roles"] == ["PACIENTE"] and "pagos.iniciar" in body["permissions"]
    assert body["nombre"] == "Estela" and body["correo"] is None


def test_me_refuses_an_account_blocked_in_the_replica(billing) -> None:
    app, replica = billing
    replica.active = False

    assert app.test_client().get("/api/v1/me", headers=AUTH).status_code == 403


def test_me_needs_a_valid_token(billing) -> None:
    app, _ = billing

    assert app.test_client().get("/api/v1/me").status_code == 401


def test_checkout_status_comes_from_the_replica_and_is_audited(billing) -> None:
    app, replica = billing

    response = app.test_client().get(f"/api/v1/invoices/{uuid4()}/checkout-status", headers=AUTH)

    assert response.status_code == 200
    body = response.get_json()
    assert body["pago_id"] == str(PAGO) and body["estado"] == "CONFIRMADO"
    assert body["reintentos_maximos"] == 5 and body["reintentos_agotados"] is False
    assert replica.billing_audits == 1


def test_an_invoice_without_payment_or_not_own_answers_not_found(billing) -> None:
    app, replica = billing
    replica.payment = None

    response = app.test_client().get(f"/api/v1/invoices/{uuid4()}/checkout-status", headers=AUTH)

    assert response.status_code == 404


def test_a_malformed_invoice_id_answers_not_found(billing) -> None:
    app, _ = billing

    response = app.test_client().get("/api/v1/invoices/abc/checkout-status", headers=AUTH)

    assert response.status_code == 404


def test_billing_is_not_served_when_the_audit_fails(billing) -> None:
    app, replica = billing
    replica.audit_down = True

    response = app.test_client().get(f"/api/v1/payments/{PAGO}/refund-status", headers=AUTH)

    assert response.status_code == 503


def test_refund_status_of_an_own_payment(billing) -> None:
    app, _ = billing

    response = app.test_client().get(f"/api/v1/payments/{PAGO}/refund-status", headers=AUTH)

    assert response.status_code == 200
    assert response.get_json() == {"estado": "PROCESADO"}


def test_refund_status_of_someone_elses_payment_is_forbidden(billing) -> None:
    app, replica = billing
    replica.refund = (False, None)

    response = app.test_client().get(f"/api/v1/payments/{PAGO}/refund-status", headers=AUTH)

    assert response.status_code == 403
