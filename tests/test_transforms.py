"""Custom text transforms: bounded subprocess filter, config, and locales."""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from pathlib import Path

import config
import hook
import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "app" / "locales"
SAMPLE_IN = "\u0441\u0435\u043a\u0440\u0435\u0442 sample-input"
SAMPLE_OUT = "TRANSFORMED-PRIVATE-OUTPUT"

TRANSFORM_KEYS = (
    "settings.g_transform",
    "settings.transform_command",
    "settings.transform_timeout",
    "settings.note_transform",
    "profiles.transform_command",
    "profiles.transform_timeout",
)


class FakeLog:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, fmt: str, *args: object) -> None:
        self.lines.append(fmt % args if args else fmt)

    def warning(self, fmt: str, *args: object) -> None:
        self.lines.append(fmt % args if args else fmt)

    def debug(self, fmt: str, *args: object) -> None:
        self.lines.append(fmt % args if args else fmt)


def _command(*parts: object) -> str:
    return " ".join(f'"{part}"' for part in parts)


def _helper(tmp_path: Path, body: str, name: str = "tf.py") -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="ascii")
    return path


# -- timeout clamping & resolve -------------------------------------------
def test_clamp_transform_timeout_handles_edges() -> None:
    assert hook.clamp_transform_timeout(0) == 1.0
    assert hook.clamp_transform_timeout(-5) == 1.0
    assert hook.clamp_transform_timeout(1) == 1.0
    assert hook.clamp_transform_timeout(7.5) == 7.5
    assert hook.clamp_transform_timeout(30) == 30.0
    assert hook.clamp_transform_timeout(999) == 30.0
    assert hook.clamp_transform_timeout("junk") == 5.0
    assert hook.clamp_transform_timeout(None) == 5.0
    assert hook.clamp_transform_timeout(True) == 5.0
    assert hook.clamp_transform_timeout(False) == 5.0
    assert hook.clamp_transform_timeout(math.nan) == 5.0
    assert hook.clamp_transform_timeout(math.inf) == 5.0
    assert hook.clamp_transform_timeout(-math.inf) == 5.0


def test_resolve_transform_global_and_profile_overrides() -> None:
    cfg = {"transform_command": "global.exe --flag", "transform_timeout_s": 9}
    assert hook.resolve_transform(cfg, None) == ("global.exe --flag", 9.0)
    assert hook.resolve_transform(cfg, {}) == ("global.exe --flag", 9.0)
    assert hook.resolve_transform(
        cfg,
        {"transform_command": "  profile.exe  "},
    ) == ("profile.exe", 9.0)
    assert hook.resolve_transform(
        cfg,
        {"transform_timeout_s": 2},
    ) == ("global.exe --flag", 2.0)
    assert hook.resolve_transform(
        cfg,
        {"transform_command": "profile.exe", "transform_timeout_s": 45},
    ) == ("profile.exe", 30.0)
    assert hook.resolve_transform(
        cfg,
        {
            "transform_command": "   ",
            "transform_timeout_s": True,
        },
    ) == ("global.exe --flag", 9.0)
    assert hook.resolve_transform(
        cfg,
        {"transform_timeout_s": "not-a-number"},
    ) == ("global.exe --flag", 9.0)
    assert hook.resolve_transform({}, None) == ("", 5.0)


