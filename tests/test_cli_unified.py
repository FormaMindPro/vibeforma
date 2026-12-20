"""Tests for the unified VibeForma CLI launcher, dictation, and meetings commands."""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import meetings_cli
import pytest
from vibeforma import STATE_IDLE, STATE_LOADING, STATE_PAUSED, STATE_PROCESSING, STATE_RECORDING
from vibeforma import app as app_mod
from vibeforma.pipe import PipeUnavailable
from vibeforma.service import Service

SOFT_ROOT = Path(__file__).resolve().parents[1]
CMD_PATH = SOFT_ROOT / "app" / "vibeforma.cmd"


class FakeLog:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, fmt: str, *args: Any) -> None:
        self.lines.append(fmt % args if args else fmt)

    def warning(self, fmt: str, *args: Any) -> None:
        self.lines.append(fmt % args if args else fmt)

    def debug(self, fmt: str, *args: Any) -> None:
        self.lines.append(fmt % args if args else fmt)

    def exception(self, fmt: str, *args: Any) -> None:
        self.lines.append(fmt % args if args else fmt)


class FakeMeetingSession:
    def __init__(self, state: str) -> None:
        self.state = state


def _make_service() -> Service:
    return Service({"locale": "en", "dictionary": []}, FakeLog())


# -- launcher script ---------------------------------------------------
def test_vibeforma_cmd_uses_console_python_only() -> None:
    assert CMD_PATH.is_file()
    text = CMD_PATH.read_text(encoding="ascii")
    assert "main.py" in text
    assert "python.exe" in text
    assert "pythonw.exe" not in text.lower()
    assert ".venv\\Scripts\\python.exe" in text
    assert "..\\.venv\\Scripts\\python.exe" in text
    assert "PYTHONIOENCODING=utf-8" in text
    assert "chcp 65001" in text
    assert "%errorlevel%" in text
    assert '"%~1"==""' in text
    assert "--help" in text


# -- help and flag parsing ---------------------------------------------
def test_parse_flags_supports_start_stop_and_meetings() -> None:
    assert app_mod.parse_flags(["--start"]) == "--start"
    assert app_mod.parse_flags(["--stop"]) == "--stop"
    assert app_mod.parse_flags(["meetings", "list"]) == "meetings"
    assert app_mod.parse_flags(["meetings", "start", "--title", "--status"]) == "meetings"


def test_cli_help_documents_unified_commands() -> None:
    text = app_mod.cli_help()
    for needle in ("vibeforma.cmd", "--start", "--stop", "meetings", "pause", "resume", "status"):
        assert needle in text
    mhelp = app_mod.meetings_help()
    for sub in ("list", "show", "chapters", "search", "export",
                "start", "pause", "resume", "stop", "status"):
        assert sub in mhelp


def test_meetings_help_and_empty_args_exit_zero() -> None:
    for args in ([], ["--help"], ["-h"], ["start", "--help"]):
        out, err = io.StringIO(), io.StringIO()
        code = app_mod.run_meetings(args, out=out, err=err)
        assert code == 0
        assert "VibeForma meetings CLI" in out.getvalue()
        assert err.getvalue() == ""


# -- --start / --stop CLI ----------------------------------------------
@pytest.mark.parametrize(
    ("flag", "pipe_cmd"),
    [("--start", "start"), ("--stop", "stop")],
)
def test_start_and_stop_cli_send_pipe_commands(flag: str, pipe_cmd: str) -> None:
    seen: list[dict[str, Any]] = []

    def client(payload: dict[str, Any]) -> dict[str, Any]:
        seen.append(payload)
        return {"event": "done", "ok": True, "state": "recording", "changed": True}

    out, err = io.StringIO(), io.StringIO()
    code = app_mod.run_cli(flag, argv=[flag], out=out, err=err, client=client)
    assert code == 0
    assert seen == [{"command": pipe_cmd}]
    assert err.getvalue() == ""

    out_j, err_j = io.StringIO(), io.StringIO()
    code_j = app_mod.run_cli(flag, argv=[flag, "--json"], out=out_j, err=err_j, client=client)
    assert code_j == 0
    assert json.loads(out_j.getvalue())["ok"] is True


