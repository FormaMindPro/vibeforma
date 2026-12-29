"""TinyASR (Telegram) engine: ultra-lightweight INT4 Zipformer on CPU.

Ships a precompiled native ``app/tinyasr/tinyasr.dll`` (pure Rust, zero
dependencies) invoked via stdlib ``ctypes`` (``tinyasr_ffi``), so it runs on
Python 3.10-3.14 without PyTorch or CUDA. Models are ~30-38 MiB gzipped and
include built-in Silero VAD, punctuation, capitalization, word timestamps,
streaming + second-pass full-context decoding, and context biasing (hotwords).
"""
from __future__ import annotations

import gc
import logging
import os
import threading
import time
from typing import Any

import engine_catalog
import model_catalog
import model_files
import model_store
import numpy as np
import tinyasr_ffi
import transcript
from config import MODELS_DIR, QUALITY_PRESET_DEFAULT
from numpy.typing import NDArray
from transcript import Segment

SAMPLE_RATE = 16000
CPU_THREADS = 4
STREAM_TAIL_CHARS = 400
MODELS = engine_catalog.TINYASR_MODELS
DEFAULT_MODEL = engine_catalog.DEFAULT_TINYASR_MODEL

QUALITY_BEAM = {
    "fast": 1,
    "normal": 4,
    "accurate": 8,
}
RETRANSCRIBE_BEAM = 8


def languages_for(model_id: str | None = None) -> tuple[str, ...]:
    """Languages supported by one TinyASR model file."""
    return engine_catalog.tinyasr_languages(model_id)


def root() -> str:
    """Folder holding TinyASR .tzf and silero_vad.onnx files."""
    return str(model_files.tinyasr_root(MODELS_DIR))


def weights_ready(model_id: str) -> bool:
    """Whether the model and Silero VAD exist on disk under MODELS_DIR."""
    return bool(model_files.tinyasr_weights_ready(model_id, MODELS_DIR))


def _join_words(words: list[dict[str, Any]]) -> str:
    """Join TinyASR word dicts into a clean string, honoring join flags."""
    parts: list[str] = []
    for item in words:
        token = str(item.get("text") or "")
        if not token:
            continue
        if item.get("join") and parts:
            parts[-1] = parts[-1] + token
        else:
            parts.append(token)
    return " ".join(parts).strip()


def _to_transcript_words(
    words: list[dict[str, Any]],
    offset_s: float = 0.0,
) -> list[transcript.Word]:
    out: list[transcript.Word] = []
    for item in words:
        token = str(item.get("text") or "").strip()
        if not token:
            continue
        start = float(item.get("start") or 0.0) + offset_s
        end = float(item.get("end") or start) + offset_s
        out.append(transcript.Word(start=start, end=end, text=token, probability=1.0))
    return out


