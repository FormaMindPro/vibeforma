"""Read-only full-text search across stored meeting transcripts and notes.

Supports:
  - Quoted exact phrases (``"exact phrase"``, literal case-insensitive).
  - Simple Russian and English suffix/prefix stemming.
  - Fuzzy matching via ``difflib.SequenceMatcher`` for tokens of length >= 5.
  - Strict ranking: exact phrase > exact token > stem/prefix > fuzzy.
  - Optional date-range filtering by epoch seconds or ``YYYY-MM-DD``.
"""
from __future__ import annotations

import difflib
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import meeting_notes
import meetings

SourceKind = Literal["transcript", "notes"]

FUZZY_MIN_LEN = 5
FUZZY_RATIO_THRESHOLD = 0.78
PREFIX_MIN_LEN = 4
PREFIX_TOKEN_MIN_LEN = 5
MIN_STEM_LEN = 3

SCORE_PHRASE = 1000.0
SCORE_ADJACENT_BONUS = 50.0
SCORE_EXACT = 40.0
SCORE_STEM = 20.0
SCORE_PREFIX = 15.0
SCORE_FUZZY_BASE = 5.0
SCORE_FUZZY_SPAN = 5.0

_PHRASE_RE = re.compile(r'"([^"]*)"')
_TOKEN_RE = re.compile(r"[A-Za-z\u0400-\u04FF0-9]+")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WS_RE = re.compile(r"\s+")

_EN_SUFFIXES: tuple[str, ...] = (
    "ations",
    "ation",
    "ments",
    "ment",
    "ings",
    "ness",
    "able",
    "ible",
    "tion",
    "sion",
    "ing",
    "ers",
    "est",
    "ful",
    "ous",
    "ive",
    "ize",
    "ise",
    "ed",
    "er",
    "es",
    "ly",
    "s",
)

_RU_VERB_SUFFIXES: frozenset[str] = frozenset({
    "\u0443\u0442",  # ut
    "\u044e\u0442",  # yut
    "\u0430\u0442",  # at
    "\u044f\u0442",  # yat
    "\u0438\u0442",  # it
    "\u0435\u0442",  # et
    "\u0430\u043b",  # al
    "\u044f\u043b",  # yal
    "\u0438\u043b",  # il
    "\u0435\u043b",  # el
})

