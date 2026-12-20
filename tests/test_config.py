"""config.json: defaults, merge, corrupt fallback, atomic save, version gate."""
import json
import os
import threading
import time
from pathlib import Path

import config
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", str(path))
    return path


def test_load_returns_defaults_when_file_is_missing(config_path):
    cfg = config.load()
    assert cfg["hotkey"] == "ctrl+alt+space"
    assert cfg["language"] == "en"
    assert set(config.DEFAULTS) <= set(cfg)


def test_load_merges_a_partial_file_over_defaults(config_path):
    config_path.write_text(json.dumps({"language": "ru"}), encoding="utf-8")

    cfg = config.load()

    assert cfg["language"] == "ru"
    assert cfg["model"] == config.DEFAULTS["model"]


def test_load_falls_back_to_defaults_on_broken_json(config_path):
    config_path.write_text("{not json", encoding="utf-8")

    assert config.load() == config.DEFAULTS


def test_save_roundtrip_leaves_no_temp_file(config_path):
    config.save({"language": "ru", "model": "small"})

    assert json.loads(config_path.read_text(encoding="utf-8")) == {
        "language": "ru", "model": "small"}
    assert not os.path.exists(str(config_path) + ".tmp")


def test_failed_replace_keeps_the_previous_config(config_path, monkeypatch):
    config.save({"language": "en"})

    def disk_full(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(config.os, "replace", disk_full)
    with pytest.raises(OSError):
        config.save({"language": "ru"})

    assert json.loads(config_path.read_text(encoding="utf-8")) == {"language": "en"}


def test_http_api_is_off_by_default():
    assert config.DEFAULTS["http_api"] is False


def _changelog_version():
    for line in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## ") and not line.startswith("## Unreleased"):
            return line[3:].split("\u2014")[0].strip()
    raise AssertionError("CHANGELOG.md has no released version heading")


def test_version_matches_the_changelog():
    assert _changelog_version() == config.VERSION


def test_version_is_parseable():
    import updater

    assert updater.version_tuple(config.VERSION) is not None


def test_load_keeps_a_model_folder_path(config_path, tmp_path):
    model_dir = os.path.join(str(tmp_path), "own-ct2-model")
    config_path.write_text(json.dumps({"model": model_dir}), encoding="utf-8")

    cfg = config.load()

    assert cfg["model"] == model_dir


def test_save_roundtrips_a_model_folder_path(config_path, tmp_path):
    model_dir = os.path.join(str(tmp_path), "own-ct2-model")
    config.save({"model": model_dir})

    assert config.load()["model"] == model_dir


def test_load_non_dict_null_falls_back_to_defaults(config_path):
    config_path.write_text("null", encoding="utf-8")

    assert config.load() == config.DEFAULTS


@pytest.mark.parametrize("payload", ["[]", "42", '"a string"'])
def test_load_non_dict_values_fall_back_to_defaults(config_path, payload):
    config_path.write_text(payload, encoding="utf-8")

    assert config.load() == config.DEFAULTS


def test_load_dict_still_merges_after_non_dict_guard(config_path):
    config_path.write_text(json.dumps({"language": "ru"}), encoding="utf-8")

    cfg = config.load()

    assert cfg["language"] == "ru"
    assert cfg["model"] == config.DEFAULTS["model"]


def test_concurrent_saves_publish_whole_documents(config_path, monkeypatch):
    """F27: one save at a time, and every writer its own temporary file.

    The HUD thread, the tray and the model worker all call save(). With one
    fixed name the threads shared the temporary file: a replace could move
    the other writer's half, and load() then read the config as broken and
    answered with the defaults.
    """
    names = []
    inside = []
    overlapped = []
    real_replace = os.replace

    def watched_replace(src, dst):
        names.append(src)
        if inside:
            overlapped.append(src)
        inside.append(src)
        time.sleep(0.02)   # the window the unsynchronized save lost
        inside.pop()
        return real_replace(src, dst)

    monkeypatch.setattr(config.os, "replace", watched_replace)

    snapshots = [{"language": "ru", "pad": "x" * (400 * i)}
                 for i in range(1, 5)]
    start = threading.Barrier(len(snapshots))
    raised = []

    def worker(snapshot):
        try:
            start.wait()
            config.save(snapshot)
        except Exception as e:  # noqa: BLE001 - reported to the main thread
            raised.append(e)

    threads = [threading.Thread(target=worker, args=(s,)) for s in snapshots]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert raised == []
    assert overlapped == []
    assert len(set(names)) == len(names) == len(snapshots)
    assert str(config_path) + ".tmp" not in names
    assert json.loads(config_path.read_text(encoding="utf-8")) in snapshots
    assert not list(config_path.parent.glob("config.json.*.tmp"))


def test_app_profile_preserves_and_validates_opencode_fields():
    profiles = config.normalize_app_profiles([
        {
            "name": "Editor",
            "process": "code.exe",
            "opencode_enabled": False,
            "opencode_model": "  provider/model  ",
            "opencode_mode": "AGENT_PROMPT",
            "opencode_prompt": "  Be terse  ",
            "opencode_style_file": "  C:\\style.md  ",
        },
        {
            "name": "Invalid",
            "process": "notepad.exe",
            "opencode_enabled": "yes",
            "opencode_mode": "unknown_mode",
        },
    ])
    assert profiles[0]["opencode_enabled"] is False
    assert profiles[0]["opencode_model"] == "provider/model"
    assert profiles[0]["opencode_mode"] == "agent_prompt"
    assert profiles[0]["opencode_prompt"] == "Be terse"
    assert profiles[0]["opencode_style_file"] == "C:\\style.md"
    assert "opencode_enabled" not in profiles[1]
    assert "opencode_mode" not in profiles[1]


def test_unparsable_config_is_copied_before_defaults_replace_it(config_path):
    """A syntax error must not silently erase the user's settings (F-15)."""
    config_path.write_text('{"http_token": "secret", ', encoding="utf-8")

    assert config.load() == config.DEFAULTS

    backup = Path(str(config_path) + ".corrupt")
    assert backup.read_text(encoding="utf-8") == '{"http_token": "secret", '


def test_load_repairs_wrongly_typed_numbers_and_flags(config_path):
    """A damaged value falls back per key, so the window can still open (F-39)."""
    config_path.write_text(json.dumps({
        "silence_ms": "abc", "max_record_s": "90", "hook_timeout_s": None,
        "auto_stop": "false", "beep_on": 3, "language": "ru"}),
        encoding="utf-8")

    cfg = config.load()

    assert cfg["silence_ms"] == config.DEFAULTS["silence_ms"]
    assert cfg["max_record_s"] == 90
    assert cfg["hook_timeout_s"] == config.DEFAULTS["hook_timeout_s"]
    assert cfg["auto_stop"] is False
    assert cfg["beep_on"] == config.DEFAULTS["beep_on"]
    assert cfg["language"] == "ru"


def test_failed_save_removes_its_temp_file(config_path):
    """A value json cannot write leaves no .tmp behind (F-16)."""
    with pytest.raises(TypeError):
        config.save({"bad": object()})

    leftovers = [p.name for p in config_path.parent.iterdir()
                 if p.name.endswith(".tmp")]
    assert leftovers == []
    assert not config_path.exists()
