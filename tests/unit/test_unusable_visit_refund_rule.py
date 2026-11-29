"""The refund rule for a paid visit that could not be reactivated (no database, no gateway)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from medicalbooking.modules.payments.domain.refunds import (
    RefundCase,
    RefundRefused,
    check_refund_eligibility,
)

PAID = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
NOW = PAID + timedelta(hours=2)


def _case(**overrides) -> RefundCase:
    values = {
        "pago_estado": "CONFIRMADO",
        "monto_pagado": Decimal("25.00"),
        "pagado_en": PAID,
        "cita_estado": "EXPIRADA",
        "cancelada_en": None,
        "cita_inicio": PAID + timedelta(days=3),
        "consulta_atendida": False,
        "reembolsos_activos": (),
        "motivo_codigo": "ERROR_DE_COBRO",
        "monto_solicitado": Decimal("25.00"),
    }
    values.update(overrides)
    return RefundCase(**values)


def test_a_paid_visit_that_could_not_be_reactivated_is_refunded_in_full() -> None:
    check_refund_eligibility(_case(), NOW)


def test_the_cancellation_reasons_do_not_apply_to_an_expired_visit() -> None:
    with pytest.raises(RefundRefused) as refused:
        check_refund_eligibility(_case(motivo_codigo="CANCELACION_PACIENTE"), NOW)
    assert refused.value.code == "CITA_NO_CANCELADA"


def test_an_active_refund_already_blocks_the_unusable_visit_refund() -> None:
    with pytest.raises(RefundRefused) as refused:
        check_refund_eligibility(_case(reembolsos_activos=("PENDIENTE",)), NOW)
    assert refused.value.code == "REEMBOLSO_EXISTENTE"


def test_a_partial_amount_is_still_refused() -> None:
    with pytest.raises(RefundRefused) as refused:
        check_refund_eligibility(_case(monto_solicitado=Decimal("10.00")), NOW)
    assert refused.value.code == "MONTO_NO_TOTAL"
