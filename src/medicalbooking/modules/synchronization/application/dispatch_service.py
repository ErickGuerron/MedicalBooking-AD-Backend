"""Outbox dispatch rules: materialize deliveries, then deliver them in per-aggregate order.

Work is drained in large batches. Within a batch the handlers run in parallel (a bounded pool) and
their outcomes are written in one transaction, so a backlog of thousands of events costs a handful of
database round trips per batch instead of several per event.

Per-aggregate order is kept by the claim itself: a delivery is only claimable when no earlier event of
its aggregate and destination is still pending, so two events of one aggregate never share a batch.

Handlers run outside any database transaction. A claim holds a lease, and the outcome is written only
if the lease is still ours, so a dispatcher that stalled past its lease cannot overwrite the result of
the dispatcher that took over.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from medicalbooking.modules.synchronization.application.ports import (
    DeliveryClaim,
    DeliveryOutcome,
    OutboxHandler,
    OutboxStore,
    PermanentDeliveryError,
)
from medicalbooking.modules.synchronization.domain.retry import MAX_ATTEMPTS, backoff_after

DEFAULT_BATCH_SIZE = 500
DEFAULT_WORKERS = 8


@dataclass
class DispatchReport:
    materialized: int = 0
    delivered: int = 0
    retry_scheduled: int = 0
    permanent_failures: int = 0
    lease_lost: int = 0


class OutboxDispatchService:
    def __init__(
        self,
        store: OutboxStore,
        handlers: Sequence[OutboxHandler],
        clock: Callable[[], datetime],
        lease: timedelta = timedelta(minutes=5),
        batch_size: int = DEFAULT_BATCH_SIZE,
        workers: int = DEFAULT_WORKERS,
    ) -> None:
        self._store = store
        self._handlers = {handler.destination_code: handler for handler in handlers}
        if len(self._handlers) != len(handlers):
            raise ValueError("each destination code may have only one handler")
        self._clock = clock
        self._lease = lease
        self._batch_size = batch_size
        self._workers = max(1, workers)

    def materialize(self) -> int:
        return self._store.materialize()

    def run_cycle(self, budget: timedelta | None = None) -> DispatchReport:
        """Materialize, then drain batches until none is due or the time budget is spent.

        The budget is checked between batches: a batch in progress always finishes, so no delivery is
        left leased by this process.
        """
        report = DispatchReport(materialized=self.materialize())
        if not self._handlers:
            return report
        codes = tuple(sorted(self._handlers))
        deadline = None if budget is None else self._clock() + budget
        with ThreadPoolExecutor(max_workers=self._workers) as pool:
            while True:
                now = self._clock()
                claims = self._store.claim_due(now, now + self._lease, codes, self._batch_size)
                if not claims:
                    return report
                outcomes = list(pool.map(self._outcome, claims))
                applied = self._store.complete_many(
                    list(zip(claims, outcomes, strict=True)), self._clock()
                )
                self._tally(report, outcomes, applied)
                if deadline is not None and self._clock() >= deadline:
                    return report

    def _outcome(self, claim: DeliveryClaim) -> DeliveryOutcome:
        handler = self._handlers[claim.destination_code]
        attempts = claim.attempts + 1
        try:
            handler.handle(claim.event)
            return DeliveryOutcome("ENTREGADO", attempts)
        except Exception as error:
            return self._failure(error, attempts, self._clock())

    @staticmethod
    def _tally(report: DispatchReport, outcomes: list[DeliveryOutcome], applied: int) -> None:
        report.lease_lost += len(outcomes) - applied
        for outcome in outcomes:
            if outcome.status == "ENTREGADO":
                report.delivered += 1
            elif outcome.status == "ERROR_TEMPORAL":
                report.retry_scheduled += 1
            else:
                report.permanent_failures += 1

    @staticmethod
    def _failure(error: Exception, attempts: int, now: datetime) -> DeliveryOutcome:
        # Only the class name is stored: the message may carry connection data.
        code = type(error).__name__
        if isinstance(error, PermanentDeliveryError) or attempts >= MAX_ATTEMPTS:
            return DeliveryOutcome("ERROR_PERMANENTE", attempts, error_code=code)
        return DeliveryOutcome(
            "ERROR_TEMPORAL",
            attempts,
            next_attempt_at=now + backoff_after(attempts),
            error_code=code,
        )
