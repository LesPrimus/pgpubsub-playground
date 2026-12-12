# pgpubsub-playground

Sample Django project for trying out [django-pgpubsub](https://django-pgpubsub.readthedocs.io/),
with [Centrifugo](https://centrifugal.dev/) for pushing real-time updates.

## Services

| Service      | What                                   | From your machine                       |
|--------------|----------------------------------------|-----------------------------------------|
| `db`         | Postgres 17                            | `localhost:5433`                        |
| `centrifugo` | Centrifugo v6 (admin UI, API, websocket) | http://localhost:8001                 |
| `migrate`    | runs `manage.py migrate`, then exits   | –                                       |
| `web`        | Django `runserver`                     | http://localhost:8000                   |
| `listener`   | pgpubsub worker (`manage.py listen`)   | – (opt-in: `--profile worker`)          |

`db` and `centrifugo` use stock images; `migrate`, `web` and `listener` are built from the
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

## Publishing to Centrifugo via the outbox

The `realtime` app owns the `centrifugo_outbox` table. Centrifugo's
[PostgreSQL consumer](https://centrifugal.dev/docs/server/consumers) reads it, runs each row as
a server API command (in insert order), then deletes the row. An insert trigger sends
`pg_notify('centrifugo_partition_change', ...)` so Centrifugo picks rows up immediately instead
of on its next poll.

Rows are only seen once their transaction commits, so a rolled-back change publishes nothing.

```python
from realtime.models import CentrifugoOutbox

CentrifugoOutbox.publish("inventory:low_stock", {"sku": "ABC", "stock": 3})
```

```sql
INSERT INTO centrifugo_outbox (method, payload)
VALUES ('publish', '{"channel": "inventory:low_stock", "data": {"sku": "ABC", "stock": 3}}');
```

To watch it arrive, open Centrifugo admin → **Tracing** and enter the channel name.

The consumer is configured in `centrifugo/config.json`; its DSN comes from `compose.yaml`
(`CENTRIFUGO_CONSUMERS_OUTBOX_POSTGRESQL_DSN`). If the table doesn't exist yet, Centrifugo logs
errors and retries until `migrate` has run.

## Tooling

- `uv run ruff check . && uv run ruff format .`
- `uv run ty check`
- `uv run pre-commit run --all-files`
