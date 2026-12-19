"""Read-only Meetings MCP tools: listing, search, pagination, notes, safety."""
from __future__ import annotations

import json
import os
import types
from pathlib import Path

import meeting_notes
import meetings
import pytest
from vibeforma import mcp_server


def _offline_loader() -> mcp_server.Service:
    raise mcp_server.ServiceError("VibeForma service is not running")


def _server(meetings_root: Path) -> mcp_server.McpServer:
    return mcp_server.McpServer(
        loader=_offline_loader,
        meetings_dir_loader=lambda: str(meetings_root),
    )


def _call_tool(
    server: mcp_server.McpServer,
    name: str,
    arguments: dict[str, object] | None = None,
) -> tuple[bool, object]:
    response = server.handle({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert response is not None
    result = response["result"]
    text = result["content"][0]["text"]
    if result["isError"]:
        return True, text
    return False, json.loads(text)


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    snap: dict[str, bytes] = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for fname in filenames:
            full = Path(dirpath) / fname
            snap[full.relative_to(root).as_posix()] = full.read_bytes()
    return snap


def _seed_meeting(
    store: meetings.MeetingStore,
    *,
    title: str,
    started_at: float,
    ended_at: float,
    segments: list[tuple[str, float, float, str]],
    save_notes: bool = False,
    notes_title: str = "",
    notes_summary: str = "",
) -> meetings.MeetingRecord:
    rec = store.create_meeting(title=title, started_at=started_at)
    for speaker, start_s, end_s, text in segments:
        store.append_segment(rec.meeting_id, speaker, start_s, end_s, text)
    finished = store.finish_meeting(rec.meeting_id, ended_at=ended_at, title=title)
    assert finished is not None
    if save_notes:
        notes = meeting_notes.build_local_notes(finished)
        if notes_title or notes_summary:
            notes = meeting_notes.MeetingNotes(
                title=notes_title or notes.title,
                summary=notes_summary or notes.summary,
                chapters=notes.chapters,
                writer="opencode",
            )
        meeting_notes.save_notes(finished.folder, notes)
    loaded = store.load_meeting(rec.meeting_id)
    assert loaded is not None
    return loaded


def test_tools_list_includes_all_meeting_tools(tmp_path: Path) -> None:
    response = _server(tmp_path).handle({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/list",
    })
    assert response is not None
    tools = {tool["name"]: tool for tool in response["result"]["tools"]}
    expected = {
        "vibeforma_meetings_list",
        "vibeforma_meeting_search",
        "vibeforma_meeting_transcript",
        "vibeforma_meeting_notes",
        "vibeforma_meeting_chapters",
    }
    assert expected <= set(tools)
    speaker_schema = tools["vibeforma_meeting_transcript"]["inputSchema"]["properties"]["speaker"]
    assert speaker_schema["enum"] == ["you", "them", "all"]
    for name in expected:
        assert tools[name]["inputSchema"]["additionalProperties"] is False


def test_load_meetings_dir_works_when_api_is_off(tmp_path: Path) -> None:
    target_dir = tmp_path / "custom_meetings"
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"meetings_dir": str(target_dir)}),
        encoding="utf-8",
    )
    loc_path = tmp_path / "location.json"
    loc_path.write_text(
        json.dumps({"api": "off", "config": str(cfg_path)}),
        encoding="utf-8",
    )
    assert mcp_server.load_meetings_dir(str(loc_path)) == os.path.abspath(str(target_dir))


def test_load_meetings_dir_falls_back_when_location_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback = tmp_path / "fallback_meetings"
    monkeypatch.setattr(
        mcp_server.config,
        "load",
        lambda: {"meetings_dir": str(fallback)},
    )
    assert mcp_server.load_meetings_dir(str(tmp_path / "absent.json")) == os.path.abspath(
        str(fallback)
    )


def test_meetings_list_offline_empty_and_non_creating(tmp_path: Path) -> None:
    missing_root = tmp_path / "does_not_exist"
    is_err, payload = _call_tool(_server(missing_root), "vibeforma_meetings_list")
    assert not is_err
    assert payload == {"meetings": [], "total": 0}
    assert not missing_root.exists()


