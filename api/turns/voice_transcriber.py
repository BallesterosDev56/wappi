from __future__ import annotations

from typing import Any, Protocol

import httpx

KAPSO_MEDIA_URL = "https://api.kapso.ai/v1/media/{media_id}"
GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
REQUEST_TIMEOUT_S = 30.0


class VoiceTranscriber(Protocol):
    async def transcribe(self, media_id: str) -> str: ...


class GroqWhisperTranscriber:
    def __init__(self, settings: Any) -> None:
        self.settings = settings

    async def transcribe(self, media_id: str) -> str:
        if self.settings.KAPSO_API_KEY is None:
            raise RuntimeError("KAPSO_API_KEY is required for voice transcription")
        if self.settings.GROQ_API_KEY is None:
            raise RuntimeError("GROQ_API_KEY is required for voice transcription")
        kapso_key = self.settings.KAPSO_API_KEY.get_secret_value()
        groq_key = self.settings.GROQ_API_KEY.get_secret_value()
        stt_model = self.settings.STT_MODEL
        kapso_headers = {"Authorization": f"Bearer {kapso_key}"}
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
            metadata_response = await client.get(
                KAPSO_MEDIA_URL.format(media_id=media_id), headers=kapso_headers
            )
            metadata_response.raise_for_status()
            metadata = metadata_response.json()
            metadata = metadata.get("data", metadata) if isinstance(metadata, dict) else {}
            media_url = (
                metadata.get("url")
                or metadata.get("download_url")
                or metadata.get("media_url")
            )
            if not media_url:
                raise RuntimeError("Kapso media metadata did not include a download URL")
            media_host = httpx.URL(media_url).host
            if media_host != "api.kapso.ai":
                media_headers = {}
            else:
                media_headers = kapso_headers
            audio = await client.get(media_url, headers=media_headers)
            audio.raise_for_status()
            response = await client.post(
                GROQ_TRANSCRIPTION_URL,
                headers={"Authorization": f"Bearer {groq_key}"},
                files={"file": (f"{media_id}.ogg", audio.content, "audio/ogg")},
                data={"model": stt_model},
            )
            response.raise_for_status()
            return str(response.json()["text"])
