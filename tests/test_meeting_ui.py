"""Tests for app/meetings_ui.py helpers and VoiceStudio engine slot visibility."""
from __future__ import annotations

import os
import sys

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import meeting_hud  # noqa: E402
import meetings  # noqa: E402
import meetings_ui  # noqa: E402
from vibeforma.settings_ops import SettingsOps  # noqa: E402


def test_format_meeting_row_and_segment_line() -> None:
    rec = meetings.MeetingRecord(
        meeting_id="abc123",
        folder="meetings/m",
        title="Weekly sync",
        started_at=1_700_000_000.0,
    )
    row = meetings_ui.format_meeting_row(rec)
    assert "Weekly sync" in row
    seg_you = meetings.MeetingSegment(speaker="you", start_s=12.0, end_s=14.0, text="Hello")
    seg_them = meetings.MeetingSegment(speaker="them", start_s=65.0, end_s=68.0, text="Hi")
    tr = lambda k: "You" if k == "meetings.speaker_you" else "Them"  # noqa: E731
    assert meetings_ui.format_segment_line(seg_you, tr) == "[00:12] You: Hello"
    assert meetings_ui.format_segment_line(seg_them, tr) == "[01:05] Them: Hi"


def test_writer_value_from_cfg() -> None:
    assert meetings_ui.writer_value_from_cfg({}) == "local"
    assert meetings_ui.writer_value_from_cfg({"meetings_llm_enabled": True}) == "opencode"
    assert meetings_ui.writer_value_from_cfg({"meetings_writer": "off"}) == "off"
    assert meetings_ui.writer_value_from_cfg({"meetings_writer": "opencode"}) == "opencode"


def test_engine_choices_enables_whisper_slot_for_external_asr() -> None:
    ops = object.__new__(SettingsOps)
    ops.cfg = {
        "engine": "gigaam",
        "model": "",
        "gigaam_model": "v4_rnnt",
        "external_asr_url": "http://127.0.0.1:3900",
    }
    ops.tr = lambda key, **_kw: key  # type: ignore[method-assign]
    choices = {eid: (label, ok) for eid, label, ok in ops.engine_choices()}
    whisper_label, whisper_ok = choices["whisper"]
    assert whisper_ok is True
    assert "VoiceStudio" in whisper_label
    assert "127.0.0.1:3900" in whisper_label


def test_meeting_hud_filter_segments() -> None:
    segs = [
        meetings.MeetingSegment(speaker="you", start_s=0.0, end_s=2.0, text="Let us ship v0.6.6"),
        meetings.MeetingSegment(speaker="them", start_s=2.5, end_s=4.0, text="Sounds great!"),
    ]
    assert len(meeting_hud.filter_segments(segs, "")) == 2
    hits = meeting_hud.filter_segments(segs, "V0.6")
    assert len(hits) == 1
    assert hits[0].speaker == "you"
    assert meeting_hud.filter_segments(segs, "missing") == []

