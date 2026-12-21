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
    assert config.DEFAULTS["annotate_output"] == "clipboard"
    assert config.DEFAULTS["annotate_dir"] == ""
    assert config.DEFAULTS["annotate_use_opencode_vision"] is False
    assert config.DEFAULTS["annotate_max_files"] == 50
    assert config.DEFAULTS["annotate_max_age_days"] == 7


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


def test_draw_strokes_arrows_and_age_pruning(tmp_path: Path) -> None:
    src = Image.new("RGB", (240, 160), (20, 24, 32))
    anns = [
        {"kind": "stroke", "points": [(10, 10), (80, 10), (80, 50)], "color": "#ffcc00", "width": 4},
        {"kind": "arrow", "start": (100, 100), "end": (180, 60), "color": "#34c759", "width": 4},
        {"kind": "box", "rect": (150, 20, 220, 70), "color": "#007aff"},
        {"kind": "point", "pt": (40, 120), "color": "#ff3b30"},
    ]
    capture, png_bytes = annotate.build_capture(
        src,
        str(tmp_path),
        annotations=anns,
        window_title="Editor",
        max_files=10,
        max_age_days=7,
    )
    assert png_bytes.startswith(b"\x89PNG")
    assert capture.stroke_count == 1
    assert capture.arrow_count == 1
    assert capture.box == (150, 20, 220, 70)
    assert capture.points == ((40, 120),)
    prompt = annotate.format_annotated_prompt("Fix alignment", capture)
    assert "strokes=1" in prompt
    assert "arrows=1" in prompt

    # Age-based pruning removes files older than max_age_days.
    now = 1700000000.0
    old_p = annotate.save_capture(src, str(tmp_path / "age"), max_files=0, max_age_days=0, now=now - 10 * 86400)
    fresh_p = annotate.save_capture(src, str(tmp_path / "age"), max_files=0, max_age_days=0, now=now - 2 * 86400)
    os.utime(old_p, (now - 10 * 86400, now - 10 * 86400))
    os.utime(fresh_p, (now - 2 * 86400, now - 2 * 86400))
    removed = annotate.prune_old_captures(str(tmp_path / "age"), max_files=50, max_age_days=7, now=now)
    assert removed == 1
    assert not os.path.exists(old_p)
    assert os.path.exists(fresh_p)


def test_in_memory_clipboard_capture_writes_no_file_and_encodes_dib(tmp_path: Path) -> None:
    src = Image.new("RGB", (180, 120), (30, 40, 50))
    capture, png_bytes, annotated = annotate.build_capture_in_memory(
        src,
        annotations=[{"kind": "arrow", "start": (10, 10), "end": (90, 60), "color": "#ff3b30"}],
        window_title="OpenCode",
        process_name="OpenCode.exe",
    )
    assert capture.image_path == ""
    assert list(tmp_path.iterdir()) == []
    assert png_bytes.startswith(b"\x89PNG")
    assert annotated.size == (180, 120)
    prompt = annotate.format_annotated_prompt("Fix this button", capture)
    assert "Fix this button" in prompt
    assert "Screenshot:" not in prompt
    assert "arrows=1" in prompt

    dib = annotate.image_to_dib(annotated)
    assert len(dib) > 40
    # BITMAPINFOHEADER starts with header size 40 (little-endian uint32).
    assert int.from_bytes(dib[:4], "little") == 40
    mons = annotate.list_monitors()
    assert len(mons) >= 1
    assert mons[0][2] > mons[0][0] and mons[0][3] > mons[0][1]


