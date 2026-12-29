"""Tests for the external OpenAI-compatible ASR client (VoiceStudio preset)."""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import pytest

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import config  # noqa: E402
import engine_catalog  # noqa: E402
import external_asr  # noqa: E402


class _FakeLog:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def info(self, fmt: str, *args: Any) -> None:
        self.messages.append(fmt % args if args else str(fmt))

    def debug(self, fmt: str, *args: Any) -> None:
        self.messages.append(fmt % args if args else str(fmt))

    def warning(self, fmt: str, *args: Any) -> None:
        self.messages.append(fmt % args if args else str(fmt))


class _MockASRState:
    def __init__(self, *, mode: str = "voicestudio", token: str = "") -> None:
        self.mode = mode
        self.token = token
        self.requests: list[tuple[str, str, bytes]] = []
        self.next_status = 200
        self.next_body: dict[str, Any] = {
            "text": "\u041f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440",
            "duration": 1.5,
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.5,
                    "text": "\u041f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440",
                    "avg_logprob": -0.2,
                    "no_speech_prob": 0.01,
                    "words": [
                        {"start": 0.0, "end": 0.7, "word": "\u041f\u0440\u0438\u0432\u0435\u0442", "probability": 0.95},
                        {"start": 0.8, "end": 1.5, "word": "\u043c\u0438\u0440", "probability": 0.92},
                    ],
                }
            ],
        }


def _make_server(state: _MockASRState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                return

        def _auth_ok(self) -> bool:
            if not state.token:
                return True
            return self.headers.get("Authorization") == f"Bearer {state.token}"

        def do_GET(self) -> None:
            if not self._auth_ok():
                self._send_json(401, {"error": "unauthorized"})
                return
            state.requests.append(("GET", self.path, b""))
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "version": "0.5.10"})
            elif self.path == "/engines" and state.mode == "voicestudio":
                self._send_json(
                    200,
                    {
                        "asr": {
                            "active": "faster-whisper",
                            "active_model": "deepdml/faster-whisper-large-v3-turbo-ct2",
                        }
                    },
                )
            elif self.path == "/v1/models":
                self._send_json(
                    200,
                    {"object": "list", "data": [{"id": "whisper-1"}]},
                )
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._auth_ok():
                self._send_json(401, {"error": "unauthorized"})
                return
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            state.requests.append(("POST", self.path, body))
            if self.path == "/v1/audio/transcriptions":
                self._send_json(state.next_status, state.next_body)
            else:
                self._send_json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _write_wav(path: Path, seconds: float = 0.5, sr: int = 16000) -> Path:
    samples = np.zeros(int(seconds * sr), dtype=np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())
    return path


def test_config_defaults_and_catalog_swap() -> None:
    assert config.DEFAULTS["external_asr_url"] == ""
    assert config.DEFAULTS["external_asr_token"] == ""
    assert config.DEFAULTS["external_asr_model"] == ""
    assert [e.id for e in engine_catalog.ENGINES] == ["whisper", "gigaam", "tinyasr"]

    log = _FakeLog()
    engine, reason = engine_catalog.create(
        {"engine": "whisper", "language": "ru", "external_asr_url": "http://127.0.0.1:3900"},
        log,
    )
    assert isinstance(engine, external_asr.ExternalASREngine)
    assert reason == ""


def test_probe_voicestudio_and_openai_fallback() -> None:
    vs_state = _MockASRState(mode="voicestudio")
    vs_srv, vs_url = _make_server(vs_state)
    oa_state = _MockASRState(mode="openai")
    oa_srv, oa_url = _make_server(oa_state)
    try:
        st_vs = external_asr.probe_server(vs_url)
        assert st_vs.ok is True
        assert st_vs.kind == "voicestudio"
        assert st_vs.version == "0.5.10"
        assert st_vs.active_engine == "faster-whisper"
        assert st_vs.active_model == "deepdml/faster-whisper-large-v3-turbo-ct2"

        st_oa = external_asr.probe_server(oa_url)
        assert st_oa.ok is True
        assert st_oa.kind == "openai"
        assert st_oa.active_model == "whisper-1"

        assert external_asr.probe_server("ftp://127.0.0.1:3900").ok is False
    finally:
        vs_srv.shutdown()
        vs_srv.server_close()
        oa_srv.shutdown()
        oa_srv.server_close()


