"""Tests for the TinyASR (Telegram) third local ASR engine."""
from __future__ import annotations

import gzip
import io
import logging
from typing import Any

import asr_tinyasr
import engine_catalog
import model_catalog
import model_files
import model_store
import numpy as np
import pytest
import tinyasr_ffi
import tinyasr_files


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)
        self._len = len(payload)

    def info(self) -> dict[str, str]:
        return {"Content-Length": str(self._len)}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def test_engine_catalog_registers_tinyasr():
    entry = engine_catalog.get(engine_catalog.TINYASR)
    assert entry is not None
    assert entry.id == "tinyasr"
    assert entry.label_key == "engine.tinyasr"
    assert "ru" in engine_catalog.tinyasr_languages("en-ru-uk")
    assert "en" in engine_catalog.tinyasr_languages("en-ru-uk")
    assert "uk" in engine_catalog.tinyasr_languages("en-ru-uk")
    assert engine_catalog.supports_language("tinyasr", "ru", "en-ru-uk") is True
    assert engine_catalog.supports_language("tinyasr", "ja", "en-ru-uk") is False
    assert engine_catalog.supports_language("tinyasr", "ja", "ja") is True


def test_engine_catalog_choose_tinyasr_and_fallback():
    ok_probe = lambda _eid: (True, "")  # noqa: E731
    eid, reason = engine_catalog.choose(
        {"engine": "tinyasr", "language": "ru", "tinyasr_model": "en-ru-uk"},
        probe=ok_probe,
    )
    assert (eid, reason) == ("tinyasr", "")

    eid2, reason2 = engine_catalog.choose(
        {"engine": "tinyasr", "language": "de", "tinyasr_model": "en-ru-uk"},
        probe=ok_probe,
    )
    assert (eid2, reason2) == ("whisper", "engine.reason.language")


def test_engine_catalog_probe_reports_missing_dll(monkeypatch):
    monkeypatch.setattr(tinyasr_ffi, "is_available", lambda: False)
    ok, reason = engine_catalog.probe(engine_catalog.TINYASR)
    assert ok is False
    assert reason == "engine.reason.tinyasr_dll_missing"


def test_model_store_downloads_and_deletes_tinyasr(tmp_path, monkeypatch):
    root = str(tmp_path)
    entry = model_catalog.by_id("en-ru-uk")
    assert entry is not None
    assert entry.engine == "tinyasr"

    tzf_gz = gzip.compress(b"TZF7-dummy-model-bytes")
    vad_gz = gzip.compress(b"ONNX-dummy-vad-bytes")

    def fake_urlopen(url: str, **_kw: Any) -> _FakeResponse:
        if url.endswith("silero_vad.onnx.gz"):
            return _FakeResponse(vad_gz)
        if url.endswith("en-ru-uk.tzf.gz"):
            return _FakeResponse(tzf_gz)
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(model_store, "urlopen", fake_urlopen)

    progress: dict[str, Any] = {}
    assert model_store.state(entry, root) == "absent"
    assert model_store.download(entry, root, progress=progress) == "downloaded"
    assert model_store.state(entry, root) == "on_disk"
    assert progress.get("phase") == "done"

    with open(model_files.tinyasr_model_path(root, "en-ru-uk"), "rb") as f:
        assert f.read() == b"TZF7-dummy-model-bytes"
    with open(model_files.tinyasr_vad_path(root), "rb") as f:
        assert f.read() == b"ONNX-dummy-vad-bytes"

    # Repeat download returns "already" without hitting network
    monkeypatch.setattr(
        model_store, "urlopen",
        lambda url, **_kw: pytest.fail(f"should not re-download {url}"),
    )
    assert model_store.download(entry, root) == "already"

    # Active model cannot be deleted; inactive model can
    assert model_store.delete(entry, root, {"en-ru-uk"}) is False
    assert model_store.delete(entry, root, set()) is True
    assert model_store.state(entry, root) == "absent"