def test_meetings_list_fields_order_limit_and_since(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path))
    m1 = _seed_meeting(
        store,
        title="Older Sync",
        started_at=1_700_000_000.0,
        ended_at=1_700_000_600.0,
        segments=[("you", 0.0, 2.0, "Hello team")],
        save_notes=False,
    )
    m2 = _seed_meeting(
        store,
        title="Middle Review",
        started_at=1_700_100_000.0,
        ended_at=1_700_101_200.0,
        segments=[
            ("you", 0.0, 3.0, "Start agenda"),
            ("them", 3.5, 8.0, "Budget update"),
        ],
        save_notes=True,
    )
    m3 = _seed_meeting(
        store,
        title="Newest Standup",
        started_at=1_700_200_000.0,
        ended_at=1_700_200_300.0,
        segments=[],
        save_notes=False,
    )
    # Expired folder under _trash must never appear.
    trash_dir = tmp_path / meetings.TRASH_DIR_NAME / "old_trashed"
    trash_dir.mkdir(parents=True)
    (trash_dir / "meta.json").write_text(
        json.dumps({"meeting_id": "trashed", "title": "Trashed", "started_at": 1_700_300_000.0}),
        encoding="utf-8",
    )

    before = _snapshot_tree(tmp_path)
    srv = _server(tmp_path)

    is_err, payload = _call_tool(srv, "vibeforma_meetings_list", {"limit": 2})
    assert not is_err
    assert isinstance(payload, dict)
    assert payload["total"] == 3
    assert [item["meeting_id"] for item in payload["meetings"]] == [
        m3.meeting_id,
        m2.meeting_id,
    ]
    assert payload["meetings"][0] == {
        "meeting_id": m3.meeting_id,
        "title": "Newest Standup",
        "started_at": 1_700_200_000.0,
        "ended_at": 1_700_200_300.0,
        "segment_count": 0,
        "has_notes": False,
    }
    assert payload["meetings"][1]["segment_count"] == 2
    assert payload["meetings"][1]["has_notes"] is True

    is_err, since_payload = _call_tool(
        srv,
        "vibeforma_meetings_list",
        {"since": 1_700_050_000.0},
    )
    assert not is_err
    assert isinstance(since_payload, dict)
    ids = [item["meeting_id"] for item in since_payload["meetings"]]
    assert m1.meeting_id not in ids
    assert ids == [m3.meeting_id, m2.meeting_id]
    assert _snapshot_tree(tmp_path) == before


def test_meeting_search_substring_and_quoted_phrase(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path))
    m1 = _seed_meeting(
        store,
        title="Planning",
        started_at=1_700_000_000.0,
        ended_at=1_700_000_900.0,
        segments=[
            ("you", 0.0, 5.0, "Let us do a Roadmap Review tomorrow morning."),
            ("them", 6.0, 10.0, "Review the roadmap items separately."),
        ],
        save_notes=True,
        notes_title="Quarterly Roadmap",
        notes_summary="Aligned on release milestone.",
    )
    m2 = _seed_meeting(
        store,
        title="Design",
        started_at=1_700_100_000.0,
        ended_at=1_700_100_600.0,
        segments=[("them", 0.0, 4.0, "We need better icon spacing.")],
        save_notes=False,
    )
    srv = _server(tmp_path)

    is_err, exact = _call_tool(
        srv,
        "vibeforma_meeting_search",
        {"query": '"roadmap review"'},
    )
    assert not is_err
    assert isinstance(exact, dict)
    # One transcript hit plus one chapter note summary copied from segment 0.
    assert exact["total_matches"] == 2
    assert {item["source"] for item in exact["results"]} == {"transcript", "notes"}
    transcript_hit = next(item for item in exact["results"] if item["source"] == "transcript")
    assert transcript_hit["meeting_id"] == m1.meeting_id
    assert transcript_hit["speaker"] == "you"

    # Case-insensitive search hitting notes summary and filtered by time window.
    is_err, note_hit = _call_tool(
        srv,
        "vibeforma_meeting_search",
        {"query": "milestone", "until": 1_700_050_000.0},
    )
    assert not is_err
    assert isinstance(note_hit, dict)
    assert note_hit["total_matches"] == 1
    assert note_hit["results"][0]["source"] == "notes"

    is_err, filtered = _call_tool(
        srv,
        "vibeforma_meeting_search",
        {"query": "icon", "since": 1_700_050_000.0, "limit": 1},
    )
    assert not is_err
    assert isinstance(filtered, dict)
    assert filtered["total_matches"] == 1
    assert filtered["results"][0]["meeting_id"] == m2.meeting_id

    is_err, err = _call_tool(srv, "vibeforma_meeting_search", {"query": "   "})
    assert is_err
    assert "query" in str(err)


