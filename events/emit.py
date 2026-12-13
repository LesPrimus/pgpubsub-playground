"""Declare on a model which row changes are written to ``app_event``.

    class Product(models.Model):
        ...
        events = EmitEvents(ProductEventSchema)

The schema's fields name the model columns copied into the payload; the triggers that write
the events are generated from them and registered with pgtrigger, so ``makemigrations``
picks them up and keeps them in sync when the schema changes.
"""

from collections.abc import Iterable

import pgtrigger
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.db.models.signals import class_prepared
from pydantic import BaseModel

from .models import Event, EventQuerySet

# topic -> EmitEvents, filled in as models are prepared
registry: dict[str, EmitEvents] = {}


class EmitEvents:
    def __init__(
        self,
        schema: type[BaseModel],
        *,
        topic: str | None = None,
        on: Iterable[Event.Type] = tuple(Event.Type),
    ) -> None:
        self.schema = schema
        self.topic: str = topic or ""  # defaults to the model name, see contribute_to_class
        self.on = frozenset(on)

    # -- model integration -------------------------------------------------------------------

    def contribute_to_class(self, cls: type[models.Model], name: str) -> None:
        self.model = cls
        self.topic = self.topic or cls.__name__.lower()  # same as _meta.model_name
        setattr(cls, name, self)
        # Fields (and the pk) are only all in place once the class is fully built.
        class_prepared.connect(self._register, sender=cls, weak=False)

    def _register(self, sender: type[models.Model], **kwargs: object) -> None:
        if self.topic in registry:
            raise ImproperlyConfigured(f"Event topic {self.topic!r} is declared twice.")
        registry[self.topic] = self
        for trigger in self.triggers():
            # pgtrigger annotates this as a model instance, but it takes the model class.
            trigger.register(sender)  # ty: ignore[invalid-argument-type]

    def __get__(self, instance: models.Model | None, owner: type[models.Model]) -> EventQuerySet:
        events = Event.objects.filter(topic=self.topic)
        return events if instance is None else events.filter(object_id=str(instance.pk))

    # -- SQL generation ----------------------------------------------------------------------

    def columns(self) -> dict[str, models.Field]:
        """Schema field name -> concrete model field. Computed fields are not columns."""
        concrete = self.model._meta.concrete_fields
        # Match by name or attname, so a foreign key can be given as e.g. `customer_id`.
        by_name = {f.name: f for f in concrete} | {f.attname: f for f in concrete}
        columns = {}
        for name in self.schema.model_fields:
            field = by_name.get(name)
            if field is None:
                raise ImproperlyConfigured(
                    f"{self.schema.__name__}.{name} is not a column of "
                    f"{self.model._meta.label}; use a @computed_field for derived values."
                )
            columns[name] = field
        return columns

    def _row_json(self, alias: str) -> str:
        pairs = []
        for name, field in self.columns().items():
            expr = f'{alias}."{field.column}"'
            if isinstance(field, models.DecimalField):
                expr += "::text"  # keep exact decimals; a JSON number would load as float
            pairs.append(f"'{name}', {expr}")
        return f"jsonb_build_object({', '.join(pairs)})"

    def _trigger(
        self,
        type_: Event.Type,
        operation: pgtrigger.Operation,
        referencing: pgtrigger.Referencing,
        select: str,
    ) -> pgtrigger.Trigger:
        """A statement-level trigger inserting one event per row returned by ``select``.

        ``select`` yields ``pk``, ``old`` and ``new`` (jsonb or NULL) per changed row.
        """
        return pgtrigger.Trigger(
            name=f"emit_{type_.value}",
            level=pgtrigger.Statement,
            when=pgtrigger.After,
            operation=operation,
            referencing=referencing,
            func=(
                f"INSERT INTO {Event._meta.db_table} (topic, type, object_id, payload) "
                f"SELECT '{self.topic}', '{type_.value}', c.pk::text, "
                "jsonb_build_object('old', c.old, 'new', c.new) "
                f"FROM ({select}) c ORDER BY c.pk; RETURN NULL;"
            ),
        )

    def triggers(self) -> list[pgtrigger.Trigger]:
        pk_field = self.model._meta.pk
        assert pk_field is not None  # every concrete model has one once prepared
        pk = f'"{pk_field.column}"'
        old, new = self._row_json("o"), self._row_json("n")
        triggers = []
        if Event.Type.CREATED in self.on:
            triggers.append(
                self._trigger(
                    Event.Type.CREATED,
                    pgtrigger.Insert,
                    pgtrigger.Referencing(new="new_rows"),
                    f"SELECT n.{pk} AS pk, NULL::jsonb AS old, {new} AS new FROM new_rows n",
                )
            )
        if Event.Type.UPDATED in self.on:
            # Only rows whose payload changed: a save that only bumps e.g. updated_at is skipped.
            triggers.append(
                self._trigger(
                    Event.Type.UPDATED,
                    pgtrigger.Update,
                    pgtrigger.Referencing(old="old_rows", new="new_rows"),
                    f"SELECT * FROM (SELECT n.{pk} AS pk, {old} AS old, {new} AS new "
                    f"FROM new_rows n JOIN old_rows o ON o.{pk} = n.{pk}) d "
                    "WHERE d.old IS DISTINCT FROM d.new",
                )
            )
        if Event.Type.DELETED in self.on:
            triggers.append(
                self._trigger(
                    Event.Type.DELETED,
                    pgtrigger.Delete,
                    pgtrigger.Referencing(old="old_rows"),
                    f"SELECT o.{pk} AS pk, {old} AS old, NULL::jsonb AS new FROM old_rows o",
                )
            )
        return triggers