# Russian inflectional and derivational suffixes (ASCII \u escapes only).
_RU_SUFFIXES: tuple[str, ...] = (
    "\u043e\u0432\u0430\u0442\u044c",  # ovat'
    "\u0435\u0432\u0430\u0442\u044c",  # evat'
    "\u0438\u0432\u0430\u0442\u044c",  # ivat'
    "\u044b\u0432\u0430\u0442\u044c",  # yvat'
    "\u043d\u043e\u0441\u0442\u044c",  # nost'
    "\u0435\u043d\u0438\u0435",        # enie
    "\u0430\u043d\u0438\u0435",        # anie
    "\u0435\u043d\u0438\u044f",        # eniya
    "\u0430\u043d\u0438\u044f",        # aniya
    "\u0435\u043d\u0438\u0438",        # enii
    "\u0430\u043d\u0438\u0438",        # anii
    "\u0442\u044c\u0441\u044f",        # t'sya
    "\u044f\u043c\u0438",              # yami
    "\u0430\u043c\u0438",              # ami
    "\u043e\u0433\u043e",              # ogo
    "\u0435\u0433\u043e",              # ego
    "\u043e\u043c\u0443",              # omu
    "\u0435\u043c\u0443",              # emu
    "\u044b\u043c\u0438",              # ymi
    "\u0438\u043c\u0438",              # imi
    "\u0438\u043b\u0438",              # ili
    "\u0430\u043b\u0438",              # ali
    "\u044f\u043b\u0438",              # yali
    "\u0435\u043b\u0438",              # eli
    "\u043e\u0439",                    # oi
    "\u0435\u0439",                    # ei
    "\u044b\u0439",                    # yi
    "\u0438\u0439",                    # ii
    "\u0430\u044f",                    # aya
    "\u044f\u044f",                    # yaya
    "\u043e\u0435",                    # oe
    "\u0435\u0435",                    # ee
    "\u044b\u0435",                    # ye
    "\u0438\u0435",                    # ie
    "\u0430\u043c",                    # am
    "\u044f\u043c",                    # yam
    "\u0430\u0445",                    # ah
    "\u044f\u0445",                    # yah
    "\u043e\u0432",                    # ov
    "\u0435\u0432",                    # ev
    "\u043e\u043c",                    # om
    "\u0435\u043c",                    # em
    "\u0438\u0438",                    # ii
    "\u0438\u044f",                    # iya
    "\u0438\u044e",                    # iyu
    "\u0443\u0442",                    # ut
    "\u044e\u0442",                    # yut
    "\u0430\u0442",                    # at
    "\u044f\u0442",                    # yat
    "\u0438\u0442",                    # it
    "\u0435\u0442",                    # et
    "\u0430\u043b",                    # al
    "\u044f\u043b",                    # yal
    "\u0438\u043b",                    # il
    "\u0435\u043b",                    # el
    "\u0442\u044c",                    # t'
    "\u0430",                          # a
    "\u044f",                          # ya
    "\u043e",                          # o
    "\u0435",                          # e
    "\u0443",                          # u
    "\u044e",                          # yu
    "\u044b",                          # y
    "\u0438",                          # i
    "\u044c",                          # '
    "\u0439",                          # j
)


@dataclass(frozen=True)
class SearchHit:
    """One ranked match from a meeting transcript or persisted notes."""

    meeting_id: str
    title: str
    speaker: str
    start_s: float
    end_s: float
    snippet: str
    score: float
    source: SourceKind


