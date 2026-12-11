from typing import Protocol

from api.services.webhook_events import WebhookEvent

# --- PORTS --------------------------------------------------------------------


# Remembers which events we already took, so duplicates are dropped; swap for Redis/DB later.
class IdempotencyStore(Protocol):
    # Atomically marks the key as taken; returns False if somebody already took it.
    async def claim(self, key: str) -> bool: ...

    # Forgets the key, so a retry of the same event is accepted again.
    async def release(self, key: str) -> None: ...


# Does the real work for one kind of event; register one per event type in the dispatcher.
class EventHandler(Protocol):
    event_type: type[WebhookEvent]

    async def handle(self, event: WebhookEvent) -> None: ...
