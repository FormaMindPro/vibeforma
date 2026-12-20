"""Local heuristic meeting chapters/summary and optional OpenCode writer.

Provides deterministic chapter splitting and a <=2-sentence summary without any
LLM, plus an opt-in OpenCode V2 writer hook that
falls back cleanly to the local notes whenever OpenCode is unavailable or
disabled. Generated notes are saved to ``notes.json`` and ``notes.md`` beside
the transcript and are never regenerated on read.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import meetings
import opencode_client

CHAPTER_WINDOW_S = 180.0
_WORD_RE = re.compile(r"[A-Za-z\u0400-\u04FF0-9]{4,}")
_STOP_WORDS = frozenset({
    "this", "that", "with", "from", "have", "will", "just", "about", "there",
    "would", "could", "should", "what", "when", "where", "which", "your",
    "then", "them", "they", "been", "into", "some", "more", "very", "also",
    "\u044d\u0442\u043e\u0442", "\u044d\u0442\u043e\u0433\u043e", "\u044d\u0442\u043e\u043c",
    "\u043a\u043e\u0442\u043e\u0440\u044b\u0439", "\u043a\u043e\u0442\u043e\u0440\u0430\u044f",
    "\u043a\u043e\u0442\u043e\u0440\u044b\u0435", "\u043c\u043e\u0436\u043d\u043e",
    "\u043d\u0443\u0436\u043d\u043e", "\u0447\u0442\u043e\u0431\u044b",
    "\u043f\u043e\u0442\u043e\u043c", "\u0441\u0435\u0439\u0447\u0430\u0441",
    "\u0437\u0434\u0435\u0441\u044c", "\u043f\u0440\u043e\u0441\u0442\u043e",
    "\u043e\u0447\u0435\u043d\u044c", "\u0431\u0443\u0434\u0435\u0442",
    "\u0431\u0443\u0434\u0443\u0442", "\u0442\u0430\u043a\u0436\u0435",
    "\u043c\u043e\u0436\u0435\u0442", "\u0434\u0430\u0432\u0430\u0439",
    "\u0434\u0430\u0432\u0430\u0439\u0442\u0435", "\u043a\u0430\u043a\u043e\u0439",
    "\u043a\u0430\u043a\u0438\u0435", "\u0435\u0441\u043b\u0438",
})


@dataclass(frozen=True)
class MeetingChapter:
    """One contiguous chapter inside a meeting transcript."""

    title: str
    summary: str
    start_s: float
    end_s: float


@dataclass(frozen=True)
class MeetingNotes:
    """Generated title, <=2-sentence summary, and chapters for a meeting."""

    title: str
    summary: str
    chapters: tuple[MeetingChapter, ...]
    writer: str = "local"


def _top_keywords(text: str, limit: int = 3) -> list[str]:
    counts: Counter[str] = Counter()
    for token in _WORD_RE.findall(text.casefold()):
        if token in _STOP_WORDS or token.isdigit():
            continue
        counts[token] += 1
    return [word for word, _n in counts.most_common(limit)]


def _first_line(segments: list[meetings.MeetingSegment], max_chars: int = 120) -> str:
    for seg in segments:
        line = seg.text.strip().replace("\n", " ")
        if line:
            return line if len(line) <= max_chars else line[: max_chars - 1].rstrip() + "\u2026"
    return ""


def build_local_notes(
    meeting: meetings.MeetingRecord,
    *,
    chapter_window_s: float = CHAPTER_WINDOW_S,
) -> MeetingNotes:
    """Compute deterministic chapters and a short summary with no LLM."""
    segs = sorted(meeting.segments, key=lambda s: (s.start_s, s.end_s))
    if not segs:
        return MeetingNotes(
            title=meeting.title.strip() or f"Meeting {meeting.meeting_id}",
            summary="",
            chapters=(),
            writer="local",
        )

    window = max(30.0, float(chapter_window_s))
    buckets: list[list[meetings.MeetingSegment]] = []
    cur: list[meetings.MeetingSegment] = []
    anchor = segs[0].start_s
    for seg in segs:
        if cur and (seg.start_s - anchor) >= window:
            buckets.append(cur)
            cur = []
            anchor = seg.start_s
        cur.append(seg)
    if cur:
        buckets.append(cur)

    chapters: list[MeetingChapter] = []
    for idx, bucket in enumerate(buckets, start=1):
        joined = " ".join(s.text for s in bucket)
        kws = _top_keywords(joined, limit=3)
        ch_title = ", ".join(w.capitalize() for w in kws) if kws else f"Part {idx}"
        chapters.append(
            MeetingChapter(
                title=ch_title,
                summary=_first_line(bucket, max_chars=140),
                start_s=bucket[0].start_s,
                end_s=max(bucket[-1].end_s, bucket[-1].start_s),
            )
        )

    all_text = " ".join(s.text for s in segs)
    title_kws = _top_keywords(all_text, limit=3)
    title = meeting.title.strip() or (
        " / ".join(w.capitalize() for w in title_kws) if title_kws else f"Meeting {meeting.meeting_id}"
    )
    first_sentence = _first_line(segs, max_chars=160)
    speakers = len({s.speaker for s in segs})
    duration = meetings.format_clock(max(segs[-1].end_s, segs[-1].start_s) - segs[0].start_s)
    meta_sentence = f"{len(segs)} segments, {speakers} speaker(s), {duration}."
    summary = f"{first_sentence} {meta_sentence}".strip() if first_sentence else meta_sentence
    return MeetingNotes(
        title=title,
        summary=summary,
        chapters=tuple(chapters),
        writer="local",
    )


def _format_notes_md(notes: MeetingNotes) -> str:
    lines = [f"# {notes.title}", ""]
    if notes.summary:
        lines.extend([notes.summary, ""])
    lines.append(f"_Writer: {notes.writer}_")
    if notes.chapters:
        lines.extend(["", "## Chapters", ""])
        for ch in notes.chapters:
            span = f"{meetings.format_clock(ch.start_s)}\u2013{meetings.format_clock(ch.end_s)}"
            line = f"- **[{span}] {ch.title}**"
            if ch.summary:
                line += f" \u2014 {ch.summary}"
            lines.append(line)
    lines.append("")
    return "\n".join(lines)


def save_notes(folder: str, notes: MeetingNotes) -> None:
    """Persist ``notes.json`` and ``notes.md`` inside a meeting folder."""
    payload = {
        "title": notes.title,
        "summary": notes.summary,
        "writer": notes.writer,
        "chapters": [
            {
                "title": ch.title,
                "summary": ch.summary,
                "start_s": round(ch.start_s, 3),
                "end_s": round(ch.end_s, 3),
            }
            for ch in notes.chapters
        ],
    }
    json_path = os.path.join(folder, "notes.json")
    meetings._atomic_write_json(json_path, payload)
    meetings._atomic_write_text(os.path.join(folder, "notes.md"), _format_notes_md(notes))


def load_notes(folder: str) -> MeetingNotes | None:
    """Load persisted notes from ``notes.json`` without regenerating."""
    path = os.path.join(folder, "notes.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    chapters: list[MeetingChapter] = []
    raw_ch = data.get("chapters")
    if isinstance(raw_ch, list):
        for item in raw_ch:
            if not isinstance(item, dict):
                continue
            chapters.append(
                MeetingChapter(
                    title=str(item.get("title") or ""),
                    summary=str(item.get("summary") or ""),
                    start_s=max(0.0, meetings._to_float(item.get("start_s"))),
                    end_s=max(0.0, meetings._to_float(item.get("end_s"))),
                )
            )
    return MeetingNotes(
        title=str(data.get("title") or ""),
        summary=str(data.get("summary") or ""),
        chapters=tuple(chapters),
        writer=str(data.get("writer") or "local"),
    )


SUMMARY_MAX_SEGMENTS = 200


def _sample_segments(segments: Any, limit: int) -> list[Any]:
    """At most ``limit`` segments spread over the whole meeting.

    The summary has to describe the end of a long meeting as well as its
    start, so a long transcript is thinned evenly, keeping order.
    """
    items = list(segments)
    if len(items) <= limit:
        return items
    step = len(items) / float(limit)
    return [items[int(i * step)] for i in range(limit)]


def summarize_with_opencode(
    meeting: meetings.MeetingRecord,
    cfg: dict[str, Any],
    *,
    local_fallback: MeetingNotes | None = None,
) -> MeetingNotes:
    """Generate title + <=2-sentence summary via OpenCode V2, falling back to local."""
    base = local_fallback or build_local_notes(meeting)
    if not meeting.segments or not cfg.get("meetings_llm_enabled", False):
        return base
    transcript_lines = [
        f"[{meetings.format_clock(s.start_s)}] {s.speaker}: {s.text}"
        for s in _sample_segments(meeting.segments, SUMMARY_MAX_SEGMENTS)
    ]
    prompt = (
        "Summarize the following meeting transcript in its original language. "
        "Return JSON only with keys \"title\" (short, <= 6 words) and "
        "\"summary\" (at most 2 concise sentences). No markdown fences.\n\n"
        + "\n".join(transcript_lines)
    )
    try:
        service = opencode_client.discover_service(
            state_dir=str(cfg.get("opencode_state_dir") or "").strip(),
            timeout_s=2.0,
        )
        if service is None:
            return base
        raw = opencode_client.generate_text(
            service,
            prompt,
            model_id=str(cfg.get("opencode_model") or "").strip(),
            timeout_s=float(cfg.get("opencode_timeout_s", 8) or 8),
        )
        parsed = json.loads(raw.strip())
    except (opencode_client.OpenCodeError, TimeoutError, TypeError, ValueError,
            json.JSONDecodeError):
        return base
    if not isinstance(parsed, dict):
        return base
    new_title = str(parsed.get("title") or "").strip() or base.title
    new_summary = str(parsed.get("summary") or "").strip() or base.summary
    return MeetingNotes(
        title=new_title,
        summary=new_summary,
        chapters=base.chapters,
        writer="opencode",
    )
