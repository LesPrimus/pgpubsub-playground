from django.apps import AppConfig
from django.utils.module_loading import autodiscover_modules


class EventsConfig(AppConfig):
    name = "events"

    def ready(self) -> None:
        from .emit import register_all

        register_all()
        # Register every app's @domain_event schemas, in the web process and the worker alike.
        autodiscover_modules("domain_events")
