"""External OpenAI-compatible ASR client (VoiceStudio preset) for the Whisper slot.

When ``external_asr_url`` is set in config, the non-GigaAM engine slot uses
this client instead of loading local ``faster-whisper`` weights, avoiding
duplicate models on disk and in VRAM.

- Uses HTTP only (never embeds or bundles AGPL VoiceStudio code or weights).
- Probes ``GET /engines`` (VoiceStudio) to display the active remote engine
  and model, falling back to ``GET /health`` and ``GET /v1/models`` for generic
  OpenAI-compatible ASR servers.
- Sends ``POST /v1/audio/transcriptions`` as ``multipart/form-data`` with
  ``model=whisper-1`` by default so VoiceStudio routes to its active engine
  instead of returning ``400 model_not_active``.
- Never logs or exposes API tokens in ``repr()``, logs, or error messages.
"""
from __future__ import annotations

import contextlib
import http.client
import io
import json
import math
import mimetypes
import os
import threading
import time
import urllib.parse
import uuid
import wave
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np
import transcript

SAMPLE_RATE = 16000
DEFAULT_VOICESTUDIO_URL = "http://127.0.0.1:3900"
DEFAULT_MODEL_ALIAS = "whisper-1"
DEFAULT_TIMEOUT_S = 60.0
DEFAULT_DICTATION_TIMEOUT_S = 20.0
DEFAULT_PROBE_TIMEOUT_S = 6.0
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024


class ExternalASRError(RuntimeError):
    """Error raised when calling an external ASR HTTP service."""

    def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class ExternalASRCancelled(ExternalASRError):
    """Raised when an external ASR call is cancelled by the caller."""


@dataclass(frozen=True)
class ExternalASRStatus:
    """Health and active engine info returned by ``probe_server``."""

    ok: bool
    kind: str = "openai"
    version: str = ""
    active_engine: str = ""
    active_model: str = ""
    error: str = ""


def is_enabled(cfg: dict[str, Any] | None) -> bool:
    """True when an external ASR base URL is configured."""
    return bool(str((cfg or {}).get("external_asr_url") or "").strip())


def _parse_base_url(raw_url: str) -> tuple[str, str, int, str] | None:
    """Return ``(scheme, host, port, base_path)`` or ``None`` if invalid."""
    text = raw_url.strip()
    if not text:
        return None
    parsed = urllib.parse.urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = (parsed.hostname or "").strip()
    if not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    if port <= 0 or port > 65535:
        return None
    base_path = parsed.path.rstrip("/")
    return scheme, host, port, base_path


