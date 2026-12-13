# pgpubsub-playground

Sample Django project that pushes database changes to clients in real time with
[Centrifugo](https://centrifugal.dev/), using Postgres triggers and a domain-events table.

## Services

| Service      | What                                   | From your machine                       |
|--------------|----------------------------------------|-----------------------------------------|
| `db`         | Postgres 17                            | `localhost:5433`                        |
| `centrifugo` | Centrifugo v6 (admin UI, API, websocket) | http://localhost:8001                 |
| `migrate`    | runs `manage.py migrate`, then exits   | –                                       |
| `web`        | Django `runserver`                     | http://localhost:8000                   |

`db` and `centrifugo` use stock images; `migrate` and `web` are built from the
`Dockerfile`. Postgres data lives in the `pgdata` volume and survives `down`/`up`;
`docker compose down -v` wipes it.

## Setup

```bash
cp .env.example .env          # then replace every change-me with a real secret
uv sync
uv run pre-commit install
```

Choose one of the two ways to run it.

### Everything in Docker

```bash
docker compose up --build                            # db, centrifugo, migrate, web
docker compose exec web python manage.py seed
docker compose exec web python manage.py createsuperuser
```

Inside the compose network the app containers use `db:5432` and `centrifugo:8000`;
`compose.yaml` overrides `DATABASE_URL` and `CENTRIFUGO_API_URL` for them.

### Only Postgres + Centrifugo in Docker, Django on your machine

Handier for debugging: no image rebuilds, and your IDE's debugger works.

```bash
docker compose up -d db centrifugo
uv run python manage.py migrate
uv run python manage.py seed
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

This uses the `localhost:5433` / `localhost:8001` addresses from `.env`.

### Centrifugo admin

http://localhost:8001, log in with `CENTRIFUGO_ADMIN_PASSWORD` from `.env`.

## Domain events

The `events` app owns the `app_event` table: one row per change to a model row (`topic`,
`type` = `created` / `updated` / `deleted`, `object_id`, and a `payload` of
`{"old": ..., "new": ...}`). Rows are meant to be written by DB triggers in the same
transaction as the change, so a rolled-back change leaves no event.

A statement-level insert trigger on `app_event` sends one `pg_notify('app_events', '')` per
`INSERT` statement (none if it inserted no rows). Postgres merges identical notifications within
a transaction, so a listener gets one wake-up per commit and then reads the pending rows from
the table (`Event.objects.pending()`); the notification carries no data.

```sql
-- watch it from psql
LISTEN app_events;
```

### Emitting events from a model

Declare `EmitEvents` on the model with a pydantic schema for the payload:

```python
# shop/schemas.py
class ProductEventSchema(BaseModel):
    id: int
    sku: str
    name: str
    price: Decimal
    stock: int
    low_stock_threshold: int


# shop/models.py
class Product(models.Model):
    ...
    events = EmitEvents(ProductEventSchema)  # topic "product"; created, updated and deleted
```

It generates three statement-level triggers (`emit_created`, `emit_updated`, `emit_deleted`)
that copy the schema's columns into the payload, and registers them with pgtrigger, so
`makemigrations` creates them and recreates them whenever the schema changes. Options:
`EmitEvents(schema, topic="...", on={Event.Type.CREATED, ...})`.

- Every schema field must be a concrete column of the model (a foreign key by its attname,
  e.g. `customer_id`) or have a `Source` (below); anything else fails at startup. Decimal
  columns are stored as strings.
- `updated` events are only written when a schema column changed, so a save that only bumps
  `updated_at` (not in the schema) writes nothing.
- A `bulk_create` / `update()` / `delete()` of N rows runs each trigger once and writes N events.
- `Product.events` is a queryset of all product events, `product.events` of one product's.
- Not captured: `TRUNCATE`, and updates that change the primary key.
- The trigger SQL references `app_event`, which Django can't see: a model's first migration
  with `EmitEvents` must depend on `("events", "0001_initial")` (add it by hand).

#### Values from related rows: `Source`

A field can copy a column of a related row by following forward foreign keys (and one-to-one
fields), using Django lookup syntax:

```python
class OrderItemEventSchema(BaseModel):
    id: int
    quantity: int
    customer_name: Annotated[str | None, Source("order__customer__name")]
    product_sku: Annotated[str | None, Source("product__sku")]
```

The triggers `LEFT JOIN` the related tables (each path once, shared between fields).

- The type must allow `None`: a nullable FK, or a deferred FK constraint whose target isn't
  inserted yet in the transaction, yields NULL.
- Values are a snapshot taken when *this* row changes. Renaming the customer writes no
  `OrderItem` event; the next item change carries the new name. To react to the rename
  itself, put `EmitEvents` on `Customer`.
- Reverse relations and many-to-many can't be followed. A path ending at a foreign key
  (`order__customer`) gives its id.
- Triggers are built in `EventsConfig.ready()`, once all models are loaded, since following a
  foreign key needs the related model.

Bookkeeping columns (`attempts`, `next_attempt_at`, `processed_at`, `failed_at`, `last_error`)
are there for the consumer, which isn't built yet. Events are visible read-only in the Django
admin.

## Tooling

- `uv run ruff check . && uv run ruff format .`
- `uv run ty check`
- `uv run pre-commit run --all-files`
