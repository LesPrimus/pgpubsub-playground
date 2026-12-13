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
| `events`     | `manage.py run_events` (event worker)  | –                                       |

`db` and `centrifugo` use stock images; `migrate`, `web` and `events` are built from the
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
docker compose up --build                            # db, centrifugo, migrate, web, events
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
uv run python manage.py run_events    # in another terminal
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

### Processing events: `run_events`

`manage.py run_events` (the `events` compose service) delivers each event to receivers of the
`model_event` signal, sent with the model class as `sender`:

```python
from django.dispatch import receiver

from events.models import Event
from events.signals import model_event
from shop.models import Product


@receiver(model_event, sender=Product)
async def on_product(sender, event, type, old, new, **kwargs):  # a plain `def` works too
    if type == Event.Type.UPDATED and new.stock <= new.low_stock_threshold < old.stock:
        await StockAlert.objects.acreate(product_id=new.id, stock=new.stock)
```

`old` / `new` are the payload validated with the model's `EmitEvents` schema (or `None`).

How it runs:

- An asyncio loop `LISTEN`s on `app_events` with an async psycopg connection; it wakes on a
  NOTIFY or every `--poll-interval` seconds (default 5), and on start it first catches up on
  anything left pending. It reconnects with backoff if the connection drops and stops cleanly
  on SIGINT/SIGTERM.
- Django has no async transactions, so batches (`--batch-size`, default 100) run in Django's
  thread-sensitive worker: claim with `SELECT ... FOR UPDATE SKIP LOCKED`, send the signal per
  event inside a savepoint, mark the results. Async receivers are awaited from there, run
  concurrently per event, and their async ORM calls land on that same thread and transaction.
- So **every receiver's DB writes commit together with the event being marked processed**, or
  roll back with it. External side effects (HTTP, email) are not rolled back: keep them
  idempotent, as a failed event is retried.
- A failing receiver rolls back that event only. It is retried after 2, 4, 8, ... seconds (up
  to 5 minutes); after 10 attempts it gets `failed_at` and is left alone. `last_error` holds
  the exception. Events are visible read-only in the Django admin.
- Events are processed in id order by one worker. `SKIP LOCKED` makes several workers safe, at
  the cost of strict ordering.
- In async receivers, load relations up front (`select_related`): lazy FK access raises
  `SynchronousOnlyOperation` there.

## Tooling

- `uv run ruff check . && uv run ruff format .`
- `uv run ty check`
- `uv run pre-commit run --all-files`