def test_start_stop_cli_errors_and_bad_args() -> None:
    out, err = io.StringIO(), io.StringIO()
    assert app_mod.run_cli("--start", argv=["--start", "--bogus"], out=out, err=err) == 2

    def unavailable(_payload: dict[str, Any]) -> dict[str, Any]:
        raise PipeUnavailable("down")

    out, err = io.StringIO(), io.StringIO()
    assert app_mod.run_cli("--start", argv=["--start"], out=out, err=err, client=unavailable) == 1
    assert "not running" in err.getvalue()

    def loading(_payload: dict[str, Any]) -> dict[str, Any]:
        return {"event": "error", "ok": False, "loading": True, "error": "the model is loading"}

    out, err = io.StringIO(), io.StringIO()
    assert app_mod.run_cli("--start", argv=["--start"], out=out, err=err, client=loading) == 1
    assert "loading" in err.getvalue()


# -- Service pipe handlers: start / stop -------------------------------
def test_service_pipe_start_idempotent_and_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _make_service()
    sent: list[dict[str, Any]] = []
    calls: list[str] = []

    def fake_start() -> None:
        calls.append("start")
        svc._set_state(STATE_RECORDING)

    monkeypatch.setattr(svc, "start_recording", fake_start)

    # loading -> error
    svc._set_state(STATE_LOADING)
    res_load = svc._pipe_request({"command": "start"}, sent.append)
    assert res_load["ok"] is False
    assert res_load["loading"] is True
    assert calls == []

    # busy states -> error
    for busy in (STATE_PROCESSING, STATE_PAUSED):
        svc._set_state(busy)
        res_busy = svc._pipe_request({"command": "start"}, sent.append)
        assert res_busy["ok"] is False
        assert res_busy["event"] == "error"
    assert calls == []

    # active unpaused meeting -> error
    svc._set_state(STATE_IDLE)
    svc._meeting_session = FakeMeetingSession("recording")  # type: ignore[attr-defined]
    res_mtg = svc._pipe_request({"command": "start"}, sent.append)
    assert res_mtg["ok"] is False
    assert "meeting" in res_mtg["error"]
    assert calls == []

    # paused meeting -> allowed
    svc._meeting_session = FakeMeetingSession("paused")  # type: ignore[attr-defined]
    res_ok = svc._pipe_request({"command": "start"}, sent.append)
    assert res_ok == {"event": "done", "ok": True, "state": STATE_RECORDING, "changed": True}
    assert calls == ["start"]

    # already recording -> idempotent no-op
    res_again = svc._pipe_request({"command": "start"}, sent.append)
    assert res_again == {"event": "done", "ok": True, "state": STATE_RECORDING, "changed": False}
    assert calls == ["start"]


