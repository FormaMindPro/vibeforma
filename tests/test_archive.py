"""Tests for local JSONL phrase archive, config defaults, and service wiring."""
from __future__ import annotations

import csv
import datetime
import json
import os

import archive
import config
import pytest
from vibeforma.service import Service


class FakeLog:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, fmt: str, *args: object) -> None:
        self.lines.append(fmt % args if args else str(fmt))

    def debug(self, fmt: str, *args: object) -> None:
        self.lines.append(fmt % args if args else str(fmt))

    def warning(self, fmt: str, *args: object) -> None:
        self.lines.append(fmt % args if args else str(fmt))

    def exception(self, fmt: str, *args: object) -> None:
        self.lines.append(fmt % args if args else str(fmt))


def _ts(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, minute, 0).timestamp()


def test_config_archive_defaults() -> None:
    assert config.DEFAULTS["archive_enabled"] is False
    assert config.DEFAULTS["archive_layout"] == "monthly"
    assert config.DEFAULTS["archive_retention"] == "365d"
    assert config.DEFAULTS["archive_save_raw"] is True


def test_helpers_and_normalization(tmp_path) -> None:
    base = str(tmp_path)
    assert archive.normalize_layout("SINGLE") == "single"
    assert archive.normalize_layout("unknown") == "monthly"
    assert archive.normalize_retention("90D") == "90d"
    assert archive.normalize_retention("bad") == "365d"

    assert archive.archive_root(base, "monthly") == os.path.join(base, "archive")
    assert archive.archive_root(base, "single") == os.path.join(base, "archive.jsonl")

    stamp = _ts(2026, 3, 15, 9, 30)
    assert archive.target_path(base, stamp, "monthly") == os.path.join(
        base, "archive", "2026-03.jsonl"
    )
    assert archive.target_path(base, stamp, "single") == os.path.join(base, "archive.jsonl")


def test_record_monthly_and_single_append_integrity(tmp_path) -> None:
    store = archive.PhraseArchive(str(tmp_path))
    assert store.record("   ") is None
    assert store.archive_files("all") == []

    ts1 = _ts(2026, 1, 10, 8, 15)
    ts2 = _ts(2026, 2, 20, 14, 45)
    ts3 = ts2 + 1
    phrase_ru = "\u041f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440"

    p1 = store.record(phrase_ru, layout="monthly", retention="forever", ts=ts1, engine="whisper")
    p2 = store.record("Second phrase", layout="monthly", retention="forever", ts=ts2, way="copy")
    p3 = store.record("Single entry", layout="single", retention="forever", ts=ts3, mode="cleanup")

    assert p1 and p1.endswith(os.path.join("archive", "2026-01.jsonl"))
    assert p2 and p2.endswith(os.path.join("archive", "2026-02.jsonl"))
    assert p3 and p3.endswith("archive.jsonl")

    assert len(store.archive_files("monthly")) == 2
    assert len(store.archive_files("single")) == 1
    assert len(store.archive_files("all")) == 3

    recs = store.iter_records(layout="all")
    assert [r["text"] for r in recs] == [phrase_ru, "Second phrase", "Single entry"]
    assert recs[0]["chars"] == len(phrase_ru)
    assert recs[0]["words"] == 2
    assert recs[0]["engine"] == "whisper"
    assert recs[0]["way"] == "insert"
    assert recs[0]["mode"] == "raw"
    assert recs[1]["way"] == "copy"
    assert recs[2]["mode"] == "cleanup"


def test_raw_text_saved_only_when_changed_and_enabled(tmp_path) -> None:
    store = archive.PhraseArchive(str(tmp_path))
    ts = _ts(2026, 4, 1, 10, 0)

    store.record("same", raw_text="same", save_raw=True, retention="forever", ts=ts)
    store.record("empty raw", raw_text="  ", save_raw=True, retention="forever", ts=ts + 1)
    store.record("disabled", raw_text="orig", save_raw=False, retention="forever", ts=ts + 2)
    store.record("final", raw_text="orig", save_raw=True, retention="forever", ts=ts + 3)

    recs = store.iter_records()
    assert "raw_text" not in recs[0]
    assert "raw_text" not in recs[1]
    assert "raw_text" not in recs[2]
    assert recs[3]["raw_text"] == "orig"


def test_iter_records_skips_malformed_lines_and_filters(tmp_path) -> None:
    store = archive.PhraseArchive(str(tmp_path))
    path = archive.target_path(str(tmp_path), _ts(2026, 5, 1), "single")
    valid1 = json.dumps({
        "ts": _ts(2026, 5, 1, 9, 0),
        "iso": "2026-05-01T09:00:00",
        "text": "Fix the build pipeline",
        "raw_text": "uh fix build pipeline",
        "app": "Code",
        "mode": "agent_prompt",
        "way": "insert",
        "engine": "whisper",
        "chars": 22,
        "words": 4,
    })
    valid2 = json.dumps({
        "ts": _ts(2026, 5, 10, 12, 0),
        "iso": "2026-05-10T12:00:00",
        "text": "Send invoice email",
        "app": "Mail",
        "mode": "cleanup",
        "way": "copy",
        "engine": "gigaam",
        "chars": 18,
        "words": 3,
    })
    with open(path, "wb") as f:
        f.write(b"{not-json\n")
        f.write(b"\xff\xfe\xfd\n")
        f.write(b'["list-not-dict"]\n')
        f.write(valid1.encode("utf-8") + b"\n")
        f.write(valid2.encode("utf-8") + b"\n")

    assert len(store.iter_records(layout="single")) == 2
    assert len(store.iter_records(since_ts=_ts(2026, 5, 5))) == 1
    assert len(store.iter_records(until_ts=_ts(2026, 5, 5))) == 1
    assert [r["text"] for r in store.iter_records(mode="agent_prompt")] == [
        "Fix the build pipeline"
    ]
    assert [r["text"] for r in store.iter_records(query="uh fix")] == [
        "Fix the build pipeline"
    ]
    assert [r["text"] for r in store.iter_records(query="mail")] == ["Send invoice email"]


