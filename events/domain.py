"""Domain events: published from app code, in the transaction that makes the change.

    # <app>/domain_events.py (imported by EventsConfig.ready)
    @domain_event("order.placed")
    class OrderPlaced(BaseModel):
        order_id: int

    # a service
    with transaction.atomic():
        order = ...
        publish(OrderPlaced(order_id=order.pk), object_id=str(order.pk))

The event row commits or rolls back with the change, and `run_events` sends it to the
`domain_event` signal (sender=the schema class) like it sends trigger events to `model_event`.
"""

from collections.abc import Callable

from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, transaction
from pydantic import BaseModel

from . import emit
from .models import Event

registry: dict[str, type[BaseModel]] = {}  # topic -> schema
_topics: dict[type[BaseModel], str] = {}  # schema -> topic


def domain_event[S: type[BaseModel]](topic: str) -> Callable[[S], S]:
    """Declare a schema as the payload of domain events published under ``topic``."""

    def wrap(schema: S) -> S:
        if topic in registry or topic in emit.registry:
            raise ImproperlyConfigured(f"Event topic {topic!r} is declared twice.")
        registry[topic] = schema
        _topics[schema] = topic
        return schema

    return wrap


def publish(data: BaseModel, *, object_id: str = "", using: str = DEFAULT_DB_ALIAS) -> Event:
    """Write ``data`` to app_event; it commits or rolls back with the caller's transaction."""
    if not transaction.get_connection(using).in_atomic_block:
        # In autocommit the event would commit on its own, even if the change it reports fails.
        raise RuntimeError("publish() must be called inside transaction.atomic().")
    topic = _topics.get(type(data))
    if topic is None:
        raise ImproperlyConfigured(f"{type(data).__name__} is not a @domain_event.")
    return Event.objects.using(using).create(
        topic=topic,
        type=Event.Type.DOMAIN,
        object_id=object_id,
        payload=data.model_dump(mode="json"),  # e.g. Decimal -> str, like the triggers
    )
