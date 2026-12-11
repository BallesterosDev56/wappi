"""Periodic cleanup of short-lived application data."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

CHECKPOINT_IDLE_S = 86_400
DEFAULT_STALE_CALL_AFTER_S = 660


@dataclass(frozen=True)
class CleanupReport:
    expired_intents: int
    deleted_links: int
    cleared_payloads: int
    pruned_threads: int
    closed_call_sessions: int = 0


class CleanupService:
    def __init__(
        self,
        *,
        intents,
        auth,
        inbound,
        prune_checkpoints: Callable[[int], Awaitable[int]],
        call_sessions=None,
        stale_call_after_s: int = DEFAULT_STALE_CALL_AFTER_S,
    ) -> None:
        self.intents = intents
        self.auth = auth
        self.inbound = inbound
        self.prune_checkpoints = prune_checkpoints
        self.call_sessions = call_sessions
        self.stale_call_after_s = stale_call_after_s

    async def run_once(self) -> CleanupReport:
        expired = await self.intents.expire_overdue()
        links = await self.auth.delete_expired_links()
        payloads = await self.inbound.clear_processed_payloads()
        pruned = await self.prune_checkpoints(CHECKPOINT_IDLE_S)
        closed_calls = 0
        if self.call_sessions is not None:
            closed_calls = await self.call_sessions.close_stale(self.stale_call_after_s)
        return CleanupReport(expired, links, payloads, pruned, closed_calls)