def test_tinyasr_engine_transcribe_and_streaming_with_fake_model():
    class _FakeFileDec:
        def __init__(self, lang: str, beam: int) -> None:
            self.lang = lang
            self.beam = beam
            self.context: tuple[str | None, str | None] = (None, None)
            self._emitted = False

        def set_context(self, *, title=None, description=None, caption=None, score=0.0):
            self.context = (title, description)

        def push(self, pcm: Any) -> None:
            pass

        def finish(self) -> None:
            pass

        def next_words(self) -> list[dict[str, Any]] | None:
            if self._emitted:
                return None
            self._emitted = True
            return [
                {"text": "Hello,", "start": 0.1, "end": 0.4},
                {"text": "VibeForma!", "start": 0.45, "end": 0.9},
            ]

        def __enter__(self) -> _FakeFileDec:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False

        def set_context(self, **_kw: Any) -> None:
            pass

        def push(self, pcm: Any) -> list[dict[str, Any]]:
            return [{"type": "partial", "open": [{"text": "Hel"}], "tail": [{"text": "lo"}]}]

        def close(self) -> None:
            self.closed = True

    class _FakeModels:
        languages = ("en", "ru", "uk")

        def __init__(self) -> None:
            self.last_dec: _FakeFileDec | None = None
            self.closed = False

        def new_file(self, lang: str, *, beam: int = 0) -> _FakeFileDec:
            self.last_dec = _FakeFileDec(lang, beam)
            return self.last_dec

        def new_session(self, lang: str, *, beam: int = 0, low_cpu: bool = False) -> _FakeSession:
            return _FakeSession()

        def close(self) -> None:
            self.closed = True

    cfg = {
        "engine": "tinyasr",
        "tinyasr_model": "en-ru-uk",
        "language": "en",
        "quality_preset": "normal",
        "hotwords": "VibeForma",
    }
    engine = asr_tinyasr.TinyASREngine(cfg, logging.getLogger("test_tinyasr"))
    fake = _FakeModels()
    engine.model = fake  # type: ignore[assignment]

    audio = np.zeros(16000, dtype=np.float32)
    partial = engine.transcribe(audio, verbose=False, partial=True)
    assert partial == "Hel lo"

    final = engine.transcribe(audio, verbose=False)
    assert final == "Hello, VibeForma!"
    assert fake.last_dec is not None
    assert fake.last_dec.beam == 4
    assert fake.last_dec.context == ("VibeForma", None)
    assert len(engine.last_segments) == 1
    assert engine.last_segments[0].words is not None
    assert len(engine.last_segments[0].words) == 2

    retried = engine.retranscribe(audio)
    assert retried == "Hello, VibeForma!"
    assert fake.last_dec.beam == asr_tinyasr.RETRANSCRIBE_BEAM

    with pytest.raises(ValueError, match="tinyasr en-ru-uk takes"):
        engine.transcribe(audio, verbose=False, language="ja")

    engine.unload()
    assert fake.closed is True
    assert engine.model is None


def test_tinyasr_files_refuses_unsupported_language_and_absent_weights(tmp_path):
    cfg = {"tinyasr_model": "en-ru-uk", "language": "ru"}
    engine = asr_tinyasr.TinyASREngine(cfg, logging.getLogger("test_tinyasr_files"))
    adapter = tinyasr_files.TinyASRFiles(engine, cfg, models_dir=str(tmp_path))

    with pytest.raises(tinyasr_files.LanguageUnsupported):
        list(adapter.transcribe_file("dummy.wav", language="ja"))

    with pytest.raises(tinyasr_files.ModelUnavailable):
        list(adapter.transcribe_file("dummy.wav", language="ru"))


def test_tinyasr_dll_loads_and_reports_version():
    if not tinyasr_ffi.is_available():
        pytest.skip("tinyasr.dll not bundled in this checkout")
    assert tinyasr_ffi.version() >= 10
