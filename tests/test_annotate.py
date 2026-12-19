"""Tests for pointer and screenshot annotation helpers."""
from __future__ import annotations

import io
import os
import sys
import time
from pathlib import Path

import pytest

Image = pytest.importorskip("PIL.Image")

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import annotate  # noqa: E402
import config  # noqa: E402


def test_annotate_config_defaults() -> None:
    assert config.DEFAULTS["annotate_dir"] == ""
    assert config.DEFAULTS["annotate_use_opencode_vision"] is True
    assert config.DEFAULTS["annotate_max_files"] == 50


def test_normalize_box_clamps_and_rejects_tiny_drag() -> None:
    assert annotate.normalize_box(50, 80, 10, 20, max_w=40, max_h=60) == (10, 20, 40, 60)
    assert annotate.normalize_box(10, 10, 12, 12) is None


def test_draw_pointer_overlay_marks_pixels_without_mutating_source() -> None:
    src = Image.new("RGB", (200, 120), (20, 24, 32))
    out = annotate.draw_pointer_overlay(
        src,
        box=(20, 20, 100, 80),
        points=[(150, 60)],
        pointer=(120, 50),
    )
    assert out.size == src.size
    # Source untouched.
    assert src.getpixel((20, 20)) == (20, 24, 32)
    # Box border pixel is red-tinted.
    r, g, b = out.getpixel((20, 50))
    assert r > 200 and g < 90 and b < 90
    # Point marker center is modified.
    assert out.getpixel((150, 60)) != (20, 24, 32)


def test_encode_png_bytes_downscales_large_image() -> None:
    big = Image.new("RGB", (2400, 1200), (40, 80, 120))
    data = annotate.encode_png_bytes(big, max_side=800)
    assert data.startswith(b"\x89PNG")
    decoded = Image.open(io.BytesIO(data))
    assert max(decoded.size) == 800
    assert decoded.size == (800, 400)


def test_save_capture_and_prune_old_captures(tmp_path: Path) -> None:
    img = Image.new("RGB", (64, 64), (10, 20, 30))
    paths: list[str] = []
    for idx in range(4):
        p = annotate.save_capture(
            img,
            str(tmp_path),
            prefix="ui shot",
            max_files=0,
            now=1700000000.0 + idx * 10,
        )
        os.utime(p, (1700000000.0 + idx * 10, 1700000000.0 + idx * 10))
        paths.append(p)
    removed = annotate.prune_old_captures(str(tmp_path), max_files=2)
    assert removed == 2
    remaining = sorted(os.listdir(tmp_path))
    assert len(remaining) == 2
    assert os.path.basename(paths[-1]) in remaining
    assert os.path.basename(paths[-2]) in remaining


def test_build_capture_and_format_prompt(tmp_path: Path) -> None:
    src = Image.new("RGB", (300, 200), (255, 255, 255))
    capture, png_bytes = annotate.build_capture(
        src,
        str(tmp_path),
        box=(10, 20, 110, 90),
        points=[(150, 100)],
        window_title="VibeForma Settings",
        process_name="pythonw.exe",
        max_files=5,
    )
    assert os.path.isfile(capture.image_path)
    assert png_bytes.startswith(b"\x89PNG")
    assert capture.box == (10, 20, 110, 90)
    assert capture.points == ((150, 100),)

    prompt = annotate.format_annotated_prompt(
        "\u0421\u0434\u0435\u043b\u0430\u0439 \u043a\u043d\u043e\u043f\u043a\u0443 \u0448\u0438\u0440\u0435",
        capture,
        vision_summary="\u041a\u043d\u043e\u043f\u043a\u0430 \u0432 \u043b\u0435\u0432\u043e\u043c \u0432\u0435\u0440\u0445\u043d\u0435\u043c \u0443\u0433\u043b\u0443.",
    )
    assert "\u0421\u0434\u0435\u043b\u0430\u0439 \u043a\u043d\u043e\u043f\u043a\u0443 \u0448\u0438\u0440\u0435" in prompt
    assert "app=pythonw.exe" in prompt
    assert 'window="VibeForma Settings"' in prompt
    assert "region=(10,20)-(110,90) 100x70" in prompt
    assert "points=[(150,100)]" in prompt
    assert "Visual: " in prompt
    assert f"Screenshot: {capture.image_path}" in prompt
    assert time.time() >= capture.created_at
