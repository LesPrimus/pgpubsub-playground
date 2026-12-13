"""Claim pending events and dispatch them to `model_event` receivers (sync code).

Django has no async transactions, so this runs in a worker thread (see run_events); async
receivers are awaited from there and their async-ORM calls land back on this same thread,
connection and transaction.
"""

import logging
from datetime import timedelta

from django.db import close_old_connections, transaction
from django.utils import timezone

from . import domain
from .emit import registry
from .models import Event
from .signals import domain_event, model_event

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 10
MAX_BACKOFF = timedelta(minutes=5)


def dispatch(event: Event) -> None:
    if event.type == Event.Type.DOMAIN:
        schema = domain.registry.get(event.topic)
        if schema is None:
            logger.warning(
                "Event #%s: no @domain_event for topic %r, skipped", event.pk, event.topic
            )
            return
        domain_event.send(sender=schema, event=event, data=schema.model_validate(event.payload))
        return
    emitter = registry.get(event.topic)
    if emitter is None:
        logger.warning("Event #%s: no EmitEvents for topic %r, skipped", event.pk, event.topic)
        return
    old, new = event.payload["old"], event.payload["new"]
    model_event.send(
        sender=emitter.model,
        event=event,
        type=Event.Type(event.type),
        old=None if old is None else emitter.schema.model_validate(old),
        new=None if new is None else emitter.schema.model_validate(new),
    )


def process_batch(batch_size: int) -> int:
    """Process up to `batch_size` pending events; return how many were claimed."""
    close_old_connections()  # drop a connection broken by e.g. a DB restart
    with transaction.atomic():
        events = list(
            Event.objects.all()
            .pending()
            .order_by("id")
            .select_for_update(skip_locked=True)[:batch_size]
        )
        now = timezone.now()
        for event in events:
            try:
                with transaction.atomic():  # savepoint: a failing receiver's writes roll back
                    dispatch(event)
            except Exception as exc:
                event.attempts += 1
                event.last_error = f"{type(exc).__name__}: {exc}"
                if event.attempts >= MAX_ATTEMPTS:
                    event.failed_at = now
                    logger.exception("Event #%s failed, giving up", event.pk)
                else:
                    event.next_attempt_at = now + min(
                        timedelta(seconds=2**event.attempts), MAX_BACKOFF
                    )
                    logger.exception("Event #%s failed (attempt %s)", event.pk, event.attempts)
            else:
                event.processed_at = now
        Event.objects.bulk_update(
            events, ["processed_at", "failed_at", "attempts", "last_error", "next_attempt_at"]
        )
    return len(events)
