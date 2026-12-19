"""Tests for local dual-stream meetings store, exports, retention, and priority."""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import config  # noqa: E402
import meetings  # noqa: E402


def test_meetings_config_defaults_opt_in() -> None:
    assert config.DEFAULTS["meetings_enabled"] is False
    assert config.DEFAULTS["meetings_dir"] == ""
    assert config.DEFAULTS["meetings_retention"] == "7d"
    assert config.DEFAULTS["meetings_save_audio"] is False


def test_store_persist_export_and_trash_retention(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path / "meetings"))
    old = store.create_meeting(title="Old sync", started_at=1700000000.0)
    store.append_segment(old.meeting_id, "you", 0.0, 2.5, "Hello team")
    store.append_segment(old.meeting_id, "them", 3.0, 6.2, "Let us review the plan")
    finished_old = store.finish_meeting(old.meeting_id, ended_at=1700000120.0, summary="Quick sync.")
    assert finished_old is not None
    assert len(finished_old.segments) == 2

    # Exports follow standard Markdown, SRT, and WebVTT shapes.
    md = meetings.export_markdown(finished_old)
    assert "# Old sync" in md
    assert "Quick sync." in md
    assert "**[00:00] \u042f:** Hello team" in md
    assert "**[00:03] \u041e\u043d\u0438:** Let us review the plan" in md

    srt = meetings.export_srt(finished_old)
    assert "00:00:00,000 --> 00:00:02,500" in srt
    assert "\u042f: Hello team" in srt

    vtt = meetings.export_vtt(finished_old)
    assert vtt.startswith("WEBVTT")
    assert "00:00:03.000 --> 00:00:06.200" in vtt
    assert "<v \u041e\u043d\u0438>Let us review the plan</v>" in vtt

    # Standalone exported file outside meeting folder is never deleted by pruning.
    external_export = tmp_path / "saved-notes.md"
    external_export.write_text(md, encoding="utf-8")

    fresh = store.create_meeting(title="Fresh sync", started_at=1700000000.0 + 9 * 86400)
    store.finish_meeting(fresh.meeting_id, ended_at=1700000000.0 + 9 * 86400 + 60)

    moved = store.prune_expired("7d", now=1700000000.0 + 10 * 86400)
    assert moved == [old.meeting_id]
    assert [m.meeting_id for m in store.list_meetings()] == [fresh.meeting_id]
    assert (tmp_path / "meetings" / meetings.TRASH_DIR_NAME / os.path.basename(old.folder)).is_dir()
    assert external_export.is_file()

    # "forever" moves nothing.
    assert store.prune_expired("forever", now=1700000000.0 + 365 * 86400) == []


def test_session_respects_dictation_priority_and_opt_in_audio(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path / "meetings"))
    busy_flag = threading.Event()
    busy_flag.set()
    calls: list[str] = []

    def fake_transcribe(_chunk: object, speaker: str) -> str:
        calls.append(speaker)
        return f"Line from {speaker}"

    session = meetings.MeetingSession(
        store,
        fake_transcribe,
        is_dictation_busy=busy_flag.is_set,
        title="Priority test",
        save_audio=False,
        poll_interval_s=0.02,
    )
    session.start()
    session.push_chunk("you", np.zeros(1600, dtype=np.float32), 0.0, 0.1)
    time.sleep(0.1)
    # While dictation is busy, the meeting chunk waits without being transcribed.
    assert calls == []

    busy_flag.clear()
    session.push_chunk("them", np.zeros(1600, dtype=np.float32), 0.2, 0.3)
    rec = session.stop(timeout_s=5.0)
    assert rec is not None
    assert calls == ["you", "them"]
    assert len(rec.segments) == 2
    assert not os.path.exists(os.path.join(rec.folder, "you.wav"))
    assert not os.path.exists(os.path.join(rec.folder, "them.wav"))
    assert os.path.isfile(os.path.join(rec.folder, "transcript.md"))
