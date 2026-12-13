import asyncio
import contextlib
import logging
import signal
from typing import Any, cast

import psycopg
from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand
from django.db import connection

from events.models import EVENTS_CHANNEL
from events.processing import process_batch

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Process app events: wake on NOTIFY, poll as a fallback."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=100)
        parser.add_argument(
            "--poll-interval", type=float, default=5.0, help="seconds between fallback polls"
        )

    def handle(self, *args, batch_size: int, poll_interval: float, **options) -> None:
        asyncio.run(Listener(batch_size, poll_interval, self.stdout.write).run())


class Listener:
    def __init__(self, batch_size: int, poll_interval: float, log) -> None:
        self.batch_size = batch_size
        self.poll_interval = poll_interval
        self.log = log
        self.stopping = asyncio.Event()
        # Django's ORM is sync-only for transactions: run batches in Django's one
        # thread-sensitive worker, so every batch (and every async receiver's ORM call)
        # uses the same thread and connection.
        self.process_batch = sync_to_async(process_batch, thread_sensitive=True)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self.stopping.set)

        backoff = 1.0
        while not self.stopping.is_set():
            try:
                await self.listen()
            except psycopg.OperationalError as exc:  # DB restart, network blip: reconnect
                self.log(f"Connection lost ({exc}); reconnecting in {backoff:.0f}s")
                await self.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            else:
                backoff = 1.0
        self.log("Stopped.")

    async def listen(self) -> None:
        # Same settings Django connects with, minus its own cursor/adapter hooks.
        params = cast("dict[str, Any]", connection.get_connection_params())
        for key in ("cursor_factory", "context"):
            params.pop(key, None)
        async with await psycopg.AsyncConnection.connect(**params, autocommit=True) as conn:
            await conn.execute(f"LISTEN {EVENTS_CHANNEL}")
            self.log(f"Listening on {EVENTS_CHANNEL!r}")
            while not self.stopping.is_set():
                await self.drain()  # also catches up on anything missed while down
                await self.wait_for_notify(conn)

    async def drain(self) -> None:
        while not self.stopping.is_set():
            count = await self.process_batch(self.batch_size)
            if count:
                logger.info("Processed %s events", count)
            if count < self.batch_size:
                return

    async def wait_for_notify(self, conn: psycopg.AsyncConnection) -> None:
        """Return on a NOTIFY, after poll_interval, or on shutdown."""

        async def notified() -> None:
            async for _ in conn.notifies(timeout=self.poll_interval, stop_after=1):
                pass

        notify = asyncio.ensure_future(notified())
        stop = asyncio.ensure_future(self.stopping.wait())
        await asyncio.wait({notify, stop}, return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        if not notify.done():
            notify.cancel()
            await asyncio.gather(notify, return_exceptions=True)
        elif exc := notify.exception():
            raise exc

    async def sleep(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.stopping.wait(), timeout=seconds)
