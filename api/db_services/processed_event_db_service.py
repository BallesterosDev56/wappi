from api.repositories.processed_event_repository import InMemoryProcessedEventRepository


# Idempotency store the services use; today it wraps the in-memory repo, later Redis or Postgres.
class ProcessedEventDbService:
    # Keeps the repository we were given (injected, so swapping storage never touches services).
    def __init__(self, repository: InMemoryProcessedEventRepository) -> None:
        self._repository = repository

    # Marks the key as taken; False means it is a duplicate.
    async def claim(self, key: str) -> bool:
        return await self._repository.claim(key)

    # Frees the key so a retry can take it again.
    async def release(self, key: str) -> None:
        await self._repository.release(key)


# Builds the idempotency store with its repository, so callers never import repositories.
def build_processed_event_db_service(ttl_seconds: int) -> ProcessedEventDbService:
    return ProcessedEventDbService(InMemoryProcessedEventRepository(ttl_seconds=ttl_seconds))
