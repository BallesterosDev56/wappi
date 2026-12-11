import time
from collections import OrderedDict
from collections.abc import Callable


# In-memory record of processed event keys with a TTL; one process only, lost on restart.
class InMemoryProcessedEventRepository:
    # Takes the TTL and a clock (injectable so tests can move time without sleeping).
    def __init__(self, ttl_seconds: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        # 1. Insertion order equals expiry order because the TTL is constant, so pruning is cheap.
        self._expires_at_by_key: OrderedDict[str, float] = OrderedDict()

    # Stores the key if it is new or expired; returns False when it is still remembered.
    # No awaits inside, so on one event loop this check-and-set cannot interleave.
    async def claim(self, key: str) -> bool:
        self._drop_expired_keys()
        if key in self._expires_at_by_key:
            return False
        self._expires_at_by_key[key] = self._clock() + self._ttl_seconds
        return True

    # Forgets the key; releasing an unknown key is fine.
    async def release(self, key: str) -> None:
        self._expires_at_by_key.pop(key, None)

    # Removes expired keys from the front of the ordered dict until one is still alive.
    def _drop_expired_keys(self) -> None:
        now = self._clock()
        while self._expires_at_by_key:
            oldest_key, expires_at = next(iter(self._expires_at_by_key.items()))
            if expires_at > now:
                return
            del self._expires_at_by_key[oldest_key]
