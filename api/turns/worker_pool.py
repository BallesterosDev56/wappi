import asyncio
import logging
from collections.abc import Awaitable, Callable

from api.db_services.inbound_message_db_service import InboundMessageDbService

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 0.5

# --- MODELS -------------------------------------------------------------------

# One claim-and-run cycle: True when a message was handled, False when the queue was empty.
RunOnce = Callable[[], Awaitable[bool]]


# --- POOL ---------------------------------------------------------------------


# A fixed set of asyncio workers that keep calling the turn runner until the queue is dry.
class WorkerPool:
    # The run_once callable is injected (TurnRunner.run_once in the app, anything in tests).
    def __init__(
        self,
        inbound_messages: InboundMessageDbService,
        run_once: RunOnce,
        worker_count: int,
        poll_interval_s: float = POLL_INTERVAL_S,
    ) -> None:
        self._inbound_messages = inbound_messages
        self._run_once = run_once
        self._worker_count = worker_count
        self._poll_interval_s = poll_interval_s
        self._tasks: list[asyncio.Task[None]] = []

    # Starts the worker tasks; calling it twice does nothing.
    def start(self) -> None:
        if self._tasks:
            return
        self._tasks = [asyncio.create_task(self._run_worker()) for _ in range(self._worker_count)]

    # Cancels the workers and waits for them; a message in flight is recovered by requeue_stale.
    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    # Loops forever: free stuck messages, run one turn, and sleep only when the queue is dry.
    async def _run_worker(self) -> None:
        while True:
            try:
                handled = await self._work_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                # 1. A database hiccup must not kill the worker; log it and try again soon.
                logger.exception("Worker loop failed; retrying")
                handled = False
            if not handled:
                await asyncio.sleep(self._poll_interval_s)

    # Frees stuck messages, then lets the turn runner take and run one; says whether it did.
    async def _work_once(self) -> bool:
        await self._inbound_messages.requeue_stale()
        return await self._run_once()
