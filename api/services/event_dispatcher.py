import asyncio
import logging
import zlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from api.services.ports import EventHandler
from api.services.webhook_events import WebhookEvent

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

MAX_HANDLER_ATTEMPTS = 3
RETRY_BACKOFF_BASE_SECONDS = 0.5
SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 10.0


# --- MODELS -------------------------------------------------------------------


# Raised when a lane is full, so the router can answer 503 and let Kapso retry later.
class QueueSaturatedError(Exception):
    pass


# An event plus the trace id of the request that brought it, so worker logs link back to it.
@dataclass(frozen=True)
class QueuedEvent:
    event: WebhookEvent
    trace_id: str


# --- DISPATCHER ---------------------------------------------------------------


# Runs events in background lanes: same sender = same lane (ordered), other senders in parallel.
class ShardedEventDispatcher:
    # Builds one bounded queue per worker and the registry that maps event types to handlers.
    def __init__(
        self,
        handlers: Sequence[EventHandler],
        worker_count: int,
        max_queue_size_per_worker: int,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        # 1. A registry (not if/else) so supporting a new event type means adding one handler.
        self._handler_by_event_type = {handler.event_type: handler for handler in handlers}
        self._queues = [
            asyncio.Queue[QueuedEvent](max_queue_size_per_worker) for _ in range(worker_count)
        ]
        self._sleep = sleep
        self._worker_tasks: list[asyncio.Task[None]] = []

    # Starts one worker task per lane; call once when the app boots.
    async def start(self) -> None:
        self._worker_tasks = [
            asyncio.create_task(self._run_worker(queue), name=f"webhook-worker-{index}")
            for index, queue in enumerate(self._queues)
        ]

    # Lets queued events finish (up to a timeout), then stops the workers.
    async def stop(self) -> None:
        # 1. In-memory queues die with the process, so give pending work a chance to finish.
        try:
            await asyncio.wait_for(self.wait_until_idle(), SHUTDOWN_DRAIN_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.error("Shutdown timed out with events still queued; they are lost")
        for task in self._worker_tasks:
            task.cancel()
        await asyncio.gather(*self._worker_tasks, return_exceptions=True)
        self._worker_tasks = []

    # Puts the event in its lane without waiting; raises QueueSaturatedError when the lane is full.
    def submit(self, event: WebhookEvent, trace_id: str) -> None:
        queue = self._queues[self._pick_lane(event.ordering_key)]
        try:
            queue.put_nowait(QueuedEvent(event=event, trace_id=trace_id))
        except asyncio.QueueFull as full_error:
            raise QueueSaturatedError("Webhook event queue is full") from full_error

    # How many events are waiting across all lanes; handy for tests and future metrics.
    def pending_count(self) -> int:
        return sum(queue.qsize() for queue in self._queues)

    # Waits until every lane is empty and idle; used on shutdown and in tests.
    async def wait_until_idle(self) -> None:
        await asyncio.gather(*(queue.join() for queue in self._queues))

    # Maps an ordering key to a lane; crc32 is stable across restarts, unlike hash().
    def _pick_lane(self, ordering_key: str) -> int:
        return zlib.crc32(ordering_key.encode()) % len(self._queues)

    # Endless loop of one lane: takes the next event and processes it, never dying on a bad one.
    async def _run_worker(self, queue: asyncio.Queue[QueuedEvent]) -> None:
        while True:
            queued_event = await queue.get()
            try:
                await self._process_with_retries(queued_event)
            finally:
                # 1. task_done must always run or wait_until_idle would hang forever.
                queue.task_done()

    # Runs the handler with a few retries and backoff; after the last failure it logs and moves on.
    async def _process_with_retries(self, queued_event: QueuedEvent) -> None:
        event = queued_event.event
        handler = self._handler_by_event_type.get(type(event))
        if handler is None:
            logger.error(
                "No handler for %s trace_id=%s", type(event).__name__, queued_event.trace_id
            )
            return
        for attempt in range(1, MAX_HANDLER_ATTEMPTS + 1):
            try:
                await handler.handle(event)
                return
            except Exception:
                # 1. Log ids only (never message text or phone numbers) to keep PII out of logs.
                logger.exception(
                    "Handler failed attempt=%s/%s key=%s trace_id=%s",
                    attempt,
                    MAX_HANDLER_ATTEMPTS,
                    event.dedupe_key,
                    queued_event.trace_id,
                )
                if attempt < MAX_HANDLER_ATTEMPTS:
                    await self._sleep(RETRY_BACKOFF_BASE_SECONDS * 2 ** (attempt - 1))
        # 2. Dead letter: Kapso already got its 200, so this log line is the only trace of the loss.
        logger.error(
            "Event dropped after retries key=%s trace_id=%s",
            event.dedupe_key,
            queued_event.trace_id,
        )
