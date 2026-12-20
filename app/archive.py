"""Local JSONL phrase archive: append-only, opt-in, never logged.

Two layouts are supported next to config.json:
- "monthly": ``archive/YYYY-MM.jsonl`` (default)
- "single": ``archive.jsonl``

This module deliberately keeps no logger: dictated text never enters logs.
"""
from __future__ import annotations

import contextlib
import csv
import datetime
import json
import os
import re
import threading
import time
from typing import Any

ARCHIVE_DIR_NAME = "archive"
SINGLE_FILE_NAME = "archive.jsonl"
LAYOUTS = ("monthly", "single")
DEFAULT_LAYOUT = "monthly"
RETENTION_POLICIES: dict[str, int] = {
    "30d": 30,
    "90d": 90,
    "365d": 365,
    "forever": 0,
}
DEFAULT_RETENTION = "365d"
EXPORT_FORMATS = ("md", "txt", "csv")

_MONTHLY_RE = re.compile(r"^(\d{4})-(\d{2})\.jsonl$")
_CSV_HEADER = ["ts", "iso", "app", "way", "engine", "mode", "chars", "words", "text", "raw_text"]
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def normalize_layout(value: Any) -> str:
    """Return a valid archive layout name, defaulting to ``monthly``."""
    cand = str(value or "").strip().lower()
    return cand if cand in LAYOUTS else DEFAULT_LAYOUT


def normalize_retention(value: Any) -> str:
    """Return a valid retention policy key, defaulting to ``365d``."""
    cand = str(value or "").strip().lower()
    return cand if cand in RETENTION_POLICIES else DEFAULT_RETENTION


def archive_root(service_dir: str, layout: str = DEFAULT_LAYOUT) -> str:
    """Return the archive directory (monthly) or single JSONL file path."""
    if normalize_layout(layout) == "single":
        return os.path.join(service_dir, SINGLE_FILE_NAME)
    return os.path.join(service_dir, ARCHIVE_DIR_NAME)


def target_path(service_dir: str, ts: float, layout: str = DEFAULT_LAYOUT) -> str:
    """Return the JSONL file path where a record at epoch ``ts`` is written."""
    if normalize_layout(layout) == "single":
        return os.path.join(service_dir, SINGLE_FILE_NAME)
    dt = datetime.datetime.fromtimestamp(float(ts))
    return os.path.join(service_dir, ARCHIVE_DIR_NAME, dt.strftime("%Y-%m.jsonl"))


