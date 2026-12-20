"""Local dual-stream meeting recording and transcript store (no bot).

Records two logical sources during one meeting session:
  - ``"you"``  (microphone)
  - ``"them"`` (system audio / WASAPI loopback)

Meetings are disabled by default (``meetings_enabled = False``), raw audio is
not written unless explicitly opted in (``meetings_save_audio = False``), and
retention defaults to 7 days with expired folders moved to ``_trash/`` rather
than hard-deleted (exported Markdown/SRT/VTT files outside the meeting folder
are never touched).

Ordinary dictation always takes priority over meeting chunk transcription:
when ``is_dictation_busy()`` returns True, queued meeting chunks wait.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import queue
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import system_recording

RETENTION_POLICIES: dict[str, int] = {
    "24h": 1,
    "7d": 7,
    "30d": 30,
    "forever": 0,
}
DEFAULT_RETENTION = "7d"
DEFAULT_SUBFOLDER = ("VibeForma", "Meetings")
TRASH_DIR_NAME = "_trash"
SPEAKER_LABELS: dict[str, str] = {
    "you": "\u042f",
    "them": "\u041e\u043d\u0438",
}
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_BLANK_LINES_RE = re.compile(r"\n{2,}")
MAX_QUEUE_CHUNKS = 256


def _to_float(val: Any, default: float = 0.0) -> float:
    """Convert ``val`` to a finite float, returning ``default`` on invalid values."""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _sorted_segments(segments: list[MeetingSegment]) -> list[MeetingSegment]:
    return sorted(segments, key=lambda s: (s.start_s, s.end_s))


def _clean_cue_text(text: str) -> str:
    return _BLANK_LINES_RE.sub("\n", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def _escape_vtt_text(text: str) -> str:
    return _clean_cue_text(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


@dataclass(frozen=True)
class MeetingSegment:
    """One transcribed utterance from either participant stream."""

    speaker: str
    start_s: float
    end_s: float
    text: str


@dataclass
class MeetingRecord:
    """Metadata and segments for a single stored meeting."""

    meeting_id: str
    folder: str
    title: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    retention: str = DEFAULT_RETENTION
    audio_saved: bool = False
    summary: str = ""
    segments: list[MeetingSegment] = field(default_factory=list)


def meetings_dir(cfg: dict[str, Any] | None = None) -> str:
    """Return configured meetings folder or ``Documents\\VibeForma\\Meetings``."""
    raw = str((cfg or {}).get("meetings_dir") or "").strip().strip('"')
    if raw:
        return os.path.abspath(os.path.expandvars(os.path.expanduser(raw)))
    return os.path.join(system_recording._documents_folder(), *DEFAULT_SUBFOLDER)


def normalize_retention(policy: Any) -> str:
    key = str(policy or DEFAULT_RETENTION).strip().lower()
    return key if key in RETENTION_POLICIES else DEFAULT_RETENTION


def format_timestamp(seconds: float, *, sep: str = ",", always_hours: bool = True) -> str:
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    if always_hours or hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}{sep}{ms:03d}"
    return f"{minutes:02d}:{secs:02d}{sep}{ms:03d}"


def format_clock(seconds: float) -> str:
    total = max(0, int(round(float(seconds))))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def export_markdown(meeting: MeetingRecord, *, labels: dict[str, str] | None = None) -> str:
    """Render a meeting record and its timestamped transcript as Markdown."""
    names = labels or SPEAKER_LABELS
    heading = meeting.title.strip() or f"Meeting {meeting.meeting_id}"
    lines = [f"# {heading}", ""]
    if meeting.started_at > 0:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(meeting.started_at))
        lines.append(f"- Started: {stamp}")
    if meeting.ended_at > meeting.started_at > 0:
        lines.append(f"- Duration: {format_clock(meeting.ended_at - meeting.started_at)}")
    lines.append(f"- ID: `{meeting.meeting_id}`")
    if meeting.summary.strip():
        lines.extend(["", "## Summary", "", meeting.summary.strip()])
    lines.extend(["", "## Transcript", ""])
    for seg in _sorted_segments(meeting.segments):
        who = names.get(seg.speaker, seg.speaker)
        lines.append(f"**[{format_clock(seg.start_s)}] {who}:** {seg.text.strip()}")
    lines.append("")
    return "\n".join(lines)


def export_srt(meeting: MeetingRecord, *, labels: dict[str, str] | None = None) -> str:
    """Render meeting transcript segments in standard SubRip (``.srt``) format."""
    names = labels or SPEAKER_LABELS
    blocks: list[str] = []
    for idx, seg in enumerate(_sorted_segments(meeting.segments), start=1):
        who = names.get(seg.speaker, seg.speaker)
        start = format_timestamp(seg.start_s, sep=",", always_hours=True)
        end = format_timestamp(max(seg.end_s, seg.start_s + 0.5), sep=",", always_hours=True)
        blocks.append(f"{idx}\n{start} --> {end}\n{who}: {_clean_cue_text(seg.text)}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def export_vtt(meeting: MeetingRecord, *, labels: dict[str, str] | None = None) -> str:
    """Render meeting transcript segments in standard WebVTT (``.vtt``) format."""
    names = labels or SPEAKER_LABELS
    lines = ["WEBVTT", ""]
    for seg in _sorted_segments(meeting.segments):
        who = _escape_vtt_text(names.get(seg.speaker, seg.speaker))
        start = format_timestamp(seg.start_s, sep=".", always_hours=True)
        end = format_timestamp(max(seg.end_s, seg.start_s + 0.5), sep=".", always_hours=True)
        lines.append(f"{start} --> {end}")
        lines.append(f"<v {who}>{_escape_vtt_text(seg.text)}</v>")
        lines.append("")
    return "\n".join(lines)


def _atomic_write_text(path: str, content: str) -> None:
    tmp = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp, path)


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


class MeetingStore:
    """Filesystem-backed store for local meetings under one root folder."""

    def __init__(self, root_dir: str) -> None:
        self.root_dir = os.path.abspath(root_dir)
        self._lock = threading.Lock()

    def _ensure_root(self) -> None:
        os.makedirs(self.root_dir, exist_ok=True)

    def _folder_for_id(self, meeting_id: str) -> str | None:
        clean = _SAFE_ID_RE.sub("", meeting_id)
        if not clean or not os.path.isdir(self.root_dir):
            return None
        for name in os.listdir(self.root_dir):
            if name == TRASH_DIR_NAME:
                continue
            full = os.path.join(self.root_dir, name)
            if not os.path.isdir(full):
                continue
            if name.endswith(f"_{clean}") or name == clean:
                return full
        return None

    def create_meeting(
        self,
        *,
        title: str = "",
        retention: str = DEFAULT_RETENTION,
        audio_saved: bool = False,
        started_at: float | None = None,
    ) -> MeetingRecord:
        self._ensure_root()
        start = time.time() if started_at is None else float(started_at)
        mid = uuid.uuid4().hex[:10]
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(start))
        folder = os.path.join(self.root_dir, f"{stamp}_{mid}")
        os.makedirs(folder, exist_ok=True)
        record = MeetingRecord(
            meeting_id=mid,
            folder=folder,
            title=title.strip(),
            started_at=start,
            retention=normalize_retention(retention),
            audio_saved=bool(audio_saved),
        )
        self._save_meta(record)
        with open(os.path.join(folder, "transcript.jsonl"), "a", encoding="utf-8"):
            pass
        return record

    def _save_meta(self, record: MeetingRecord) -> None:
        meta = {
            "meeting_id": record.meeting_id,
            "title": record.title,
            "started_at": record.started_at,
            "ended_at": record.ended_at,
            "retention": record.retention,
            "audio_saved": record.audio_saved,
            "summary": record.summary,
        }
        _atomic_write_json(os.path.join(record.folder, "meta.json"), meta)

    def append_segment(
        self,
        meeting_id: str,
        speaker: str,
        start_s: float,
        end_s: float,
        text: str,
    ) -> MeetingSegment | None:
        cleaned = text.strip()
        if not cleaned:
            return None
        role = "you" if speaker == "you" else "them"
        seg = MeetingSegment(
            speaker=role,
            start_s=max(0.0, float(start_s)),
            end_s=max(float(start_s), float(end_s)),
            text=cleaned,
        )
        with self._lock:
            folder = self._folder_for_id(meeting_id)
            if folder is None:
                raise FileNotFoundError(f"Unknown meeting id: {meeting_id}")
            path = os.path.join(folder, "transcript.jsonl")
            payload = {
                "speaker": seg.speaker,
                "start_s": round(seg.start_s, 3),
                "end_s": round(seg.end_s, 3),
                "text": seg.text,
            }
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
                fh.flush()
        return seg

    def load_meeting(self, meeting_id: str) -> MeetingRecord | None:
        folder = self._folder_for_id(meeting_id)
        if folder is None:
            return None
        meta_path = os.path.join(folder, "meta.json")
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(meta, dict):
            return None
        segments: list[MeetingSegment] = []
        tr_path = os.path.join(folder, "transcript.jsonl")
        if os.path.isfile(tr_path):
            try:
                with open(tr_path, encoding="utf-8") as fh:
                    for line in fh:
                        raw = line.strip()
                        if not raw:
                            continue
                        try:
                            item = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(item, dict) and str(item.get("text") or "").strip():
                            segments.append(
                                MeetingSegment(
                                    speaker=str(item.get("speaker") or "them"),
                                    start_s=max(0.0, _to_float(item.get("start_s"))),
                                    end_s=max(0.0, _to_float(item.get("end_s"))),
                                    text=str(item["text"]).strip(),
                                )
                            )
            except (OSError, UnicodeDecodeError):
                pass
        segments = _sorted_segments(segments)
        return MeetingRecord(
            meeting_id=str(meta.get("meeting_id") or meeting_id),
            folder=folder,
            title=str(meta.get("title") or ""),
            started_at=_to_float(meta.get("started_at")),
            ended_at=_to_float(meta.get("ended_at")),
            retention=normalize_retention(meta.get("retention")),
            audio_saved=bool(meta.get("audio_saved", False)),
            summary=str(meta.get("summary") or ""),
            segments=segments,
        )

    def finish_meeting(
        self,
        meeting_id: str,
        *,
        ended_at: float | None = None,
        title: str | None = None,
        summary: str | None = None,
    ) -> MeetingRecord | None:
        with self._lock:
            record = self.load_meeting(meeting_id)
            if record is None:
                return None
            record.ended_at = time.time() if ended_at is None else float(ended_at)
            if title is not None:
                record.title = title.strip()
            if summary is not None:
                record.summary = summary.strip()
            self._save_meta(record)
            md_path = os.path.join(record.folder, "transcript.md")
            _atomic_write_text(md_path, export_markdown(record))
            return record

    def list_meetings(self) -> list[MeetingRecord]:
        if not os.path.isdir(self.root_dir):
            return []
        items: list[MeetingRecord] = []
        for name in os.listdir(self.root_dir):
            if name == TRASH_DIR_NAME:
                continue
            full = os.path.join(self.root_dir, name)
            if not os.path.isdir(full):
                continue
            meta_path = os.path.join(full, "meta.json")
            if not os.path.isfile(meta_path):
                continue
            try:
                with open(meta_path, encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            items.append(
                MeetingRecord(
                    meeting_id=str(meta.get("meeting_id") or name),
                    folder=full,
                    title=str(meta.get("title") or ""),
                    started_at=_to_float(meta.get("started_at")),
                    ended_at=_to_float(meta.get("ended_at")),
                    retention=normalize_retention(meta.get("retention")),
                    audio_saved=bool(meta.get("audio_saved", False)),
                    summary=str(meta.get("summary") or ""),
                )
            )
        items.sort(key=lambda r: r.started_at, reverse=True)
        return items

    def prune_expired(
        self,
        policy: str = DEFAULT_RETENTION,
        *,
        now: float | None = None,
    ) -> list[str]:
        """Move expired meeting folders into ``_trash/``; never deletes exports."""
        norm = normalize_retention(policy)
        days = RETENTION_POLICIES[norm]
        if days <= 0 or not os.path.isdir(self.root_dir):
            return []
        ref = time.time() if now is None else float(now)
        cutoff = ref - days * 86400.0
        trash_dir = os.path.join(self.root_dir, TRASH_DIR_NAME)
        moved: list[str] = []
        for rec in self.list_meetings():
            stamp = rec.ended_at or rec.started_at
            if stamp <= 0 or stamp >= cutoff:
                continue
            os.makedirs(trash_dir, exist_ok=True)
            dest = os.path.join(trash_dir, os.path.basename(rec.folder))
            if os.path.exists(dest):
                dest = f"{dest}_{int(ref)}"
            try:
                shutil.move(rec.folder, dest)
                moved.append(rec.meeting_id)
            except OSError:
                continue
        return moved


class MeetingSession:
    """Orchestrates one live meeting with dictation-priority chunk processing."""

    def __init__(
        self,
        store: MeetingStore,
        transcribe_fn: Callable[[Any, str], str],
        *,
        is_dictation_busy: Callable[[], bool] | None = None,
        on_segment: Callable[[MeetingSegment], None] | None = None,
        title: str = "",
        retention: str = DEFAULT_RETENTION,
        save_audio: bool = False,
        poll_interval_s: float = 0.05,
    ) -> None:
        self.store = store
        self._transcribe_fn = transcribe_fn
        self._is_dictation_busy = is_dictation_busy or (lambda: False)
        self._on_segment = on_segment
        self._poll_interval_s = max(0.01, float(poll_interval_s))
        self.save_audio = bool(save_audio)
        self.record = store.create_meeting(
            title=title,
            retention=retention,
            audio_saved=self.save_audio,
        )
        self._queue: queue.Queue[tuple[str, float, float, Any] | None] = queue.Queue(
            maxsize=MAX_QUEUE_CHUNKS
        )
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self._wav_lock = threading.Lock()
        self.state = "idle"
        self.segments_written = 0
        self.dropped_chunks = 0
        self.last_error = ""
        self._wav_you: system_recording.WavWriter | None = None
        self._wav_them: system_recording.WavWriter | None = None
        if self.save_audio:
            self._wav_you = system_recording.WavWriter(
                os.path.join(self.record.folder, "you.wav")
            )
            self._wav_them = system_recording.WavWriter(
                os.path.join(self.record.folder, "them.wav")
            )

    def start(self) -> None:
        if self._thread is not None:
            return
        self.state = "recording"
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="vibeforma-meeting-worker"
        )
        self._thread.start()

    def push_chunk(
        self,
        speaker: str,
        audio_chunk: Any,
        start_s: float,
        end_s: float,
    ) -> bool:
        role = "you" if speaker == "you" else "them"
        if self.save_audio:
            with self._wav_lock:
                writer = self._wav_you if role == "you" else self._wav_them
                if writer is not None:
                    writer.push(audio_chunk)
        try:
            self._queue.put_nowait((role, float(start_s), float(end_s), audio_chunk))
            return True
        except queue.Full:
            self.dropped_chunks += 1
            return False

    def stop(self, *, timeout_s: float = 10.0) -> MeetingRecord | None:
        self._stopping.set()
        bound = max(0.5, float(timeout_s))
        with contextlib.suppress(queue.Full):
            self._queue.put(None, timeout=min(0.2, bound))
        if self._thread is not None:
            self._thread.join(timeout=bound)
        with self._wav_lock:
            wav_you, self._wav_you = self._wav_you, None
            wav_them, self._wav_them = self._wav_them, None
        if wav_you is not None:
            wav_you.close()
        if wav_them is not None:
            wav_them.close()
        self.state = "stopped"
        return self.store.finish_meeting(self.record.meeting_id)

    def status(self) -> dict[str, Any]:
        return {
            "meeting_id": self.record.meeting_id,
            "state": self.state,
            "queued_chunks": self._queue.qsize(),
            "segments_written": self.segments_written,
            "dropped_chunks": self.dropped_chunks,
            "error": self.last_error,
            "audio_saved": self.save_audio,
        }

    def _run(self) -> None:
        pending: tuple[str, float, float, Any] | None = None
        while True:
            if pending is None:
                try:
                    item = self._queue.get(timeout=self._poll_interval_s)
                except queue.Empty:
                    if self._stopping.is_set():
                        break
                    continue
                if item is None:
                    break
                pending = item

            # Ordinary dictation always wins the ASR engine.
            if self._is_dictation_busy() and not self._stopping.is_set():
                time.sleep(self._poll_interval_s)
                continue

            role, start_s, end_s, chunk = pending
            pending = None
            try:
                text = str(self._transcribe_fn(chunk, role) or "").strip()
            except Exception as exc:  # noqa: BLE001 - one bad chunk must not kill meeting
                self.last_error = str(exc)
                continue
            if text:
                seg = self.store.append_segment(
                    self.record.meeting_id, role, start_s, end_s, text
                )
                self.segments_written += 1
                if seg is not None and self._on_segment is not None:
                    with contextlib.suppress(Exception):
                        self._on_segment(seg)
