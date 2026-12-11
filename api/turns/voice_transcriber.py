from __future__ import annotations

from typing import Any, Protocol

import httpx

KAPSO_MEDIA_URL = "https://api.kapso.ai/meta/whatsapp/v24.0/{media_id}"
META_MEDIA_URL = "https://graph.facebook.com/{graph_version}/{media_id}"
META_PROVIDER = "meta"
GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
REQUEST_TIMEOUT_S = 30.0


class VoiceTranscriber(Protocol):
    async def transcribe(self, media_id: str) -> str: ...


class GroqWhisperTranscriber:
    def __init__(self, settings: Any) -> None:
        self.settings = settings

    async def transcribe(self, media_id: str) -> str:
        if not str(media_id).strip():
            raise ValueError("media_id is required for voice transcription")
        if getattr(self.settings, "WHATSAPP_PROVIDER", None) == META_PROVIDER:
            return await self._transcribe_with_meta(media_id)
        kapso_secret = self.settings.KAPSO_API_KEY
        groq_secret = self.settings.GROQ_API_KEY
        if kapso_secret is None or not kapso_secret.get_secret_value().strip():
            raise RuntimeError("KAPSO_API_KEY is required for voice transcription")
        if groq_secret is None or not groq_secret.get_secret_value().strip():
            raise RuntimeError("GROQ_API_KEY is required for voice transcription")
        phone_number_id = str(self.settings.KAPSO_PHONE_NUMBER_ID).strip()
        if not phone_number_id:
            raise RuntimeError("KAPSO_PHONE_NUMBER_ID is required for voice transcription")
        kapso_key = kapso_secret.get_secret_value()
        groq_key = groq_secret.get_secret_value()
        stt_model = self.settings.STT_MODEL
        if not str(stt_model).strip():
            raise RuntimeError("STT_MODEL is required for voice transcription")
        kapso_headers = {"X-API-Key": kapso_key}
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
            metadata_response = await client.get(
                KAPSO_MEDIA_URL.format(media_id=media_id),
                params={"phone_number_id": phone_number_id},
                headers=kapso_headers,
            )
            metadata_response.raise_for_status()
            metadata = metadata_response.json()
            metadata = metadata.get("data", metadata) if isinstance(metadata, dict) else {}
            media_url = (
                metadata.get("download_url")
                or metadata.get("url")
                or metadata.get("media_url")
            )
            if not media_url:
                raise RuntimeError("Kapso media metadata did not include a download URL")
            # The URL is signed by Kapso; never forward the API key to its host.
            audio = await client.get(media_url)
            audio.raise_for_status()
            response = await client.post(
                GROQ_TRANSCRIPTION_URL,
                headers={"Authorization": f"Bearer {groq_key}"},
                files={"file": (f"{media_id}.ogg", audio.content, "audio/ogg")},
                data={"model": stt_model},
            )
            response.raise_for_status()
            return str(response.json()["text"])

    # Downloads a voice note from Meta (the bearer token is needed) and transcribes it.
    async def _transcribe_with_meta(self, media_id: str) -> str:
        token_secret = self.settings.META_GRAPH_ACCESS_TOKEN
        groq_secret = self.settings.GROQ_API_KEY
        if token_secret is None or not token_secret.get_secret_value().strip():
            raise RuntimeError("META_GRAPH_ACCESS_TOKEN is required for voice transcription")
        if groq_secret is None or not groq_secret.get_secret_value().strip():
            raise RuntimeError("GROQ_API_KEY is required for voice transcription")
        stt_model = self.settings.STT_MODEL
        if not str(stt_model).strip():
            raise RuntimeError("STT_MODEL is required for voice transcription")
        meta_headers = {"Authorization": f"Bearer {token_secret.get_secret_value()}"}
        media_url = META_MEDIA_URL.format(
            graph_version=self.settings.META_GRAPH_VERSION, media_id=media_id
        )
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
            metadata_response = await client.get(media_url, headers=meta_headers)
            metadata_response.raise_for_status()
            download_url = metadata_response.json().get("url")
            if not download_url:
                raise RuntimeError("Meta media metadata did not include a download URL")
            audio = await client.get(download_url, headers=meta_headers)
            audio.raise_for_status()
            response = await client.post(
                GROQ_TRANSCRIPTION_URL,
                headers={"Authorization": f"Bearer {groq_secret.get_secret_value()}"},
                files={"file": (f"{media_id}.ogg", audio.content, "audio/ogg")},
                data={"model": stt_model},
            )
            response.raise_for_status()
            return str(response.json()["text"])
