"""TinyASR file mode: long audio and video with bounded RAM.

Implements the same ``transcribe_file`` contract as ``asr.ASR`` and
``gigaam_files.GigaAMFiles``: PyAV decodes any audio/video container to
16 kHz mono float32, then ``tinyasr_file_*`` streams chunks through its
full-context second-pass decoder with built-in Silero VAD and ~2-3 MiB
sliding window memory.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from typing import Any

import asr_tinyasr
import engine_catalog
import model_files
import numpy as np
from config import MODELS_DIR
from transcript import Segment

TINYASR_CHUNK_S = 10.0


class LanguageUnsupported(ValueError):
    """The TinyASR model does not cover the requested language."""

    reason = "language_unsupported"

    def __init__(
        self, model: str, language: str, accepted: tuple[str, ...]
    ) -> None:
        self.model = str(model)
        self.language = str(language)
        self.accepted = tuple(accepted)
        names = ", ".join(self.accepted) or "no known languages"
        super().__init__(f"tinyasr {self.model} takes {names}: {self.language}")


class ModelUnavailable(ValueError):
    """The TinyASR model files are not on disk; file mode never downloads."""

    reason = "weights_absent"

    def __init__(self, model: str) -> None:
        self.model = str(model)
        super().__init__(
            f"tinyasr/{self.model} is not on disk: the file mode never downloads weights"
        )


class TinyASRFiles:
    """Queue file contract backed by a loaded ``asr_tinyasr.TinyASREngine``."""

    def __init__(
        self,
        engine: Any,
        cfg: dict[str, Any] | None = None,
        log: logging.Logger | None = None,
        *,
        models_dir: str | None = None,
    ) -> None:
        self.engine = engine
        self.cfg: dict[str, Any] = dict(
            cfg if cfg is not None else getattr(engine, "cfg", None) or {}
        )
        self.log = (
            log
            or getattr(engine, "log", None)
            or logging.getLogger("tinyasr_files")
        )
        self.models_dir = str(
            models_dir if models_dir is not None else MODELS_DIR
        )

    @property
    def model_id(self) -> str:
        return str(
            self.cfg.get("tinyasr_model")
            or engine_catalog.DEFAULT_TINYASR_MODEL
        ).strip()

    @property
    def model_name(self) -> str:
        return str(
            getattr(self.engine, "model_name", "")
            or f"{engine_catalog.TINYASR}/{self.model_id}"
        )

    def _language(self, language: str | None) -> str:
        lang = str(language or self.cfg.get("language") or "").strip().lower()
        if not lang or lang == "auto":
            return "en"
        return lang

    def _refuse_unsupported(self, language: str) -> None:
        accepted = engine_catalog.tinyasr_languages(self.model_id)
        if language not in accepted:
            raise LanguageUnsupported(self.model_id, language, accepted)

    def _require_weights(self) -> None:
        if not model_files.tinyasr_weights_ready(self.model_id, self.models_dir):
            raise ModelUnavailable(self.model_id)

    def transcribe_file(
        self,
        path: str,
        *,
        language: str | None = None,
        word_timestamps: bool = False,
        initial_prompt: str | None = None,
        clip_timestamps: str | list[float] | None = None,
        max_s: float | None = None,
        on_progress: Callable[[float], None] | None = None,
        on_duration: Callable[[float], None] | None = None,
        should_pause: Callable[[], bool] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> Iterator[Segment]:
        import asr

        if should_stop is not None and should_stop():
            raise asr.AsrCancelled()
        lang = self._language(language)
        self._refuse_unsupported(lang)
        self._require_weights()

        if getattr(self.engine, "model", None) is None:
            raise RuntimeError("TinyASR is not loaded")

        audio, duration = asr.decode_audio_file(path, self.log, max_s=max_s)
        if on_duration is not None:
            on_duration(duration)
        total = max(0.0, float(duration or 0.0))
        samples = int(audio.shape[0])
        if samples <= 0:
            self.log.info("TinyASR file transcription: empty audio")
            if on_progress is not None:
                on_progress(100.0)
            return

        rate = float(asr.TARGET_RATE)
        chunk_samples = int(TINYASR_CHUNK_S * rate)
        last_progress = 0.0

        def report(done_s: float) -> None:
            nonlocal last_progress
            if on_progress is None or total <= 0:
                return
            value = min(99.0, max(0.0, done_s / total * 100.0))
            if value <= last_progress:
                return
            last_progress = value
            on_progress(value)

        def emit_chunk(
            raw_words: list[dict[str, Any]], offset_s: float
        ) -> Segment | None:
            text = asr_tinyasr._join_words(raw_words)
            if not text:
                return None
            words = asr_tinyasr._to_transcript_words(raw_words, offset_s=offset_s)
            start = words[0].start if words else offset_s
            end = words[-1].end if words else offset_s
            return Segment(
                start,
                max(start, end),
                text,
                words=words if word_timestamps and words else None,
            )

        clips = asr.parse_clip_timestamps(clip_timestamps, total)
        spans = clips or [(0.0, total)]
        beam = self.engine._beam() if hasattr(self.engine, "_beam") else 4
        hw = str(self.cfg.get("hotwords") or "").strip()
        prompt = str(initial_prompt or "").strip()

        for clip_start, clip_end in spans:
            first = min(samples, max(0, int(round(clip_start * rate))))
            last = min(samples, max(0, int(round(clip_end * rate))))
            if last <= first:
                continue
            offset_s = first / rate
            with self.engine.model.new_file(lang, beam=beam) as dec:
                if hw or prompt:
                    dec.set_context(
                        title=hw or None,
                        description=prompt or None,
                    )
                for pos in range(first, last, chunk_samples):
                    if should_stop is not None and should_stop():
                        raise asr.AsrCancelled()
                    while should_pause is not None and should_pause():
                        time.sleep(0.1)
                        if should_stop is not None and should_stop():
                            raise asr.AsrCancelled()
                    end_pos = min(last, pos + chunk_samples)
                    dec.push(
                        np.ascontiguousarray(audio[pos:end_pos], dtype=np.float32)
                    )
                    while True:
                        raw = dec.next_words()
                        if raw is None:
                            break
                        seg = emit_chunk(raw, offset_s)
                        if seg is not None:
                            yield seg
                    report(end_pos / rate)
                dec.finish()
                while True:
                    if should_stop is not None and should_stop():
                        raise asr.AsrCancelled()
                    raw = dec.next_words()
                    if raw is None:
                        break
                    seg = emit_chunk(raw, offset_s)
                    if seg is not None:
                        yield seg
        if on_progress is not None:
            on_progress(100.0)
