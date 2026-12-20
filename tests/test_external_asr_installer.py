"""Tests for the --external-asr-url installer option."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import install_env
import install_steps


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)


def test_models_from_args_external_only_skips_whisper() -> None:
    parser = argparse.ArgumentParser()
    install_env.add_model_flags(parser)
    args = parser.parse_args(["--external-asr-url", "http://127.0.0.1:3900"])
    choice = install_env.models_from_args(args)
    assert choice is not None
    assert choice["models"] == []
    assert choice["external_asr_url"] == "http://127.0.0.1:3900"


def test_models_from_args_external_with_gigaam() -> None:
    parser = argparse.ArgumentParser()
    install_env.add_model_flags(parser)
    args = parser.parse_args(
        ["--models", "v4_rnnt", "--external-asr-url", "http://127.0.0.1:3900"]
    )
    choice = install_env.models_from_args(args)
    assert choice is not None
    assert choice["models"] == ["v4_rnnt"]
    assert choice["external_asr_url"] == "http://127.0.0.1:3900"


def test_write_config_sets_external_asr_url(tmp_path: Path) -> None:
    log = _Log()
    install_steps.write_config(
        str(tmp_path), "", "cuda", "float16", "ru", log,
        external_asr_url="http://127.0.0.1:3900",
    )
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert cfg["external_asr_url"] == "http://127.0.0.1:3900"
    assert cfg["model"] == ""
    assert cfg["installer_configured"] is True
    assert "engine" not in cfg

    # Existing config updates external_asr_url without wiping model.
    cfg["model"] = "large-v3-turbo"
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    install_steps.write_config(
        str(tmp_path), "large-v3-turbo", "cuda", "float16", "ru", log,
        external_asr_url="http://127.0.0.1:3999",
    )
    updated = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert updated["external_asr_url"] == "http://127.0.0.1:3999"
    assert updated["model"] == "large-v3-turbo"
    assert updated["installer_configured"] is True

    # Upgrade with blank external_asr_url preserves the user's configured URL.
    install_steps.write_config(
        str(tmp_path), "large-v3-turbo", "cuda", "float16", "ru", log,
        external_asr_url="",
    )
    preserved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert preserved["external_asr_url"] == "http://127.0.0.1:3999"