class TinyASREngine:
    """Local TinyASR dictation engine matching VibeForma's engine contract."""

    def __init__(self, cfg: dict[str, Any], log: logging.Logger) -> None:
        self.cfg = cfg
        self.log = log
        self._lock = threading.Lock()
        self.model: tinyasr_ffi.TinyASRModels | None = None
        self.last_segments: list[Segment] = []
        self.last_language_hint: tuple[str, float] | None = None
        self.last_timings: dict[str, float] = {}
        self._stream: tinyasr_ffi.TinyASRSession | None = None
        self._stream_key: tuple[str, str] | None = None
        self._stream_committed: list[dict[str, Any]] = []
        self._stream_partial: list[dict[str, Any]] = []
        self._stream_prev: NDArray[np.float32] | None = None

    def _model_id(self) -> str:
        raw = str(self.cfg.get("tinyasr_model") or DEFAULT_MODEL).strip()
        return raw if raw in MODELS else DEFAULT_MODEL

    def _models_root(self) -> str:
        return str(self.cfg.get("_models_dir") or MODELS_DIR)

    def _beam(self) -> int:
        preset = str(
            self.cfg.get("quality_preset") or QUALITY_PRESET_DEFAULT
        ).strip().lower()
        return QUALITY_BEAM.get(preset, QUALITY_BEAM[QUALITY_PRESET_DEFAULT])

    def _threads(self) -> int:
        cpus = os.cpu_count() or CPU_THREADS
        return max(1, min(CPU_THREADS, cpus))

    def _hotwords(self) -> str:
        return str(self.cfg.get("hotwords") or "").strip()

    def _language(self, language: str | None = None) -> str:
        lang = str(language or self.cfg.get("language") or "").strip().lower()
        if not lang or lang == "auto":
            return "en"
        return lang

    @property
    def model_name(self) -> str:
        return f"tinyasr/{self._model_id()}"

    def _ensure_weights(self, model_id: str) -> tuple[str, str]:
        models_dir = self._models_root()
        if not model_files.tinyasr_weights_ready(model_id, models_dir):
            entry = model_catalog.by_id(model_id)
            if entry is None:
                raise RuntimeError(f"Unknown TinyASR model: {model_id}")
            self.log.info("Downloading TinyASR model %s...", model_id)
            model_store.download(entry, models_dir)
        return (
            model_files.tinyasr_model_path(models_dir, model_id),
            model_files.tinyasr_vad_path(models_dir),
        )

    def _load_model(self, model_id: str) -> tinyasr_ffi.TinyASRModels:
        asr_path, vad_path = self._ensure_weights(model_id)
        para_candidate = model_files.tinyasr_para_path(self._models_root())
        para_path = (
            para_candidate
            if os.path.isfile(para_candidate) and os.path.getsize(para_candidate) > 0
            else None
        )
        return tinyasr_ffi.TinyASRModels(
            asr_path,
            vad_path,
            threads=self._threads(),
            para_path=para_path,
        )

    def load(self) -> None:
        model_id = self._model_id()
        self.log.info("Loading TinyASR model %s (threads=%d)",
                      model_id, self._threads())
        t0 = time.time()
        loaded = self._load_model(model_id)
        with self._lock:
            old = self.model
            self.model = loaded
            self._forget_stream()
        if old is not None:
            old.close()
        self.log.info("TinyASR %s ready in %.2f s (langs=%s)",
                      model_id, time.time() - t0, ",".join(loaded.languages))

    def _forget_stream(self) -> None:
        session = self._stream
        self._stream = None
        self._stream_key = None
        self._stream_committed = []
        self._stream_partial = []
        self._stream_prev = None
        if session is not None:
            session.close()

    def unload(self) -> None:
        with self._lock:
            old = self.model
            self.model = None
            self._forget_stream()
        if old is not None:
            old.close()
        gc.collect()

    def model_busy(self) -> bool:
        if self.model is None:
            return False
        acquired = self._lock.acquire(blocking=False)
        if acquired:
            self._lock.release()
        return not acquired

    def _stream_delta(
        self, snapshot: NDArray[np.float32]
    ) -> tuple[NDArray[np.float32], bool]:
        prev = self._stream_prev
        if prev is None or prev.size == 0:
            self._stream_prev = snapshot.copy()
            return snapshot, True
        if snapshot.size >= prev.size and np.array_equal(
            snapshot[:prev.size], prev
        ):
            delta = snapshot[prev.size:]
            self._stream_prev = snapshot.copy()
            return delta, False
        self._stream_prev = snapshot.copy()
        return snapshot, True

    def _partial_text(
        self, audio: NDArray[np.float32], lang: str, model_id: str
    ) -> str:
        if self.model is None:
            raise RuntimeError("TinyASR is not loaded")
        delta, reset = self._stream_delta(audio)
        key = (model_id, lang)
        if reset or self._stream is None or self._stream_key != key:
            self._forget_stream()
            session = self.model.new_session(lang, beam=1, low_cpu=True)
            hw = self._hotwords()
            if hw:
                session.set_context(title=hw)
            self._stream = session
            self._stream_key = key
            self._stream_prev = audio.copy()
            delta = audio
        events = self._stream.push(delta) if delta.size > 0 else []
        for ev in events:
            ev_type = ev.get("type")
            if ev_type == "commit":
                self._stream_committed.extend(ev.get("words") or [])
                self._stream_partial = []
            elif ev_type == "replace":
                self._stream_committed = list(ev.get("words") or [])
                self._stream_partial = []
            elif ev_type == "partial":
                self._stream_partial = list(ev.get("open") or []) + list(
                    ev.get("tail") or []
                )
        text = _join_words(self._stream_committed + self._stream_partial)
        if len(text) > STREAM_TAIL_CHARS:
            return text[-STREAM_TAIL_CHARS:].lstrip()
        return text

    def _decode_full(
        self,
        audio: NDArray[np.float32],
        lang: str,
        *,
        beam: int,
    ) -> tuple[str, list[transcript.Word]]:
        if self.model is None:
            raise RuntimeError("TinyASR is not loaded")
        pcm = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        if pcm.size == 0:
            return "", []
        with self.model.new_file(lang, beam=beam) as dec:
            hw = self._hotwords()
            if hw:
                dec.set_context(title=hw)
            dec.push(pcm)
            dec.finish()
            raw_words: list[dict[str, Any]] = []
            while True:
                chunk = dec.next_words()
                if chunk is None:
                    break
                raw_words.extend(chunk)
        text = _join_words(raw_words)
        return text, _to_transcript_words(raw_words)

    def transcribe(
        self,
        audio: NDArray[np.float32],
        verbose: bool = True,
        *,
        partial: bool = False,
        language: str | None = None,
        beam: int | None = None,
    ) -> str:
        """Transcribe 16 kHz float32 mono audio; returns stripped text."""
        entered = time.monotonic()
        if partial:
            if not self._lock.acquire(blocking=False):
                return ""
        else:
            self._lock.acquire()
        try:
            lock_wait = time.monotonic() - entered
            lang = self._language(language)
            model_id = self._model_id()
            accepted = languages_for(model_id)
            if lang not in accepted:
                raise ValueError(
                    f"tinyasr {model_id} takes {', '.join(accepted)}: {lang}"
                )
            if self.model is None:
                raise RuntimeError("TinyASR is not loaded")
            pcm = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
            t0 = time.time()
            work = time.monotonic()
            if pcm.size == 0:
                if not partial:
                    self.last_segments = []
                    self.last_language_hint = None
                    self.last_timings = {
                        "lock_wait_s": lock_wait,
                        "decode_s": 0.0,
                        "language_s": 0.0,
                        "first_segment_at": 0.0,
                        "segments": 0.0,
                        "chars": 0.0,
                    }
                return ""
            if partial:
                text = self._partial_text(pcm, lang, model_id)
            else:
                try:
                    use_beam = int(beam) if beam is not None else self._beam()
                    text, words = self._decode_full(pcm, lang, beam=use_beam)
                finally:
                    self._forget_stream()
                decode_s = time.monotonic() - work
                self.last_segments = (
                    [
                        Segment(
                            0.0,
                            len(pcm) / float(SAMPLE_RATE),
                            text,
                            words=words or None,
                        )
                    ]
                    if text
                    else []
                )
                self.last_language_hint = None
                self.last_timings = {
                    "lock_wait_s": lock_wait,
                    "decode_s": decode_s,
                    "language_s": 0.0,
                    "first_segment_at": time.monotonic() if text else 0.0,
                    "segments": float(len(self.last_segments)),
                    "chars": float(len(text)),
                }
            if verbose:
                self.log.info(
                    "TinyASR transcription: audio %.1f s, recognition %.2f s",
                    pcm.shape[0] / float(SAMPLE_RATE),
                    time.time() - t0,
                )
            return text.strip()
        finally:
            self._lock.release()

    def retranscribe(self, audio: NDArray[np.float32]) -> str:
        """Re-decode one take with the wider beam width."""
        return self.transcribe(audio, beam=RETRANSCRIBE_BEAM)

    def reload_model(self, name: str) -> bool:
        """Swap the active TinyASR model in place; returns success."""
        if name not in MODELS:
            self.log.warning("Unknown TinyASR model: %s", name)
            return False
        self.log.info("Switching TinyASR model to %s", name)
        t0 = time.time()
        try:
            loaded = self._load_model(name)
        except Exception as exc:
            self.log.exception("TinyASR model switch failed: %s", exc)
            return False
        with self._lock:
            old = self.model
            self.model = loaded
            self.cfg["tinyasr_model"] = name
            self._forget_stream()
        if old is not None:
            old.close()
        gc.collect()
        self.log.info("TinyASR model %s loaded in %.2f s", name, time.time() - t0)
        return True
