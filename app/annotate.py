"""Pointer and screenshot annotation helpers for voice dictation.

Captures the screen (or a selected region), renders freehand strokes, arrows,
highlight boxes, and numbered pointer markers onto a PNG, saves it locally with
bounded count and age retention, and builds a paste-ready prompt for coding
agents such as OpenCode.

Pure image/file/prompt helpers have no Tk dependency so they run cleanly in
headless tests and CLI flows. ``run_interactive_overlay`` opens a fullscreen
editor only when an interactive capture is requested.
"""
from __future__ import annotations

import contextlib
import io
import math
import os
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageGrab

DEFAULT_HIGHLIGHT_COLOR = (255, 59, 48)  # #ff3b30
DEFAULT_BOX_WIDTH = 4
DEFAULT_STROKE_WIDTH = 4
DEFAULT_ARROW_WIDTH = 4
DEFAULT_POINT_RADIUS = 11
DEFAULT_MAX_SIDE = 1600
DEFAULT_MAX_FILES = 50
DEFAULT_MAX_AGE_DAYS = 7.0
_SAFE_PREFIX_RE = re.compile(r"[^A-Za-z0-9_-]+")

TOOLBAR_COLORS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("#ff3b30", (255, 59, 48)),
    ("#ffcc00", (255, 204, 0)),
    ("#34c759", (52, 199, 89)),
    ("#007aff", (0, 122, 255)),
)


@dataclass(frozen=True)
class AnnotatedCapture:
    """Metadata describing one saved screenshot with pointer annotations."""

    image_path: str
    width: int
    height: int
    window_title: str = ""
    process_name: str = ""
    box: tuple[int, int, int, int] | None = None
    points: tuple[tuple[int, int], ...] = ()
    stroke_count: int = 0
    arrow_count: int = 0
    created_at: float = 0.0


def normalize_box(
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    *,
    max_w: int | None = None,
    max_h: int | None = None,
) -> tuple[int, int, int, int] | None:
    """Normalize drag coordinates into ``(left, top, right, bottom)`` or None."""
    left, right = (x0, x1) if x0 <= x1 else (x1, x0)
    top, bottom = (y0, y1) if y0 <= y1 else (y1, y0)
    if max_w is not None:
        left = max(0, min(left, max_w))
        right = max(0, min(right, max_w))
    if max_h is not None:
        top = max(0, min(top, max_h))
        bottom = max(0, min(bottom, max_h))
    if right - left < 4 or bottom - top < 4:
        return None
    return (int(left), int(top), int(right), int(bottom))