def _clamp_timeout(value: Any, default: float, low: float, high: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:
        return default
    return max(low, min(high, num))


def _auth_header(token: str) -> dict[str, str]:
    clean = token.strip()
    if not clean:
        return {}
    return {"Authorization": f"Bearer {clean}"}


def _join_path(base_path: str, suffix: str) -> str:
    if not base_path:
        return suffix
    return f"{base_path}{suffix}"


def _open_connection(scheme: str, host: str, port: int,
                     timeout: float) -> http.client.HTTPConnection:
    if scheme == "https":
        return http.client.HTTPSConnection(host, port, timeout=timeout)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _read_bounded(resp: http.client.HTTPResponse,
                  limit: int = MAX_RESPONSE_BYTES) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ExternalASRError("External ASR response exceeded size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _extract_error(parsed: Any, raw_text: str) -> tuple[str, str]:
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")
            msg = str(err.get("message") or code or "")
            if msg:
                return msg, code
        elif isinstance(err, str) and err:
            return err, str(parsed.get("code") or "")
        detail = parsed.get("detail")
        if isinstance(detail, str) and detail:
            return detail, str(parsed.get("code") or "")
        msg = str(parsed.get("message") or "")
        if msg:
            return msg, str(parsed.get("code") or "")
    return raw_text.strip()[:240], ""


def _http_get_json(url: str, path: str, *, token: str = "",
                   timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> tuple[int, Any, str]:
    parsed_url = _parse_base_url(url)
    if parsed_url is None:
        raise ExternalASRError("Invalid external_asr_url")
    scheme, host, port, base_path = parsed_url
    headers = {"Accept": "application/json", "Connection": "close"}
    headers.update(_auth_header(token))
    conn = _open_connection(scheme, host, port, timeout=timeout_s)
    try:
        conn.request("GET", _join_path(base_path, path), headers=headers)
        resp = conn.getresponse()
        raw = _read_bounded(resp)
        status = int(resp.status)
    except ExternalASRError:
        raise
    except (OSError, http.client.HTTPException, TimeoutError) as exc:
        raise ExternalASRError(
            f"External ASR transport error: {type(exc).__name__}"
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            conn.close()
    text = raw.decode("utf-8", errors="replace")
    data: Any = None
    if text.strip():
        with contextlib.suppress(json.JSONDecodeError):
            data = json.loads(text)
    return status, data, text


def probe_server(url: str, *, token: str = "",
                 timeout_s: float = DEFAULT_PROBE_TIMEOUT_S) -> ExternalASRStatus:
    """Check whether an external ASR service is reachable and inspect its engine."""
    if _parse_base_url(url) is None:
        return ExternalASRStatus(ok=False, error="invalid_url")
    budget = _clamp_timeout(timeout_s, DEFAULT_PROBE_TIMEOUT_S, 0.3, 15.0)
    version = ""
    with contextlib.suppress(ExternalASRError):
        status, parsed, _ = _http_get_json(url, "/health", token=token, timeout_s=budget)
        if status == 200 and isinstance(parsed, dict):
            version = str(parsed.get("version") or "")

    # VoiceStudio exposes /engines with asr.active and asr.active_model.
    try:
        status, parsed, _ = _http_get_json(url, "/engines", token=token, timeout_s=budget)
    except ExternalASRError as exc:
        return ExternalASRStatus(ok=False, error=str(exc))

    if status == 200 and isinstance(parsed, dict) and isinstance(parsed.get("asr"), dict):
        asr_info = parsed["asr"]
        return ExternalASRStatus(
            ok=True,
            kind="voicestudio",
            version=version,
            active_engine=str(asr_info.get("active") or ""),
            active_model=str(asr_info.get("active_model") or ""),
        )

    # Generic OpenAI-compatible ASR server fallback (/v1/models).
    try:
        status, parsed, raw_text = _http_get_json(
            url, "/v1/models", token=token, timeout_s=budget
        )
    except ExternalASRError as exc:
        return ExternalASRStatus(ok=False, error=str(exc))
    if status == 200:
        active_model = ""
        if isinstance(parsed, dict) and isinstance(parsed.get("data"), list):
            for item in parsed["data"]:
                if isinstance(item, dict) and item.get("id"):
                    active_model = str(item["id"])
                    break
        return ExternalASRStatus(
            ok=True,
            kind="openai",
            version=version,
            active_model=active_model,
        )
    msg, _ = _extract_error(parsed, raw_text)
    return ExternalASRStatus(
        ok=False, error=f"HTTP {status}: {msg}" if msg else f"HTTP {status}"
    )


def _encode_wav_bytes(audio: np.ndarray[Any, Any],
                      sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode a 1D float32 [-1, 1] array as 16-bit mono PCM WAV in memory."""
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return b""
    clipped = np.clip(arr, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _safe_filename(name: str) -> str:
    base = os.path.basename(name or "audio.wav")
    return base.replace('"', "").replace("\r", "").replace("\n", "") or "audio.wav"


def _multipart_fields(
    boundary: str,
    fields: list[tuple[str, str]],
    filename: str,
    content_type: str,
    file_size: int,
) -> tuple[bytes, bytes]:
    b = boundary.encode("ascii")
    parts: list[bytes] = []
    for name, value in fields:
        parts.append(
            b"--" + b + b"\r\n"
            + f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
            + value.encode("utf-8") + b"\r\n"
        )
    safe = _safe_filename(filename)
    parts.append(
        b"--" + b + b"\r\n"
        + f'Content-Disposition: form-data; name="file"; filename="{safe}"\r\n'.encode()
        + f"Content-Type: {content_type}\r\n\r\n".encode()
    )
    prefix = b"".join(parts)
    suffix = b"\r\n--" + b + b"--\r\n"
    _ = file_size
    return prefix, suffix


def _build_fields(
    *,
    model: str,
    language: str | None,
    prompt: str | None,
    temperature: float | None,
    word_timestamps: bool,
) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = [
        ("model", model.strip() or DEFAULT_MODEL_ALIAS),
        ("response_format", "verbose_json"),
    ]
    lang = str(language or "").strip().lower()
    if lang and lang != "auto":
        fields.append(("language", lang))
    if prompt and prompt.strip():
        fields.append(("prompt", prompt.strip()))
    if temperature is not None:
        fields.append(("temperature", str(float(temperature))))
    fields.append(("timestamp_granularities[]", "segment"))
    if word_timestamps:
        fields.append(("timestamp_granularities[]", "word"))
    return fields


def _send_multipart(
    url: str,
    *,
    token: str,
    fields: list[tuple[str, str]],
    filename: str,
    content_type: str,
    file_bytes: bytes | None = None,
    file_path: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[int, Any, str]:
    parsed_url = _parse_base_url(url)
    if parsed_url is None:
        raise ExternalASRError("Invalid external_asr_url")
    if should_stop is not None and should_stop():
        raise ExternalASRCancelled("External ASR request cancelled")

    scheme, host, port, base_path = parsed_url
    boundary = "----vibeforma" + uuid.uuid4().hex
    if file_bytes is not None:
        file_size = len(file_bytes)
    elif file_path is not None:
        try:
            file_size = os.path.getsize(file_path)
        except OSError as exc:
            raise ExternalASRError(f"Cannot read input file: {exc}") from exc
    else:
        raise ExternalASRError("No audio payload provided")
    if file_size > MAX_UPLOAD_BYTES:
        raise ExternalASRError("Input file exceeds external ASR upload limit")

    prefix, suffix = _multipart_fields(boundary, fields, filename, content_type, file_size)
    total_len = len(prefix) + file_size + len(suffix)
    headers: dict[str, str] = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(total_len),
        "Accept": "application/json",
        "Connection": "close",
    }
    headers.update(_auth_header(token))

    conn = _open_connection(scheme, host, port, timeout=timeout_s)
    try:
        conn.putrequest("POST", _join_path(base_path, "/v1/audio/transcriptions"))
        for key, value in headers.items():
            conn.putheader(key, value)
        conn.endheaders()
        conn.send(prefix)
        if file_bytes is not None:
            conn.send(file_bytes)
        elif file_path is not None:
            with open(file_path, "rb") as fh:
                while True:
                    if should_stop is not None and should_stop():
                        raise ExternalASRCancelled("External ASR request cancelled")
                    chunk = fh.read(262144)
                    if not chunk:
                        break
                    conn.send(chunk)
        conn.send(suffix)
        if should_stop is not None and should_stop():
            raise ExternalASRCancelled("External ASR request cancelled")
        resp = conn.getresponse()
        raw = _read_bounded(resp)
        status = int(resp.status)
    except (ExternalASRCancelled, ExternalASRError):
        raise
    except (OSError, http.client.HTTPException, TimeoutError) as exc:
        raise ExternalASRError(
            f"External ASR transport error: {type(exc).__name__}"
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            conn.close()

    text = raw.decode("utf-8", errors="replace")
    parsed: Any = None
    if text.strip():
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(text)
    return status, parsed, text


def _opt_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        return num if math.isfinite(num) else None
    return None


def _parse_words(raw_words: Any) -> list[transcript.Word] | None:
    if not isinstance(raw_words, list) or not raw_words:
        return None
    words: list[transcript.Word] = []
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        word_text = str(item.get("word") if "word" in item else item.get("text") or "")
        if not word_text.strip():
            continue
        start_raw = _opt_float(item.get("start"))
        start = max(0.0, start_raw if start_raw is not None else 0.0)
        end_raw = _opt_float(item.get("end"))
        end = max(start, end_raw if end_raw is not None else start)
        prob = _opt_float(item.get("probability"))
        words.append(
            transcript.Word(start=start, end=end,
                            text=word_text, probability=prob)
        )
    return words or None


def _parse_transcription_response(
    parsed: Any, raw_text: str, *, fallback_duration: float = 0.0
) -> tuple[str, list[transcript.Segment], float]:
    """Extract ``(text, segments, duration)`` from OpenAI transcription JSON."""
    if not isinstance(parsed, dict):
        text = raw_text.strip()
        if not text:
            return "", [], fallback_duration
        seg = transcript.Segment(start=0.0, end=max(0.0, fallback_duration), text=text)
        return text, [seg], fallback_duration

    duration = _opt_float(parsed.get("duration"))
    dur = max(0.0, duration) if duration is not None else max(0.0, fallback_duration)
    top_text = str(parsed.get("text") or "").strip()
    top_words = _parse_words(parsed.get("words"))
    raw_segments = parsed.get("segments")
    segments: list[transcript.Segment] = []
    if isinstance(raw_segments, list):
        for item in raw_segments:
            if not isinstance(item, dict):
                continue
            seg_text = str(item.get("text") or "").strip()
            if not seg_text:
                continue
            start = max(0.0, _opt_float(item.get("start")) or 0.0)
            end = max(start, _opt_float(item.get("end")) or start)
            seg_words = _parse_words(item.get("words"))
            segments.append(
                transcript.Segment(
                    start=start,
                    end=end,
                    text=seg_text,
                    words=seg_words,
                    avg_logprob=_opt_float(item.get("avg_logprob")),
                    compression_ratio=_opt_float(item.get("compression_ratio")),
                    no_speech_prob=_opt_float(item.get("no_speech_prob")),
                    temperature=_opt_float(item.get("temperature")),
                )
            )
    if segments and top_words and all(seg.words is None for seg in segments):
        for seg in segments:
            seg_words = [
                w for w in top_words
                if w.end >= seg.start - 0.05 and w.start <= seg.end + 0.05
            ]
            if seg_words:
                seg.words = seg_words
    if not segments and top_text:
        segments.append(
            transcript.Segment(start=0.0, end=dur, text=top_text, words=top_words)
        )
    if not top_text and segments:
        top_text = " ".join(seg.text for seg in segments)
    return top_text, segments, dur


def transcribe_wav_bytes(
    url: str,
    wav_bytes: bytes,
    *,
    token: str = "",
    model: str = DEFAULT_MODEL_ALIAS,
    language: str | None = None,
    prompt: str | None = None,
    temperature: float | None = None,
    word_timestamps: bool = False,
    timeout_s: float = DEFAULT_DICTATION_TIMEOUT_S,
    duration_hint: float = 0.0,
    should_stop: Callable[[], bool] | None = None,
    max_timeout_s: float = 120.0,
) -> tuple[str, list[transcript.Segment], float]:
    """Send in-memory WAV bytes to ``POST /v1/audio/transcriptions``."""
    fields = _build_fields(
        model=model,
        language=language,
        prompt=prompt,
        temperature=temperature,
        word_timestamps=word_timestamps,
    )
    status, parsed, raw_text = _send_multipart(
        url,
        token=token,
        fields=fields,
        filename="dictation.wav",
        content_type="audio/wav",
        file_bytes=wav_bytes,
        timeout_s=_clamp_timeout(timeout_s, DEFAULT_DICTATION_TIMEOUT_S, 3.0, max_timeout_s),
        should_stop=should_stop,
    )
    if status != 200:
        msg, code = _extract_error(parsed, raw_text)
        raise ExternalASRError(
            f"External ASR failed ({status}): {msg}", status=status, code=code
        )
    return _parse_transcription_response(
        parsed, raw_text, fallback_duration=duration_hint
    )


def transcribe_file_path(
    url: str,
    path: str,
    *,
    token: str = "",
    model: str = DEFAULT_MODEL_ALIAS,
    language: str | None = None,
    prompt: str | None = None,
    temperature: float | None = None,
    word_timestamps: bool = False,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[str, list[transcript.Segment], float]:
    """Upload a local media file to ``POST /v1/audio/transcriptions``."""
    fields = _build_fields(
        model=model,
        language=language,
        prompt=prompt,
        temperature=temperature,
        word_timestamps=word_timestamps,
    )
    guessed, _ = mimetypes.guess_type(path)
    content_type = guessed or "application/octet-stream"
    status, parsed, raw_text = _send_multipart(
        url,
        token=token,
        fields=fields,
        filename=os.path.basename(path),
        content_type=content_type,
        file_path=path,
        timeout_s=_clamp_timeout(timeout_s, DEFAULT_TIMEOUT_S, 5.0, 600.0),
        should_stop=should_stop,
    )
    if status != 200:
        msg, code = _extract_error(parsed, raw_text)
        raise ExternalASRError(
            f"External ASR failed ({status}): {msg}", status=status, code=code
        )
    return _parse_transcription_response(parsed, raw_text)


class ExternalASREngine:
    """Drop-in replacement for the Whisper engine slot backed by HTTP ASR."""

    def __init__(self, cfg: dict[str, Any], log: Any) -> None:
        self.cfg = cfg
        self.log = log
        self.model: Any = None
        self._lock = threading.Lock()
        self.last_segments: list[transcript.Segment] = []
        self.last_language_hint: dict[str, Any] | None = None
        self.last_timings: dict[str, float] = {}
        self.server_kind = ""
        self.remote_engine = ""
        self.remote_model = ""
        self.remote_version = ""
        self._slot_model_name = str(cfg.get("model") or "").strip()

    @property
    def _url(self) -> str:
        return str(self.cfg.get("external_asr_url") or "").strip()

    @property
    def _token(self) -> str:
        return str(self.cfg.get("external_asr_token") or "")

    @property
    def _request_model(self) -> str:
        return str(self.cfg.get("external_asr_model") or "").strip() or DEFAULT_MODEL_ALIAS

    @property
    def model_name(self) -> str:
        """Slot identifier so ``service.py`` adopts this handle without reloading."""
        if self._slot_model_name:
            return self._slot_model_name
        return "external"

    def _language(self, language: str | None = None) -> str:
        lang = str(language or self.cfg.get("language") or "").strip()
        if not lang or lang == "auto":
            return ""
        return lang

    def _load_unlocked(self) -> None:
        status = probe_server(self._url, token=self._token)
        if not status.ok:
            raise ExternalASRError(
                f"External ASR server unavailable at {self._url}: {status.error}"
            )
        self.server_kind = status.kind
        self.remote_engine = status.active_engine
        self.remote_model = status.active_model
        self.remote_version = status.version
        self.model = object()
        self.log.info(
            "External ASR ready (%s%s): engine=%s model=%s",
            status.kind,
            f" {status.version}" if status.version else "",
            status.active_engine or "default",
            status.active_model or self._request_model,
        )

    def load(self) -> None:
        """Verify the external ASR server is reachable (loads no local weights)."""
        with self._lock:
            self._load_unlocked()

    def unload(self) -> None:
        with self._lock:
            self.model = None

    def model_busy(self) -> bool:
        if self.model is None:
            return False
        acquired = self._lock.acquire(blocking=False)
        if acquired:
            self._lock.release()
        return not acquired

    def transcribe(
        self,
        audio: np.ndarray[Any, Any],
        verbose: bool = True,
        *,
        partial: bool = False,
        language: str | None = None,
    ) -> str:
        """Transcribe 16 kHz float32 mono audio via the external ASR server."""
        if self.model is None:
            self.load()
        arr = np.asarray(audio, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return ""
        if partial:
            if arr.size < 4800:
                return ""
            if not self._lock.acquire(blocking=False):
                return ""
            try:
                wav = _encode_wav_bytes(arr)
                text, _, _ = transcribe_wav_bytes(
                    self._url,
                    wav,
                    token=self._token,
                    model=self._request_model,
                    language=self._language(language) or None,
                    timeout_s=min(
                        8.0,
                        _clamp_timeout(
                            self.cfg.get("external_asr_dictation_timeout_s"),
                            DEFAULT_DICTATION_TIMEOUT_S, 3.0, 120.0,
                        ),
                    ),
                    duration_hint=arr.size / SAMPLE_RATE,
                )
                return text
            except ExternalASRError:
                return ""
            finally:
                self._lock.release()

        t0 = time.monotonic()
        with self._lock:
            wav = _encode_wav_bytes(arr)
            prompt = str(self.cfg.get("hotwords") or "").strip() or None
            timeout_s = _clamp_timeout(
                self.cfg.get("external_asr_dictation_timeout_s"),
                DEFAULT_DICTATION_TIMEOUT_S, 3.0, 120.0,
            )
            text, segments, _ = transcribe_wav_bytes(
                self._url,
                wav,
                token=self._token,
                model=self._request_model,
                language=self._language(language) or None,
                prompt=prompt,
                timeout_s=timeout_s,
                duration_hint=arr.size / SAMPLE_RATE,
            )
            self.last_segments = segments
            self.last_language_hint = None
            elapsed = time.monotonic() - t0
            self.last_timings = {"decode_s": elapsed, "total_s": elapsed}
            if verbose:
                self.log.info(
                    "External ASR transcribed %.1f s in %.2f s (%d chars)",
                    arr.size / SAMPLE_RATE, elapsed, len(text),
                )
            return text

    def retranscribe(self, audio: np.ndarray[Any, Any]) -> str:
        return self.transcribe(audio, verbose=True)

    def transcribe_array(
        self,
        audio: np.ndarray[Any, Any],
        duration: float,
        *,
        language: str | None = None,
        word_timestamps: bool = False,
        initial_prompt: str | None = None,
        temperature: float | None = None,
        clip_timestamps: str | list[float] | None = None,
        on_progress: Callable[[float], None] | None = None,
        on_duration: Callable[[float], None] | None = None,
        should_pause: Callable[[], bool] | None = None,
        should_stop: Callable[[], bool] | None = None,
        batched: bool = False,
        batch_size: int | None = None,
    ) -> Iterator[transcript.Segment]:
        _ = (clip_timestamps, should_pause, batched, batch_size)
        if should_stop is not None and should_stop():
            raise ExternalASRCancelled("External ASR request cancelled")
        if on_duration is not None:
            on_duration(max(0.0, float(duration)))
        if self.model is None:
            self.load()
        wav = _encode_wav_bytes(audio)
        if not wav:
            if on_progress is not None:
                on_progress(100.0)
            return
        with self._lock:
            timeout_s = _clamp_timeout(
                self.cfg.get("external_asr_timeout_s"),
                DEFAULT_TIMEOUT_S, 5.0, 600.0,
            )
            _, segments, _ = transcribe_wav_bytes(
                self._url,
                wav,
                token=self._token,
                model=self._request_model,
                language=self._language(language) or None,
                prompt=initial_prompt,
                temperature=temperature,
                word_timestamps=word_timestamps,
                timeout_s=timeout_s,
                duration_hint=duration,
                should_stop=should_stop,
                max_timeout_s=600.0,
            )
        yield from segments
        if on_progress is not None:
            on_progress(100.0)

    def transcribe_file(
        self,
        path: str,
        *,
        language: str | None = None,
        word_timestamps: bool = False,
        initial_prompt: str | None = None,
        temperature: float | None = None,
        clip_timestamps: str | list[float] | None = None,
        max_s: float | None = None,
        on_progress: Callable[[float], None] | None = None,
        on_duration: Callable[[float], None] | None = None,
        should_pause: Callable[[], bool] | None = None,
        should_stop: Callable[[], bool] | None = None,
        batched: bool | None = None,
        batch_size: int | None = None,
    ) -> Iterator[transcript.Segment]:
        _ = (clip_timestamps, max_s, should_pause, batched, batch_size)
        if should_stop is not None and should_stop():
            raise ExternalASRCancelled("External ASR request cancelled")
        if self.model is None:
            self.load()
        with self._lock:
            timeout_s = _clamp_timeout(
                self.cfg.get("external_asr_timeout_s"),
                DEFAULT_TIMEOUT_S, 5.0, 600.0,
            )
            _, segments, duration = transcribe_file_path(
                self._url,
                path,
                token=self._token,
                model=self._request_model,
                language=self._language(language) or None,
                prompt=initial_prompt,
                temperature=temperature,
                word_timestamps=word_timestamps,
                timeout_s=timeout_s,
                should_stop=should_stop,
            )
        if on_duration is not None and duration > 0:
            on_duration(duration)
        yield from segments
        if on_progress is not None:
            on_progress(100.0)

    def reload_model(self, name: str) -> bool:
        with self._lock:
            prev_name = self._slot_model_name
            self._slot_model_name = str(name or "").strip()
            try:
                self._load_unlocked()
            except ExternalASRError as exc:
                self._slot_model_name = prev_name
                self.log.warning("External ASR reload failed: %s", exc)
                return False
            return True

    def switch_model(self, name: str) -> None:
        self.reload_model(name)
