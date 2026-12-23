import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from app.services.auth_service import get_current_user
from app.services.voice_service import (
    VoiceServiceError,
    VoiceServiceUnavailable,
    synthesize_speech,
    transcribe_audio,
)
from app.core.rate_limiter import voice_limiter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])

MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10MB -- generous for a single spoken question
MAX_TTS_CHARS = 1000  # cap length so a runaway insights block doesn't blow up cost/latency


def _rate_limit_guard(request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if voice_limiter.is_rate_limited(client_ip):
        raise HTTPException(status_code=429, detail="Too many voice requests. Please slow down.")


@router.post("/transcribe")
async def voice_transcribe(
    request: Request,
    audio: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """Accepts a recorded audio clip, returns the transcribed question text."""
    _rate_limit_guard(request)

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio file too large (max 10MB).")

    content_type = audio.content_type or "audio/wav"

    try:
        text = await transcribe_audio(audio_bytes, content_type=content_type)
    except VoiceServiceUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except VoiceServiceError as exc:
        logger.warning(f"Voice transcription failed: {exc}")
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Unexpected error during voice transcription")
        raise HTTPException(status_code=500, detail="Voice transcription failed unexpectedly.")

    if not text:
        raise HTTPException(status_code=422, detail="Could not understand the audio. Please try again.")

    return {"text": text}


@router.post("/speak")
async def voice_speak(
    request: Request,
    text: str = Form(...),
    current_user: dict = Depends(get_current_user),
):
    """Converts text (e.g. an insight/explanation) to speech, returns MP3 bytes."""
    _rate_limit_guard(request)

    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="No text provided.")

    truncated = text[:MAX_TTS_CHARS]

    try:
        audio_bytes = await synthesize_speech(truncated)
    except VoiceServiceUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except VoiceServiceError as exc:
        logger.warning(f"Voice synthesis failed: {exc}")
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Unexpected error during voice synthesis")
        raise HTTPException(status_code=500, detail="Voice synthesis failed unexpectedly.")

    return Response(content=audio_bytes, media_type="audio/mpeg")