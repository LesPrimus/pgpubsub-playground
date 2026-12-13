"""Domain events: published from app code, in the transaction that makes the change.

    # <app>/domain_events.py (imported by EventsConfig.ready)
    class OrderPlaced(DomainEvent):
        topic = "order.placed"
        order_id: int

    # a service
    with transaction.atomic():
        order = ...
        publish(OrderPlaced(order_id=order.pk), object_id=str(order.pk))

The event row commits or rolls back with the change, and `run_events` sends it to the
`domain_event` signal (sender=the event class) like it sends trigger events to `model_event`.
"""

from typing import Any, ClassVar

from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, transaction
from pydantic import BaseModel

from . import emit
from .models import Event

registry: dict[str, type[DomainEvent]] = {}  # topic -> event class


class DomainEvent(BaseModel):
    """Base class of domain events; each subclass that sets ``topic`` is registered under it.

    A subclass without its own ``topic`` is a shared base for others and can't be published.
    """

    topic: ClassVar[str]

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        topic = cls.__dict__.get("topic")
        if topic is None:
            return
        if topic in registry or topic in emit.registry:
            raise ImproperlyConfigured(f"Event topic {topic!r} is declared twice.")
        registry[topic] = cls


def publish(data: DomainEvent, *, object_id: str = "", using: str = DEFAULT_DB_ALIAS) -> Event:
    """Write ``data`` to app_event; it commits or rolls back with the caller's transaction."""
    if not transaction.get_connection(using).in_atomic_block:
        # In autocommit the event would commit on its own, even if the change it reports fails.
        raise RuntimeError("publish() must be called inside transaction.atomic().")
    cls = type(data)
    if "topic" not in cls.__dict__:
        raise ImproperlyConfigured(f"{cls.__name__} sets no topic, so it can't be published.")
    return Event.objects.using(using).create(
        topic=cls.topic,
        type=Event.Type.DOMAIN,
        object_id=object_id,
        payload=data.model_dump(mode="json"),  # e.g. Decimal -> str, like the triggers
    )
