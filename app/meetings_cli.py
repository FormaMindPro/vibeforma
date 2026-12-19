"""Standalone read-only CLI for local VibeForma meetings.

Reads meeting folders directly from disk and never starts the VibeForma service.

Exit codes:
  0  success
  2  usage or argument error
  3  meeting not found
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

import meeting_notes
import meeting_search
import meetings

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
DEFAULT_SEARCH_LIMIT = 20


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--dir",
        dest="meetings_dir",
        default=argparse.SUPPRESS,
        help="meetings root directory (defaults to Documents/VibeForma/Meetings)",
    )
    common.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="emit JSON output",
    )
    common.add_argument(
        "--since",
        default=argparse.SUPPRESS,
        help="include meetings started on or after YYYY-MM-DD",
    )
    common.add_argument(
        "--from",
        dest="from_date",
        default=argparse.SUPPRESS,
        help="alias for --since (YYYY-MM-DD)",
    )
    common.add_argument(
        "--to",
        dest="to_date",
        default=argparse.SUPPRESS,
        help="include meetings started on or before YYYY-MM-DD",
    )
    common.add_argument(
        "--limit",
        type=int,
        default=argparse.SUPPRESS,
        help="maximum number of results to return",
    )

    parser = argparse.ArgumentParser(
        prog="meetings_cli",
        description="Read-only CLI for local VibeForma meetings.",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", parents=[common], help="list stored meetings")

    p_show = sub.add_parser("show", parents=[common], help="show meeting transcript and notes")
    p_show.add_argument("meeting_id", help="meeting identifier")

    p_ch = sub.add_parser("chapters", parents=[common], help="show meeting chapters")
    p_ch.add_argument("meeting_id", help="meeting identifier")

    p_search = sub.add_parser("search", parents=[common], help="search transcripts and notes")
    p_search.add_argument("query", help="search query (supports quoted phrases)")

    p_export = sub.add_parser("export", parents=[common], help="export a meeting transcript")
    p_export.add_argument("meeting_id", help="meeting identifier")
    p_export.add_argument(
        "--format",
        dest="export_format",
        choices=("md", "srt", "vtt"),
        default="md",
        help="export format (md, srt, or vtt)",
    )
    return parser


def _format_started(started_at: float) -> str:
    if started_at <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(started_at))


def _duration_s(record: meetings.MeetingRecord) -> float:
    if record.ended_at > record.started_at > 0:
        return round(max(0.0, float(record.ended_at - record.started_at)), 3)
    if record.segments:
        ordered = sorted(record.segments, key=lambda s: (s.start_s, s.end_s))
        last = ordered[-1]
        return round(max(0.0, float(max(last.end_s, last.start_s) - ordered[0].start_s)), 3)
    return 0.0


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _parse_bounds(args: argparse.Namespace) -> tuple[float | None, float | None]:
    since_opt: str | None = getattr(args, "since", None)
    from_opt: str | None = getattr(args, "from_date", None)
    if since_opt is not None and from_opt is not None and since_opt != from_opt:
        raise ValueError("Conflicting values for --since and --from")
    since_raw = since_opt if since_opt is not None else from_opt
    to_raw: str | None = getattr(args, "to_date", None)
    since_ts = meeting_search.parse_date_bound(since_raw, end_of_day=False)
    until_ts = meeting_search.parse_date_bound(to_raw, end_of_day=True)
    return since_ts, until_ts


def _cmd_list(
    store: meetings.MeetingStore,
    *,
    as_json: bool,
    since_ts: float | None,
    until_ts: float | None,
    limit: int | None,
) -> int:
    records: list[meetings.MeetingRecord] = []
    for rec in store.list_meetings():
        if since_ts is not None and rec.started_at < since_ts:
            continue
        if until_ts is not None and rec.started_at > until_ts:
            continue
        records.append(rec)
    if limit is not None:
        records = records[:limit]

    if as_json:
        _print_json([
            {
                "meeting_id": rec.meeting_id,
                "title": rec.title,
                "started_at": rec.started_at,
                "ended_at": rec.ended_at,
                "duration_s": _duration_s(rec),
                "retention": rec.retention,
                "audio_saved": rec.audio_saved,
                "summary": rec.summary,
                "folder": rec.folder,
            }
            for rec in records
        ])
        return EXIT_OK

    if not records:
        print("No meetings found.")
        return EXIT_OK

    for rec in records:
        title = rec.title.strip() or f"Meeting {rec.meeting_id}"
        dur = meetings.format_clock(_duration_s(rec)) if _duration_s(rec) > 0 else "-"
        print(f"{_format_started(rec.started_at)}  {rec.meeting_id}  {dur:>8}  {title}")
    return EXIT_OK


def _cmd_show(
    store: meetings.MeetingStore,
    meeting_id: str,
    *,
    as_json: bool,
) -> int:
    record = store.load_meeting(meeting_id)
    if record is None:
        print(f"Meeting not found: {meeting_id}", file=sys.stderr)
        return EXIT_NOT_FOUND
    notes = meeting_notes.load_notes(record.folder)

    if as_json:
        _print_json({
            "meeting_id": record.meeting_id,
            "title": record.title,
            "started_at": record.started_at,
            "ended_at": record.ended_at,
            "duration_s": _duration_s(record),
            "retention": record.retention,
            "audio_saved": record.audio_saved,
            "summary": record.summary,
            "notes": (
                {
                    "title": notes.title,
                    "summary": notes.summary,
                    "writer": notes.writer,
                    "chapters": [asdict(ch) for ch in notes.chapters],
                }
                if notes is not None
                else None
            ),
            "segments": [asdict(seg) for seg in record.segments],
        })
        return EXIT_OK

    title = record.title.strip() or f"Meeting {record.meeting_id}"
    print(f"{title} ({record.meeting_id})")
    print(f"Started: {_format_started(record.started_at)}")
    dur = _duration_s(record)
    if dur > 0:
        print(f"Duration: {meetings.format_clock(dur)}")
    summary = (notes.summary if notes is not None and notes.summary.strip() else record.summary)
    if summary.strip():
        print("")
        print(f"Summary: {summary.strip()}")
    if record.segments:
        print("")
        for seg in record.segments:
            who = meetings.SPEAKER_LABELS.get(seg.speaker, seg.speaker)
            print(f"[{meetings.format_clock(seg.start_s)}] {who}: {seg.text}")
    return EXIT_OK


def _cmd_chapters(
    store: meetings.MeetingStore,
    meeting_id: str,
    *,
    as_json: bool,
) -> int:
    record = store.load_meeting(meeting_id)
    if record is None:
        print(f"Meeting not found: {meeting_id}", file=sys.stderr)
        return EXIT_NOT_FOUND
    notes = meeting_notes.load_notes(record.folder)
    if notes is None:
        notes = meeting_notes.build_local_notes(record)

    if as_json:
        _print_json({
            "meeting_id": record.meeting_id,
            "title": notes.title,
            "writer": notes.writer,
            "summary": notes.summary,
            "chapters": [asdict(ch) for ch in notes.chapters],
        })
        return EXIT_OK

    print(f"{notes.title} ({record.meeting_id})")
    if notes.summary.strip():
        print(notes.summary.strip())
    if not notes.chapters:
        print("No chapters.")
        return EXIT_OK
    print("")
    for ch in notes.chapters:
        span = f"{meetings.format_clock(ch.start_s)}-{meetings.format_clock(ch.end_s)}"
        line = f"[{span}] {ch.title}"
        if ch.summary.strip():
            line += f" \u2014 {ch.summary.strip()}"
        print(line)
    return EXIT_OK


def _cmd_search(
    store: meetings.MeetingStore,
    query: str,
    *,
    as_json: bool,
    since_ts: float | None,
    until_ts: float | None,
    limit: int,
) -> int:
    hits = meeting_search.search_meetings(
        store,
        query,
        limit=limit,
        since=since_ts,
        until=until_ts,
    )
    if as_json:
        _print_json([asdict(hit) for hit in hits])
        return EXIT_OK
    if not hits:
        print("No matches found.")
        return EXIT_OK
    for hit in hits:
        stamp = meetings.format_clock(hit.start_s)
        print(
            f"[{hit.score:.1f}] {hit.meeting_id} ({hit.source}) "
            f"[{stamp}] {hit.speaker}: {hit.snippet}"
        )
    return EXIT_OK


def _cmd_export(
    store: meetings.MeetingStore,
    meeting_id: str,
    export_format: str,
    *,
    as_json: bool,
) -> int:
    record = store.load_meeting(meeting_id)
    if record is None:
        print(f"Meeting not found: {meeting_id}", file=sys.stderr)
        return EXIT_NOT_FOUND
    if export_format == "md":
        content = meetings.export_markdown(record)
    elif export_format == "srt":
        content = meetings.export_srt(record)
    elif export_format == "vtt":
        content = meetings.export_vtt(record)
    else:
        print(f"Unsupported format: {export_format}", file=sys.stderr)
        return EXIT_USAGE

    if as_json:
        _print_json({
            "meeting_id": record.meeting_id,
            "format": export_format,
            "content": content,
        })
        return EXIT_OK
    sys.stdout.write(content)
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the standalone read-only meetings CLI."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE
        return code

    try:
        since_ts, until_ts = _parse_bounds(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE

    raw_limit: int | None = getattr(args, "limit", None)
    if raw_limit is not None and raw_limit < 1:
        print("--limit must be a positive integer", file=sys.stderr)
        return EXIT_USAGE

    root_dir = str(getattr(args, "meetings_dir", "") or "").strip() or meetings.meetings_dir()
    store = meetings.MeetingStore(root_dir)
    as_json = bool(getattr(args, "as_json", False))

    command = str(args.command)
    if command == "list":
        return _cmd_list(
            store,
            as_json=as_json,
            since_ts=since_ts,
            until_ts=until_ts,
            limit=raw_limit,
        )
    if command == "show":
        return _cmd_show(store, str(args.meeting_id), as_json=as_json)
    if command == "chapters":
        return _cmd_chapters(store, str(args.meeting_id), as_json=as_json)
    if command == "search":
        return _cmd_search(
            store,
            str(args.query),
            as_json=as_json,
            since_ts=since_ts,
            until_ts=until_ts,
            limit=raw_limit if raw_limit is not None else DEFAULT_SEARCH_LIMIT,
        )
    if command == "export":
        return _cmd_export(
            store,
            str(args.meeting_id),
            str(args.export_format),
            as_json=as_json,
        )
    print(f"Unknown command: {command}", file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
