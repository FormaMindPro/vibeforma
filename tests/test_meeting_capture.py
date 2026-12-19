"""Tests for app/meeting_capture.py (dual-stream chunking and status)."""
from __future__ import annotations

import os
import sys

import pytest

np = pytest.importorskip("numpy")

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import meeting_capture  # noqa: E402


def _tone(seconds: float, amp: float = 0.2, rate: int = 16000) -> np.ndarray:
    n = int(round(seconds * rate))
    t = np.arange(n, dtype=np.float32) / rate
    return (np.sin(2.0 * np.pi * 220.0 * t) * amp).astype(np.float32)


def _silence(seconds: float, rate: int = 16000) -> np.ndarray:
    return np.zeros(int(round(seconds * rate)), dtype=np.float32)


def test_to_mono_and_rms() -> None:
    stereo = np.column_stack([_tone(0.1, 0.2), _tone(0.1, 0.2)])
    mono = meeting_capture.to_mono_float32(stereo)
    assert mono.ndim == 1
    assert mono.dtype == np.float32
    assert meeting_capture.frame_rms(mono) > 0.1
    assert meeting_capture.frame_rms(np.zeros(0, dtype=np.float32)) == 0.0


def test_chunker_skips_silence_and_flushes_utterance() -> None:
    got: list[tuple[str, int, float, float]] = []
    chunker = meeting_capture.StreamChunker(
        "you",
        lambda spk, arr, s, e: got.append((spk, int(arr.size), s, e)),
        silence_flush_s=0.5,
        min_speech_s=0.3,
        max_chunk_s=5.0,
    )
    chunker.push(_silence(1.0), 1.0)
    assert got == []
    chunker.push(_tone(0.6), 1.6)
    chunker.push(_silence(0.6), 2.2)
    assert len(got) == 1
    spk, size, start_s, end_s = got[0]
    assert spk == "you"
    assert size > 16000
    assert 0.9 <= start_s <= 1.1
    assert end_s >= 2.1


def test_chunker_drops_short_blip_and_splits_max_chunk() -> None:
    got: list[tuple[str, float, float]] = []
    chunker = meeting_capture.StreamChunker(
        "them",
        lambda spk, _arr, s, e: got.append((spk, s, e)),
        silence_flush_s=0.5,
        min_speech_s=0.4,
        max_chunk_s=1.0,
    )
    chunker.push(_tone(0.1), 0.1)
    chunker.push(_silence(0.6), 0.7)
    assert got == []
    chunker.push(_tone(1.2), 1.9)
    assert len(got) == 1
    assert got[0][0] == "them"
    chunker.push(_tone(0.5), 2.4)
    chunker.flush(2.4)
    assert len(got) == 2


def test_dual_capture_reports_loopback_failure_honestly() -> None:
    emitted: list[tuple[str, float, float]] = []
    feed_ref: list = []

    class _FakeStream:
        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    def _open_mic(cb):
        feed_ref.append(cb)
        return _FakeStream()

    def _broken_loopback():
        raise RuntimeError("no default output")

    now = [100.0]
    cap = meeting_capture.DualMeetingCapture(
        lambda spk, _arr, s, e: emitted.append((spk, s, e)),
        clock=lambda: now[0],
        mic_opener=_open_mic,
        loopback_factory=_broken_loopback,
    )
    cap.start()
    try:
        assert cap.you_active is True
        now[0] = 100.8
        feed_ref[0](_tone(0.8))
    finally:
        cap.stop()
    st = cap.status()
    assert len(emitted) == 1
    assert emitted[0][0] == "you"
    assert st["you_chunks"] == 1
    assert "no default output" in st["them_error"] or st["them_active"] is False


def test_dual_capture_pause_and_resume_preserves_clock() -> None:
    emitted: list[tuple[str, float, float]] = []
    feed_ref: list = []
    opens = [0]
    closes = [0]

    class _FakeStream:
        def stop(self) -> None:
            closes[0] += 1

        def close(self) -> None:
            pass

    def _open_mic(cb):
        opens[0] += 1
        feed_ref.append(cb)
        return _FakeStream()

    def _broken_loopback():
        raise RuntimeError("offline")

    now = [10.0]
    cap = meeting_capture.DualMeetingCapture(
        lambda spk, _arr, s, e: emitted.append((spk, s, e)),
        clock=lambda: now[0],
        mic_opener=_open_mic,
        loopback_factory=_broken_loopback,
    )
    cap.start()
    now[0] = 12.0
    feed_ref[-1](_tone(0.6, amp=0.1))
    assert cap.status()["you_level"] > 0.0
    cap.pause()
    assert cap.status()["paused"] is True
    assert closes[0] == 1
    # Time advancing while paused must NOT advance the meeting clock.
    now[0] = 50.0
    assert abs(cap.elapsed_s() - 2.0) < 0.05
    cap.resume()
    assert cap.status()["paused"] is False
    assert opens[0] == 2
    now[0] = 53.0
    assert abs(cap.elapsed_s() - 5.0) < 0.05
    cap.stop()


def test_loopback_falls_back_to_mono_and_skips_external_exit(monkeypatch) -> None:
    import threading
    import time

    monkeypatch.setattr(meeting_capture, "_make_resampler", lambda _rate: None)

    calls: list[tuple[int, int]] = []
    exit_threads: list[int] = []
    enter_thread: list[int] = []
    empty_seen = threading.Event()
    record_calls = [0]

    class _FakeRec:
        def __enter__(self) -> _FakeRec:
            enter_thread.append(threading.get_ident())
            return self

        def __exit__(self, *_exc: object) -> None:
            exit_threads.append(threading.get_ident())

        def record(self, numframes: int) -> np.ndarray:
            record_calls[0] += 1
            if record_calls[0] == 1:
                empty_seen.set()
                return np.zeros((0, 1), dtype=np.float32)
            time.sleep(0.01)
            return np.zeros((numframes, 1), dtype=np.float32)

    class _FakeMic:
        def recorder(self, samplerate: int, channels: int) -> _FakeRec:
            calls.append((samplerate, channels))
            if channels == 2:
                raise RuntimeError("stereo not supported")
            return _FakeRec()

    class _FakeStream:
        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    cap = meeting_capture.DualMeetingCapture(
        lambda *_args: None,
        mic_opener=lambda _cb: _FakeStream(),
        loopback_factory=lambda: (_FakeMic(), "BT HFP"),
    )
    cap.start()
    assert empty_seen.wait(timeout=2.0)
    cap.stop()
    assert (48000, 2) in calls
    assert (48000, 1) in calls
    # __exit__ must only be called once, from the thread that called __enter__.
    assert len(exit_threads) == 1
    assert exit_threads == enter_thread


def test_loopback_generation_event_prevents_clear_race() -> None:
    import threading

    seen_events: list[threading.Event] = []
    cap = meeting_capture.DualMeetingCapture(
        lambda *_args: None,
        mic_opener=lambda _cb: type(
            "_S", (), {"stop": lambda self: None, "close": lambda self: None}
        )(),
        loopback_factory=lambda: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    cap.start()
    seen_events.append(cap._stopping)
    cap.pause()
    assert seen_events[0].is_set() is True
    cap.resume()
    seen_events.append(cap._stopping)
    assert seen_events[0] is not seen_events[1]
    assert seen_events[0].is_set() is True
    assert seen_events[1].is_set() is False
    cap.stop()
    assert seen_events[1].is_set() is True

