"""Notification drain: batches until nothing is due, several sends at once, and a time budget."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

from medicalbooking.modules.notifications.application.dispatcher import NotificationDispatcher
from medicalbooking.modules.notifications.application.ports import DueNotification, EmailMessage

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


class _Queue:
    """Serves the rows in batches and records each sent or failed row."""

    def __init__(self, count: int) -> None:
        self._pending = [
            DueNotification(
                id=f"n{i}",
                tipo="CITA_RESERVADA",
                destinatario=f"p{i}@example.com",
                numero_intentos=0,
            )
            for i in range(count)
        ]
        self._lock = threading.Lock()
        self.sent: list[str] = []
        self.failed: list[str] = []

    def claim_due(self, now, lease_until, limit):
        with self._lock:
            batch, self._pending = self._pending[:limit], self._pending[limit:]
            return batch

    def mark_sent(self, notification_id, provider_message_id, now):
        with self._lock:
            self.sent.append(notification_id)

    def mark_attempt_failed(self, notification_id, attempts, error_code, next_attempt_at, now):
        with self._lock:
            self.failed.append(notification_id)


class _Sender:
    def __init__(self, fail: set[str] | None = None) -> None:
        self._fail = fail or set()
        self.messages: list[EmailMessage] = []
        self._lock = threading.Lock()

    def send(self, message: EmailMessage) -> str | None:
        with self._lock:
            self.messages.append(message)
        if message.to in self._fail:
            raise RuntimeError("provider rejected")
        return "ok"


def _dispatcher(queue: _Queue, sender: _Sender, clock=lambda: NOW) -> NotificationDispatcher:
    return NotificationDispatcher(queue=queue, sender=sender, clock=clock)


def test_drain_sends_every_due_row_across_batches() -> None:
    queue = _Queue(count=25)

    report = _dispatcher(queue, _Sender()).drain(batch_size=10, workers=4)

    assert report.attempted == 25
    assert report.sent == 25
    assert len(queue.sent) == 25


def test_drain_counts_failed_sends_and_keeps_going() -> None:
    queue = _Queue(count=3)
    sender = _Sender(fail={"p1@example.com"})

    report = _dispatcher(queue, sender).drain(batch_size=10, workers=2)

    assert report.attempted == 3
    assert report.sent == 2
    assert report.failed == 1
    assert queue.failed == ["n1"]


def test_drain_stops_after_the_budget_is_spent_at_a_batch_boundary() -> None:
    ticks = iter([NOW, NOW, NOW + timedelta(seconds=60), NOW + timedelta(seconds=60)])
    queue = _Queue(count=100)

    def clock():
        return next(ticks, NOW + timedelta(seconds=60))

    report = _dispatcher(queue, _Sender(), clock=clock).drain(
        batch_size=10, budget=timedelta(seconds=30), workers=2
    )

    # The first batch finishes; the budget is then past, so the remaining rows wait for the
    # next run.
    assert report.attempted == 10
    assert len(queue.sent) == 10


def test_drain_sends_several_messages_at_once() -> None:
    barrier = threading.Barrier(4, timeout=5)

    class Waiting(_Sender):
        def send(self, message: EmailMessage) -> str | None:
            barrier.wait()
            return super().send(message)

    queue = _Queue(count=4)

    report = _dispatcher(queue, Waiting()).drain(batch_size=4, workers=4)

    assert report.sent == 4
