"""Live dual-stream capture for local Meetings (microphone + WASAPI loopback).

Captures two logical speakers simultaneously against one monotonic meeting
clock:
  - ``"you"``  from the configured microphone (``sounddevice``)
  - ``"them"`` from the default output loopback (``system_audio``)

Frames are resampled to 16 kHz mono via ``audio.Resampler`` and grouped into
utterance chunks by RMS energy / silence / max duration before being handed to
``meetings.MeetingSession.push_chunk``. Silence is skipped to avoid wasting
ASR work. If the loopback device disappears mid-call, the loopback thread
retries automatically and reports honest status.
"""
from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

SAMPLE_RATE = 16000
DEFAULT_SPEECH_RMS = 0.008
DEFAULT_SILENCE_FLUSH_S = 1.2
DEFAULT_MIN_SPEECH_S = 0.35
DEFAULT_MAX_CHUNK_S = 15.0
LOOPBACK_RATES = (48000, 44100, 16000)
MIC_RATES = (16000, 48000, 44100)
LOOPBACK_RECONNECT_S = 0.5


def to_mono_float32(samples: Any) -> np.ndarray[Any, np.dtype[np.float32]]:
    """Convert a 1D/2D audio frame into contiguous mono ``float32``."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim == 2:
        if arr.shape[1] == 0:
            return np.empty(0, dtype=np.float32)
        arr = arr.mean(axis=1, dtype=np.float32)
    elif arr.ndim > 2:
        arr = arr.reshape(-1)
    out: np.ndarray[Any, np.dtype[np.float32]] = np.ascontiguousarray(
        arr, dtype=np.float32
    )
    return out


def frame_rms(samples: np.ndarray) -> float:
    """Return root-mean-square amplitude for a 1D float32 array."""
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples, dtype=np.float32))))


class StreamChunker:
    """Energy-based utterance chunker for one 16 kHz mono speaker stream.

    Calls ``on_chunk(speaker, audio_16k, start_s, end_s)`` whenever a spoken
    utterance finishes with silence, hits ``max_chunk_s``, or ``flush()`` is
    called. Pure silence is discarded.
    """

    def __init__(
        self,
        speaker: str,
        on_chunk: Callable[[str, np.ndarray, float, float], Any],
        *,
        sample_rate: int = SAMPLE_RATE,
        speech_rms: float = DEFAULT_SPEECH_RMS,
        silence_flush_s: float = DEFAULT_SILENCE_FLUSH_S,
        min_speech_s: float = DEFAULT_MIN_SPEECH_S,
        max_chunk_s: float = DEFAULT_MAX_CHUNK_S,
    ) -> None:
        self.speaker = "you" if speaker == "you" else "them"
        self._on_chunk = on_chunk
        self.sample_rate = max(8000, int(sample_rate))
        self.speech_rms = max(0.0, float(speech_rms))
        self.silence_flush_s = max(0.2, float(silence_flush_s))
        self.min_speech_s = max(0.1, float(min_speech_s))
        self.max_chunk_s = max(self.min_speech_s + 0.5, float(max_chunk_s))
        self._frames: list[np.ndarray] = []
        self._start_s = 0.0
        self._buffered_samples = 0
        self._speech_samples = 0
        self._silence_samples = 0
        self._lock = threading.Lock()
        self.chunks_emitted = 0

    def push(self, samples: np.ndarray, now_s: float) -> None:
        """Feed one 16 kHz mono float32 chunk with its meeting-clock end time."""
        mono = to_mono_float32(samples)
        if mono.size == 0:
            return
        dur_s = mono.size / self.sample_rate
        voiced = frame_rms(mono) >= self.speech_rms
        emit: tuple[np.ndarray, float, float] | None = None
        with self._lock:
            if not self._frames:
                if not voiced:
                    return
                self._start_s = max(0.0, float(now_s) - dur_s)
                self._buffered_samples = 0
                self._speech_samples = 0
                self._silence_samples = 0
            self._frames.append(mono)
            self._buffered_samples += mono.size
            if voiced:
                self._speech_samples += mono.size
                self._silence_samples = 0
            else:
                self._silence_samples += mono.size

            buf_s = self._buffered_samples / self.sample_rate
            sil_s = self._silence_samples / self.sample_rate
            if sil_s >= self.silence_flush_s or buf_s >= self.max_chunk_s:
                emit = self._drain_locked(float(now_s))
        if emit is not None:
            audio, start_s, end_s = emit
            self.chunks_emitted += 1
            self._on_chunk(self.speaker, audio, start_s, end_s)

    def flush(self, now_s: float) -> None:
        """Emit any pending spoken utterance at the end of a meeting."""
        with self._lock:
            emit = self._drain_locked(float(now_s))
        if emit is not None:
            audio, start_s, end_s = emit
            self.chunks_emitted += 1
            self._on_chunk(self.speaker, audio, start_s, end_s)

    def _drain_locked(self, now_s: float) -> tuple[np.ndarray, float, float] | None:
        if not self._frames:
            return None
        speech_s = self._speech_samples / self.sample_rate
        audio = np.concatenate(self._frames)
        start_s = self._start_s
        end_s = max(start_s + audio.size / self.sample_rate, now_s)
        self._frames = []
        self._buffered_samples = 0
        self._speech_samples = 0
        self._silence_samples = 0
        if speech_s < self.min_speech_s:
            return None
        return audio, start_s, end_s


def _make_resampler(rate: int) -> Any | None:
    if rate == SAMPLE_RATE:
        return None
    import audio as audio_mod

    return audio_mod.Resampler(rate)


def _resample_chunk(
    resampler: Any | None, mono: np.ndarray[Any, np.dtype[np.float32]]
) -> np.ndarray[Any, np.dtype[np.float32]]:
    if mono.size == 0 or resampler is None:
        return mono
    out: np.ndarray[Any, np.dtype[np.float32]] = np.asarray(
        resampler.process(mono), dtype=np.float32
    ).reshape(-1)
    return out


class DualMeetingCapture:
    """Simultaneously captures microphone (``you``) and loopback (``them``)."""

    def __init__(
        self,
        on_chunk: Callable[[str, np.ndarray, float, float], Any],
        *,
        input_device: str | int | None = None,
        clock: Callable[[], float] = time.monotonic,
        log: Any | None = None,
        mic_opener: Callable[[Callable[[np.ndarray], None]], Any] | None = None,
        loopback_factory: Callable[[], tuple[Any, str]] | None = None,
    ) -> None:
        self._on_chunk = on_chunk
        self._input_device = input_device
        self._clock = clock
        self._log = log
        self._mic_opener = mic_opener
        self._loopback_factory = loopback_factory
        self._t0 = 0.0
        self._elapsed_offset_s = 0.0
        self._paused = False
        self._state_lock = threading.Lock()
        self._stopping = threading.Event()
        self._mic_stream: Any | None = None
        self._loopback_thread: threading.Thread | None = None
        self._mic_resampler: Any | None = None
        self._chunker_you = StreamChunker("you", self._on_chunk)
        self._chunker_them = StreamChunker("them", self._on_chunk)
        self.you_active = False
        self.them_active = False
        self.you_level = 0.0
        self.them_level = 0.0
        self.you_error = ""
        self.them_error = ""
        self.them_device = ""

    def _elapsed(self) -> float:
        if self._paused or self._t0 <= 0.0:
            return max(0.0, self._elapsed_offset_s)
        return max(0.0, self._elapsed_offset_s + (self._clock() - self._t0))

    def elapsed_s(self) -> float:
        """Total active recorded seconds (excluding paused intervals)."""
        return self._elapsed()

    @staticmethod
    def _scaled_level(mono: np.ndarray[Any, np.dtype[np.float32]]) -> float:
        rms = frame_rms(mono)
        return max(0.0, min(1.0, rms * 10.0))

    def _update_level(self, speaker: str, mono: np.ndarray[Any, np.dtype[np.float32]]) -> None:
        raw = self._scaled_level(mono)
        if speaker == "you":
            self.you_level = max(raw, self.you_level * 0.65)
        else:
            self.them_level = max(raw, self.them_level * 0.65)

    def _log_info(self, msg: str, *args: Any) -> None:
        if self._log is not None:
            with contextlib.suppress(Exception):
                self._log.info(msg, *args)

    def _log_warn(self, msg: str, *args: Any) -> None:
        if self._log is not None:
            with contextlib.suppress(Exception):
                self._log.warning(msg, *args)

    def start(self) -> None:
        """Start both capture streams; raises only if microphone cannot open."""
        with self._state_lock:
            stop_ev = threading.Event()
            self._stopping = stop_ev
            self._paused = False
            self._elapsed_offset_s = 0.0
            self._t0 = self._clock()
            self.you_error = ""
            self.them_error = ""
            self.you_level = 0.0
            self.them_level = 0.0
            self._start_mic(stop_ev)
            thread = threading.Thread(
                target=self._run_loopback,
                args=(stop_ev,),
                daemon=True,
                name="vibeforma-meeting-loopback",
            )
            self._loopback_thread = thread
            thread.start()

    def pause(self) -> None:
        """Release mic and loopback cleanly so dictation can run unobstructed."""
        with self._state_lock:
            if self._paused:
                return
            now_s = self._elapsed()
            self._elapsed_offset_s = now_s
            self._paused = True
            self._t0 = 0.0
            self._stopping.set()
            mic_stream, loop_thread = self._detach_streams_locked()
        self._close_detached_streams(mic_stream, loop_thread)
        self._chunker_you.flush(now_s)
        self._chunker_them.flush(now_s)
        self.you_level = 0.0
        self.them_level = 0.0

    def resume(self) -> None:
        """Re-open mic and loopback streams and continue the same meeting clock."""
        with self._state_lock:
            if not self._paused:
                return
            stop_ev = threading.Event()
            self._stopping = stop_ev
            self._paused = False
            self._t0 = self._clock()
            self.you_error = ""
            self.them_error = ""
            try:
                self._start_mic(stop_ev)
            except Exception:
                self._paused = True
                self._t0 = 0.0
                stop_ev.set()
                raise
            thread = threading.Thread(
                target=self._run_loopback,
                args=(stop_ev,),
                daemon=True,
                name="vibeforma-meeting-loopback",
            )
            self._loopback_thread = thread
            thread.start()

    def _start_mic(self, stop_ev: threading.Event) -> None:
        if self._mic_opener is not None:
            self._mic_stream = self._mic_opener(self._feed_you_16k)
            self.you_active = True
            return
        import audio as audio_mod
        import sounddevice as sd
        from config import find_input_device

        device_index: int | None = None
        if self._input_device not in (None, ""):
            raw = str(self._input_device).strip()
            device_index = int(raw) if raw.isdigit() else find_input_device(raw)

        plans = audio_mod.capture_plans(device_index)
        last_exc: Exception | None = None
        for dev, raw_rate, raw_channels in plans:
            rate = max(8000, int(round(float(raw_rate))))
            channels = max(1, int(raw_channels))
            try:
                resampler = _make_resampler(rate)

                def _cb(
                    indata: np.ndarray[Any, Any],
                    _frames: int,
                    _time_info: Any,
                    _status: Any,
                    _r: Any = resampler,
                    _stop_ev: threading.Event = stop_ev,
                ) -> None:
                    if _stop_ev.is_set():
                        return
                    mono = to_mono_float32(indata)
                    chunk = _resample_chunk(_r, mono)
                    self._update_level("you", chunk)
                    self._chunker_you.push(chunk, self._elapsed())

                blocksize = max(256, int(round(rate * 0.032)))
                stream = sd.InputStream(
                    device=dev,
                    samplerate=rate,
                    channels=channels,
                    dtype="float32",
                    blocksize=blocksize,
                    callback=_cb,
                )
                stream.start()
                self._mic_resampler = resampler
                self._mic_stream = stream
                self.you_active = True
                self._log_info(
                    "Meeting mic capture started: device=%s rate=%d Hz x%d",
                    dev, rate, channels,
                )
                return
            except Exception as exc:  # noqa: BLE001 - try next capture plan
                last_exc = exc
        self.you_active = False
        self.you_error = str(last_exc or "microphone unavailable")
        raise RuntimeError(f"meeting microphone could not be opened: {self.you_error}")

    def _feed_you_16k(self, frame: np.ndarray[Any, Any]) -> None:
        if not self._stopping.is_set():
            mono = to_mono_float32(frame)
            self._update_level("you", mono)
            self._chunker_you.push(mono, self._elapsed())

    def _open_loopback(self) -> tuple[Any, int, str] | None:
        factory = self._loopback_factory
        if factory is None:
            from system_audio import default_loopback

            factory = default_loopback
        mic, name = factory()
        last_exc: Exception | None = None
        for rate in LOOPBACK_RATES:
            for channels in (2, 1):
                try:
                    rec = mic.recorder(samplerate=rate, channels=channels)
                    rec.__enter__()
                    return rec, rate, str(name)
                except Exception as exc:  # noqa: BLE001 - try next loopback format
                    last_exc = exc
        raise RuntimeError(f"loopback open failed ({name}): {last_exc}")

    def _run_loopback(self, stop_ev: threading.Event) -> None:
        while not stop_ev.is_set():
            rec: Any | None = None
            try:
                opened = self._open_loopback()
                if opened is None:
                    self.them_active = False
                    self.them_error = "loopback unavailable"
                    stop_ev.wait(LOOPBACK_RECONNECT_S)
                    continue
                rec, rate, name = opened
                self.them_device = name
                self.them_active = True
                self.them_error = ""
                self._log_info("Meeting loopback started: %s rate=%d Hz", name, rate)
                resampler = _make_resampler(rate)
                block = max(512, int(round(rate * 0.064)))
                while not stop_ev.is_set():
                    data = rec.record(numframes=block)
                    if data.size == 0:
                        time.sleep(0.02)
                        continue
                    mono = to_mono_float32(data)
                    chunk = _resample_chunk(resampler, mono)
                    self._update_level("them", chunk)
                    self._chunker_them.push(chunk, self._elapsed())
            except Exception as exc:  # noqa: BLE001 - keep meeting alive and retry
                self.them_active = False
                if not stop_ev.is_set():
                    self.them_error = str(exc)
                    self._log_warn("Meeting loopback interrupted: %s", exc)
                    stop_ev.wait(LOOPBACK_RECONNECT_S)
            finally:
                if rec is not None:
                    with contextlib.suppress(Exception):
                        rec.__exit__(None, None, None)
        self.them_active = False

    def _detach_streams_locked(self) -> tuple[Any | None, threading.Thread | None]:
        mic_stream, self._mic_stream = self._mic_stream, None
        self.you_active = False
        loop_thread, self._loopback_thread = self._loopback_thread, None
        return mic_stream, loop_thread

    def _close_detached_streams(
        self,
        mic_stream: Any | None,
        loop_thread: threading.Thread | None,
    ) -> None:
        if mic_stream is not None:
            with contextlib.suppress(Exception):
                mic_stream.stop()
            with contextlib.suppress(Exception):
                mic_stream.close()
        if loop_thread is not None:
            loop_thread.join(timeout=2.0)
        self.them_active = False

    def stop(self) -> None:
        """Stop both streams and flush any final spoken utterances."""
        with self._state_lock:
            end_s = self._elapsed()
            self._elapsed_offset_s = end_s
            self._paused = False
            self._t0 = 0.0
            self._stopping.set()
            mic_stream, loop_thread = self._detach_streams_locked()
        self._close_detached_streams(mic_stream, loop_thread)
        self._chunker_you.flush(end_s)
        self._chunker_them.flush(end_s)
        self.you_level = 0.0
        self.them_level = 0.0

    def status(self) -> dict[str, Any]:
        return {
            "paused": self._paused,
            "elapsed_s": round(self._elapsed(), 2),
            "you_active": self.you_active,
            "them_active": self.them_active,
            "you_level": round(self.you_level, 3),
            "them_level": round(self.them_level, 3),
            "you_error": self.you_error,
            "them_error": self.them_error,
            "them_device": self.them_device,
            "you_chunks": self._chunker_you.chunks_emitted,
            "them_chunks": self._chunker_them.chunks_emitted,
        }