def test_meeting_search_builtin_fallback_without_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = meetings.MeetingStore(str(tmp_path))
    m1 = _seed_meeting(
        store,
        title="Planning",
        started_at=1_700_000_000.0,
        ended_at=1_700_000_900.0,
        segments=[
            ("you", 0.0, 5.0, "Let us do a Roadmap Review tomorrow morning."),
            ("them", 6.0, 10.0, "Review the roadmap items separately."),
        ],
        save_notes=True,
        notes_title="Quarterly Roadmap",
        notes_summary="Aligned on release milestone.",
    )
    monkeypatch.setitem(__import__("sys").modules, "meeting_search", None)
    srv = _server(tmp_path)

    is_err, exact = _call_tool(
        srv,
        "vibeforma_meeting_search",
        {"query": '"roadmap review"'},
    )
    assert not is_err
    assert isinstance(exact, dict)
    assert exact["total_matches"] == 2
    assert {item["source"] for item in exact["results"]} == {"transcript", "notes"}
    transcript_hit = next(item for item in exact["results"] if item["source"] == "transcript")
    assert transcript_hit["meeting_id"] == m1.meeting_id

    is_err, note_hit = _call_tool(
        srv,
        "vibeforma_meeting_search",
        {"query": "milestone"},
    )
    assert not is_err
    assert isinstance(note_hit, dict)
    assert note_hit["total_matches"] == 1
    assert note_hit["results"][0]["source"] == "notes"


def test_meeting_search_delegates_to_runtime_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, int, float | None, float | None]] = []
    fake_mod = types.ModuleType("meeting_search")

    def fake_search(
        root_dir: str,
        query: str,
        *,
        limit: int = 20,
        since: float | None = None,
        until: float | None = None,
    ) -> dict[str, object]:
        calls.append((root_dir, query, limit, since, until))
        return {
            "query": query,
            "results": [{"meeting_id": "abc", "source": "external"}],
            "total_matches": 1,
        }

    fake_mod.search_meetings = fake_search  # type: ignore[attr-defined]
    monkeypatch.setitem(__import__("sys").modules, "meeting_search", fake_mod)

    is_err, payload = _call_tool(
        _server(tmp_path),
        "vibeforma_meeting_search",
        {"query": "alpha", "limit": 5},
    )
    assert not is_err
    assert isinstance(payload, dict)
    assert payload["results"] == [{"meeting_id": "abc", "source": "external"}]
    assert calls == [(str(tmp_path), "alpha", 5, None, None)]


def test_meeting_transcript_pagination_and_filters(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path))
    rec = _seed_meeting(
        store,
        title="Long Call",
        started_at=1_700_000_000.0,
        ended_at=1_700_000_500.0,
        segments=[
            ("you", 0.0, 2.0, "First sentence from microphone"),
            ("them", 3.0, 6.0, "Second sentence from remote side"),
            ("you", 7.0, 10.0, "Third sentence with extra details for paging"),
            ("them", 12.0, 15.0, "Fourth sentence wraps up the discussion"),
        ],
    )
    srv = _server(tmp_path)

    collected: list[str] = []
    cursor: int | None = 0
    pages = 0
    while cursor is not None:
        is_err, page = _call_tool(
            srv,
            "vibeforma_meeting_transcript",
            {"meeting_id": rec.meeting_id, "max_chars": 60, "cursor": cursor},
        )
        assert not is_err
        assert isinstance(page, dict)
        assert page["total_segments"] == 4
        assert page["segments"]
        collected.extend(seg["text"] for seg in page["segments"])
        cursor = page["next_cursor"]
        assert page["has_more"] is (cursor is not None)
        pages += 1
        assert pages <= 10

    assert pages > 1
    assert collected == [
        "First sentence from microphone",
        "Second sentence from remote side",
        "Third sentence with extra details for paging",
        "Fourth sentence wraps up the discussion",
    ]

    # Single segment longer than max_chars is returned in full without looping.
    is_err, single = _call_tool(
        srv,
        "vibeforma_meeting_transcript",
        {"meeting_id": rec.meeting_id, "max_chars": 5, "cursor": 0},
    )
    assert not is_err
    assert isinstance(single, dict)
    assert len(single["segments"]) == 1
    assert single["segments"][0]["text"] == "First sentence from microphone"
    assert single["next_cursor"] == 1
    assert single["has_more"] is True

    # Filter by speaker and time range.
    is_err, filtered = _call_tool(
        srv,
        "vibeforma_meeting_transcript",
        {"meeting_id": rec.meeting_id, "speaker": "them", "start_s": 5.0, "end_s": 13.0},
    )
    assert not is_err
    assert isinstance(filtered, dict)
    assert filtered["total_segments"] == 2
    assert all(seg["speaker"] == "them" for seg in filtered["segments"])


