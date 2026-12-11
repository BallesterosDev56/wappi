import asyncio
from types import SimpleNamespace
from uuid import uuid4

from api.voice.session import VoiceSession


# Records metric calls in order so the test can compare started and ended.
class RecordingMetrics:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    async def record_call_started(self, *, user_id, source) -> None:
        self.events.append(("started", source))

    async def record_call_ended(self, *, user_id, duration_s, end_reason) -> None:
        self.events.append(("ended", end_reason))


# Media that only accepts speech, since an unlinked call never converses.
class SilentMedia:
    async def say(self, text: str) -> None:
        return None

    async def close(self) -> None:
        return None


# An unlinked call must still record voice_call_started before voice_call_ended.
def test_unlinked_call_records_started_and_ended() -> None:
    async def no_token(_user_id):
        return None

    async def create_link(_user_id) -> str:
        return "https://example.test/link"

    async def send(*_args) -> None:
        return None

    async def end(_reason: str) -> None:
        return None

    metrics = RecordingMetrics()
    call = SimpleNamespace(call_id="c1", source="kapso", user_id=uuid4(), chat_id="1", end=end)
    session = VoiceSession(
        call,
        credentials=SimpleNamespace(get_access_token=no_token),
        links=SimpleNamespace(create_link=create_link),
        sender=SimpleNamespace(send=send),
        metrics=metrics,
        media=SilentMedia(),
        build_conversation=None,
        max_call_seconds=5,
    )

    assert asyncio.run(session.run()) == "unlinked"
    assert metrics.events == [("started", "kapso"), ("ended", "unlinked")]
