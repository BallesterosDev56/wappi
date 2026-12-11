"""Periodic cleanup of short-lived application data."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

CHECKPOINT_IDLE_S = 86_400


@dataclass(frozen=True)
class CleanupReport:
    expired_intents: int
    deleted_links: int
    cleared_payloads: int
    pruned_threads: int


class CleanupService:
    def __init__(
        self, *, intents, auth, inbound, prune_checkpoints: Callable[[int], Awaitable[int]]
    ) -> None:
        self.intents = intents
        self.auth = auth
        self.inbound = inbound
        self.prune_checkpoints = prune_checkpoints

    async def run_once(self) -> CleanupReport:
        expired = await self.intents.expire_overdue()
        links = await self.auth.delete_expired_links()
        payloads = await self.inbound.clear_processed_payloads()
        pruned = await self.prune_checkpoints(CHECKPOINT_IDLE_S)
        return CleanupReport(expired, links, payloads, pruned)
