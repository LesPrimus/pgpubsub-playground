from typing import ClassVar

import pgtrigger
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

# Listeners LISTEN on this channel; the payload is empty (it's only a wake-up).
EVENTS_CHANNEL = "app_events"


class EventQuerySet(models.QuerySet["Event"]):
    def pending(self) -> EventQuerySet:
        return self.filter(
            processed_at__isnull=True, failed_at__isnull=True, next_attempt_at__lte=Now()
        )


class Event(models.Model):
    """Something that happened, written in the same transaction as the change itself.

    Either a change to a model row, written by DB triggers (see events/emit.py), or a domain
    event published from app code (see events/domain.py).
    """

    class Type(models.TextChoices):
        CREATED = "created", "Created"
        UPDATED = "updated", "Updated"
        DELETED = "deleted", "Deleted"
        DOMAIN = "domain", "Domain"  # published from app code, see events/domain.py

    objects: ClassVar[models.Manager[Event, EventQuerySet]] = EventQuerySet.as_manager()

    id = models.BigAutoField(primary_key=True)
    topic = models.TextField()  # e.g. "product", "order.placed"
    type = models.CharField(max_length=16, choices=Type)
    # pk of the changed row, as text; "" for a domain event not about a single row
    object_id = models.TextField(blank=True, default="", db_default="")
    # change events: {"old": {...} | null, "new": {...} | null}; domain events: the schema's data
    payload = models.JSONField()
    # DB-side defaults: rows are inserted by triggers via plain SQL.
    created_at = models.DateTimeField(db_default=Now())
    next_attempt_at = models.DateTimeField(db_default=Now())
    attempts = models.PositiveIntegerField(default=0, db_default=0)
    processed_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="", db_default="")

    class Meta:
        db_table = "app_event"
        ordering = ["-id"]
        indexes = [
            models.Index(
                fields=["next_attempt_at", "id"],
                condition=Q(processed_at__isnull=True, failed_at__isnull=True),
                name="app_event_pending_idx",
            ),
            models.Index(fields=["topic", "object_id"], name="app_event_object_idx"),
        ]
        triggers = [
            # One wake-up per INSERT statement, none if it inserted 0 rows.
            pgtrigger.Trigger(
                name="app_event_notify",
                level=pgtrigger.Statement,
                when=pgtrigger.After,
                operation=pgtrigger.Insert,
                referencing=pgtrigger.Referencing(new="new_rows"),
                func=(
                    "IF EXISTS (SELECT 1 FROM new_rows) THEN "
                    f"PERFORM pg_notify('{EVENTS_CHANNEL}', ''); END IF; RETURN NULL;"
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.topic}.{self.type} {self.object_id}"