def test_stroke_widths_constant_and_custom_widths_in_overlay() -> None:
    assert annotate.STROKE_WIDTHS == (2, 4, 7)

    src = Image.new("RGB", (240, 120), (20, 24, 32))
    thin = annotate.draw_pointer_overlay(
        src,
        annotations=[
            {"kind": "stroke", "points": [(20, 60), (200, 60)], "color": "#ff3b30", "width": 2},
            {"kind": "box", "rect": (20, 10, 100, 40), "color": "#007aff", "width": 2},
            {"kind": "arrow", "start": (120, 90), "end": (220, 90), "color": "#34c759", "width": 2},
        ],
    )
    thick = annotate.draw_pointer_overlay(
        src,
        annotations=[
            {"kind": "stroke", "points": [(20, 60), (200, 60)], "color": "#ff3b30", "width": 7},
            {"kind": "box", "rect": (20, 10, 100, 40), "color": "#007aff", "width": 7},
            {"kind": "arrow", "start": (120, 90), "end": (220, 90), "color": "#34c759", "width": 7},
        ],
    )

    def _changed_pixels(img: Image.Image) -> int:
        raw = img.convert("RGB").tobytes()
        bg = bytes((20, 24, 32))
        return sum(1 for i in range(0, len(raw), 3) if raw[i : i + 3] != bg)

    assert _changed_pixels(thick) > _changed_pixels(thin) > 0

    mid = annotate.draw_pointer_overlay(
        src,
        annotations=[
            {"kind": "stroke", "points": [(20, 60), (200, 60)], "color": "#ff3b30", "width": 4},
        ],
    )
    assert _changed_pixels(mid) > 0


def test_annotate_source_is_ascii_only_without_cyrillic_escapes() -> None:
    import re

    src_path = Path(APP_DIR) / "annotate.py"
    text = src_path.read_text(encoding="utf-8")
    assert all(ord(ch) < 128 for ch in text)
    assert re.search(r"\\u04[0-9a-fA-F]{2}", text) is None