def test_service_pipe_start_failure_reports_error(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _make_service()
    svc._set_state(STATE_IDLE)
    monkeypatch.setattr(svc, "start_recording", lambda: None)
    res = svc._pipe_request({"command": "start"}, lambda _e: None)
    assert res["ok"] is False
    assert res["event"] == "error"


def test_service_pipe_stop_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _make_service()
    calls: list[str] = []

    def fake_stop(reason: str) -> None:
        calls.append(reason)
        svc._set_state(STATE_PROCESSING)

    monkeypatch.setattr(svc, "stop_recording", fake_stop)

    # idle -> no-op
    svc._set_state(STATE_IDLE)
    res_idle = svc._pipe_request({"command": "stop"}, lambda _e: None)
    assert res_idle == {"event": "done", "ok": True, "state": STATE_IDLE, "changed": False}
    assert calls == []

    # recording -> stops once
    svc._set_state(STATE_RECORDING)
    res_stop = svc._pipe_request({"command": "stop"}, lambda _e: None)
    assert res_stop == {"event": "done", "ok": True, "state": STATE_PROCESSING, "changed": True}
    assert calls == ["cli"]


# -- meetings CLI delegation -------------------------------------------
@pytest.mark.parametrize(
    "args",
    [
        ["list", "--json"],
        ["show", "m1"],
        ["chapters", "m1", "--json"],
        ["search", "budget"],
        ["export", "m1", "--format", "srt"],
        ["--dir", "some_dir", "list"],
    ],
)
def test_meetings_read_subcommands_delegate_to_meetings_cli(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    captured: list[list[str]] = []

    def fake_main(argv: Any = None) -> int:
        captured.append(list(argv))
        print("delegated")
        return 3

    monkeypatch.setattr(meetings_cli, "main", fake_main)
    out, err = io.StringIO(), io.StringIO()
    code = app_mod.run_cli("meetings", argv=["meetings", *args], out=out, err=err)
    assert code == 3
    assert captured == [args]
    assert "delegated" in out.getvalue()


# -- meetings live control CLI -----------------------------------------
@pytest.mark.parametrize(
    ("argv", "expected_payload"),
    [
        (["start"], {"command": "meeting_start", "title": ""}),
        (["start", "--title", "Weekly Sync", "--json"],
         {"command": "meeting_start", "title": "Weekly Sync"}),
        (["pause"], {"command": "meeting_pause"}),
        (["resume"], {"command": "meeting_resume"}),
        (["stop"], {"command": "meeting_stop"}),
        (["status", "--json"], {"command": "meeting_status"}),
    ],
)
def test_meetings_control_cli_payloads_and_output(
    argv: list[str], expected_payload: dict[str, Any]
) -> None:
    seen: list[dict[str, Any]] = []

    def client(payload: dict[str, Any]) -> dict[str, Any]:
        seen.append(payload)
        return {
            "event": "done",
            "ok": True,
            "meeting_id": "mtg-1",
            "active": True,
            "paused": argv[0] == "pause",
        }

    out, err = io.StringIO(), io.StringIO()
    code = app_mod.run_meetings(argv, out=out, err=err, client=client)
    assert code == 0
    assert seen == [expected_payload]
    assert err.getvalue() == ""
    if "--json" in argv:
        data = json.loads(out.getvalue())
        assert data["ok"] is True
        assert data["meeting_id"] == "mtg-1"
    else:
        assert "mtg-1" in out.getvalue()


def test_meetings_control_bad_args_and_errors() -> None:
    for bad in (
        ["unknown"],
        ["start", "--title"],
        ["pause", "--title", "Nope"],
        ["status", "--bad-flag"],
        ["stop", "extra"],
    ):
        out, err = io.StringIO(), io.StringIO()
        assert app_mod.run_meetings(bad, out=out, err=err) == 2

    def unavailable(_payload: dict[str, Any]) -> dict[str, Any]:
        raise PipeUnavailable("down")

    out, err = io.StringIO(), io.StringIO()
    assert app_mod.run_meetings(["status"], out=out, err=err, client=unavailable) == 1
    assert "not running" in err.getvalue()

    def failed(_payload: dict[str, Any]) -> dict[str, Any]:
        return {"event": "error", "ok": False, "error": "No active meeting."}

    out, err = io.StringIO(), io.StringIO()
    assert app_mod.run_meetings(["pause"], out=out, err=err, client=failed) == 1
    assert "No active meeting." in err.getvalue()


# -- Service pipe handlers: meetings -----------------------------------
def test_service_pipe_meeting_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _make_service()
    titles: list[str] = []

    def fake_start(title: str = "") -> dict[str, Any]:
        titles.append(title)
        return {"ok": True, "meeting_id": "m1"}

    monkeypatch.setattr(svc, "start_meeting", fake_start)
    monkeypatch.setattr(svc, "pause_meeting", lambda: {"ok": False, "error": "No active meeting."})
    monkeypatch.setattr(svc, "resume_meeting", lambda: {"ok": True, "meeting_id": "m1"})
    monkeypatch.setattr(svc, "stop_meeting", lambda: {"ok": True, "meeting_id": "m1"})
    monkeypatch.setattr(
        svc,
        "meeting_status",
        lambda: {"active": False, "paused": False, "elapsed_s": 0.0},
    )

    r_start = svc._pipe_request({"command": "meeting_start", "title": "  Sync  "}, lambda _e: None)
    assert r_start == {"ok": True, "meeting_id": "m1", "event": "done"}
    assert titles == ["Sync"]

    r_pause = svc._pipe_request({"command": "meeting_pause"}, lambda _e: None)
    assert r_pause == {"ok": False, "error": "No active meeting.", "event": "error", "code": 1}

    r_resume = svc._pipe_request({"command": "meeting_resume"}, lambda _e: None)
    assert r_resume == {"ok": True, "meeting_id": "m1", "event": "done"}

    r_stop = svc._pipe_request({"command": "meeting_stop"}, lambda _e: None)
    assert r_stop == {"ok": True, "meeting_id": "m1", "event": "done"}

    r_status = svc._pipe_request({"command": "meeting_status"}, lambda _e: None)
    assert r_status == {
        "event": "done",
        "ok": True,
        "active": False,
        "paused": False,
        "elapsed_s": 0.0,
    }
