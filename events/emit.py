"""Declare on a model which row changes are written to ``app_event``.

    class Product(models.Model):
        ...
        events = EmitEvents(ProductEventSchema)

The schema's fields name the model columns copied into the payload; the triggers that write
the events are generated from them and registered with pgtrigger, so ``makemigrations``
picks them up and keeps them in sync when the schema changes.

A field can also copy a column of a related row, following forward foreign keys:

    customer_name: Annotated[str | None, Source("order__customer__name")]
"""

import types
import typing
from collections.abc import Iterable
from dataclasses import dataclass

import pgtrigger
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from pydantic import BaseModel

from .models import Event, EventQuerySet

# topic -> EmitEvents; filled by register_all() once all models are loaded
registry: dict[str, EmitEvents] = {}
_declared: list[EmitEvents] = []


@dataclass(frozen=True)
class Source:
    """Where a schema field's value comes from: a Django lookup path through forward FKs."""

    path: str


@dataclass(frozen=True)
class _Column:
    """A resolved schema field: the FK chain to follow, then the column to read."""

    relations: tuple[models.ForeignKey, ...]
    field: models.Field


def _allows_none(annotation: object) -> bool:
    return annotation is None or (
        typing.get_origin(annotation) in (typing.Union, types.UnionType)
        and type(None) in typing.get_args(annotation)
    )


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
        # Triggers are built in register_all(): following a foreign key needs the related
        # model, which may not be loaded yet while this class is being created.
        _declared.append(self)

    def register(self) -> None:
        from .domain import registry as domain_registry  # domain imports this module

        if self.topic in registry or self.topic in domain_registry:
            raise ImproperlyConfigured(f"Event topic {self.topic!r} is declared twice.")
        registry[self.topic] = self
        for trigger in self.triggers():
            # pgtrigger annotates this as a model instance, but it takes the model class.
            trigger.register(self.model)  # ty: ignore[invalid-argument-type]

    def __get__(self, instance: models.Model | None, owner: type[models.Model]) -> EventQuerySet:
        events = Event.objects.filter(topic=self.topic)
        return events if instance is None else events.filter(object_id=str(instance.pk))

    # -- SQL generation ----------------------------------------------------------------------

    def columns(self) -> dict[str, _Column]:
        """Schema field name -> where its value comes from. Computed fields are not columns."""
        columns = {}
        for name, info in self.schema.model_fields.items():
            source = next((m for m in info.metadata if isinstance(m, Source)), None)
            path = source.path if source else name
            column = self._resolve(path, label=f"{self.schema.__name__}.{name}")
            if column.relations and not _allows_none(info.annotation):
                # LEFT JOINs yield NULL when the related row is missing: a nullable FK, or a
                # deferred FK constraint whose target isn't inserted yet in this transaction.
                raise ImproperlyConfigured(
                    f"{self.schema.__name__}.{name} follows a relation ({path!r}), "
                    "so its type must allow None."
                )
            columns[name] = column
        return columns

    def _resolve(self, path: str, *, label: str) -> _Column:
        model = self.model
        *links, last = path.split("__")
        relations = []
        for link in links:
            field = next((f for f in model._meta.concrete_fields if f.name == link), None)
            if not isinstance(field, models.ForeignKey):  # OneToOneField is a ForeignKey too
                raise ImproperlyConfigured(
                    f"{label}: {link!r} in {path!r} is not a forward foreign key of "
                    f"{model._meta.label}; only those can be followed."
                )
            relations.append(field)
            model = field.related_model
            assert isinstance(model, type)  # resolved from "app.Model" once apps are ready
        concrete = model._meta.concrete_fields
        # Match by name or attname, so a foreign key can be given as e.g. `customer_id`.
        by_name = {f.name: f for f in concrete} | {f.attname: f for f in concrete}
        field = by_name.get(last)
        if field is None:
            raise ImproperlyConfigured(
                f"{label}: {last!r} is not a column of {model._meta.label}; "
                "use a @computed_field for derived values."
            )
        return _Column(tuple(relations), field)

    def _row_json(self, alias: str) -> tuple[str, str]:
        """The payload expression for rows aliased ``alias``, and the joins it needs."""
        joins: dict[tuple[str, ...], str] = {}  # FK path -> join alias, shared by fields
        join_sql = []
        pairs = []
        for name, column in self.columns().items():
            source = alias
            for depth, fk in enumerate(column.relations, start=1):
                key = tuple(f.name for f in column.relations[:depth])
                if key not in joins:
                    joins[key] = target = f"{alias}{len(joins) + 1}"
                    related = fk.related_model._meta
                    join_sql.append(
                        f' LEFT JOIN "{related.db_table}" {target} '
                        f'ON {target}."{fk.target_field.column}" = {source}."{fk.column}"'
                    )
                source = joins[key]
            expr = f'{source}."{column.field.column}"'
            if isinstance(column.field, models.DecimalField):
                expr += "::text"  # keep exact decimals; a JSON number would load as float
            pairs.append(f"'{name}', {expr}")
        return f"jsonb_build_object({', '.join(pairs)})", "".join(join_sql)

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
        (old, old_joins), (new, new_joins) = self._row_json("o"), self._row_json("n")
        triggers = []
        if Event.Type.CREATED in self.on:
            triggers.append(
                self._trigger(
                    Event.Type.CREATED,
                    pgtrigger.Insert,
                    pgtrigger.Referencing(new="new_rows"),
                    f"SELECT n.{pk} AS pk, NULL::jsonb AS old, {new} AS new "
                    f"FROM new_rows n{new_joins}",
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
                    f"FROM new_rows n JOIN old_rows o ON o.{pk} = n.{pk}{new_joins}{old_joins}) d "
                    "WHERE d.old IS DISTINCT FROM d.new",
                )
            )
        if Event.Type.DELETED in self.on:
            triggers.append(
                self._trigger(
                    Event.Type.DELETED,
                    pgtrigger.Delete,
                    pgtrigger.Referencing(old="old_rows"),
                    f"SELECT o.{pk} AS pk, {old} AS old, NULL::jsonb AS new "
                    f"FROM old_rows o{old_joins}",
                )
            )
        return triggers


def register_all() -> None:
    """Build and register the triggers of every EmitEvents; called from EventsConfig.ready()."""
    for emitter in _declared:
        if registry.get(emitter.topic) is not emitter:  # ready() may run more than once
            emitter.register()
