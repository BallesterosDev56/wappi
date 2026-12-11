import asyncio
import logging
from collections.abc import Awaitable, Callable

from api.db_services.inbound_message_db_service import ClaimedMessage, InboundMessageDbService

# --- CONSTANTS ----------------------------------------------------------------

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 0.5

# --- MODELS -------------------------------------------------------------------

TurnHandler = Callable[[ClaimedMessage], Awaitable[None]]


# --- POOL ---------------------------------------------------------------------


# A fixed set of asyncio workers that claim messages from Postgres and run a handler on each.
class WorkerPool:
    # The handler is injected: the real turn is wired in later, tests pass their own.
    def __init__(
        self,
        inbound_messages: InboundMessageDbService,
        handler: TurnHandler,
        worker_count: int,
        poll_interval_s: float = POLL_INTERVAL_S,
    ) -> None:
        self._inbound_messages = inbound_messages
        self._handler = handler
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

    # Loops forever: free stuck messages, claim one, run it, and sleep only when the queue is dry.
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

    # Runs one claim cycle and says whether a message was handled.
    async def _work_once(self) -> bool:
        await self._inbound_messages.requeue_stale()
        message = await self._inbound_messages.claim_next()
        if message is None:
            return False
        try:
            await self._handler(message)
        except Exception as handler_error:
            # 1. Keep the error in the row and let the queue decide between retry and failed.
            logger.exception("Turn failed for message %s", message.id)
            await self._inbound_messages.mark_failed_attempt(message.id, repr(handler_error))
            return True
        await self._inbound_messages.mark_done(message.id)
        return True