def _record_ts(record: dict[str, Any]) -> float | None:
    try:
        return float(record.get("ts"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _month_end_ts(year: int, month: int) -> float | None:
    """Epoch timestamp for the start of the month following (year, month)."""
    try:
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        return datetime.datetime(next_year, next_month, 1).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula prefixes on exported text cells."""
    text = str(value if value is not None else "")
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _atomic_write_text(path: str, content: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(content)
            f.flush()
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _atomic_write_lines(path: str, lines: list[bytes]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            for line in lines:
                f.write(line)
                f.write(b"\n")
            f.flush()
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _parse_line(raw_line: bytes) -> dict[str, Any] | None:
    try:
        text = raw_line.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    try:
        record = json.loads(text)
    except ValueError:
        return None
    if not isinstance(record, dict) or not isinstance(record.get("text"), str):
        return None
    return record


class PhraseArchive:
    """Thread-safe local JSONL archive writer, reader, pruner, and exporter."""

    def __init__(self, service_dir: str) -> None:
        self.service_dir = service_dir
        self._lock = threading.Lock()
        self._last_prune_day = ""

    def record(
        self,
        text: str,
        *,
        way: str = "insert",
        app: str = "",
        engine: str = "",
        mode: str = "raw",
        raw_text: str = "",
        layout: str = DEFAULT_LAYOUT,
        retention: str = DEFAULT_RETENTION,
        save_raw: bool = True,
        ts: float | None = None,
    ) -> str | None:
        """Append one finalized dictation record to the archive JSONL file."""
        cleaned = str(text or "").strip()
        if not cleaned:
            return None
        stamp = float(time.time() if ts is None else ts)
        dt = datetime.datetime.fromtimestamp(stamp)
        norm_layout = normalize_layout(layout)
        norm_retention = normalize_retention(retention)

        entry: dict[str, Any] = {
            "ts": stamp,
            "iso": dt.strftime("%Y-%m-%dT%H:%M:%S"),
            "text": cleaned,
            "chars": len(cleaned),
            "words": len(cleaned.split()),
            "app": str(app or "")[:80],
            "way": "copy" if str(way or "") == "copy" else "insert",
            "engine": str(engine or "")[:40],
            "mode": str(mode or "raw")[:40],
        }
        raw_clean = str(raw_text or "").strip()
        if save_raw and raw_clean and raw_clean != cleaned:
            entry["raw_text"] = raw_clean

        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        path = target_path(self.service_dir, stamp, norm_layout)
        parent = os.path.dirname(path)
        today_key = datetime.date.today().isoformat()

        with self._lock:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
            if norm_retention != "forever" and self._last_prune_day != today_key:
                self._last_prune_day = today_key
                with contextlib.suppress(OSError):
                    self._prune_locked(norm_retention, now=time.time())
        return path

    def archive_files(self, layout: str = DEFAULT_LAYOUT) -> list[str]:
        """Return sorted list of existing JSONL files for the requested layout."""
        kind = str(layout or "").strip().lower()
        want_monthly = kind in ("all", "monthly") or kind not in LAYOUTS
        want_single = kind in ("all", "single")
        files: list[str] = []
        if want_monthly:
            folder = archive_root(self.service_dir, "monthly")
            if os.path.isdir(folder):
                with contextlib.suppress(OSError):
                    for name in sorted(os.listdir(folder)):
                        if name.endswith(".jsonl"):
                            full = os.path.join(folder, name)
                            if os.path.isfile(full):
                                files.append(full)
        if want_single:
            single = archive_root(self.service_dir, "single")
            if os.path.isfile(single):
                files.append(single)
        return sorted(files)

    def iter_records(
        self,
        *,
        layout: str = "all",
        since_ts: float | None = None,
        until_ts: float | None = None,
        mode: str = "",
        query: str = "",
    ) -> list[dict[str, Any]]:
        """Read and filter archive records, skipping malformed JSONL lines."""
        wanted_mode = str(mode or "").strip().casefold()
        needle = str(query or "").strip().casefold()
        since_val = float(since_ts) if since_ts is not None else None
        until_val = float(until_ts) if until_ts is not None else None

        with self._lock:
            paths = self.archive_files(layout)
            results: list[dict[str, Any]] = []
            for path in paths:
                try:
                    with open(path, "rb") as f:
                        raw = f.read()
                except OSError:
                    continue
                for raw_line in raw.splitlines():
                    rec = _parse_line(raw_line)
                    if rec is None:
                        continue
                    rec_ts = _record_ts(rec)
                    if since_val is not None and (rec_ts is None or rec_ts < since_val):
                        continue
                    if until_val is not None and (rec_ts is None or rec_ts > until_val):
                        continue
                    if wanted_mode and str(rec.get("mode") or "").strip().casefold() != wanted_mode:
                        continue
                    if needle:
                        hay_text = str(rec.get("text") or "").casefold()
                        hay_raw = str(rec.get("raw_text") or "").casefold()
                        hay_app = str(rec.get("app") or "").casefold()
                        if needle not in hay_text and needle not in hay_raw and needle not in hay_app:
                            continue
                    results.append(rec)
        results.sort(key=lambda item: _record_ts(item) or 0.0)
        return results

    def prune(self, retention: str = DEFAULT_RETENTION, *, now: float | None = None) -> int:
        """Delete archive records older than the retention window."""
        norm_retention = normalize_retention(retention)
        if RETENTION_POLICIES[norm_retention] <= 0:
            return 0
        ref_now = float(time.time() if now is None else now)
        with self._lock:
            return self._prune_locked(norm_retention, now=ref_now)

    def _prune_locked(self, norm_retention: str, *, now: float) -> int:
        days = RETENTION_POLICIES[norm_retention]
        if days <= 0:
            return 0
        cutoff = now - days * 86400.0
        removed = 0

        for path in self.archive_files("monthly"):
            name = os.path.basename(path)
            match = _MONTHLY_RE.match(name)
            if match:
                end_ts = _month_end_ts(int(match.group(1)), int(match.group(2)))
                if end_ts is not None and end_ts <= cutoff:
                    count = self._count_valid_records(path)
                    with contextlib.suppress(OSError):
                        os.remove(path)
                        removed += count
                    continue
            removed += self._prune_file_lines(path, cutoff, remove_if_empty=True)

        for path in self.archive_files("single"):
            removed += self._prune_file_lines(path, cutoff, remove_if_empty=False)

        return removed

    def _count_valid_records(self, path: str) -> int:
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            return 0
        return sum(1 for raw_line in raw.splitlines() if _parse_line(raw_line) is not None)

    def _prune_file_lines(self, path: str, cutoff: float, *, remove_if_empty: bool) -> int:
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            return 0
        kept: list[bytes] = []
        removed = 0
        for raw_line in raw.splitlines():
            if not raw_line.strip():
                continue
            rec = _parse_line(raw_line)
            if rec is None:
                # Preserve malformed lines rather than silently altering unrelated data.
                kept.append(raw_line)
                continue
            rec_ts = _record_ts(rec)
            if rec_ts is not None and rec_ts < cutoff:
                removed += 1
            else:
                kept.append(raw_line)
        if removed == 0:
            return 0
        if remove_if_empty and not kept:
            with contextlib.suppress(OSError):
                os.remove(path)
        else:
            _atomic_write_lines(path, kept)
        return removed

    def export_archive(
        self,
        out_path: str,
        *,
        fmt: str = "md",
        records: list[dict[str, Any]] | None = None,
        layout: str = "all",
        since_ts: float | None = None,
        mode: str = "",
    ) -> int:
        """Export archive records atomically to Markdown, plain text, or CSV."""
        norm_fmt = str(fmt or "md").strip().lower()
        if norm_fmt not in EXPORT_FORMATS:
            raise ValueError(f"Unsupported export format: {norm_fmt}")
        rows = (
            self.iter_records(layout=layout, since_ts=since_ts, mode=mode)
            if records is None
            else list(records)
        )
        if norm_fmt == "csv":
            content = self._render_csv(rows)
        elif norm_fmt == "txt":
            content = self._render_txt(rows)
        else:
            content = self._render_md(rows)
        _atomic_write_text(out_path, content)
        return len(rows)

    def _render_csv(self, rows: list[dict[str, Any]]) -> str:
        import io

        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(_CSV_HEADER)
        for rec in rows:
            text = str(rec.get("text") or "")
            writer.writerow([
                rec.get("ts", ""),
                _csv_cell(rec.get("iso", "")),
                _csv_cell(rec.get("app", "")),
                _csv_cell(rec.get("way", "")),
                _csv_cell(rec.get("engine", "")),
                _csv_cell(rec.get("mode", "")),
                rec.get("chars", len(text)),
                rec.get("words", len(text.split())),
                _csv_cell(text),
                _csv_cell(rec.get("raw_text", "")),
            ])
        return buf.getvalue()

    def _render_txt(self, rows: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for rec in rows:
            iso = str(rec.get("iso") or "")
            if not iso:
                rec_ts = _record_ts(rec)
                if rec_ts is not None:
                    iso = datetime.datetime.fromtimestamp(rec_ts).strftime("%Y-%m-%dT%H:%M:%S")
            text = str(rec.get("text") or "")
            lines.append(f"[{iso}] {text}" if iso else text)
        return ("\n".join(lines) + "\n") if lines else ""

    def _render_md(self, rows: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        current_day = ""
        for rec in rows:
            iso = str(rec.get("iso") or "")
            if not iso:
                rec_ts = _record_ts(rec)
                if rec_ts is not None:
                    iso = datetime.datetime.fromtimestamp(rec_ts).strftime("%Y-%m-%dT%H:%M:%S")
            day = iso[:10] if len(iso) >= 10 else "unknown"
            clock = iso[11:19] if len(iso) >= 19 else ""
            if day != current_day:
                if lines:
                    lines.append("")
                lines.append(f"## {day}")
                lines.append("")
                current_day = day
            meta = [
                str(part).strip()
                for part in (rec.get("mode"), rec.get("way"), rec.get("app"))
                if str(part or "").strip()
            ]
            prefix = f"**{clock}** " if clock else ""
            meta_str = f"({' | '.join(meta)}) " if meta else ""
            text = str(rec.get("text") or "")
            lines.append(f"- {prefix}{meta_str}{text}")
        return ("\n".join(lines) + "\n") if lines else ""
