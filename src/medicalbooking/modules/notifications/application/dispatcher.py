"""Send due notifications through the sender port and record each outcome.

Each claimed row gets one attempt per run. A failure stores only an error code (the
NotificationError code, or the exception type name for anything unexpected), never the message,
the body or any credential.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from medicalbooking.modules.notifications.application.ports import (
    DueNotification,
    EmailAttachment,
    EmailContent,
    EmailMessage,
    NotificationError,
    NotificationQueue,
    NotificationSender,
)
from medicalbooking.modules.notifications.domain.delivery import next_attempt_at
from medicalbooking.modules.notifications.domain.templates import TEMPLATES

# A claim holds its rows this long; a crashed worker's rows become due again after it.
LEASE = timedelta(minutes=5)
_MAX_ERROR_CODE_LENGTH = 100
# How many messages go out at once. Brevo accepts parallel requests; this keeps the rate bounded.
DEFAULT_WORKERS = 8


@dataclass(frozen=True)
class SendReport:
    attempted: int
    sent: int
    failed: int


class NotificationDispatcher:
    def __init__(
        self,
        queue: NotificationQueue,
        sender: NotificationSender,
        clock: Callable[[], datetime],
        attachments_for: Callable[[DueNotification], tuple[EmailAttachment, ...]] | None = None,
        content_for: Callable[[DueNotification], EmailContent] | None = None,
    ) -> None:
        self._queue = queue
        self._sender = sender
        self._clock = clock
        self._attachments_for = attachments_for
        self._content_for = content_for

    def send_due(self, limit: int) -> SendReport:
        now = self._clock()
        claimed = self._queue.claim_due(now, now + LEASE, limit)
        sent = 0
        for notification in claimed:
            if self._attempt(notification, now):
                sent += 1
        return SendReport(attempted=len(claimed), sent=sent, failed=len(claimed) - sent)

    def drain(
        self,
        batch_size: int,
        budget: timedelta | None = None,
        workers: int = DEFAULT_WORKERS,
    ) -> SendReport:
        """Send batch after batch, several messages at once, until nothing is due or the budget is spent.

        Each claimed row is leased before its batch goes out, so the next claim never returns it. The
        budget is checked between batches, so a batch in progress always finishes.
        """
        deadline = None if budget is None else self._clock() + budget
        attempted = 0
        sent = 0
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            while True:
                now = self._clock()
                claimed = self._queue.claim_due(now, now + LEASE, batch_size)
                if not claimed:
                    break
                results = list(pool.map(lambda notification: self._attempt(notification, now), claimed))
                attempted += len(claimed)
                sent += sum(results)
                if deadline is not None and self._clock() >= deadline:
                    break
        return SendReport(attempted=attempted, sent=sent, failed=attempted - sent)

    def _content(self, notification: DueNotification) -> EmailContent:
        if self._content_for is not None:
            return self._content_for(notification)
        template = TEMPLATES[notification.tipo]
        return EmailContent(subject=template.subject, text=template.text, html=template.html)

    def _attempt(self, notification: DueNotification, now: datetime) -> bool:
        attempts = notification.numero_intentos + 1
        try:
            content = self._content(notification)
            attachments = self._attachments_for(notification) if self._attachments_for else ()
            message_id = self._sender.send(
                EmailMessage(
                    to=notification.destinatario,
                    subject=content.subject,
                    text=content.text,
                    attachments=attachments,
                    html=content.html,
                )
            )
        except Exception as error:
            code = error.code if isinstance(error, NotificationError) else type(error).__name__
            self._queue.mark_attempt_failed(
                notification.id,
                attempts,
                code[:_MAX_ERROR_CODE_LENGTH],
                next_attempt_at(attempts, now),
                now,
            )
            return False
        self._queue.mark_sent(notification.id, message_id, now)
        return True
