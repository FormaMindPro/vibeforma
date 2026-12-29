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


def test_tinyasr_files_transcribe_file_streams_segments_and_progress(tmp_path, monkeypatch):
    import asr

    root = tmp_path / "models"
    tiny_dir = root / "tinyasr"
    tiny_dir.mkdir(parents=True)
    (tiny_dir / "en-ru-uk.tzf").write_bytes(b"TZF7")
    (tiny_dir / "silero_vad.onnx").write_bytes(b"ONNX")

    class _FakeDec:
        def __init__(self) -> None:
            self.pushed = 0
            self.finished = False
            self.emitted = 0
            self.context: tuple[str | None, str | None] = (None, None)

        def set_context(self, *, title=None, description=None, caption=None, score=0.0):
            self.context = (title, description)

        def push(self, pcm: Any) -> None:
            self.pushed += len(pcm)

        def finish(self) -> None:
            self.finished = True

        def next_words(self) -> list[dict[str, Any]] | None:
            if self.emitted == 0 and self.pushed > 0:
                self.emitted = 1
                return [{"text": "Privet,", "start": 0.1, "end": 0.5}]
            if self.emitted == 1 and self.finished:
                self.emitted = 2
                return [{"text": "mir!", "start": 0.6, "end": 1.0}]
            return None

        def __enter__(self) -> _FakeDec:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    fake_dec = _FakeDec()

    class _FakeModel:
        def new_file(self, lang: str, *, beam: int = 0) -> _FakeDec:
            return fake_dec

    cfg = {"tinyasr_model": "en-ru-uk", "language": "ru", "hotwords": "VibeForma"}
    engine = asr_tinyasr.TinyASREngine(cfg, logging.getLogger("test_files_ok"))
    engine.model = _FakeModel()  # type: ignore[assignment]
    adapter = tinyasr_files.TinyASRFiles(engine, cfg, models_dir=str(root))

    monkeypatch.setattr(
        asr, "decode_audio_file",
        lambda path, log, max_s=None: (np.zeros(32000, dtype=np.float32), 2.0),
    )

    progress_vals: list[float] = []
    durations: list[float] = []
    segs = list(adapter.transcribe_file(
        "clip.wav",
        language="ru",
        word_timestamps=True,
        initial_prompt="hello context",
        on_progress=progress_vals.append,
        on_duration=durations.append,
    ))
    assert durations == [2.0]
    assert [s.text for s in segs] == ["Privet,", "mir!"]
    assert segs[0].words is not None and segs[0].words[0].text == "Privet,"
    assert progress_vals[-1] == 100.0
    assert fake_dec.context == ("VibeForma", "hello context")

    # Stop immediately raises AsrCancelled
    with pytest.raises(asr.AsrCancelled):
        list(adapter.transcribe_file("clip.wav", should_stop=lambda: True))


def test_tinyasr_engine_lifecycle_reload_and_empty_audio(tmp_path, monkeypatch):
    class _FakeLoaded:
        languages = ("en", "ru", "uk")
        closed = False

        def close(self) -> None:
            self.closed = True

    first = _FakeLoaded()
    second = _FakeLoaded()
    created = iter([first, second])

    cfg = {
        "engine": "tinyasr",
        "tinyasr_model": "en-ru-uk",
        "language": "ru",
        "quality_preset": "fast",
        "_models_dir": str(tmp_path),
    }
    engine = asr_tinyasr.TinyASREngine(cfg, logging.getLogger("test_life"))
    monkeypatch.setattr(engine, "_load_model", lambda _mid: next(created))

    assert engine.model_busy() is False
    engine.load()
    assert engine.model is first
    assert engine.model_name == "tinyasr/en-ru-uk"
    assert engine._beam() == 1
    assert engine.transcribe(np.zeros(0, dtype=np.float32), verbose=False) == ""

    assert engine.reload_model("nonexistent") is False
    assert engine.reload_model("fr-de") is True
    assert first.closed is True
    assert engine.model is second
    assert cfg["tinyasr_model"] == "fr-de"

    engine.unload()
    assert second.closed is True


def test_tinyasr_ffi_helpers_and_missing_dll_error(tmp_path):
    missing = str(tmp_path / "nope.dll")
    assert tinyasr_ffi.is_available(missing) is False
    with pytest.raises(tinyasr_ffi.TinyASRError):
        tinyasr_ffi.load_library(missing)
    buf, n = tinyasr_ffi._as_float32_ptr([0.1, -0.2, 0.3])
    assert n == 3
    buf0, n0 = tinyasr_ffi._as_float32_ptr([])
    assert n0 == 0
    assert tinyasr_ffi._decode_json(b'[{"text":"hi"}]') == [{"text": "hi"}]
    assert tinyasr_ffi._decode_json(None) is None
    assert asr_tinyasr._join_words([
        {"text": "Hello"}, {"text": ",", "join": True}, {"text": "world"},
    ]) == "Hello, world"


def test_api_engines_and_tray_opencode_toggle(tmp_path, monkeypatch):
    import vibeforma.api_engines as api_engines
    import vibeforma.settings_ops as settings_ops

    assert api_engines.entry_path("tinyasr") == "/tinyasr/v1"
    cfg = {"engine": "tinyasr", "tinyasr_model": "en-ru-uk", "model": ""}
    assert api_engines.active_model("tinyasr", cfg) == "en-ru-uk"
    assert api_engines.tinyasr_supports(cfg, "ru") is True
    assert api_engines.tinyasr_supports(cfg, "ja") is False

    monkeypatch.setattr(api_engines, "probe", lambda eid: (True, ""))
    monkeypatch.setattr(api_engines, "tinyasr_weights_ready", lambda mid: True)
    assert api_engines.tinyasr_available(cfg) is True
    entry = api_engines.engine_entry(cfg, "tinyasr", port=8765)
    assert entry["path"] == "/tinyasr/v1"
    assert entry["base_url"] == "http://127.0.0.1:8765/tinyasr/v1"
    assert entry["word_timestamps"] is True

    # Tray OpenCode toggle
    saved: list[bool] = []
    notified: list[str] = []

    class _Tray:
        def notify(self, msg: str) -> None:
            notified.append(msg)

    class _Host(settings_ops.SettingsOps):
        def __init__(self) -> None:
            self.cfg = {"opencode_enabled": False}
            self.log = logging.getLogger("test_toggle")
            self.tray = _Tray()

        def tr(self, key: str, **_kw: Any) -> str:
            return key

    monkeypatch.setattr(settings_ops, "save", lambda c: saved.append(bool(c["opencode_enabled"])))
    host = _Host()
    assert host.toggle_opencode() is True
    assert saved == [True]
    assert notified == ["notify.opencode_on"]
    assert host.toggle_opencode() is False
    assert saved == [True, False]
    assert notified == ["notify.opencode_on", "notify.opencode_off"]