def test_engine_transcribe_and_file_and_cancel(tmp_path: Path) -> None:
    secret = secrets.token_hex(12)
    state = _MockASRState(mode="voicestudio", token=secret)
    srv, url = _make_server(state)
    try:
        log = _FakeLog()
        cfg = {
            "engine": "whisper",
            "model": "",
            "language": "ru",
            "external_asr_url": url,
            "external_asr_token": secret,
        }
        eng = external_asr.ExternalASREngine(cfg, log)
        assert eng.model_name == "external"
        eng.load()
        assert eng.remote_engine == "faster-whisper"
        assert eng.model_busy() is False

        audio = np.zeros(16000, dtype=np.float32)
        text = eng.transcribe(audio, language="ru")
        assert text == "\u041f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440"
        assert len(eng.last_segments) == 1
        assert eng.last_segments[0].words is not None
        assert len(eng.last_segments[0].words) == 2
        assert eng.last_timings["total_s"] >= 0.0

        post_body = next(b for m, p, b in state.requests if m == "POST")
        assert b'name="model"\r\n\r\nwhisper-1' in post_body
        assert b'name="language"\r\n\r\nru' in post_body
        assert b'name="response_format"\r\n\r\nverbose_json' in post_body

        # Too-short partial skips network.
        before = len(state.requests)
        assert eng.transcribe(np.zeros(1000, dtype=np.float32), partial=True) == ""
        assert len(state.requests) == before

        # File upload streams segments and reports duration/progress.
        wav_path = _write_wav(tmp_path / "sample.wav")
        durations: list[float] = []
        progress: list[float] = []
        segs = list(
            eng.transcribe_file(
                str(wav_path),
                language="ru",
                word_timestamps=True,
                on_duration=durations.append,
                on_progress=progress.append,
            )
        )
        assert len(segs) == 1
        assert durations == [1.5]
        assert progress == [100.0]

        # Cancellation raises cleanly.
        with pytest.raises(external_asr.ExternalASRCancelled):
            list(eng.transcribe_file(str(wav_path), should_stop=lambda: True))

        # Errors do not leak the bearer token.
        state.next_status = 400
        state.next_body = {"error": {"code": "model_not_active", "message": "not active"}}
        with pytest.raises(external_asr.ExternalASRError, match="not active") as exc_info:
            eng.transcribe(audio, language="ru")
        assert exc_info.value.code == "model_not_active"
        assert secret not in str(exc_info.value)
        assert secret not in "\n".join(log.messages)

        eng.unload()
        assert eng.model is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_engine_slot_name_matches_configured_model() -> None:
    eng = external_asr.ExternalASREngine(
        {"model": "large-v3-turbo", "external_asr_url": "http://127.0.0.1:3900"},
        _FakeLog(),
    )
    assert eng.model_name == "large-v3-turbo"


def test_opt_float_and_word_clamping_and_reload_returns_false(monkeypatch) -> None:
    assert external_asr._opt_float(float("nan")) is None
    assert external_asr._opt_float(float("inf")) is None
    assert external_asr._opt_float(float("-inf")) is None
    words = external_asr._parse_words([
        {"word": "ok", "start": -2.0, "end": -5.0, "probability": float("nan")},
    ])
    assert words is not None
    assert words[0].start == 0.0
    assert words[0].end == 0.0
    assert words[0].probability is None

    monkeypatch.setattr(
        external_asr,
        "probe_server",
        lambda *_a, **_kw: external_asr.ExternalASRStatus(ok=False, error="down"),
    )
    eng = external_asr.ExternalASREngine(
        {"model": "m1", "external_asr_url": "http://127.0.0.1:3900"},
        _FakeLog(),
    )
    assert eng.reload_model("m2") is False
    assert eng.model_name == "m1"