def test_run_interactive_overlay_signature_and_tr_helper() -> None:
    import inspect

    sig = inspect.signature(annotate.run_interactive_overlay)
    params = sig.parameters
    assert list(params.keys()) == ["image", "parent", "tr", "default_width", "default_color"]
    assert params["image"].default is None
    assert params["parent"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["parent"].default is None
    assert params["tr"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["tr"].default is None
    assert params["default_width"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["default_width"].default == annotate.DEFAULT_STROKE_WIDTH
    assert params["default_color"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["default_color"].default is None

    t_default = annotate._make_tr(None)
    assert "Clear" in t_default("annotate.clear")
    assert "Screen 1" in t_default("annotate.pick_hint", idx=1, w=1920, h=1080)

    t_echo = annotate._make_tr(lambda key: key)
    assert t_echo("annotate.clear") == "Clear"

    t_custom = annotate._make_tr(lambda key: "Custom" if key == "annotate.clear" else key)
    assert t_custom("annotate.clear") == "Custom"
    assert "Copy" in t_custom("annotate.done")
    assert "With mic" in t_custom("annotate.done_mic")
    assert "Ctrl+Enter" in t_custom("annotate.hint_bar")


def test_begin_annotated_capture_copy_only_and_with_mic(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import sys
    import types
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    from vibeforma.service import Service

    svc = Service.__new__(Service)
    svc.cfg = {"annotate_output": "clipboard", "confirm_focus_change": True}
    svc.log = types.SimpleNamespace(
        info=lambda *a, **k: None,
        exception=lambda *a, **k: None,
        warning=lambda *a, **k: None,
    )
    svc.tray = None
    svc._pending_annotate = None
    svc._panel_mode = False
    svc._target_hwnd = None
    svc._target_title = ""
    started = []
    svc.start_recording = lambda: started.append(True)  # type: ignore[method-assign]

    calls: list[tuple[str, object]] = []
    fake_insert = types.SimpleNamespace(
        get_foreground_hwnd=lambda: 123,
        paste_clipboard_image=lambda img, target_hwnd=None, log=None: calls.append(
            ("paste_image", target_hwnd)
        ),
        copy_image=lambda img, log=None: calls.append(("copy_image", img)),
        insert_text=lambda text, **kw: calls.append(("insert_text", text)),
        copy_text=lambda text: calls.append(("copy_text", text)),
    )
    monkeypatch.setitem(sys.modules, "insert", fake_insert)

    img = Image.new("RGB", (60, 40), color=(20, 40, 60))

    # Copy only while target window is focused -> immediate image paste, no recording.
    svc.begin_annotated_capture(
        {"image": img, "with_mic": False}, target_hwnd=123, window_title="Editor"
    )
    assert started == []
    assert svc._pending_annotate is None
    assert calls == [("paste_image", 123)]

    # Copy only while focus moved away -> stays in clipboard, no paste/recording.
    calls.clear()
    svc.begin_annotated_capture(
        {"image": img, "with_mic": False}, target_hwnd=999, window_title="Other"
    )
    assert started == []
    assert svc._pending_annotate is None
    assert len(calls) == 1 and calls[0][0] == "copy_image"

    # With mic -> saves pending capture and starts recording.
    calls.clear()
    svc.begin_annotated_capture(
        {"image": img, "with_mic": True}, target_hwnd=123, window_title="Editor"
    )
    assert started == [True]
    assert svc._pending_annotate is not None
    assert calls == []

    # File mode copy only -> formats path/context and pastes text without recording.
    calls.clear()
    started.clear()
    svc._pending_annotate = None
    svc.cfg = {"annotate_output": "file", "annotate_dir": str(tmp_path / "vf_ann_test")}
    svc.begin_annotated_capture(
        {"image": img, "with_mic": False}, target_hwnd=123, window_title="Editor"
    )
    assert started == []
    assert svc._pending_annotate is None
    assert len(calls) == 1 and calls[0][0] == "insert_text"
    assert "Screenshot:" in str(calls[0][1])


def test_find_window_at_z_order_boundaries_and_miss() -> None:
    windows = [
        (100, 100, 300, 250, "Top Window"),
        (50, 50, 400, 400, "Bottom Window"),
        (500, 100, 700, 300, "Right Window"),
    ]
    # Overlapping point returns topmost window in Z-order.
    assert annotate.find_window_at(windows, 150, 150) == windows[0]
    # Inclusive left/top boundary matches top window.
    assert annotate.find_window_at(windows, 100, 100) == windows[0]
    # Exclusive right/bottom boundary falls through to bottom window.
    assert annotate.find_window_at(windows, 300, 150) == windows[1]
    assert annotate.find_window_at(windows, 150, 250) == windows[1]
    # Miss outside all windows returns None.
    assert annotate.find_window_at(windows, 450, 200) is None
    assert annotate.find_window_at([], 10, 10) is None


def test_clip_box_to_monitor_cases() -> None:
    mon = (0, 0, 1920, 1080, True)
    # Full containment.
    assert annotate.clip_box_to_monitor((100, 200, 600, 500), mon) == (100, 200, 600, 500)
    # Partial overlap across top-left and right edge.
    assert annotate.clip_box_to_monitor((-100, -50, 400, 300), mon) == (0, 0, 400, 300)
    assert annotate.clip_box_to_monitor((1800, 900, 2200, 1200), mon) == (1800, 900, 1920, 1080)
    # Disjoint monitor returns None.
    assert annotate.clip_box_to_monitor((2000, 0, 2500, 600), mon) is None
    # Tiny sliver (< 8 px width or height) returns None.
    assert annotate.clip_box_to_monitor((1913, 100, 2200, 400), mon) is None
    assert annotate.clip_box_to_monitor((100, 1073, 400, 1200), mon) is None
    # Exact 8x8 intersection is valid.
    assert annotate.clip_box_to_monitor((1912, 1072, 2200, 1200), mon) == (1912, 1072, 1920, 1080)


def test_list_visible_windows_shape_and_non_windows_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wins = annotate.list_visible_windows()
    assert isinstance(wins, list)
    for item in wins:
        assert isinstance(item, tuple)
        assert len(item) == 5
        left, top, right, bottom, title = item
        assert all(isinstance(v, int) for v in (left, top, right, bottom))
        assert right - left >= 40
        assert bottom - top >= 40
        assert isinstance(title, str)

    monkeypatch.setattr(annotate.sys, "platform", "linux")
    assert annotate.list_visible_windows() == []



def test_prune_never_touches_foreign_pngs(tmp_path: Path) -> None:
    """A user-chosen folder keeps its own images; only app captures go (F-22)."""
    img = Image.new("RGB", (16, 16), (1, 2, 3))
    own = [annotate.save_capture(img, str(tmp_path), max_files=0,
                                 now=1700000000.0 + i * 10) for i in range(3)]
    for i, p in enumerate(own):
        os.utime(p, (1700000000.0 + i * 10, 1700000000.0 + i * 10))
    foreign = tmp_path / "holiday.png"
    img.save(foreign)
    os.utime(foreign, (1500000000.0, 1500000000.0))
    removed = annotate.prune_old_captures(
        str(tmp_path), max_files=1, max_age_days=1, now=1800000000.0)
    assert removed == 3
    assert foreign.exists()