def test_meeting_notes_and_chapters_are_strictly_read_only(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path))
    without_notes = _seed_meeting(
        store,
        title="No Notes Yet",
        started_at=1_700_000_000.0,
        ended_at=1_700_000_600.0,
        segments=[
            ("you", 0.0, 20.0, "Discussing deployment pipeline and tests"),
            ("them", 200.0, 220.0, "Switching to database migration plan"),
        ],
        save_notes=False,
    )
    with_notes = _seed_meeting(
        store,
        title="Saved Notes",
        started_at=1_700_100_000.0,
        ended_at=1_700_100_600.0,
        segments=[("you", 0.0, 15.0, "Release checklist review")],
        save_notes=True,
        notes_title="Release Sync",
        notes_summary="Ready to ship.",
    )
    before = _snapshot_tree(tmp_path)
    srv = _server(tmp_path)

    # Missing notes.json returns null and writes nothing.
    is_err, missing = _call_tool(
        srv,
        "vibeforma_meeting_notes",
        {"meeting_id": without_notes.meeting_id},
    )
    assert not is_err
    assert missing is None

    # Persisted notes.json returned verbatim.
    is_err, saved = _call_tool(
        srv,
        "vibeforma_meeting_notes",
        {"meeting_id": with_notes.meeting_id},
    )
    assert not is_err
    assert isinstance(saved, dict)
    assert saved["title"] == "Release Sync"
    assert saved["summary"] == "Ready to ship."
    assert saved["writer"] == "opencode"

    # Chapters computed in memory when notes.json is absent.
    is_err, computed = _call_tool(
        srv,
        "vibeforma_meeting_chapters",
        {"meeting_id": without_notes.meeting_id},
    )
    assert not is_err
    assert isinstance(computed, dict)
    assert computed["source"] == "computed"
    assert len(computed["chapters"]) == 2

    # Chapters loaded from persisted notes.json when present.
    is_err, persisted = _call_tool(
        srv,
        "vibeforma_meeting_chapters",
        {"meeting_id": with_notes.meeting_id},
    )
    assert not is_err
    assert isinstance(persisted, dict)
    assert persisted["source"] == "persisted"
    assert len(persisted["chapters"]) == 1

    # No files created or modified by any read-only call.
    assert _snapshot_tree(tmp_path) == before
    assert not (Path(without_notes.folder) / "notes.json").exists()
    assert not (Path(without_notes.folder) / "notes.md").exists()


@pytest.mark.parametrize(
    "bad_id",
    [
        "../secret",
        "..\\secret",
        "../../etc/passwd",
        "/abs/path",
        "a/b",
        "id with spaces",
        "missing_id",
    ],
)
def test_path_traversal_and_invalid_ids_are_rejected(
    tmp_path: Path,
    bad_id: str,
) -> None:
    store = meetings.MeetingStore(str(tmp_path))
    _seed_meeting(
        store,
        title="Legit",
        started_at=1_700_000_000.0,
        ended_at=1_700_000_100.0,
        segments=[("you", 0.0, 1.0, "hi")],
    )
    srv = _server(tmp_path)
    for tool_name in (
        "vibeforma_meeting_transcript",
        "vibeforma_meeting_notes",
        "vibeforma_meeting_chapters",
    ):
        is_err, err = _call_tool(srv, tool_name, {"meeting_id": bad_id})
        assert is_err, f"{tool_name} accepted {bad_id!r}"
        assert isinstance(err, str)
