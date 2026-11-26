import base64
import io
import os
from urllib.parse import urlsplit
import wave

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse
import httpx

from bianliang.providers.security import protect_http_logs

router = APIRouter(prefix="/api/v2/speech", tags=["speech"])
MAX_BYTES = 2 * 1024 * 1024


class SpeechClient:
    def __init__(self, *, transport=None):
        self.transport = transport

    async def transcribe(self, content, key, base):
        protect_http_logs(key)
        payload = {"model": "qwen-audio-3.1-asr-flash", "input": {"messages": [{"role": "user", "content": [{
            "type": "input_audio", "input_audio": {"data": "data:audio/wav;base64," + base64.b64encode(content).decode("ascii")}}]}]},
            "parameters": {"format": "wav", "sample_rate": "16000", "keep_dialect": True}}
        try:
            async with httpx.AsyncClient(timeout=40, transport=self.transport, follow_redirects=False) as client:
                response = await client.post(base + "/services/aigc/multimodal-generation/generation", json=payload,
                    headers={"Authorization": "Bearer " + key, "X-DashScope-SSE": "disable"})
                response.raise_for_status()
                body = response.json()
                if body.get("code"):
                    raise ValueError
                output = body["output"]
                text = output.get("text")
                if text is None:
                    text = output["output"]["sentence"]["text"]
                if not isinstance(text, str) or not text.strip():
                    raise ValueError
                return text.strip()
        except httpx.TimeoutException:
            raise HTTPException(504, "speech_timeout") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(502, "speech_failed") from None


def speech_client():
    return SpeechClient()


def configuration():
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key:
        raise HTTPException(503, "speech_not_configured")
    base = os.environ.get("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/api/v1").rstrip("/")
    try:
        parts = urlsplit(base)
        host = parts.hostname or ""
        allowed = host in ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com") or host.endswith((".cn-beijing.maas.aliyuncs.com", ".ap-southeast-1.maas.aliyuncs.com"))
        valid = allowed and parts.scheme == "https" and parts.path == "/api/v1" and parts.port in (None, 443) and not (parts.username or parts.password or parts.query or parts.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(503, "speech_invalid_configuration")
    return key, base


def validate_wav(content):
    try:
        with wave.open(io.BytesIO(content), "rb") as audio:
            if audio.getnchannels() != 1 or audio.getsampwidth() != 2 or audio.getframerate() != 16000 or audio.getcomptype() != "NONE":
                raise HTTPException(415, "speech_wav_format_required")
            frames = audio.getnframes()
            if not 1 <= frames <= 60 * 16000:
                raise HTTPException(422, "speech_duration_invalid")
            if len(audio.readframes(frames)) != frames * 2:
                raise HTTPException(422, "speech_wav_incomplete")
    except (wave.Error, EOFError, ValueError):
        raise HTTPException(415, "speech_wav_invalid") from None


@router.post("/transcriptions")
async def transcription(file: UploadFile = File(...), client: SpeechClient = Depends(speech_client)):
    try:
        key, base = configuration()
        content = await file.read(MAX_BYTES + 1)
    finally:
        await file.close()
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "speech_too_large")
    validate_wav(content)
    return JSONResponse({"text": await client.transcribe(content, key, base)}, headers={"Cache-Control": "no-store"})
