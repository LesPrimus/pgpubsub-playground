# pgpubsub-playground

Sample Django project for trying out [django-pgpubsub](https://django-pgpubsub.readthedocs.io/).

## Setup

```bash
# one-off: create the role + database in your local Postgres
sudo -u postgres psql -c "CREATE ROLE pubsub LOGIN PASSWORD 'pubsub' CREATEDB;"
sudo -u postgres createdb -O pubsub pubsub

cp .env.example .env          # adjust DATABASE_URL / SECRET_KEY
uv sync
uv run pre-commit install
uv run python manage.py migrate
uv run python manage.py seed
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

## Tooling

- `uv run ruff check . && uv run ruff format .`
- `uv run ty check`
- `uv run pre-commit run --all-files`