def test_prune_monthly_and_single_and_forever(tmp_path) -> None:
    store = archive.PhraseArchive(str(tmp_path))
    now = _ts(2026, 6, 15, 12, 0)
    old_month_ts = _ts(2026, 3, 10, 12, 0)
    boundary_old_ts = _ts(2026, 5, 10, 12, 0)  # 36 days ago
    boundary_new_ts = _ts(2026, 5, 25, 12, 0)  # 21 days ago
    recent_ts = _ts(2026, 6, 10, 12, 0)

    store.record("old month", layout="monthly", retention="forever", ts=old_month_ts)
    store.record("boundary old", layout="monthly", retention="forever", ts=boundary_old_ts)
    store.record("boundary new", layout="monthly", retention="forever", ts=boundary_new_ts)
    store.record("recent", layout="monthly", retention="forever", ts=recent_ts)

    store.record("single old", layout="single", retention="forever", ts=old_month_ts)
    store.record("single new", layout="single", retention="forever", ts=recent_ts)

    assert store.prune("forever", now=now) == 0
    assert len(store.iter_records(layout="all")) == 6

    removed = store.prune("30d", now=now)
    assert removed == 3

    assert not os.path.exists(archive.target_path(str(tmp_path), old_month_ts, "monthly"))
    monthly_texts = [r["text"] for r in store.iter_records(layout="monthly")]
    assert monthly_texts == ["boundary new", "recent"]
    single_texts = [r["text"] for r in store.iter_records(layout="single")]
    assert single_texts == ["single new"]


def test_export_md_txt_csv_and_invalid_format(tmp_path) -> None:
    store = archive.PhraseArchive(str(tmp_path))
    store.record(
        "=SUM(A1:A2)",
        app="Sheet",
        way="insert",
        engine="whisper",
        mode="cleanup",
        raw_text="sum a1 a2",
        retention="forever",
        ts=_ts(2026, 6, 1, 9, 5),
    )
    store.record(
        "Hello world",
        app="Editor",
        way="copy",
        engine="gigaam",
        mode="raw",
        retention="forever",
        ts=_ts(2026, 6, 2, 14, 30),
    )

    md_path = tmp_path / "out.md"
    txt_path = tmp_path / "out.txt"
    csv_path = tmp_path / "out.csv"

    assert store.export_archive(str(md_path), fmt="md") == 2
    md_text = md_path.read_text(encoding="utf-8")
    assert "## 2026-06-01" in md_text
    assert "## 2026-06-02" in md_text
    assert "**09:05:00**" in md_text
    assert "Hello world" in md_text

    assert store.export_archive(str(txt_path), fmt="txt") == 2
    txt_text = txt_path.read_text(encoding="utf-8")
    assert "[2026-06-02T14:30:00] Hello world" in txt_text

    assert store.export_archive(str(csv_path), fmt="csv") == 2
    with open(csv_path, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == [
        "ts", "iso", "app", "way", "engine", "mode", "chars", "words", "text", "raw_text"
    ]
    assert rows[1][8] == "'=SUM(A1:A2)"
    assert rows[1][9] == "sum a1 a2"
    assert rows[2][8] == "Hello world"

    with pytest.raises(ValueError, match="Unsupported export format"):
        store.export_archive(str(tmp_path / "bad.xml"), fmt="xml")


def test_service_archive_record_opt_in_and_no_text_in_logs(tmp_path) -> None:
    log = FakeLog()
    cfg = dict(config.DEFAULTS)
    svc = Service(cfg, log)
    svc.archive = archive.PhraseArchive(str(tmp_path))
    svc._target_title = "Code"

    # Off by default: nothing written.
    svc._archive_record("secret phrase off", mode="raw", raw_text="secret phrase off")
    assert svc.archive.iter_records() == []

    # Opt-in on, history_app off: phrase stored without window title.
    cfg["archive_enabled"] = True
    cfg["archive_layout"] = "single"
    cfg["archive_retention"] = "forever"
    cfg["history_app"] = False
    svc._archive_record("clean text", mode="cleanup", raw_text="raw text")

    # history_app on: app recorded.
    cfg["history_app"] = True
    svc._archive_record("agent text", way="copy", mode="agent_prompt", raw_text="spoken text")

    recs = svc.archive.iter_records(layout="single")
    assert len(recs) == 2
    assert recs[0]["text"] == "clean text"
    assert recs[0]["raw_text"] == "raw text"
    assert recs[0]["mode"] == "cleanup"
    assert recs[0]["app"] == ""
    assert recs[1]["text"] == "agent text"
    assert recs[1]["raw_text"] == "spoken text"
    assert recs[1]["mode"] == "agent_prompt"
    assert recs[1]["way"] == "copy"
    assert recs[1]["app"] == "Code"

    joined_logs = "\n".join(log.lines)
    assert "clean text" not in joined_logs
    assert "agent text" not in joined_logs
    assert "secret phrase off" not in joined_logs
