"""Speech-to-text / text-to-speech adapters.

The ESP32 sends and receives raw PCM: signed 16-bit little-endian, 16 kHz, mono.

Providers (choose with JARVIS_STT / JARVIS_TTS):

* ``elevenlabs`` - needs ELEVENLABS_API_KEY (+ JARVIS_ELEVENLABS_VOICE for TTS).
* ``cmd``        - any local program, no cloud. ffmpeg is used to convert to PCM.
    JARVIS_STT_CMD  e.g.  whisper-cli -m models/ggml-base.en.bin -f {wav} -nt -np
                    (receives a 16 kHz mono WAV at {wav}, prints the transcript on stdout)
    JARVIS_TTS_CMD  e.g.  piper --model en_US-lessac-medium.onnx --output_file {out}
                          espeak-ng -w {out} --stdin
                    (reads the text on stdin, writes an audio file to {out})
"""
from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import tempfile
import uuid
import urllib.error
import urllib.request
import wave
from pathlib import Path

from .config import Config

RATE = 16000


class SpeechError(RuntimeError):
    pass


def pcm_to_wav(pcm: bytes, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _to_pcm16k(path: Path) -> bytes:
    try:
        proc = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(path),
                               "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-"],
                              capture_output=True, timeout=60)
    except FileNotFoundError as exc:
        raise SpeechError("ffmpeg is required for JARVIS_TTS=cmd (apt install ffmpeg)") from exc
    if proc.returncode != 0:
        raise SpeechError("ffmpeg failed: " + proc.stderr.decode("utf-8", "replace")[-300:])
    return proc.stdout


def _expand(template: str, **values: str) -> list[str]:
    return [tok.format(**values) if "{" in tok else tok for tok in shlex.split(template)]


class Speech:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    @property
    def stt_enabled(self) -> bool:
        return self.cfg.stt in ("elevenlabs", "cmd")

    @property
    def tts_enabled(self) -> bool:
        return self.cfg.tts in ("elevenlabs", "cmd")

    # -- speech to text -----------------------------------------------------
    def transcribe(self, audio: bytes) -> str:
        """`audio` is raw 16 kHz PCM, or a WAV file."""
        wav = audio if audio[:4] == b"RIFF" else pcm_to_wav(audio)
        if self.cfg.stt == "elevenlabs":
            return self._eleven_stt(wav)
        if self.cfg.stt == "cmd":
            tpl = os.environ.get("JARVIS_STT_CMD", "")
            if not tpl:
                raise SpeechError("JARVIS_STT=cmd needs JARVIS_STT_CMD")
            with tempfile.TemporaryDirectory() as d:
                wp = Path(d) / "in.wav"
                wp.write_bytes(wav)
                try:
                    proc = subprocess.run(_expand(tpl, wav=str(wp)), capture_output=True, text=True, timeout=120)
                except FileNotFoundError as exc:
                    raise SpeechError(f"STT command not found: {exc}") from exc
                if proc.returncode != 0:
                    raise SpeechError("STT command failed: " + proc.stderr[-300:])
                return proc.stdout.strip()
        raise SpeechError("speech-to-text is not configured (set JARVIS_STT)")

    def _eleven_key(self) -> str:
        key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not key:
            raise SpeechError("ELEVENLABS_API_KEY is not set")
        return key

    def _eleven_stt(self, wav: bytes) -> str:
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (("model_id", os.environ.get("JARVIS_ELEVENLABS_STT_MODEL", "scribe_v1")),):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
                     "Content-Type: audio/wav\r\n\r\n".encode() + wav + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            "https://api.elevenlabs.io/v1/speech-to-text", data=b"".join(parts), method="POST",
            headers={"xi-api-key": self._eleven_key(), "Content-Type": f"multipart/form-data; boundary={boundary}"})
        return (json.loads(self._open(req).decode()).get("text") or "").strip()

    # -- text to speech ------------------------------------------------------
    def synthesize(self, text: str) -> bytes:
        text = text.strip()
        if not text:
            return b""
        if self.cfg.tts == "elevenlabs":
            voice = os.environ.get("JARVIS_ELEVENLABS_VOICE", "")
            if not voice:
                raise SpeechError("set JARVIS_ELEVENLABS_VOICE to a voice id")
            body = json.dumps({"text": text, "model_id": os.environ.get("JARVIS_ELEVENLABS_TTS_MODEL", "eleven_flash_v2_5")})
            req = urllib.request.Request(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000",
                data=body.encode(), method="POST",
                headers={"xi-api-key": self._eleven_key(), "Content-Type": "application/json"})
            return self._open(req)
        if self.cfg.tts == "cmd":
            tpl = os.environ.get("JARVIS_TTS_CMD", "")
            if not tpl:
                raise SpeechError("JARVIS_TTS=cmd needs JARVIS_TTS_CMD")
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "out.audio"
                try:
                    proc = subprocess.run(_expand(tpl, out=str(out)), input=text, capture_output=True, text=True, timeout=120)
                except FileNotFoundError as exc:
                    raise SpeechError(f"TTS command not found: {exc}") from exc
                if proc.returncode != 0 or not out.exists():
                    raise SpeechError("TTS command failed: " + proc.stderr[-300:])
                return _to_pcm16k(out)
        raise SpeechError("text-to-speech is not configured (set JARVIS_TTS)")

    @staticmethod
    def _open(req: urllib.request.Request) -> bytes:
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as exc:
            raise SpeechError(f"speech API error {exc.code}: {exc.read()[:200].decode('utf-8', 'replace')}") from exc
        except urllib.error.URLError as exc:
            raise SpeechError(f"speech API unreachable: {exc.reason}") from exc
