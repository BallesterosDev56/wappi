from __future__ import annotations

from typing import Any, Protocol

import httpx


class VoiceTranscriber(Protocol):
    async def transcribe(self, media_id: str) -> str: ...


class GroqWhisperTranscriber:
    def __init__(self, settings: Any) -> None:
        self.settings = settings

    async def transcribe(self, media_id: str) -> str:
        kapso_key = self.settings.KAPSO_API_KEY.get_secret_value()
        groq_key = self.settings.GROQ_API_KEY.get_secret_value()
        stt_model = self.settings.STT_MODEL
        headers = {"Authorization": f"Bearer {kapso_key}"}
        async with httpx.AsyncClient() as client:
            audio = await client.get(f"https://api.kapso.ai/v1/media/{media_id}", headers=headers)
            audio.raise_for_status()
            response = await client.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {groq_key}"},
                files={"file": (f"{media_id}.ogg", audio.content, "audio/ogg")},
                data={"model": stt_model},
            )
            response.raise_for_status()
            return str(response.json()["text"])