def list_monitors() -> list[tuple[int, int, int, int, bool]]:
    """Return physical monitor rects ``(left, top, right, bottom, is_primary)``."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32

            class _RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            class _MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", _RECT),
                    ("rcWork", _RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            monitors: list[tuple[int, int, int, int, bool]] = []

            cb_proto = ctypes.WINFUNCTYPE(
                ctypes.c_int,
                wintypes.HMONITOR,
                wintypes.HDC,
                ctypes.POINTER(_RECT),
                wintypes.LPARAM,
            )

            user32.GetMonitorInfoW.argtypes = [
                wintypes.HMONITOR,
                ctypes.POINTER(_MONITORINFO),
            ]
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            user32.EnumDisplayMonitors.argtypes = [
                wintypes.HDC,
                ctypes.POINTER(_RECT),
                cb_proto,
                wintypes.LPARAM,
            ]
            user32.EnumDisplayMonitors.restype = wintypes.BOOL

            def _cb(hmon: Any, _hdc: Any, _lprect: Any, _lparam: Any) -> int:
                info = _MONITORINFO()
                info.cbSize = ctypes.sizeof(_MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                    r = info.rcMonitor
                    monitors.append(
                        (int(r.left), int(r.top), int(r.right), int(r.bottom), bool(info.dwFlags & 1))
                    )
                return 1

            user32.EnumDisplayMonitors(None, None, cb_proto(_cb), 0)
            if monitors:
                monitors.sort(key=lambda m: (m[0], m[1]))
                return monitors
        except Exception:  # noqa: BLE001, S110 - fall back to primary screen
            pass
    try:
        shot = ImageGrab.grab()
        return [(0, 0, int(shot.width), int(shot.height), True)]
    except Exception:  # noqa: BLE001 - safe fallback
        return [(0, 0, 1920, 1080, True)]


def image_to_dib(image: Image.Image) -> bytes:
    """Convert a Pillow image to Windows ``CF_DIB`` bytes (BMP without 14-byte header)."""
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="BMP")
    raw = buf.getvalue()
    if len(raw) <= 14:
        raise ValueError("Encoded BMP is too short")
    return raw[14:]


def capture_screen(bbox: tuple[int, int, int, int] | None = None) -> Image.Image:
    """Grab the desktop (or ``bbox``) as an RGB Pillow image."""
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    return img.convert("RGB")


def _draw_arrow(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color: tuple[int, int, int, int],
    width: int,
) -> None:
    dx = x1 - x0
    dy = y1 - y0
    length = math.hypot(dx, dy)
    if length < 6:
        return
    draw.line([(x0, y0), (x1, y1)], fill=color, width=max(2, width))
    head_len = max(14.0, min(28.0, length * 0.25))
    head_w = head_len * 0.55
    angle = math.atan2(dy, dx)
    ux, uy = math.cos(angle), math.sin(angle)
    px, py = -uy, ux
    tip = (x1, y1)
    left = (int(x1 - head_len * ux + head_w * px), int(y1 - head_len * uy + head_w * py))
    right = (int(x1 - head_len * ux - head_w * px), int(y1 - head_len * uy - head_w * py))
    draw.polygon([tip, left, right], fill=color)


def _clamp_pt(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    return (max(0, min(int(x), width - 1)), max(0, min(int(y), height - 1)))


def _hex_to_rgb(value: Any, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    if isinstance(value, tuple) and len(value) == 3:
        return (int(value[0]), int(value[1]), int(value[2]))
    if isinstance(value, str):
        text = value.strip().lstrip("#")
        if len(text) == 6:
            try:
                return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
            except ValueError:
                return fallback
    return fallback


def draw_pointer_overlay(
    image: Image.Image,
    *,
    box: tuple[int, int, int, int] | None = None,
    boxes: Sequence[tuple[int, int, int, int]] = (),
    points: Sequence[tuple[int, int]] = (),
    strokes: Sequence[Sequence[tuple[int, int]]] = (),
    arrows: Sequence[tuple[tuple[int, int], tuple[int, int]]] = (),
    annotations: Sequence[dict[str, Any]] = (),
    pointer: tuple[int, int] | None = None,
    color: tuple[int, int, int] = DEFAULT_HIGHLIGHT_COLOR,
    box_width: int = DEFAULT_BOX_WIDTH,
    stroke_width: int = DEFAULT_STROKE_WIDTH,
    point_radius: int = DEFAULT_POINT_RADIUS,
) -> Image.Image:
    """Return a copy of ``image`` with boxes, strokes, arrows, and markers."""
    out = image.convert("RGBA")
    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    def _paint_box(rect: tuple[int, int, int, int], rgb: tuple[int, int, int]) -> None:
        norm = normalize_box(
            rect[0], rect[1], rect[2], rect[3], max_w=out.width, max_h=out.height
        )
        if norm is not None:
            left, top, right, bottom = norm
            draw.rectangle(
                [left, top, right, bottom],
                fill=(rgb[0], rgb[1], rgb[2], 28),
                outline=(rgb[0], rgb[1], rgb[2], 255),
                width=max(2, int(box_width)),
            )

    def _paint_stroke(
        pts: Sequence[tuple[int, int]], rgb: tuple[int, int, int], w: int
    ) -> None:
        clamped = [_clamp_pt(x, y, out.width, out.height) for x, y in pts]
        if len(clamped) == 1:
            px, py = clamped[0]
            r = max(2, w // 2)
            draw.ellipse([px - r, py - r, px + r, py + r], fill=(*rgb, 240))
        elif len(clamped) >= 2:
            draw.line(clamped, fill=(*rgb, 240), width=max(2, w), joint="curve")

    def _paint_point(
        pt: tuple[int, int], idx: int, rgb: tuple[int, int, int]
    ) -> None:
        px, py = _clamp_pt(pt[0], pt[1], out.width, out.height)
        r = max(6, int(point_radius))
        draw.ellipse(
            [px - r, py - r, px + r, py + r],
            fill=(*rgb, 235),
            outline=(255, 255, 255, 255),
            width=2,
        )
        draw.text((px - 3, py - 6), str(idx), fill=(255, 255, 255, 255))

    if box is not None:
        _paint_box(box, color)
    for rect in boxes:
        _paint_box(rect, color)
    for stroke in strokes:
        _paint_stroke(stroke, color, stroke_width)
    for start, end in arrows:
        p0 = _clamp_pt(start[0], start[1], out.width, out.height)
        p1 = _clamp_pt(end[0], end[1], out.width, out.height)
        _draw_arrow(draw, p0[0], p0[1], p1[0], p1[1], (*color, 245), DEFAULT_ARROW_WIDTH)

    point_num = 1
    for pt in points:
        _paint_point(pt, point_num, color)
        point_num += 1

    for item in annotations:
        kind = str(item.get("kind") or "")
        rgb = _hex_to_rgb(item.get("color"), color)
        if kind == "box" and "rect" in item:
            _paint_box(item["rect"], rgb)
        elif kind == "stroke" and "points" in item:
            _paint_stroke(item["points"], rgb, int(item.get("width") or stroke_width))
        elif kind == "arrow" and "start" in item and "end" in item:
            p0 = _clamp_pt(item["start"][0], item["start"][1], out.width, out.height)
            p1 = _clamp_pt(item["end"][0], item["end"][1], out.width, out.height)
            _draw_arrow(
                draw, p0[0], p0[1], p1[0], p1[1], (*rgb, 245),
                int(item.get("width") or DEFAULT_ARROW_WIDTH),
            )
        elif kind == "point" and "pt" in item:
            _paint_point(item["pt"], point_num, rgb)
            point_num += 1

    if pointer is not None:
        px, py = _clamp_pt(pointer[0], pointer[1], out.width, out.height)
        arm = max(10, int(point_radius) + 6)
        draw.line([(px - arm, py), (px + arm, py)], fill=(*color, 230), width=2)
        draw.line([(px, py - arm), (px, py + arm)], fill=(*color, 230), width=2)
        draw.ellipse(
            [px - 4, py - 4, px + 4, py + 4],
            fill=(*color, 255),
            outline=(255, 255, 255, 255),
            width=2,
        )

    composited = Image.alpha_composite(out, overlay)
    return composited.convert("RGB")


def encode_png_bytes(image: Image.Image, *, max_side: int = DEFAULT_MAX_SIDE) -> bytes:
    """Encode ``image`` as PNG bytes, downscaling when larger than ``max_side``."""
    work = image.convert("RGB")
    limit = max(64, int(max_side))
    if max(work.width, work.height) > limit:
        work = work.copy()
        work.thumbnail((limit, limit), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    work.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def prune_old_captures(
    out_dir: str,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_age_days: float = 0.0,
    now: float | None = None,
) -> int:
    """Remove expired PNGs (older than ``max_age_days``) and cap count at ``max_files``."""
    if not out_dir or not os.path.isdir(out_dir):
        return 0
    ref_time = time.time() if now is None else float(now)
    cutoff = ref_time - float(max_age_days) * 86400.0 if max_age_days and max_age_days > 0 else 0.0
    entries: list[tuple[float, str]] = []
    try:
        for name in os.listdir(out_dir):
            if not name.lower().endswith(".png"):
                continue
            full = os.path.join(out_dir, name)
            if not os.path.isfile(full):
                continue
            try:
                mtime = os.path.getmtime(full)
            except OSError:
                continue
            entries.append((mtime, full))
    except OSError:
        return 0

    removed = 0
    kept: list[tuple[float, str]] = []
    for mtime, path in entries:
        if cutoff > 0.0 and mtime < cutoff:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                continue
        else:
            kept.append((mtime, path))

    if max_files >= 0:
        kept.sort(key=lambda item: item[0], reverse=True)
        for _mtime, path in kept[int(max_files):]:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                continue
    return removed


def save_capture(
    image: Image.Image,
    out_dir: str,
    *,
    prefix: str = "shot",
    max_files: int = DEFAULT_MAX_FILES,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
    now: float | None = None,
) -> str:
    """Save ``image`` as a timestamped PNG in ``out_dir`` and return its path."""
    os.makedirs(out_dir, exist_ok=True)
    stamp_val = time.time() if now is None else float(now)
    safe_prefix = _SAFE_PREFIX_RE.sub("-", prefix).strip("-") or "shot"
    ms = int(stamp_val * 1000)
    filename = (
        f"{safe_prefix}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(stamp_val))}"
        f"-{ms % 1000:03d}.png"
    )
    target = os.path.abspath(os.path.join(out_dir, filename))
    image.convert("RGB").save(target, format="PNG")
    if max_files > 0 or max_age_days > 0:
        prune_old_captures(
            out_dir,
            max_files=max_files if max_files > 0 else -1,
            max_age_days=max_age_days,
            now=stamp_val,
        )
    return target


def default_shots_dir(base_dir: str) -> str:
    """Default local directory for annotated captures."""
    return os.path.join(base_dir, "shots")


def format_annotated_prompt(
    dictation_text: str,
    capture: AnnotatedCapture,
    *,
    vision_summary: str = "",
) -> str:
    """Format dictated text, window/pointer context, vision summary, and PNG path."""
    lines: list[str] = []
    text = dictation_text.strip()
    if text:
        lines.append(text)

    context_parts: list[str] = []
    if capture.process_name.strip():
        context_parts.append(f"app={capture.process_name.strip()}")
    if capture.window_title.strip():
        context_parts.append(f'window="{capture.window_title.strip()}"')
    if capture.box is not None:
        left, top, right, bottom = capture.box
        context_parts.append(
            f"region=({left},{top})-({right},{bottom}) {right - left}x{bottom - top}"
        )
    if capture.points:
        pts = ", ".join(f"({x},{y})" for x, y in capture.points)
        context_parts.append(f"points=[{pts}]")
    if capture.stroke_count:
        context_parts.append(f"strokes={capture.stroke_count}")
    if capture.arrow_count:
        context_parts.append(f"arrows={capture.arrow_count}")

    if context_parts:
        lines.append("Context: " + "; ".join(context_parts))
    summary = vision_summary.strip()
    if summary:
        lines.append("Visual: " + summary)
    if capture.image_path.strip():
        lines.append(f"Screenshot: {capture.image_path.strip()}")
    return "\n".join(lines)


def build_capture(
    image: Image.Image,
    out_dir: str,
    *,
    box: tuple[int, int, int, int] | None = None,
    boxes: Sequence[tuple[int, int, int, int]] = (),
    points: Sequence[tuple[int, int]] = (),
    strokes: Sequence[Sequence[tuple[int, int]]] = (),
    arrows: Sequence[tuple[tuple[int, int], tuple[int, int]]] = (),
    annotations: Sequence[dict[str, Any]] = (),
    pointer: tuple[int, int] | None = None,
    window_title: str = "",
    process_name: str = "",
    max_files: int = DEFAULT_MAX_FILES,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
) -> tuple[AnnotatedCapture, bytes]:
    """Render annotations, save PNG, and return ``(capture, vision_png_bytes)``."""
    annotated = draw_pointer_overlay(
        image,
        box=box,
        boxes=boxes,
        points=points,
        strokes=strokes,
        arrows=arrows,
        annotations=annotations,
        pointer=pointer,
    )
    now = time.time()
    path = save_capture(
        annotated,
        out_dir,
        max_files=max_files,
        max_age_days=max_age_days,
        now=now,
    )

    all_points: list[tuple[int, int]] = [(int(x), int(y)) for x, y in points]
    first_box = box
    stroke_count = len(strokes)
    arrow_count = len(arrows)
    for item in annotations:
        kind = str(item.get("kind") or "")
        if kind == "box" and first_box is None and "rect" in item:
            first_box = item["rect"]
        elif kind == "point" and "pt" in item:
            px, py = item["pt"]
            all_points.append((int(px), int(py)))
        elif kind == "stroke":
            stroke_count += 1
        elif kind == "arrow":
            arrow_count += 1

    norm_box = (
        normalize_box(
            first_box[0], first_box[1], first_box[2], first_box[3],
            max_w=annotated.width, max_h=annotated.height,
        )
        if first_box is not None
        else None
    )
    capture = AnnotatedCapture(
        image_path=path,
        width=annotated.width,
        height=annotated.height,
        window_title=window_title,
        process_name=process_name,
        box=norm_box,
        points=tuple(all_points),
        stroke_count=stroke_count,
        arrow_count=arrow_count,
        created_at=now,
    )
    return capture, encode_png_bytes(annotated)


def build_capture_in_memory(
    image: Image.Image,
    *,
    box: tuple[int, int, int, int] | None = None,
    boxes: Sequence[tuple[int, int, int, int]] = (),
    points: Sequence[tuple[int, int]] = (),
    strokes: Sequence[Sequence[tuple[int, int]]] = (),
    arrows: Sequence[tuple[tuple[int, int], tuple[int, int]]] = (),
    annotations: Sequence[dict[str, Any]] = (),
    pointer: tuple[int, int] | None = None,
    window_title: str = "",
    process_name: str = "",
) -> tuple[AnnotatedCapture, bytes, Image.Image]:
    """Render annotations strictly in memory (zero files written to disk)."""
    annotated = draw_pointer_overlay(
        image,
        box=box,
        boxes=boxes,
        points=points,
        strokes=strokes,
        arrows=arrows,
        annotations=annotations,
        pointer=pointer,
    )
    now = time.time()
    all_points: list[tuple[int, int]] = [(int(x), int(y)) for x, y in points]
    first_box = box
    stroke_count = len(strokes)
    arrow_count = len(arrows)
    for item in annotations:
        kind = str(item.get("kind") or "")
        if kind == "box" and first_box is None and "rect" in item:
            first_box = item["rect"]
        elif kind == "point" and "pt" in item:
            px, py = item["pt"]
            all_points.append((int(px), int(py)))
        elif kind == "stroke":
            stroke_count += 1
        elif kind == "arrow":
            arrow_count += 1
    norm_box = (
        normalize_box(
            first_box[0], first_box[1], first_box[2], first_box[3],
            max_w=annotated.width, max_h=annotated.height,
        )
        if first_box is not None
        else None
    )
    capture = AnnotatedCapture(
        image_path="",
        width=annotated.width,
        height=annotated.height,
        window_title=window_title,
        process_name=process_name,
        box=norm_box,
        points=tuple(all_points),
        stroke_count=stroke_count,
        arrow_count=arrow_count,
        created_at=now,
    )
    return capture, encode_png_bytes(annotated), annotated


def _pick_region_across_monitors(
    parent: Any,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int, bool]] | None:
    """Step 1: show a translucent selector over every monitor.

    Drag to crop a region on any monitor, or click once to capture that full
    monitor. Press Esc or right-click to cancel.
    """
    import tkinter as tk

    monitors = list_monitors()
    picked: dict[str, Any] = {"bbox": None, "monitor": None}
    windows: list[Any] = []
    done_flag = tk.BooleanVar(master=parent, value=False)

    def _close_all() -> None:
        for w in list(windows):
            with contextlib.suppress(tk.TclError):
                w.destroy()
        windows.clear()
        done_flag.set(True)

    for idx, mon in enumerate(monitors, start=1):
        left, top, right, bottom, _is_primary = mon
        mw = max(1, right - left)
        mh = max(1, bottom - top)
        win = tk.Toplevel(parent)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.30)
        win.configure(bg="#0B0E14", cursor="crosshair")
        win.geometry(f"{mw}x{mh}+{left}+{top}")
        windows.append(win)

        cv = tk.Canvas(win, width=mw, height=mh, bg="#0B0E14", highlightthickness=0)
        cv.pack(fill="both", expand=True)
        hint = (
            f"\u042d\u043a\u0440\u0430\u043d {idx} \u00b7 {mw}\u00d7{mh}  \u2014  "
            "\u0432\u044b\u0434\u0435\u043b\u0438 \u043e\u0431\u043b\u0430\u0441\u0442\u044c "
            "\u0438\u043b\u0438 \u043a\u043b\u0438\u043a\u043d\u0438 \u0434\u043b\u044f "
            "\u0432\u0441\u0435\u0433\u043e \u044d\u043a\u0440\u0430\u043d\u0430  "
            "(Esc \u2014 \u043e\u0442\u043c\u0435\u043d\u0430)"
        )
        cv.create_rectangle(14, 14, min(mw - 14, 620), 46, fill="#161A22", outline="#3A404D")
        cv.create_text(26, 30, text=hint, fill="#FFFFFF", anchor="w", font=("Segoe UI", 10, "bold"))

        drag_state: dict[str, Any] = {"start": None, "rect_id": None}

        def _make_handlers(
            c_ref: Any = cv,
            m_ref: tuple[int, int, int, int, bool] = mon,
            ds: dict[str, Any] = drag_state,
            mw_v: int = mw,
            mh_v: int = mh,
            left_v: int = left,
            top_v: int = top,
            right_v: int = right,
            bottom_v: int = bottom,
        ) -> tuple[Any, Any, Any]:
            def _down(event: Any) -> None:
                ds["start"] = (int(event.x), int(event.y))
                if ds["rect_id"] is not None:
                    c_ref.delete(ds["rect_id"])
                    ds["rect_id"] = None

            def _drag(event: Any) -> None:
                if ds["start"] is None:
                    return
                sx, sy = ds["start"]
                if ds["rect_id"] is not None:
                    c_ref.delete(ds["rect_id"])
                ds["rect_id"] = c_ref.create_rectangle(
                    sx, sy, int(event.x), int(event.y),
                    outline="#4DA3FF", width=3, fill="#2E86DE", stipple="gray25",
                )

            def _up(event: Any) -> None:
                if ds["start"] is None:
                    return
                sx, sy = ds["start"]
                ds["start"] = None
                ex, ey = int(event.x), int(event.y)
                norm = normalize_box(sx, sy, ex, ey, max_w=mw_v, max_h=mh_v)
                if norm is not None and (norm[2] - norm[0] >= 12 and norm[3] - norm[1] >= 12):
                    picked["bbox"] = (
                        left_v + norm[0],
                        top_v + norm[1],
                        left_v + norm[2],
                        top_v + norm[3],
                    )
                else:
                    picked["bbox"] = (left_v, top_v, right_v, bottom_v)
                picked["monitor"] = m_ref
                _close_all()

            return _down, _drag, _up

        on_d, on_m, on_u = _make_handlers()
        cv.bind("<ButtonPress-1>", on_d)
        cv.bind("<B1-Motion>", on_m)
        cv.bind("<ButtonRelease-1>", on_u)
        cv.bind("<Button-3>", lambda _e: _close_all())
        win.bind("<Escape>", lambda _e: _close_all())

    if windows:
        with contextlib.suppress(tk.TclError):
            windows[0].focus_force()
    parent.wait_variable(done_flag)
    if picked["bbox"] is None or picked["monitor"] is None:
        return None
    return (picked["bbox"], picked["monitor"])


def run_interactive_overlay(
    image: Image.Image | None = None,
    *,
    parent: Any = None,
) -> dict[str, Any] | None:
    """Two-step capture: pick a monitor or region, then annotate the cropped shot.

    Pass ``parent`` (a Tk root) to keep all windows on the caller's GUI thread
    and avoid cross-interpreter ``pyimage`` errors.
    """
    import tkinter as tk

    from PIL import ImageTk

    owns_root = parent is None
    tk_parent: Any = tk.Tk() if owns_root else parent
    if owns_root:
        tk_parent.withdraw()

    picked_monitor: tuple[int, int, int, int, bool] | None = None
    region_bbox: tuple[int, int, int, int] | None = None
    try:
        if image is None:
            sel = _pick_region_across_monitors(tk_parent)
            if sel is None:
                return None
            region_bbox, picked_monitor = sel
            tk_parent.update()
            time.sleep(0.14)
            shot = capture_screen(bbox=region_bbox)
        else:
            shot = image.convert("RGB")
            mons = list_monitors()
            picked_monitor = next((m for m in mons if m[4]), mons[0])

        result: dict[str, Any] = {"cancelled": True, "annotations": []}

        if picked_monitor is None:
            mons = list_monitors()
            picked_monitor = next((m for m in mons if m[4]), mons[0])
        ml, mt, mr, mb, _prim = picked_monitor
        mon_w = max(100, mr - ml)
        mon_h = max(100, mb - mt)

        max_disp_w = max(420, int(mon_w * 0.90))
        max_disp_h = max(240, int(mon_h * 0.84))
        fit_scale = min(1.0, max_disp_w / float(shot.width), max_disp_h / float(shot.height))
        disp_w = max(1, int(round(shot.width * fit_scale)))
        disp_h = max(1, int(round(shot.height * fit_scale)))
        scale_x = shot.width / float(disp_w)
        scale_y = shot.height / float(disp_h)

        display_img = (
            shot
            if (disp_w == shot.width and disp_h == shot.height)
            else shot.resize((disp_w, disp_h), Image.Resampling.LANCZOS)
        )

        root: Any = tk.Toplevel(tk_parent)
        root.title("VibeForma Annotate")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg="#181C24", highlightbackground="#3A404D", highlightthickness=1)

        bar = tk.Frame(root, bg="#1B1F27", padx=8, pady=6)
        bar.pack(side="top", fill="x")

        photo = ImageTk.PhotoImage(display_img, master=root)
        canvas = tk.Canvas(
            root, width=disp_w, height=disp_h, bg="#111318",
            highlightthickness=0, cursor="crosshair",
        )
        canvas.pack(side="top")
        canvas.create_image(0, 0, anchor="nw", image=photo)
        canvas._photo = photo  # type: ignore[attr-defined]

        state: dict[str, Any] = {
            "tool": "pen",
            "color": TOOLBAR_COLORS[0][0],
            "start": None,
            "stroke_pts": [],
            "stroke_img_pts": [],
            "active_ids": [],
            "history": [],
        }

        def _to_img(cx: float, cy: float) -> tuple[int, int]:
            return (
                max(0, min(int(round(cx * scale_x)), shot.width - 1)),
                max(0, min(int(round(cy * scale_y)), shot.height - 1)),
            )

        def _point_count() -> int:
            return sum(1 for ann, _ids in state["history"] if ann.get("kind") == "point")

        tool_buttons: dict[str, tk.Button] = {}
        color_buttons: dict[str, tk.Button] = {}

        def _select_tool(name: str) -> None:
            if state["start"] is not None:
                state["start"] = None
                for cid in state["active_ids"]:
                    canvas.delete(cid)
                state["active_ids"] = []
                state["stroke_pts"] = []
                state["stroke_img_pts"] = []
            state["tool"] = name
            for key, btn in tool_buttons.items():
                btn.configure(
                    bg="#2D6CDF" if key == name else "#272C36",
                    fg="#FFFFFF",
                )

        def _select_color(hex_color: str) -> None:
            state["color"] = hex_color
            for key, btn in color_buttons.items():
                btn.configure(
                    highlightthickness=2 if key == hex_color else 1,
                    highlightbackground="#FFFFFF" if key == hex_color else "#444B58",
                )

        def _undo(_event: Any = None) -> None:
            if not state["history"]:
                return
            _ann, ids = state["history"].pop()
            for cid in ids:
                canvas.delete(cid)

        def _clear() -> None:
            while state["history"]:
                _undo()

        def _confirm(_event: Any = None) -> None:
            result["annotations"] = [ann for ann, _ids in state["history"]]
            result["cancelled"] = False
            root.destroy()

        def _cancel(_event: Any = None) -> None:
            result["cancelled"] = True
            root.destroy()

        tool_defs = (
            ("pen", "\u270e \u041a\u0438\u0441\u0442\u044c"),
            ("box", "\u25ad \u0420\u0430\u043c\u043a\u0430"),
            ("arrow", "\u2197 \u0421\u0442\u0440\u0435\u043b\u043a\u0430"),
            ("point", "\u2460 \u0422\u043e\u0447\u043a\u0430"),
        )

        def _make_tool_cmd(name: str) -> Any:
            def _cmd() -> None:
                _select_tool(name)
            return _cmd

        def _make_color_cmd(hex_val: str) -> Any:
            def _cmd() -> None:
                _select_color(hex_val)
            return _cmd

        for key, label in tool_defs:
            btn = tk.Button(
                bar, text=label, command=_make_tool_cmd(key),
                font=("Segoe UI", 9), bg="#272C36", fg="#FFFFFF",
                relief="flat", padx=8, pady=3, cursor="hand2",
                activebackground="#345DA7", activeforeground="#FFFFFF",
            )
            btn.pack(side="left", padx=2)
            tool_buttons[key] = btn

        tk.Frame(bar, width=1, height=20, bg="#3A404D").pack(side="left", padx=6)

        for hex_color, _rgb in TOOLBAR_COLORS:
            cbtn = tk.Button(
                bar, text=" ", width=2, bg=hex_color, activebackground=hex_color,
                relief="flat", cursor="hand2",
                command=_make_color_cmd(hex_color),
            )
            cbtn.pack(side="left", padx=2)
            color_buttons[hex_color] = cbtn

        tk.Frame(bar, width=1, height=20, bg="#3A404D").pack(side="left", padx=6)

        tk.Button(
            bar, text="\u21b6", command=_undo,
            font=("Segoe UI", 10), bg="#272C36", fg="#FFFFFF",
            relief="flat", padx=7, pady=2, cursor="hand2",
        ).pack(side="left", padx=2)
        tk.Button(
            bar, text="\u0421\u0431\u0440\u043e\u0441", command=_clear,
            font=("Segoe UI", 9), bg="#272C36", fg="#D5D9E2",
            relief="flat", padx=7, pady=3, cursor="hand2",
        ).pack(side="left", padx=2)
        tk.Button(
            bar, text="\u2713 \u0413\u043e\u0442\u043e\u0432\u043e", command=_confirm,
            font=("Segoe UI", 9, "bold"), bg="#2D8A4E", fg="#FFFFFF",
            relief="flat", padx=10, pady=3, cursor="hand2",
            activebackground="#35A25C", activeforeground="#FFFFFF",
        ).pack(side="left", padx=(6, 2))
        tk.Button(
            bar, text="\u2715", command=_cancel,
            font=("Segoe UI", 9), bg="#3A2426", fg="#F5B7B1",
            relief="flat", padx=8, pady=3, cursor="hand2",
        ).pack(side="left", padx=2)

        _select_tool("pen")
        _select_color(TOOLBAR_COLORS[0][0])

        root.update_idletasks()
        bar_h = max(40, int(bar.winfo_reqheight()))
        bar_w = int(bar.winfo_reqwidth())
        win_w = max(disp_w, bar_w)
        win_h = disp_h + bar_h
        pos_x = ml + max(0, (mon_w - win_w) // 2)
        pos_y = mt + max(0, (mon_h - win_h) // 2)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

        def _clear_active() -> None:
            for cid in state["active_ids"]:
                canvas.delete(cid)
            state["active_ids"] = []

        def on_down(event: Any) -> None:
            cx, cy = int(event.x), int(event.y)
            state["start"] = (cx, cy)
            state["active_ids"] = []
            if state["tool"] == "pen":
                state["stroke_pts"] = [(cx, cy)]
                state["stroke_img_pts"] = [_to_img(cx, cy)]

        def on_drag(event: Any) -> None:
            if state["start"] is None:
                return
            cx, cy = int(event.x), int(event.y)
            sx, sy = state["start"]
            color = state["color"]
            tool = state["tool"]
            if tool == "pen":
                if not state["stroke_pts"]:
                    return
                last_x, last_y = state["stroke_pts"][-1]
                if abs(cx - last_x) + abs(cy - last_y) < 2:
                    return
                cid = canvas.create_line(
                    last_x, last_y, cx, cy,
                    fill=color, width=DEFAULT_STROKE_WIDTH,
                    capstyle="round", joinstyle="round", smooth=True,
                )
                state["active_ids"].append(cid)
                state["stroke_pts"].append((cx, cy))
                state["stroke_img_pts"].append(_to_img(cx, cy))
            elif tool == "box":
                _clear_active()
                cid = canvas.create_rectangle(sx, sy, cx, cy, outline=color, width=3)
                state["active_ids"].append(cid)
            elif tool == "arrow":
                _clear_active()
                cid = canvas.create_line(
                    sx, sy, cx, cy, fill=color, width=4,
                    arrow="last", arrowshape=(14, 18, 7),
                )
                state["active_ids"].append(cid)

        def on_up(event: Any) -> None:
            if state["start"] is None:
                return
            cx, cy = int(event.x), int(event.y)
            sx, sy = state["start"]
            state["start"] = None
            color = state["color"]
            tool = state["tool"]
            ids = list(state["active_ids"])
            state["active_ids"] = []

            if tool == "pen":
                pts = list(state["stroke_img_pts"])
                state["stroke_pts"] = []
                state["stroke_img_pts"] = []
                if not ids:
                    r = 3
                    ids.append(
                        canvas.create_oval(
                            cx - r, cy - r, cx + r, cy + r, fill=color, outline=color
                        )
                    )
                if pts:
                    state["history"].append(
                        (
                            {
                                "kind": "stroke",
                                "points": pts,
                                "color": color,
                                "width": DEFAULT_STROKE_WIDTH,
                            },
                            ids,
                        )
                    )
            elif tool == "box":
                p0 = _to_img(sx, sy)
                p1 = _to_img(cx, cy)
                rect = normalize_box(p0[0], p0[1], p1[0], p1[1], max_w=shot.width, max_h=shot.height)
                if rect is not None and ids:
                    state["history"].append(({"kind": "box", "rect": rect, "color": color}, ids))
                else:
                    for cid in ids:
                        canvas.delete(cid)
            elif tool == "arrow":
                p0 = _to_img(sx, sy)
                p1 = _to_img(cx, cy)
                if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) >= 6 and ids:
                    state["history"].append(
                        (
                            {
                                "kind": "arrow",
                                "start": p0,
                                "end": p1,
                                "color": color,
                                "width": DEFAULT_ARROW_WIDTH,
                            },
                            ids,
                        )
                    )
                else:
                    for cid in ids:
                        canvas.delete(cid)
            elif tool == "point":
                pt = _to_img(cx, cy)
                num = _point_count() + 1
                r = 11
                oval = canvas.create_oval(
                    cx - r, cy - r, cx + r, cy + r,
                    fill=color, outline="#ffffff", width=2,
                )
                txt = canvas.create_text(
                    cx, cy, text=str(num), fill="#ffffff", font=("Segoe UI", 9, "bold")
                )
                state["history"].append(({"kind": "point", "pt": pt, "color": color}, [oval, txt]))

        canvas.bind("<ButtonPress-1>", on_down)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_up)
        canvas.bind("<Button-3>", _cancel)
        root.bind("<Return>", _confirm)
        root.bind("<Escape>", _cancel)
        root.bind("<Control-z>", _undo)
        root.bind("<Control-Z>", _undo)
        root.bind("1", lambda _e: _select_tool("pen"))
        root.bind("2", lambda _e: _select_tool("box"))
        root.bind("3", lambda _e: _select_tool("arrow"))
        root.bind("4", lambda _e: _select_tool("point"))
        try:
            root.grab_set()
            root.focus_force()
        except tk.TclError:
            pass
        tk_parent.wait_window(root)

        if result["cancelled"]:
            return None
        anns = result["annotations"]
        first_box = next((a["rect"] for a in anns if a.get("kind") == "box"), None)
        points = tuple(a["pt"] for a in anns if a.get("kind") == "point")
        return {
            "image": shot,
            "annotations": anns,
            "box": first_box,
            "points": points,
            "region": region_bbox,
        }
    finally:
        if owns_root:
            with contextlib.suppress(tk.TclError):
                tk_parent.destroy()
