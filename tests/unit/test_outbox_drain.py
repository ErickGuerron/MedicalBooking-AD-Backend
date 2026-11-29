"""Outbox drain: big batches, one commit per batch, and a time budget. Fake store, no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from medicalbooking.modules.synchronization.application.dispatch_service import (
    OutboxDispatchService,
)
from medicalbooking.modules.synchronization.application.ports import (
    DeliveryClaim,
    DeliveryOutcome,
)
from medicalbooking.modules.synchronization.domain.events import OutboxEvent

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def _event(number: int) -> OutboxEvent:
    return OutboxEvent(
        id=UUID(int=number),
        aggregate_type="cita",
        aggregate_id=UUID(int=number + 1000),
        event_type="cita.reservada",
        aggregate_version=1,
        created_at=NOW,
    )


def _claim(number: int) -> DeliveryClaim:
    return DeliveryClaim(
        delivery_id=f"entrega-{number}",
        destination_code="NOTIFICATIONS",
        attempts=0,
        lease_until=NOW + timedelta(minutes=5),
        event=_event(number),
    )


class BatchStore:
    """Hands out the given batches in order and records how completion was written."""

    def __init__(self, batches: list[list[DeliveryClaim]]) -> None:
        self._batches = list(batches)
        self.complete_many_calls: list[int] = []
        self.complete_calls = 0
        self.completed: list[str] = []

    def materialize(self) -> int:
        return 0

    def claim_due(self, now, lease_until, destination_codes, limit):
        return self._batches.pop(0) if self._batches else []

    def complete(self, claim, outcome, now) -> bool:
        self.complete_calls += 1
        return True

    def complete_many(self, items, now) -> int:
        self.complete_many_calls.append(len(items))
        self.completed.extend(claim.delivery_id for claim, _ in items)
        return len(items)


class Handler:
    destination_code = "NOTIFICATIONS"

    def __init__(self) -> None:
        self.handled: list[UUID] = []

    def handle(self, event: OutboxEvent) -> None:
        self.handled.append(event.id)


def test_a_batch_is_completed_with_one_call_not_one_per_delivery() -> None:
    store = BatchStore([[_claim(1), _claim(2), _claim(3)]])
    service = OutboxDispatchService(store=store, handlers=[Handler()], clock=lambda: NOW)

    report = service.run_cycle()

    assert store.complete_many_calls == [3]
    assert store.complete_calls == 0
    assert report.delivered == 3


def test_every_due_batch_is_drained_in_one_cycle() -> None:
    store = BatchStore([[_claim(1), _claim(2)], [_claim(3)]])
    service = OutboxDispatchService(
        store=store, handlers=[Handler()], clock=lambda: NOW, batch_size=2
    )

    report = service.run_cycle()

    assert store.complete_many_calls == [2, 1]
    assert report.delivered == 3


def test_the_time_budget_stops_after_the_batch_in_progress() -> None:
    store = BatchStore([[_claim(1)], [_claim(2)], [_claim(3)]])
    service = OutboxDispatchService(store=store, handlers=[Handler()], clock=lambda: NOW)

    report = service.run_cycle(budget=timedelta(seconds=0))

    # The first batch always finishes, so nothing is left leased by this process; the rest waits.
    assert store.complete_many_calls == [1]
    assert report.delivered == 1


def test_every_handler_runs_even_when_they_run_in_parallel() -> None:
    handler = Handler()
    store = BatchStore([[_claim(number) for number in range(1, 41)]])
    service = OutboxDispatchService(store=store, handlers=[handler], clock=lambda: NOW, workers=8)

    report = service.run_cycle()

    assert sorted(handler.handled) == sorted(UUID(int=number) for number in range(1, 41))
    assert report.delivered == 40


def test_a_failing_handler_in_a_batch_does_not_stop_the_others() -> None:
    class Flaky(Handler):
        def handle(self, event: OutboxEvent) -> None:
            if event.id == UUID(int=2):
                raise RuntimeError("provider down")
            super().handle(event)

    store = BatchStore([[_claim(1), _claim(2), _claim(3)]])
    service = OutboxDispatchService(store=store, handlers=[Flaky()], clock=lambda: NOW)

    report = service.run_cycle()

    assert sorted(store.completed) == ["entrega-1", "entrega-2", "entrega-3"]
    assert report.delivered == 2
    assert report.retry_scheduled == 1
