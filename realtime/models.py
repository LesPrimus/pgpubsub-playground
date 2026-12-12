from typing import ClassVar

import pgtrigger
from django.db import models
from django.db.models.functions import Now

# Must match `partition_notification_channel` in centrifugo/config.json.
PARTITION_NOTIFICATION_CHANNEL = "centrifugo_partition_change"


class CentrifugoOutbox(models.Model):
    """Centrifugo API commands, executed by Centrifugo's PostgreSQL consumer.

    Rows become visible to Centrifugo only once the inserting transaction commits,
    so a rolled-back change never publishes anything.
    """

    objects: ClassVar[models.Manager[CentrifugoOutbox]] = models.Manager()

    id = models.BigAutoField(primary_key=True)
    method = models.TextField()
    payload = models.JSONField()
    # DB-side defaults so plain SQL inserts (e.g. from triggers) work too.
    partition = models.IntegerField(default=0, db_default=0)
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "centrifugo_outbox"
        verbose_name = "Centrifugo outbox entry"
        verbose_name_plural = "Centrifugo outbox"
        triggers = [
            # Wakes the consumer immediately instead of waiting for its next poll.
            pgtrigger.Trigger(
                name="centrifugo_partition_notify",
                when=pgtrigger.After,
                operation=pgtrigger.Insert,
                func=(
                    f"PERFORM pg_notify('{PARTITION_NOTIFICATION_CHANNEL}', "
                    "NEW.partition::text); RETURN NEW;"
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.method} {self.payload.get('channel', '')}"

    @classmethod
    def publish(cls, channel: str, data: object) -> CentrifugoOutbox:
        """Queue a publish; it goes out only if the current transaction commits."""
        return cls.objects.create(method="publish", payload={"channel": channel, "data": data})
