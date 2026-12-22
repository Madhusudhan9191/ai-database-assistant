"""
Voice Service — Azure Speech (REST API, not the native SDK).

Uses Azure's plain REST endpoints for speech-to-text and text-to-speech
instead of the azure-cognitiveservices-speech SDK. Deliberate choice:
- No native binary dependency (SDK ships a large compiled extension that's
  awkward in slim containers / serverless).
- Easier to reason about and test with plain httpx calls.
- Same Azure Speech resource works for both; nothing else to provision.

Non-streaming by design for v1 (record -> upload -> transcribe -> respond ->
play), per the phased build plan. Streaming STT/TTS can replace this module's
internals later without changing the route contracts.
"""

import logging
from xml.sax.saxutils import escape as xml_escape

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class VoiceServiceUnavailable(Exception):
    """Raised when Azure Speech credentials aren't configured yet."""


class VoiceServiceError(Exception):
    """Raised when Azure Speech is configured but the API call itself failed."""


def _is_configured() -> bool:
    return bool(settings.azure_speech_key) and bool(settings.azure_speech_region)


def _require_configured():
    if not _is_configured():
        raise VoiceServiceUnavailable(
            "Voice features aren't configured yet. Set AZURE_SPEECH_KEY and "
            "AZURE_SPEECH_REGION in your .env to enable them."
        )


async def transcribe_audio(audio_bytes: bytes, content_type: str = "audio/wav", language: str = "en-US") -> str:
    """Sends recorded audio to Azure Speech-to-Text, returns the transcript.
    Expects a single-utterance recording (browser MediaRecorder output is fine)."""
    _require_configured()

    region = settings.azure_speech_region
    url = f"https://{region}.stt.speech.microsoft.com/speech/recognition/conversation/cognitiveservices/v1"
    params = {"language": language, "format": "detailed"}
    headers = {
        "Ocp-Apim-Subscription-Key": settings.azure_speech_key,
        "Content-Type": content_type,
        "Accept": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(url, params=params, headers=headers, content=audio_bytes)
    except httpx.HTTPError as exc:
        raise VoiceServiceError(f"Could not reach Azure Speech STT: {exc}") from exc

    if response.status_code != 200:
        raise VoiceServiceError(f"Azure Speech STT returned {response.status_code}: {response.text[:200]}")

    data = response.json()
    status = data.get("RecognitionStatus")
    if status != "Success":
        raise VoiceServiceError(f"Speech recognition did not succeed (status={status}).")

    return data.get("DisplayText", "").strip()


async def _get_access_token() -> str:
    region = settings.azure_speech_region
    url = f"https://{region}.api.cognitive.microsoft.com/sts/v1.0/issuetoken"
    headers = {"Ocp-Apim-Subscription-Key": settings.azure_speech_key}

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(url, headers=headers)
    except httpx.HTTPError as exc:
        raise VoiceServiceError(f"Could not reach Azure Speech token endpoint: {exc}") from exc

    if response.status_code != 200:
        raise VoiceServiceError(f"Azure Speech token request returned {response.status_code}.")

    return response.text


async def synthesize_speech(text: str, voice_name: str = None) -> bytes:
    """Converts text to speech via Azure Neural TTS. Returns MP3 bytes."""
    _require_configured()

    voice_name = voice_name or settings.azure_speech_voice
    region = settings.azure_speech_region
    token = await _get_access_token()

    url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
    ssml = (
        "<speak version='1.0' xml:lang='en-US'>"
        f"<voice xml:lang='en-US' xml:gender='Female' name='{voice_name}'>"
        f"{xml_escape(text)}"
        "</voice></speak>"
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/ssml+xml",
        "X-Microsoft-OutputFormat": "audio-16khz-128kbitrate-mono-mp3",
        "User-Agent": "ai-db-assistant-voice-layer",
    }

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(url, headers=headers, content=ssml.encode("utf-8"))
    except httpx.HTTPError as exc:
        raise VoiceServiceError(f"Could not reach Azure Speech TTS: {exc}") from exc

    if response.status_code != 200:
        raise VoiceServiceError(f"Azure Speech TTS returned {response.status_code}: {response.text[:200]}")

    return response.content