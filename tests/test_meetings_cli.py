"""Tests for full-text meeting search and the standalone read-only meetings CLI."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import meeting_notes
import meeting_search
import meetings
import meetings_cli
import pytest

SOFT_ROOT = Path(__file__).resolve().parents[1]
CLI_SCRIPT = SOFT_ROOT / "app" / "meetings_cli.py"


def _epoch(date_str: str, hour: int = 12) -> float:
    year, month, day = (int(part) for part in date_str.split("-"))
    return time.mktime((year, month, day, hour, 0, 0, 0, 0, -1))


def _seed_store(tmp_path: Path) -> tuple[meetings.MeetingStore, str, str]:
    store = meetings.MeetingStore(str(tmp_path / "meetings"))

    first = store.create_meeting(title="Architecture Sync", started_at=_epoch("2025-05-10"))
    store.append_segment(
        first.meeting_id,
        "you",
        0.0,
        5.0,
        "We discussed kubernetes migration and the exact budget review plan.",
    )
    store.append_segment(
        first.meeting_id,
        "them",
        6.0,
        12.0,
        "budget and later review are separate words here.",
    )
    store.append_segment(
        first.meeting_id,
        "them",
        195.0,
        205.0,
        "Alexandr approved deployment of the gateway service.",
    )
    store.append_segment(
        first.meeting_id,
        "you",
        210.0,
        220.0,
        "\u041f\u0440\u043e\u0432\u0435\u0440\u0438\u043b\u0438 \u043f\u0440\u043e\u0435\u043a\u0442\u044b "
        "\u0438 \u043e\u0442\u0447\u0451\u0442 \u043f\u043e \u0440\u0435\u043b\u0438\u0437\u0443.",
    )
    rec1 = store.finish_meeting(first.meeting_id, ended_at=_epoch("2025-05-10") + 240.0)
    assert rec1 is not None
    notes1 = meeting_notes.MeetingNotes(
        title="Architecture Sync",
        summary="Agreed on milestone deadline and rollout checklist.",
        chapters=(
            meeting_notes.MeetingChapter(
                title="Rollout",
                summary="Kubernetes rollout timeline confirmed.",
                start_s=0.0,
                end_s=220.0,
            ),
        ),
        writer="local",
    )
    meeting_notes.save_notes(rec1.folder, notes1)

    second = store.create_meeting(title="Weekly Retro", started_at=_epoch("2025-05-20"))
    store.append_segment(
        second.meeting_id,
        "you",
        0.0,
        4.0,
        "Budget review notes were finalized for deployment.",
    )
    store.append_segment(
        second.meeting_id,
        "them",
        5.0,
        9.0,
        "Alxandr raised a question about contract terms.",
    )
    rec2 = store.finish_meeting(second.meeting_id, ended_at=_epoch("2025-05-20") + 60.0)
    assert rec2 is not None
    return store, first.meeting_id, second.meeting_id


def test_search_exact_phrase_requires_literal_match(tmp_path: Path) -> None:
    store, m1, m2 = _seed_store(tmp_path)
    hits = meeting_search.search_meetings(store, '"budget review"')
    assert len(hits) == 2
    assert {h.meeting_id for h in hits} == {m1, m2}
    # The segment with separated "budget ... review" must not match.
    assert all("separate words" not in h.snippet for h in hits)
    assert all(h.source == "transcript" for h in hits)


def test_search_ru_en_stemming_and_fuzzy(tmp_path: Path) -> None:
    store, m1, m2 = _seed_store(tmp_path)

    # English stemming: "deployments" matches "deployment".
    en_hits = meeting_search.search_meetings(store, "deployments")
    assert {h.meeting_id for h in en_hits} == {m1, m2}

    # Russian stemming and yo/e normalization.
    ru_proj = meeting_search.search_meetings(store, "\u043f\u0440\u043e\u0435\u043a\u0442\u0430")
    assert len(ru_proj) == 1
    assert ru_proj[0].meeting_id == m1

    ru_rep = meeting_search.search_meetings(store, "\u043e\u0442\u0447\u0435\u0442\u044b")
    assert len(ru_rep) == 1
    assert ru_rep[0].meeting_id == m1

    # Fuzzy match for misspelled name (>= 5 chars, ratio >= 0.78).
    fuzzy_hits = meeting_search.search_meetings(store, "Alexandr")
    assert {h.meeting_id for h in fuzzy_hits} == {m1, m2}
    by_meeting = {h.meeting_id: h for h in fuzzy_hits}
    assert by_meeting[m1].score > by_meeting[m2].score

    # Short token (< 5 chars) must not fuzzy-match unrelated words.
    short_hits = meeting_search.search_meetings(store, "kbrt")
    assert short_hits == []


def test_search_ranking_order_and_notes_source(tmp_path: Path) -> None:
    store, m1, _m2 = _seed_store(tmp_path)

    # Exact phrase > exact token > stem/prefix > fuzzy.
    s_dir = tmp_path / "meetings"
    rank_store = meetings.MeetingStore(str(s_dir / "rank"))
    rec = rank_store.create_meeting(title="Ranking", started_at=_epoch("2025-06-01"))
    rank_store.append_segment(rec.meeting_id, "you", 1.0, 2.0, "alpha beta together")
    rank_store.append_segment(rec.meeting_id, "you", 3.0, 4.0, "kuberntes typo only")
    rank_store.append_segment(rec.meeting_id, "you", 5.0, 6.0, "deployment stem hit")
    rank_store.append_segment(rec.meeting_id, "you", 7.0, 8.0, "deploy exact token")
    rank_store.append_segment(rec.meeting_id, "you", 9.0, 10.0, "exact deploy phrase here")
    rank_store.finish_meeting(rec.meeting_id, ended_at=_epoch("2025-06-01") + 30.0)

    ranked = meeting_search.search_meetings(rank_store, '"deploy phrase" deploy')
    assert len(ranked) == 1
    assert "exact deploy phrase" in ranked[0].snippet

    token_ranked = meeting_search.search_meetings(rank_store, "deploy")
    assert [h.snippet for h in token_ranked[:3]] == [
        "deploy exact token",
        "exact deploy phrase here",
        "deployment stem hit",
    ]
    assert token_ranked[0].score > token_ranked[2].score

    fuzzy_only = meeting_search.search_meetings(rank_store, "kubernets")
    assert len(fuzzy_only) == 1
    assert "kuberntes" in fuzzy_only[0].snippet
    assert fuzzy_only[0].score < token_ranked[2].score

    # Notes hits are returned with source="notes" alongside transcript hits.
    note_hits = meeting_search.search_meetings(str(store.root_dir), "milestone")
    assert len(note_hits) == 1
    assert note_hits[0].meeting_id == m1
    assert note_hits[0].source == "notes"
    assert note_hits[0].speaker == "notes"


def test_search_date_filters_and_edge_cases(tmp_path: Path) -> None:
    store, m1, m2 = _seed_store(tmp_path)

    only_first = meeting_search.search_meetings(
        store, "budget", since="2025-05-01", until="2025-05-15"
    )
    assert {h.meeting_id for h in only_first} == {m1}

    only_second = meeting_search.search_meetings(
        store, "budget", since=_epoch("2025-05-16")
    )
    assert {h.meeting_id for h in only_second} == {m2}

    assert meeting_search.search_meetings(store, "") == []
    assert meeting_search.search_meetings(store, '   ""   ') == []
    assert meeting_search.search_meetings(store, "budget", limit=0) == []

    with pytest.raises(ValueError, match="Invalid date bound"):
        meeting_search.search_meetings(store, "budget", since="not-a-date")


def test_cli_subcommands_json_and_read_only(tmp_path: Path) -> None:
    store, m1, m2 = _seed_store(tmp_path)
    root = str(store.root_dir)
    rec2 = store.load_meeting(m2)
    assert rec2 is not None
    notes2_path = Path(rec2.folder) / "notes.json"
    assert not notes2_path.exists()

    def run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(  # noqa: S603 - invokes local CLI script with sys.executable
            [sys.executable, str(CLI_SCRIPT), *cli_args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )

    # list with --from / --to and --json
    res_list = run_cli("list", "--dir", root, "--from", "2025-05-15", "--json")
    assert res_list.returncode == 0, res_list.stderr
    listed = json.loads(res_list.stdout)
    assert [row["meeting_id"] for row in listed] == [m2]

    # flags before subcommand also work
    res_since = run_cli("--dir", root, "--since", "2025-05-01", "--limit", "1", "--json", "list")
    assert res_since.returncode == 0, res_since.stderr
    assert len(json.loads(res_since.stdout)) == 1

    # show
    res_show = run_cli("show", m1, "--dir", root, "--json")
    assert res_show.returncode == 0, res_show.stderr
    shown = json.loads(res_show.stdout)
    assert shown["meeting_id"] == m1
    assert shown["notes"]["summary"] == "Agreed on milestone deadline and rollout checklist."
    assert len(shown["segments"]) == 4

    # chapters on meeting without notes.json computes in-memory and stays read-only
    res_ch = run_cli("chapters", m2, "--dir", root, "--json")
    assert res_ch.returncode == 0, res_ch.stderr
    ch_data = json.loads(res_ch.stdout)
    assert ch_data["meeting_id"] == m2
    assert len(ch_data["chapters"]) >= 1
    assert not notes2_path.exists()

    # search
    res_search = run_cli("search", '"budget review"', "--dir", root, "--json")
    assert res_search.returncode == 0, res_search.stderr
    found = json.loads(res_search.stdout)
    assert len(found) == 2
    assert {item["meeting_id"] for item in found} == {m1, m2}

    # export md, srt, vtt
    res_md = run_cli("export", m1, "--format", "md", "--dir", root)
    assert res_md.returncode == 0, res_md.stderr
    assert "# Architecture Sync" in res_md.stdout

    res_srt = run_cli("export", m1, "--format", "srt", "--dir", root)
    assert res_srt.returncode == 0, res_srt.stderr
    assert "00:00:00,000 --> 00:00:05,000" in res_srt.stdout

    res_vtt = run_cli("export", m1, "--format", "vtt", "--dir", root)
    assert res_vtt.returncode == 0, res_vtt.stderr
    assert res_vtt.stdout.startswith("WEBVTT")


def test_cli_exit_codes_and_text_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, m1, _m2 = _seed_store(tmp_path)
    root = str(store.root_dir)

    assert meetings_cli.main(["show", "missing-id", "--dir", root]) == 3
    assert meetings_cli.main(["chapters", "missing-id", "--dir", root]) == 3
    assert meetings_cli.main(["export", "missing-id", "--format", "md", "--dir", root]) == 3

    assert meetings_cli.main(["list", "--dir", root, "--since", "bad-date"]) == 2
    assert meetings_cli.main(["search", "x", "--dir", root, "--limit", "0"]) == 2
    assert meetings_cli.main([
        "list", "--dir", root, "--since", "2025-05-01", "--from", "2025-05-02"
    ]) == 2
    assert meetings_cli.main(["export", m1, "--format", "pdf", "--dir", root]) == 2

    capsys.readouterr()
    assert meetings_cli.main(["list", "--dir", root]) == 0
    out = capsys.readouterr().out
    assert m1 in out
    assert "Architecture Sync" in out

    assert meetings_cli.main(["search", "milestone", "--dir", root]) == 0
    search_out = capsys.readouterr().out
    assert "(notes)" in search_out
    assert m1 in search_out


def test_search_three_letter_root_matches_inflected_forms(tmp_path: Path) -> None:
    store = meetings.MeetingStore(str(tmp_path / "meetings"))
    rec = store.create_meeting(title="Short root", started_at=_epoch("2025-05-10"))
    store.append_segment(rec.meeting_id, "you", 0.0, 2.0, "We ran the job queue")
    store.finish_meeting(rec.meeting_id, ended_at=_epoch("2025-05-10") + 10.0)
    hits = meeting_search.search_meetings(store, "jobs")
    assert len(hits) == 1
    assert hits[0].meeting_id == rec.meeting_id


def test_cli_duration_sorts_segments_and_clamps() -> None:
    rec = meetings.MeetingRecord(
        meeting_id="d1",
        folder=".",
        segments=[
            meetings.MeetingSegment(speaker="them", start_s=20.0, end_s=25.0, text="Later"),
            meetings.MeetingSegment(speaker="you", start_s=5.0, end_s=10.0, text="Earlier"),
        ],
    )
    assert meetings_cli._duration_s(rec) == 20.0