def parse_date_bound(
    value: float | int | str | None,
    *,
    end_of_day: bool = False,
) -> float | None:
    """Parse an epoch timestamp or ``YYYY-MM-DD`` date string into epoch seconds."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid date bound: {value!r}")
    if isinstance(value, (int, float)):
        return float(value)
    raw = value.strip()
    if not raw:
        return None
    if _DATE_RE.match(raw):
        dt = datetime.strptime(raw, "%Y-%m-%d")
        hour, minute, second = (23, 59, 59) if end_of_day else (0, 0, 0)
        frac = 0.999 if end_of_day else 0.0
        return time.mktime((dt.year, dt.month, dt.day, hour, minute, second, 0, 0, -1)) + frac
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid date bound: {value!r} (expected YYYY-MM-DD or epoch)") from exc


def _resolve_store(
    store_or_dir: meetings.MeetingStore | str | os.PathLike[str],
) -> meetings.MeetingStore:
    if isinstance(store_or_dir, meetings.MeetingStore):
        return store_or_dir
    return meetings.MeetingStore(os.fspath(store_or_dir))


def _collapse_ws(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _parse_query(query: str) -> tuple[list[str], list[str]]:
    phrases: list[str] = []
    for match in _PHRASE_RE.finditer(query):
        phrase = _collapse_ws(match.group(1)).casefold()
        if phrase:
            phrases.append(phrase)
    remainder = _PHRASE_RE.sub(" ", query)
    seen: set[str] = set()
    tokens: list[str] = []
    for token in _TOKEN_RE.findall(remainder.casefold()):
        if token not in seen:
            seen.add(token)
            tokens.append(token)
    return phrases, tokens


def _stem(token: str) -> str:
    if len(token) <= MIN_STEM_LEN:
        return token
    if _CYRILLIC_RE.search(token):
        normalized = token.replace("\u0451", "\u0435")
        for suffix in _RU_SUFFIXES:
            min_rem = 4 if suffix in _RU_VERB_SUFFIXES else MIN_STEM_LEN
            if normalized.endswith(suffix) and len(normalized) - len(suffix) >= min_rem:
                return normalized[: -len(suffix)]
        return normalized
    if token.endswith("ies") and len(token) - 3 >= MIN_STEM_LEN:
        return token[:-3] + "y"
    for suffix in _EN_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= MIN_STEM_LEN:
            return token[: -len(suffix)]
    return token


def _match_token(
    qtok: str,
    dtoks: list[str],
    dtok_set: frozenset[str],
    d_stems: frozenset[str],
) -> tuple[float, str] | None:
    if qtok in dtok_set:
        freq_bonus = 0.1 * min(dtoks.count(qtok) - 1, 5)
        return (SCORE_EXACT + freq_bonus, qtok)

    qstem = _stem(qtok)
    if len(qstem) >= MIN_STEM_LEN and qstem in d_stems:
        anchor = next((dt for dt in dtoks if _stem(dt) == qstem), qtok)
        return (SCORE_STEM, anchor)

    if len(qtok) >= PREFIX_TOKEN_MIN_LEN:
        qnorm = qtok.replace("\u0451", "\u0435")
        prefix = qnorm[:PREFIX_MIN_LEN]
        best_prefix_tok = ""
        best_prefix_len = 0
        for dtok in dtok_set:
            dnorm = dtok.replace("\u0451", "\u0435")
            if len(dnorm) >= PREFIX_TOKEN_MIN_LEN and dnorm[:PREFIX_MIN_LEN] == prefix:
                common = len(os.path.commonprefix((qnorm, dnorm)))
                if common > best_prefix_len:
                    best_prefix_len = common
                    best_prefix_tok = dtok
        if best_prefix_tok:
            return (SCORE_PREFIX, best_prefix_tok)

    if len(qtok) >= FUZZY_MIN_LEN:
        qnorm = qtok.replace("\u0451", "\u0435")
        best_ratio = 0.0
        best_tok = ""
        qlen = len(qnorm)
        for dtok in dtok_set:
            dnorm = dtok.replace("\u0451", "\u0435")
            dlen = len(dnorm)
            if dlen < FUZZY_MIN_LEN:
                continue
            # Upper bound on SequenceMatcher ratio from lengths alone.
            if (2.0 * min(qlen, dlen)) / (qlen + dlen) < FUZZY_RATIO_THRESHOLD:
                continue
            ratio = difflib.SequenceMatcher(None, qnorm, dnorm).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_tok = dtok
        if best_ratio >= FUZZY_RATIO_THRESHOLD:
            return (SCORE_FUZZY_BASE + SCORE_FUZZY_SPAN * best_ratio, best_tok)

    return None


def _score_text(
    text: str,
    phrases: list[str],
    tokens: list[str],
) -> tuple[float, str] | None:
    clean = _collapse_ws(text)
    if not clean:
        return None
    text_cf = clean.casefold()
    score = 0.0
    anchor = ""

    for phrase in phrases:
        count = text_cf.count(phrase)
        if count == 0:
            return None
        score += SCORE_PHRASE + min(5.0, float(count - 1))
        if not anchor:
            anchor = phrase

    if tokens:
        dtoks = _TOKEN_RE.findall(text_cf)
        dtok_set = frozenset(dtoks)
        d_stems = frozenset(_stem(dt) for dt in dtok_set if len(dt) >= MIN_STEM_LEN)
        matched_tokens = 0
        for qtok in tokens:
            res = _match_token(qtok, dtoks, dtok_set, d_stems)
            if res is not None:
                tok_score, tok_anchor = res
                score += tok_score
                matched_tokens += 1
                if not anchor:
                    anchor = tok_anchor
        if not phrases and matched_tokens == 0:
            return None
        if len(tokens) >= 2 and matched_tokens == len(tokens) and " ".join(tokens) in text_cf:
            score += SCORE_ADJACENT_BONUS
    elif not phrases:
        return None

    return (score, anchor)


def _build_snippet(text: str, anchor: str, max_len: int = 180) -> str:
    clean = _collapse_ws(text)
    if len(clean) <= max_len:
        return clean
    idx = clean.casefold().find(anchor.casefold()) if anchor else 0
    if idx < 0:
        idx = 0
    center = idx + len(anchor) // 2
    half = max_len // 2
    start = max(0, center - half)
    end = min(len(clean), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    snippet = clean[start:end].strip()
    if start > 0:
        snippet = "\u2026" + snippet
    if end < len(clean):
        snippet = snippet + "\u2026"
    return snippet


def _note_entries(record: meetings.MeetingRecord) -> list[tuple[float, float, str]]:
    entries: list[tuple[float, float, str]] = []
    notes = meeting_notes.load_notes(record.folder)
    if notes is not None:
        title = notes.title.strip()
        summary = notes.summary.strip()
        if title and summary and title.casefold() not in summary.casefold():
            entries.append((0.0, 0.0, f"{title}: {summary}"))
        elif summary:
            entries.append((0.0, 0.0, summary))
        elif title:
            entries.append((0.0, 0.0, title))
        for ch in notes.chapters:
            ch_title = ch.title.strip()
            ch_summary = ch.summary.strip()
            if ch_title and ch_summary:
                text = f"{ch_title} \u2014 {ch_summary}"
            else:
                text = ch_title or ch_summary
            if text:
                entries.append((ch.start_s, ch.end_s, text))
        return entries

    summary = record.summary.strip()
    title = record.title.strip()
    if summary:
        entries.append((0.0, 0.0, summary))
    elif title:
        entries.append((0.0, 0.0, title))
    return entries


def search_meetings(
    store_or_dir: meetings.MeetingStore | str | os.PathLike[str],
    query: str,
    *,
    limit: int = 20,
    since: float | int | str | None = None,
    until: float | int | str | None = None,
) -> list[SearchHit]:
    """Search stored meetings and persisted notes and return ranked hits."""
    if limit <= 0:
        return []
    phrases, tokens = _parse_query(query)
    if not phrases and not tokens:
        return []

    since_ts = parse_date_bound(since, end_of_day=False)
    until_ts = parse_date_bound(until, end_of_day=True)
    store = _resolve_store(store_or_dir)
    hits: list[SearchHit] = []

    for meta in store.list_meetings():
        if since_ts is not None and meta.started_at < since_ts:
            continue
        if until_ts is not None and meta.started_at > until_ts:
            continue
        record = store.load_meeting(meta.meeting_id)
        if record is None:
            continue
        display_title = record.title.strip() or f"Meeting {record.meeting_id}"

        for seg in record.segments:
            scored = _score_text(seg.text, phrases, tokens)
            if scored is None:
                continue
            score, anchor = scored
            hits.append(
                SearchHit(
                    meeting_id=record.meeting_id,
                    title=display_title,
                    speaker=seg.speaker,
                    start_s=seg.start_s,
                    end_s=seg.end_s,
                    snippet=_build_snippet(seg.text, anchor),
                    score=round(score, 4),
                    source="transcript",
                )
            )

        for start_s, end_s, note_text in _note_entries(record):
            scored = _score_text(note_text, phrases, tokens)
            if scored is None:
                continue
            score, anchor = scored
            hits.append(
                SearchHit(
                    meeting_id=record.meeting_id,
                    title=display_title,
                    speaker="notes",
                    start_s=start_s,
                    end_s=end_s,
                    snippet=_build_snippet(note_text, anchor),
                    score=round(score, 4),
                    source="notes",
                )
            )

    hits.sort(
        key=lambda h: (-h.score, h.meeting_id, h.start_s, 0 if h.source == "transcript" else 1)
    )
    return hits[:limit]
