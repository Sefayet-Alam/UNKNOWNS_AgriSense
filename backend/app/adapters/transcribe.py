"""Voice-note transcription via Gemini or OpenRouter (Tier 2 accessibility).

Low-literacy farmers can send a spoken voice note instead of typing; this
adapter turns the audio into text (Bengali or English) that then flows through
the normal agent pipeline. Gemini transcribes natively in Bengali, so no
separate ASR service is needed. With ``GEMINI_API_KEY`` set the Gemini API is
called directly; otherwise the same model family is reached through OpenRouter
with the ``OPENROUTER_API_KEY`` the chat agent already uses.

Design mirrors the other adapters: an injectable client so tests run offline,
a typed ``TranscribeError`` sentinel, and no invention — a failure raises rather
than fabricating a transcript. The LLM here does one narrow job (speech->text);
the agentic reasoning still happens downstream on the transcribed text.
"""
from __future__ import annotations

import base64
import logging

import httpx

from ..config import settings

log = logging.getLogger("agrisense.adapters.transcribe")

_TRANSCRIBE_PROMPT = (
    "You are a speech-to-text engine for a Bangladeshi farming assistant. "
    "Transcribe the attached voice note VERBATIM in its original language "
    "(usually Bengali or English). Output ONLY the transcript text with no "
    "quotes, labels, or commentary. If the audio is silent or unintelligible, "
    "output an empty string."
)


# OpenRouter takes a container name rather than a MIME type.
_OPENROUTER_FORMAT_BY_MIME = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
}


class TranscribeError(Exception):
    """Transcription provider unavailable or returned no usable text."""


def _build_client():
    if not settings.GEMINI_API_KEY:
        raise TranscribeError("neither GEMINI_API_KEY nor OPENROUTER_API_KEY is configured")
    try:
        from google import genai
    except Exception as exc:  # pragma: no cover - import guard
        raise TranscribeError(f"google-genai unavailable: {exc}") from exc
    return genai.Client(api_key=settings.GEMINI_API_KEY)


async def _transcribe_openrouter(
    audio_bytes: bytes,
    mime_type: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict:
    audio_format = _OPENROUTER_FORMAT_BY_MIME.get(mime_type)
    if audio_format is None:
        raise TranscribeError(f"unsupported audio type: {mime_type}")
    model = settings.OPENROUTER_TRANSCRIBE_MODEL
    body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _TRANSCRIBE_PROMPT},
                    {
                        "type": "input_audio",
                        "input_audio": {
                            "data": base64.b64encode(audio_bytes).decode("ascii"),
                            "format": audio_format,
                        },
                    },
                ],
            }
        ],
    }
    owns_client = http_client is None
    http = http_client or httpx.AsyncClient(timeout=60.0)
    try:
        response = await http.post(
            settings.OPENROUTER_BASE_URL.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            json=body,
        )
        response.raise_for_status()
        text = response.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise TranscribeError(f"transcription request failed: {exc}") from exc
    finally:
        if owns_client:
            await http.aclose()
    return {
        "transcript": (text or "").strip(),
        "model": model,
        "mime_type": mime_type,
        "provider": "openrouter",
    }


async def transcribe_audio(
    audio_bytes: bytes,
    mime_type: str,
    *,
    client=None,
    http_client: httpx.AsyncClient | None = None,
) -> dict:
    """Transcribe a voice note to text. Returns ``{"transcript", "model", ...}``.

    ``client`` (Gemini) and ``http_client`` (OpenRouter) may be injected by
    tests. Without either key configured this raises. Raises ``TranscribeError`` on any provider failure so the
    caller degrades instead of inventing a transcript.
    """
    if not audio_bytes:
        raise TranscribeError("empty audio payload")
    if client is None and not settings.GEMINI_API_KEY and settings.OPENROUTER_API_KEY:
        return await _transcribe_openrouter(
            audio_bytes, mime_type, http_client=http_client
        )
    cl = client or _build_client()
    try:
        from google.genai import types

        part = types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)
        response = await cl.aio.models.generate_content(
            model=settings.GEMINI_TRANSCRIBE_MODEL,
            contents=[part, _TRANSCRIBE_PROMPT],
        )
    except TranscribeError:
        raise
    except Exception as exc:
        raise TranscribeError(f"transcription request failed: {exc}") from exc

    transcript = (getattr(response, "text", None) or "").strip()
    return {
        "transcript": transcript,
        "model": settings.GEMINI_TRANSCRIBE_MODEL,
        "mime_type": mime_type,
        "provider": "gemini",
    }
