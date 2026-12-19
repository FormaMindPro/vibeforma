"""Tests for heuristic meeting chapters/summary and optional OpenCode writer."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import meeting_notes  # noqa: E402
import meetings  # noqa: E402


def test_local_notes_chapters_and_persistence(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path / "meetings"))
    rec = store.create_meeting(started_at=1700000000.0)
    store.append_segment(rec.meeting_id, "you", 0.0, 5.0, "Planning release timeline and release checklist")
    store.append_segment(rec.meeting_id, "them", 12.0, 18.0, "Checklist review completed for release")
    store.append_segment(rec.meeting_id, "you", 200.0, 210.0, "Next topic database migration strategy")
    store.append_segment(rec.meeting_id, "them", 220.0, 230.0, "Migration backup verified before deploy")
    loaded = store.load_meeting(rec.meeting_id)
    assert loaded is not None

    notes = meeting_notes.build_local_notes(loaded, chapter_window_s=180.0)
    assert notes.writer == "local"
    assert len(notes.chapters) == 2
    assert notes.chapters[0].start_s == 0.0
    assert notes.chapters[1].start_s == 200.0
    assert notes.summary != ""

    meeting_notes.save_notes(loaded.folder, notes)
    assert (Path(loaded.folder) / "notes.md").is_file()
    reloaded = meeting_notes.load_notes(loaded.folder)
    assert reloaded == notes


def test_opencode_writer_falls_back_when_disabled(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path / "meetings"))
    rec = store.create_meeting(started_at=1700000000.0)
    store.append_segment(rec.meeting_id, "you", 0.0, 4.0, "Quick status update")
    loaded = store.load_meeting(rec.meeting_id)
    assert loaded is not None
    notes = meeting_notes.summarize_with_opencode(loaded, {"meetings_llm_enabled": False})
    assert notes.writer == "local"


def test_local_notes_sorts_segments_and_handles_bad_notes_json(tmp_path: Path) -> None:
    rec = meetings.MeetingRecord(
        meeting_id="unsorted",
        folder=str(tmp_path),
        segments=[
            meetings.MeetingSegment(speaker="them", start_s=200.0, end_s=210.0, text="Second chapter"),
            meetings.MeetingSegment(speaker="you", start_s=5.0, end_s=10.0, text="First chapter"),
        ],
    )
    notes = meeting_notes.build_local_notes(rec, chapter_window_s=60.0)
    assert len(notes.chapters) == 2
    assert notes.chapters[0].start_s == 5.0
    assert notes.chapters[1].start_s == 200.0

    (tmp_path / "notes.json").write_text(
        '{"title":"T","summary":"S","chapters":[{"title":"C","start_s":"bad","end_s":null}]}',
        encoding="utf-8",
    )
    loaded = meeting_notes.load_notes(str(tmp_path))
    assert loaded is not None
    assert loaded.chapters[0].start_s == 0.0
    assert loaded.chapters[0].end_s == 0.0