# -- run_transform behavior -----------------------------------------------
def test_transform_replaces_text_and_strips_single_added_newline(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys\n"
        "data = sys.stdin.buffer.read().decode('utf-8')\n"
        "print(data.upper())\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 10, log)

    assert out == SAMPLE_IN.upper()
    joined = "\n".join(log.lines)
    assert "exit code: 0" in joined
    assert SAMPLE_IN not in joined
    assert SAMPLE_IN.upper() not in joined


def test_transform_preserves_intentional_trailing_newline(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys\n"
        "data = sys.stdin.buffer.read()\n"
        "sys.stdout.buffer.write(data.upper())\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), "hello\n", 10, log)

    assert out == "HELLO\n"


def test_transform_strips_only_one_trailing_newline(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys\n"
        "sys.stdout.buffer.write(b'line1\\n\\n')\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), "hello", 10, log)

    assert out == "line1\n"


def test_transform_passes_context_env_vars(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import json, os, sys\n"
        "payload = {\n"
        "    'process': os.environ.get('VF_PROCESS'),\n"
        "    'window': os.environ.get('VF_WINDOW'),\n"
        "    'lang': os.environ.get('VF_LANG'),\n"
        "    'engine': os.environ.get('VF_ENGINE'),\n"
        "}\n"
        "sys.stdout.buffer.write(json.dumps(payload).encode('utf-8'))\n",
    )
    log = FakeLog()

    out = hook.run_transform(
        _command(sys.executable, helper),
        "hello",
        10,
        log,
        process="Code.exe",
        window="notes.md - VS Code",
        lang="ru",
        engine="whisper",
    )

    assert json.loads(out) == {
        "process": "Code.exe",
        "window": "notes.md - VS Code",
        "lang": "ru",
        "engine": "whisper",
    }


def test_transform_empty_command_or_text_spawns_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: calls.append((a, kw)))
    log = FakeLog()

    assert hook.run_transform("", SAMPLE_IN, 5, log) == SAMPLE_IN
    assert hook.run_transform("   ", SAMPLE_IN, 5, log) == SAMPLE_IN
    assert hook.run_transform("some-tool", "", 5, log) == ""
    assert calls == []
    assert log.lines == []


def test_transform_nonzero_exit_falls_back_without_leaking(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys\n"
        f"sys.stdout.write('{SAMPLE_OUT}')\n"
        "sys.exit(4)\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 10, log)

    assert out == SAMPLE_IN
    joined = "\n".join(log.lines)
    assert "exit code: 4" in joined
    assert SAMPLE_IN not in joined
    assert SAMPLE_OUT not in joined


def test_transform_timeout_kills_and_falls_back(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys, time\n"
        f"sys.stdout.write('{SAMPLE_OUT}')\n"
        "sys.stdout.flush()\n"
        "time.sleep(10)\n",
    )
    log = FakeLog()
    started = time.monotonic()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 1, log)

    assert out == SAMPLE_IN
    assert time.monotonic() - started < 8
    joined = "\n".join(log.lines)
    assert "timed out" in joined
    assert SAMPLE_IN not in joined
    assert SAMPLE_OUT not in joined


def test_transform_timeout_after_stdout_close_falls_back(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import os, sys, time\n"
        f"sys.stdout.write('{SAMPLE_OUT}')\n"
        "sys.stdout.flush()\n"
        "os.close(1)\n"
        "time.sleep(10)\n",
    )
    log = FakeLog()
    started = time.monotonic()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 1, log)

    assert out == SAMPLE_IN
    assert time.monotonic() - started < 8
    assert "timed out" in "\n".join(log.lines)


def test_transform_oversized_output_falls_back(tmp_path: Path) -> None:
    limit = hook.TRANSFORM_MAX_OUTPUT_BYTES
    helper = _helper(
        tmp_path,
        "import sys\n"
        f"sys.stdout.buffer.write(b'A' * ({limit} + 1024))\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 10, log)

    assert out == SAMPLE_IN
    joined = "\n".join(log.lines)
    assert "exceeded" in joined
    assert SAMPLE_IN not in joined


def test_transform_exact_limit_output_succeeds(tmp_path: Path) -> None:
    limit = hook.TRANSFORM_MAX_OUTPUT_BYTES
    helper = _helper(
        tmp_path,
        "import sys\n"
        f"sys.stdout.buffer.write(b'B' * {limit})\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 10, log)

    assert len(out) == limit
    assert out == "B" * limit


def test_transform_invalid_utf8_falls_back(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys\n"
        "sys.stdout.buffer.write(b'\\xff\\xfe\\x80')\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 10, log)

    assert out == SAMPLE_IN
    joined = "\n".join(log.lines)
    assert "UTF-8" in joined
    assert SAMPLE_IN not in joined


def test_transform_empty_or_whitespace_output_falls_back(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys\n"
        "sys.stdout.buffer.write(b'   \\r\\n')\n",
    )
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), SAMPLE_IN, 10, log)

    assert out == SAMPLE_IN
    joined = "\n".join(log.lines)
    assert "empty output" in joined
    assert SAMPLE_IN not in joined


def test_transform_unbalanced_quote_and_missing_exe_fall_back() -> None:
    log = FakeLog()

    assert hook.run_transform('"unterminated', SAMPLE_IN, 5, log) == SAMPLE_IN
    assert hook.run_transform("definitely-nonexistent-binary-vf-999", SAMPLE_IN, 5, log) == SAMPLE_IN
    joined = "\n".join(log.lines)
    assert "could not start" in joined
    assert SAMPLE_IN not in joined


def test_transform_metacharacters_are_not_executed(tmp_path: Path) -> None:
    helper = _helper(
        tmp_path,
        "import sys\n"
        "sys.stdout.buffer.write(sys.stdin.buffer.read())\n",
    )
    text = "hello & echo HACKED > hacked.txt | more"
    log = FakeLog()

    out = hook.run_transform(_command(sys.executable, helper), text, 10, log)

    assert out == text
    assert not (tmp_path / "hacked.txt").exists()


# -- config & app_profiles ------------------------------------------------
def test_config_defaults_and_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert config.DEFAULTS["transform_command"] == ""
    assert config.DEFAULTS["transform_timeout_s"] == 5

    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", str(cfg_path))
    config.save(
        {
            "transform_command": "my-filter --json",
            "transform_timeout_s": 12,
            "app_profiles": [
                {
                    "name": "Editor",
                    "process": "code.exe",
                    "transform_command": "  code-filter  ",
                    "transform_timeout_s": 8,
                }
            ],
        }
    )
    loaded = config.load()
    assert loaded["transform_command"] == "my-filter --json"
    assert loaded["transform_timeout_s"] == 12
    assert config.normalize_app_profiles(loaded["app_profiles"]) == [
        {
            "name": "Editor",
            "process": "code.exe",
            "window": "",
            "dictionary": [],
            "snippets": [],
            "transform_command": "code-filter",
            "transform_timeout_s": 8,
        }
    ]


def test_app_profile_validates_and_clamps_transform_fields() -> None:
    profiles = config.normalize_app_profiles(
        [
            {
                "name": "Low",
                "process": "a.exe",
                "transform_command": "x" * 700,
                "transform_timeout_s": 0,
            },
            {
                "name": "High",
                "process": "b.exe",
                "transform_timeout_s": 99.9,
            },
            {
                "name": "Invalid",
                "process": "c.exe",
                "transform_command": "   ",
                "transform_timeout_s": True,
            },
            {
                "name": "NaN",
                "process": "d.exe",
                "transform_timeout_s": math.nan,
            },
            {
                "name": "Str",
                "process": "e.exe",
                "transform_timeout_s": "7",
            },
        ]
    )
    assert len(profiles[0]["transform_command"]) == config.MAX_PROFILE_TRANSFORM_COMMAND
    assert profiles[0]["transform_timeout_s"] == 1
    assert profiles[1]["transform_timeout_s"] == 30
    assert "transform_command" not in profiles[2]
    assert "transform_timeout_s" not in profiles[2]
    assert "transform_timeout_s" not in profiles[3]
    assert "transform_timeout_s" not in profiles[4]


# -- locales --------------------------------------------------------------
def test_transform_locale_keys_exist_and_match() -> None:
    en = json.loads((LOCALES / "en.json").read_text(encoding="utf-8"))
    ru = json.loads((LOCALES / "ru.json").read_text(encoding="utf-8"))
    assert set(en) == set(ru)
    for key in TRANSFORM_KEYS:
        assert key in en and str(en[key]).strip()
        assert key in ru and str(ru[key]).strip()


# -- settings_window profile editor round-trip ----------------------------
def test_profile_editor_roundtrips_transform_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "win32":
        pytest.skip("settings_window uses Windows APIs")
    tk = pytest.importorskip("tkinter")
    import i18n
    import settings_window

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display for a live Tk widget test")
    root.withdraw()
    try:
        monkeypatch.setattr(settings_window.dictlearn, "suggestions", lambda: [])

        class _Host(settings_window.SettingsWindow):
            def __init__(self) -> None:
                cfg = {"locale": "en", "dictionary": [], "snippets": [], "app_profiles": []}
                self.win = root
                self.cfg = cfg
                self.tr = lambda key, **kw: i18n.t(cfg, key, **kw)
                self._px = lambda value: int(round(value))
                self.rows = {}
                self._search_index = []
                self._frame_key = {}
                frame = tk.Frame(root)
                self._frame_key[frame] = "dictionary"
                frame.pack()
                self._build_dictionary_tab(frame)

        host = _Host()
        host.v_profile_name.set("Editor")
        host.v_profile_process.set("code.exe")
        host.v_profile_transform_cmd.set("  my-cmd --flag  ")
        host.v_profile_transform_timeout.set("12")
        host._add_profile()

        assert host.app_profiles[0]["transform_command"] == "my-cmd --flag"
        assert host.app_profiles[0]["transform_timeout_s"] == 12
        assert host.v_profile_transform_cmd.get() == "my-cmd --flag"
        assert host.v_profile_transform_timeout.get() == "12"

        host.v_profile_transform_cmd.set("")
        host.v_profile_transform_timeout.set("")
        host._apply_profile()
        assert "transform_command" not in host.app_profiles[0]
        assert "transform_timeout_s" not in host.app_profiles[0]
    finally:
        root.destroy()


def test_service_apply_transform_profile_override_and_env(monkeypatch):
    import insert as insert_mod
    from vibeforma.service import Service

    svc = Service.__new__(Service)
    svc.cfg = {
        "transform_command": "global-cmd",
        "transform_timeout_s": 5,
        "language": "ru",
        "engine": "gigaam",
    }
    svc.log = FakeLog()
    svc._target_hwnd = 12345
    svc._target_title = "Fallback Title"

    monkeypatch.setattr(
        insert_mod,
        "window_identity",
        lambda hwnd: ("code.exe", "main.py - VS Code") if hwnd == 12345 else ("", ""),
    )

    captured = {}

    def _fake_run(command, text, timeout_s, log, *, process="", window="", lang="", engine=""):
        captured["command"] = command
        captured["timeout_s"] = timeout_s
        captured["process"] = process
        captured["window"] = window
        captured["lang"] = lang
        captured["engine"] = engine
        return text.upper()

    monkeypatch.setattr(hook, "run_transform", _fake_run)

    out = svc._apply_transform(
        "hello world",
        {"transform_command": "profile-cmd", "transform_timeout_s": 9},
    )
    assert out == "HELLO WORLD"
    assert captured == {
        "command": "profile-cmd",
        "timeout_s": 9.0,
        "process": "code.exe",
        "window": "main.py - VS Code",
        "lang": "ru",
        "engine": "gigaam",
    }


def test_service_apply_transform_noop_when_unconfigured(monkeypatch):
    from vibeforma.service import Service

    svc = Service.__new__(Service)
    svc.cfg = {"transform_command": "", "transform_timeout_s": 5}
    svc.log = FakeLog()

    def _fail(*_args, **_kwargs):
        raise AssertionError("run_transform must not be called")

    monkeypatch.setattr(hook, "run_transform", _fail)
    assert svc._apply_transform("keep me", None) == "keep me"

