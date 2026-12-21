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
from collections.abc import Callable, Sequence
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
STROKE_WIDTHS: tuple[int, ...] = (2, 4, 7)
_SAFE_PREFIX_RE = re.compile(r"[^A-Za-z0-9_-]+")
_OWN_CAPTURE_RE = re.compile(r"^[A-Za-z0-9_-]+-\d{8}-\d{6}-\d{3}\.png$")

TOOLBAR_COLORS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("#ff3b30", (255, 59, 48)),
    ("#ffcc00", (255, 204, 0)),
    ("#34c759", (52, 199, 89)),
    ("#007aff", (0, 122, 255)),
)

# Dark palette matching Dictation HUD / Meeting HUD.
BG = "#16181D"
BAR_BG = "#1B1F27"
PILL_BG = "#22262E"
PILL_HOVER = "#2A2F39"
DIVIDER = "#2E3440"
CANVAS_BG = "#111318"
FG = "#D5D9E0"
DIM = "#7A8290"
ACCENT = "#2E86DE"
ACCENT_HOVER = "#3D94EB"
CANCEL_BG = "#332226"
CANCEL_HOVER = "#B83B3B"
CANCEL_FG = "#F5B7B1"
CORNER_R = 14

_DEFAULT_STRINGS: dict[str, str] = {
    "annotate.tool_pen": "\u270e Pen",
    "annotate.tool_box": "\u25ad Box",
    "annotate.tool_arrow": "\u2197 Arrow",
    "annotate.tool_point": "\u2460 Point",
    "annotate.undo": "\u21b6 Undo",
    "annotate.clear": "Clear",
    "annotate.done": "\u2713 Copy",
    "annotate.done_mic": "\U0001f3a4 With mic",
    "annotate.cancel": "\u2715",
    "annotate.hint_bar": (
        "1-4 tools \u00b7 Ctrl+Z undo \u00b7 Enter copy \u00b7 Ctrl+Enter mic \u00b7 Esc cancel"
    ),
    "annotate.pick_hint": (
        "Screen {idx} \u00b7 {w}\u00d7{h}  \u2014  "
        "drag a region or click for full screen  (Esc \u2014 cancel)"
    ),
}


def _make_tr(tr: Callable[..., str] | None) -> Callable[..., str]:
    """Wrap an optional ``tr(key)`` callback with ASCII English fallbacks."""

    def _t(key: str, **kw: Any) -> str:
        default = _DEFAULT_STRINGS.get(key, key)
        text = default
        if callable(tr):
            try:
                candidate = tr(key, **kw) if kw else tr(key)
            except TypeError:
                try:
                    candidate = tr(key)
                except Exception:  # noqa: BLE001
                    candidate = default
            except Exception:  # noqa: BLE001
                candidate = default
            if isinstance(candidate, str) and candidate and candidate != key:
                text = candidate
        if kw and "{" in text:
            with contextlib.suppress(KeyError, IndexError, ValueError):
                text = text.format(**kw)
        return text

    return _t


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

            user32 = ctypes.WinDLL("user32")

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


_DESKTOP_SHELL_CLASSES: frozenset[str] = frozenset({"Progman", "WorkerW", "Shell_TrayWnd"})
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14


def list_visible_windows(
    *,
    exclude_hwnds: Sequence[int] = (),
    min_size: int = 40,
) -> list[tuple[int, int, int, int, str]]:
    """Return visible top-level windows in Z-order (top-to-bottom).

    Each tuple is ``(left, top, right, bottom, title)``. Skips excluded,
    invisible, minimized, cloaked, tool, and desktop-shell windows, as well as
    rectangles smaller than ``min_size`` x ``min_size``. Returns ``[]`` on
    non-Windows platforms or if enumeration fails.
    """
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        dwmapi: Any = None
        with contextlib.suppress(OSError, AttributeError):
            dwmapi = ctypes.windll.dwmapi

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        enum_cb_proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        user32.EnumWindows.argtypes = [enum_cb_proto, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int

        get_long_ptr = getattr(user32, "GetWindowLongPtrW", None)
        if get_long_ptr is not None:
            get_long_w: Any = get_long_ptr
            get_long_w.restype = ctypes.c_ssize_t
        else:
            get_long_w = user32.GetWindowLongW
            get_long_w.restype = ctypes.c_long
        get_long_w.argtypes = [wintypes.HWND, ctypes.c_int]

        dwm_get_attr: Any = None
        if dwmapi is not None:
            with contextlib.suppress(AttributeError):
                dwm_get_attr = dwmapi.DwmGetWindowAttribute
                dwm_get_attr.argtypes = [
                    wintypes.HWND,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                ]
                dwm_get_attr.restype = ctypes.c_long

        excluded = {int(h) for h in exclude_hwnds}
        min_dim = max(1, int(min_size))
        found: list[tuple[int, int, int, int, str]] = []

        def _cb(hwnd: Any, _lparam: Any) -> bool:
            try:
                hwnd_val = int(hwnd or 0)
                if not hwnd_val or hwnd_val in excluded:
                    return True
                if not user32.IsWindowVisible(hwnd):
                    return True
                if user32.IsIconic(hwnd):
                    return True
                ex_style = int(get_long_w(hwnd, _GWL_EXSTYLE))
                if ex_style & _WS_EX_TOOLWINDOW:
                    return True

                cls_buf = ctypes.create_unicode_buffer(256)
                cls_len = int(user32.GetClassNameW(hwnd, cls_buf, 256))
                cls_name = cls_buf.value[:cls_len] if cls_len > 0 else ""
                if cls_name in _DESKTOP_SHELL_CLASSES:
                    return True

                if dwm_get_attr is not None:
                    cloaked = wintypes.DWORD(0)
                    hr = dwm_get_attr(
                        hwnd,
                        _DWMWA_CLOAKED,
                        ctypes.byref(cloaked),
                        ctypes.sizeof(cloaked),
                    )
                    if hr == 0 and cloaked.value != 0:
                        return True

                rect = _RECT()
                got_rect = False
                if dwm_get_attr is not None:
                    hr = dwm_get_attr(
                        hwnd,
                        _DWMWA_EXTENDED_FRAME_BOUNDS,
                        ctypes.byref(rect),
                        ctypes.sizeof(rect),
                    )
                    if hr == 0:
                        got_rect = True
                if not got_rect and not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True

                left = int(rect.left)
                top = int(rect.top)
                right = int(rect.right)
                bottom = int(rect.bottom)
                if right - left < min_dim or bottom - top < min_dim:
                    return True

                title_len = int(user32.GetWindowTextLengthW(hwnd))
                if title_len > 0:
                    title_buf = ctypes.create_unicode_buffer(title_len + 1)
                    copied = int(user32.GetWindowTextW(hwnd, title_buf, title_len + 1))
                    title = title_buf.value[:copied].strip()
                else:
                    title = ""

                found.append((left, top, right, bottom, title))
            except Exception:  # noqa: BLE001 - skip problematic window
                return True
            return True

        cb_instance = enum_cb_proto(_cb)
        user32.EnumWindows(cb_instance, 0)
        return found
    except Exception:  # noqa: BLE001 - safe fallback on any OS/ctypes error
        return []


def find_window_at(
    windows: Sequence[tuple[int, int, int, int, str]],
    x: int,
    y: int,
) -> tuple[int, int, int, int, str] | None:
    """Return the first (topmost Z-order) window containing ``(x, y)``."""
    px = int(x)
    py = int(y)
    for win in windows:
        left, top, right, bottom, _title = win
        if left <= px < right and top <= py < bottom:
            return win
    return None


def clip_box_to_monitor(
    box: tuple[int, int, int, int],
    monitor: tuple[int, int, int, int, bool],
) -> tuple[int, int, int, int] | None:
    """Intersect ``box`` with ``monitor`` bounds; return None if width or height < 8."""
    bl, bt, br, bb = box
    ml, mt, mr, mb, _is_primary = monitor
    left = max(int(bl), int(ml))
    top = max(int(bt), int(mt))
    right = min(int(br), int(mr))
    bottom = min(int(bb), int(mb))
    if right - left < 8 or bottom - top < 8:
        return None
    return (left, top, right, bottom)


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

    def _paint_box(
        rect: tuple[int, int, int, int],
        rgb: tuple[int, int, int],
        w: int = box_width,
    ) -> None:
        norm = normalize_box(
            rect[0], rect[1], rect[2], rect[3], max_w=out.width, max_h=out.height
        )
        if norm is not None:
            left, top, right, bottom = norm
            draw.rectangle(
                [left, top, right, bottom],
                fill=(rgb[0], rgb[1], rgb[2], 28),
                outline=(rgb[0], rgb[1], rgb[2], 255),
                width=max(2, int(w)),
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
            _paint_box(item["rect"], rgb, int(item.get("width") or box_width))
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
            if not _OWN_CAPTURE_RE.match(name):
                # Only files this module wrote are ever pruned: the folder is
                # user-chosen and may hold unrelated PNGs.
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


def _draw_round_rect(
    canvas: Any,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    r: float,
    **kw: Any,
) -> int:
    """Draw a smooth rounded rectangle polygon onto a Tk ``Canvas``."""
    rr = max(0.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    pts = [
        x1 + rr, y1,
        x2 - rr, y1,
        x2, y1,
        x2, y1 + rr,
        x2, y2 - rr,
        x2, y2,
        x2 - rr, y2,
        x1 + rr, y2,
        x1, y2,
        x1, y2 - rr,
        x1, y1 + rr,
        x1, y1,
    ]
    return int(canvas.create_polygon(pts, smooth=True, **kw))


def _dpi_px(win: Any, n: float) -> int:
    """Scale logical pixels using ``winfx.dpi_factor`` when available."""
    try:
        import winfx

        return max(1, int(round(n * winfx.dpi_factor(win))))
    except Exception:  # noqa: BLE001 - safe fallback without winfx
        return max(1, int(round(n)))


def _apply_round_region(win: Any, radius_px: int) -> None:
    """Clip a borderless window to rounded corners (no-op off Windows)."""
    try:
        import winfx

        winfx.round_region(win, radius_px)
    except Exception:  # noqa: BLE001, S110 - safe fallback headless/non-Windows
        pass


def _pick_region_across_monitors(
    parent: Any,
    *,
    tr: Callable[..., str] | None = None,
    meta_out: dict[str, str] | None = None,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int, bool]] | None:
    """Step 1: show a translucent selector over every monitor.

    Drag to crop a region on any monitor, click a highlighted window to snap to
    its exact bounds, or click empty space to capture that full monitor. Press
    Esc or right-click to cancel.
    """
    import tkinter as tk
    import tkinter.font as tkfont

    t = _make_tr(tr)
    monitors = list_monitors()
    desktop_windows = list_visible_windows()
    picked: dict[str, Any] = {"bbox": None, "monitor": None, "window_title": ""}
    overlay_windows: list[Any] = []
    done_flag = tk.BooleanVar(master=parent, value=False)

    def _close_all() -> None:
        for w in list(overlay_windows):
            with contextlib.suppress(tk.TclError):
                w.destroy()
        overlay_windows.clear()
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
        overlay_windows.append(win)

        cv = tk.Canvas(win, width=mw, height=mh, bg="#0B0E14", highlightthickness=0)
        cv.pack(fill="both", expand=True)
        hint = t("annotate.pick_hint", idx=idx, w=mw, h=mh)
        hint_font = ("Segoe UI", 10, "bold")
        text_w = int(len(hint) * 7.2)
        with contextlib.suppress(tk.TclError):
            text_w = int(tkfont.Font(root=win, font=hint_font).measure(hint))
        pill_x2 = min(mw - 14, max(200, text_w + 42))
        _draw_round_rect(cv, 14, 14, pill_x2, 48, 10, fill=BG, outline=DIVIDER, tags=("pick_hint",))
        cv.create_text(
            28, 31, text=hint, fill="#FFFFFF", anchor="w", font=hint_font, tags=("pick_hint",),
        )

        drag_state: dict[str, Any] = {
            "start": None,
            "rect_id": None,
            "hover_key": None,
            "hover_ids": [],
        }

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
        ) -> tuple[Any, Any, Any, Any, Any]:
            def _clear_hover() -> None:
                for hid in ds["hover_ids"]:
                    c_ref.delete(hid)
                ds["hover_ids"] = []
                ds["hover_key"] = None

            def _hover(event: Any) -> None:
                if ds["start"] is not None:
                    return
                hit = find_window_at(desktop_windows, left_v + int(event.x), top_v + int(event.y))
                clipped = clip_box_to_monitor(hit[:4], m_ref) if hit is not None else None
                if hit is None or clipped is None:
                    _clear_hover()
                    return
                hover_key = (clipped, hit[4])
                if ds["hover_key"] == hover_key:
                    return
                _clear_hover()
                ds["hover_key"] = hover_key
                x0 = clipped[0] - left_v
                y0 = clipped[1] - top_v
                x1 = clipped[2] - left_v
                y1 = clipped[3] - top_v
                rid = c_ref.create_rectangle(x0, y0, x1, y1, outline=ACCENT, width=3)
                ds["hover_ids"].append(rid)

                title = hit[4].strip()
                if title and (x1 - x0) >= 80 and (y1 - y0) >= 32:
                    if len(title) > 48:
                        title = title[:45] + "..."
                    label_font = ("Segoe UI", 9, "bold")
                    tw = int(len(title) * 6.8)
                    with contextlib.suppress(tk.TclError):
                        tw = int(tkfont.Font(root=c_ref, font=label_font).measure(title))
                    lx0 = x0 + 8
                    ly0 = y0 + 8
                    lx1 = min(x1 - 8, lx0 + tw + 18)
                    ly1 = ly0 + 24
                    if lx1 > lx0 + 20 and ly1 < y1 - 4:
                        pill_id = _draw_round_rect(
                            c_ref, lx0, ly0, lx1, ly1, 7,
                            fill=BG, outline=ACCENT, width=1,
                        )
                        txt_id = c_ref.create_text(
                            lx0 + 9, (ly0 + ly1) / 2.0,
                            text=title, fill="#FFFFFF", anchor="w", font=label_font,
                        )
                        ds["hover_ids"].extend((pill_id, txt_id))
                c_ref.tag_raise("pick_hint")

            def _leave(_event: Any) -> None:
                if ds["start"] is None:
                    _clear_hover()

            def _down(event: Any) -> None:
                _clear_hover()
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
                    outline="#4DA3FF", width=3, fill=ACCENT, stipple="gray25",
                )

            def _up(event: Any) -> None:
                if ds["start"] is None:
                    return
                sx, sy = ds["start"]
                ds["start"] = None
                ex, ey = int(event.x), int(event.y)
                if math.hypot(ex - sx, ey - sy) >= 6.0:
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
                else:
                    hit = find_window_at(desktop_windows, left_v + ex, top_v + ey)
                    clipped = clip_box_to_monitor(hit[:4], m_ref) if hit is not None else None
                    if hit is not None and clipped is not None:
                        picked["bbox"] = clipped
                        picked["window_title"] = hit[4]
                    else:
                        picked["bbox"] = (left_v, top_v, right_v, bottom_v)
                picked["monitor"] = m_ref
                _close_all()

            return _hover, _leave, _down, _drag, _up

        on_h, on_l, on_d, on_m, on_u = _make_handlers()
        cv.bind("<Motion>", on_h)
        cv.bind("<Leave>", on_l)
        cv.bind("<ButtonPress-1>", on_d)
        cv.bind("<B1-Motion>", on_m)
        cv.bind("<ButtonRelease-1>", on_u)
        cv.bind("<Button-3>", lambda _e: _close_all())
        win.bind("<Escape>", lambda _e: _close_all())

    if overlay_windows:
        with contextlib.suppress(tk.TclError):
            overlay_windows[0].focus_force()
    parent.wait_variable(done_flag)
    if picked["bbox"] is None or picked["monitor"] is None:
        return None
    if meta_out is not None and picked["window_title"]:
        meta_out["window_title"] = str(picked["window_title"])
    return (picked["bbox"], picked["monitor"])


def run_interactive_overlay(
    image: Image.Image | None = None,
    *,
    parent: Any = None,
    tr: Callable[..., str] | None = None,
    default_width: int = DEFAULT_STROKE_WIDTH,
    default_color: str | None = None,
) -> dict[str, Any] | None:
    """Two-step capture: pick a monitor or region, then annotate the cropped shot.

    Pass ``parent`` (a Tk root) to keep all windows on the caller's GUI thread
    and avoid cross-interpreter ``pyimage`` errors. Pass ``tr`` (a localization
    callback returning translated strings for ``annotate.*`` keys) to override
    the built-in English labels.
    """
    import tkinter as tk
    import tkinter.font as tkfont

    from PIL import ImageTk

    t = _make_tr(tr)

    try:
        init_width = max(1, int(default_width))
    except (TypeError, ValueError):
        init_width = DEFAULT_STROKE_WIDTH

    init_color = TOOLBAR_COLORS[0][0]
    if isinstance(default_color, str):
        cand = default_color.strip().lower()
        for hex_c, _rgb in TOOLBAR_COLORS:
            if hex_c.lower() == cand:
                init_color = hex_c
                break

    class _PillButton(tk.Canvas):
        """Rounded dark/accent pill button rendered on a ``tk.Canvas``."""

        def __init__(
            self,
            host: Any,
            text: str,
            command: Any,
            *,
            bg: str = PILL_BG,
            hover_bg: str = PILL_HOVER,
            fg: str = FG,
            hover_fg: str | None = None,
            parent_bg: str = BAR_BG,
            height: int = 28,
            radius: int = 10,
            padx: int = 10,
            min_w: int = 32,
            font: tuple[Any, ...] = ("Segoe UI", 9, "bold"),
        ) -> None:
            self._text = text
            self._command = command
            self._bg = bg
            self._hover_bg = hover_bg
            self._fg = fg
            self._hover_fg = hover_fg
            self._radius = radius
            self._padx = padx
            self._min_w = min_w
            self._font = font
            self._hovered = False
            super().__init__(
                host,
                height=height,
                width=min_w,
                bg=parent_bg,
                highlightthickness=0,
                bd=0,
                cursor="hand2",
            )
            self._fit_width()
            self.bind("<Configure>", lambda _e: self._redraw())
            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<Button-1>", self._on_click)

        def _fit_width(self) -> None:
            tw = int(len(self._text) * 7)
            with contextlib.suppress(tk.TclError):
                tw = int(tkfont.Font(root=self, font=self._font).measure(self._text))
            self.configure(width=max(self._min_w, tw + self._padx * 2))

        def set_colors(
            self,
            bg: str,
            hover_bg: str | None = None,
            fg: str | None = None,
            hover_fg: str | None = None,
        ) -> None:
            changed = False
            if bg != self._bg:
                self._bg = bg
                changed = True
            if hover_bg is not None and hover_bg != self._hover_bg:
                self._hover_bg = hover_bg
                changed = True
            if fg is not None and fg != self._fg:
                self._fg = fg
                changed = True
            if hover_fg is not None and hover_fg != self._hover_fg:
                self._hover_fg = hover_fg
                changed = True
            if changed:
                self._redraw()

        def _on_enter(self, _evt: Any) -> None:
            self._hovered = True
            self._redraw()

        def _on_leave(self, _evt: Any) -> None:
            self._hovered = False
            self._redraw()

        def _on_click(self, _evt: Any) -> None:
            if callable(self._command):
                self._command()

        def _redraw(self) -> None:
            with contextlib.suppress(tk.TclError):
                w = max(4, int(self.winfo_width()))
                h = max(4, int(self.winfo_height()))
                if w <= 4:
                    w = max(4, int(self.winfo_reqwidth()))
                if h <= 4:
                    h = max(4, int(self.winfo_reqheight()))
                self.delete("all")
                fill = self._hover_bg if self._hovered else self._bg
                fg = self._hover_fg if (self._hovered and self._hover_fg) else self._fg
                _draw_round_rect(self, 0, 0, w, h, self._radius, fill=fill, outline="")
                self.create_text(
                    w / 2.0, h / 2.0, text=self._text, fill=fg, font=self._font,
                )

    class _ColorSwatch(tk.Canvas):
        """Round color swatch with crisp white selection ring."""

        def __init__(
            self,
            host: Any,
            hex_color: str,
            command: Any,
            *,
            size: int = 24,
            parent_bg: str = BAR_BG,
        ) -> None:
            self._hex = hex_color
            self._command = command
            self._size = max(18, int(size))
            self._selected = False
            self._hovered = False
            super().__init__(
                host,
                width=self._size,
                height=self._size,
                bg=parent_bg,
                highlightthickness=0,
                bd=0,
                cursor="hand2",
            )
            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<Button-1>", self._on_click)
            self._redraw()

        def set_selected(self, selected: bool) -> None:
            flag = bool(selected)
            if flag != self._selected:
                self._selected = flag
                self._redraw()

        def _on_enter(self, _evt: Any) -> None:
            self._hovered = True
            self._redraw()

        def _on_leave(self, _evt: Any) -> None:
            self._hovered = False
            self._redraw()

        def _on_click(self, _evt: Any) -> None:
            if callable(self._command):
                self._command()

        def _redraw(self) -> None:
            with contextlib.suppress(tk.TclError):
                s = self._size
                self.delete("all")
                if self._selected:
                    self.create_oval(1, 1, s - 1, s - 1, outline="#FFFFFF", width=2)
                    pad = 5
                elif self._hovered:
                    self.create_oval(2, 2, s - 2, s - 2, outline=DIM, width=1)
                    pad = 4
                else:
                    pad = 4
                self.create_oval(
                    pad, pad, s - pad, s - pad, fill=self._hex, outline="",
                )

    class _WidthPill(tk.Canvas):
        """Compact rounded dot pill for selecting stroke width."""

        def __init__(
            self,
            host: Any,
            stroke_w: int,
            command: Any,
            *,
            size: int = 26,
            radius: int = 9,
            dot_px: int = 6,
            parent_bg: str = BAR_BG,
        ) -> None:
            self._stroke_w = stroke_w
            self._command = command
            self._size = max(22, int(size))
            self._radius = radius
            self._dot_px = max(3, int(dot_px))
            self._selected = False
            self._hovered = False
            super().__init__(
                host,
                width=self._size,
                height=self._size,
                bg=parent_bg,
                highlightthickness=0,
                bd=0,
                cursor="hand2",
            )
            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<Button-1>", self._on_click)
            self._redraw()

        def set_selected(self, selected: bool) -> None:
            flag = bool(selected)
            if flag != self._selected:
                self._selected = flag
                self._redraw()

        def _on_enter(self, _evt: Any) -> None:
            self._hovered = True
            self._redraw()

        def _on_leave(self, _evt: Any) -> None:
            self._hovered = False
            self._redraw()

        def _on_click(self, _evt: Any) -> None:
            if callable(self._command):
                self._command()

        def _redraw(self) -> None:
            with contextlib.suppress(tk.TclError):
                s = self._size
                self.delete("all")
                if self._selected:
                    bg = ACCENT_HOVER if self._hovered else ACCENT
                    dot_fill = "#FFFFFF"
                else:
                    bg = PILL_HOVER if self._hovered else PILL_BG
                    dot_fill = FG
                _draw_round_rect(self, 0, 0, s, s, self._radius, fill=bg, outline="")
                c = s / 2.0
                r = min(c - 4.0, self._dot_px / 2.0)
                self.create_oval(c - r, c - r, c + r, c + r, fill=dot_fill, outline="")

    owns_root = parent is None
    tk_parent: Any = tk.Tk() if owns_root else parent
    if owns_root:
        tk_parent.withdraw()

    picked_monitor: tuple[int, int, int, int, bool] | None = None
    region_bbox: tuple[int, int, int, int] | None = None
    pick_meta: dict[str, str] = {}
    try:
        if image is None:
            sel = _pick_region_across_monitors(tk_parent, tr=tr, meta_out=pick_meta)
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

        result: dict[str, Any] = {
            "cancelled": True,
            "annotations": [],
            "with_mic": False,
        }

        if picked_monitor is None:
            mons = list_monitors()
            picked_monitor = next((m for m in mons if m[4]), mons[0])
        ml, mt, mr, mb, _prim = picked_monitor
        mon_w = max(100, mr - ml)
        mon_h = max(100, mb - mt)

        root: Any = tk.Toplevel(tk_parent)
        root.title("VibeForma Annotate")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=BG)

        def _px(n: float) -> int:
            return _dpi_px(root, n)

        max_disp_w = max(420, int(mon_w * 0.90))
        max_disp_h = max(240, int(mon_h * 0.84) - _px(72))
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

        bar = tk.Frame(root, bg=BAR_BG, padx=_px(10), pady=_px(7))
        bar.pack(side="top", fill="x")

        tk.Frame(root, height=1, bg=DIVIDER).pack(side="top", fill="x")

        canvas_wrap = tk.Frame(root, bg=BG)
        canvas_wrap.pack(side="top", fill="x")

        photo = ImageTk.PhotoImage(display_img, master=root)
        canvas = tk.Canvas(
            canvas_wrap, width=disp_w, height=disp_h, bg=CANVAS_BG,
            highlightthickness=0, cursor="crosshair",
        )
        canvas.pack(anchor="center")
        canvas.create_image(0, 0, anchor="nw", image=photo)
        canvas._photo = photo  # type: ignore[attr-defined]

        tk.Frame(root, height=1, bg=DIVIDER).pack(side="top", fill="x")

        hint_bar = tk.Frame(root, bg=BAR_BG, padx=_px(12), pady=_px(4))
        hint_bar.pack(side="top", fill="x")
        hint_label = tk.Label(
            hint_bar,
            text=t("annotate.hint_bar"),
            fg=DIM,
            bg=BAR_BG,
            font=("Segoe UI", 8),
            anchor="center",
        )
        hint_label.pack(side="top", fill="x")

        state: dict[str, Any] = {
            "tool": "pen",
            "color": init_color,
            "width": init_width,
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

        tool_buttons: dict[str, _PillButton] = {}
        color_swatches: dict[str, _ColorSwatch] = {}
        width_pills: dict[int, _WidthPill] = {}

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
                if key == name:
                    btn.set_colors(ACCENT, ACCENT_HOVER, "#FFFFFF")
                else:
                    btn.set_colors(PILL_BG, PILL_HOVER, FG)

        def _select_color(hex_color: str) -> None:
            state["color"] = hex_color
            for key, swatch in color_swatches.items():
                swatch.set_selected(key == hex_color)

        def _select_width(stroke_w: int) -> None:
            state["width"] = stroke_w
            for key, wp in width_pills.items():
                wp.set_selected(key == stroke_w)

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
            result["with_mic"] = False
            result["cancelled"] = False
            root.destroy()

        def _confirm_mic(_event: Any = None) -> None:
            result["annotations"] = [ann for ann, _ids in state["history"]]
            result["with_mic"] = True
            result["cancelled"] = False
            root.destroy()

        def _cancel(_event: Any = None) -> None:
            result["cancelled"] = True
            root.destroy()

        tool_defs = (
            ("pen", t("annotate.tool_pen")),
            ("box", t("annotate.tool_box")),
            ("arrow", t("annotate.tool_arrow")),
            ("point", t("annotate.tool_point")),
        )

        def _make_tool_cmd(name: str) -> Any:
            def _cmd() -> None:
                _select_tool(name)
            return _cmd

        def _make_color_cmd(hex_val: str) -> Any:
            def _cmd() -> None:
                _select_color(hex_val)
            return _cmd

        def _make_width_cmd(w_val: int) -> Any:
            def _cmd() -> None:
                _select_width(w_val)
            return _cmd

        pill_h = _px(28)
        pill_r = _px(10)
        pill_font = ("Segoe UI", 9, "bold")

        for key, label in tool_defs:
            btn = _PillButton(
                bar, label, _make_tool_cmd(key),
                bg=PILL_BG, hover_bg=PILL_HOVER, fg=FG,
                parent_bg=BAR_BG, height=pill_h, radius=pill_r,
                padx=_px(10), min_w=_px(48), font=pill_font,
            )
            btn.pack(side="left", padx=_px(2))
            tool_buttons[key] = btn

        tk.Frame(bar, width=1, height=_px(20), bg=DIVIDER).pack(
            side="left", padx=_px(7),
        )

        swatch_size = _px(24)
        for hex_color, _rgb in TOOLBAR_COLORS:
            sw = _ColorSwatch(
                bar, hex_color, _make_color_cmd(hex_color),
                size=swatch_size, parent_bg=BAR_BG,
            )
            sw.pack(side="left", padx=_px(2))
            color_swatches[hex_color] = sw

        tk.Frame(bar, width=1, height=_px(20), bg=DIVIDER).pack(
            side="left", padx=_px(7),
        )

        wp_size = _px(26)
        wp_radius = _px(9)
        for sw_val in STROKE_WIDTHS:
            dot_px = _px(sw_val + 2)
            wp = _WidthPill(
                bar, sw_val, _make_width_cmd(sw_val),
                size=wp_size, radius=wp_radius, dot_px=dot_px, parent_bg=BAR_BG,
            )
            wp.pack(side="left", padx=_px(2))
            width_pills[sw_val] = wp

        # Minimum breathing space between drawing controls and action pills.
        bar_spacer = tk.Frame(bar, width=_px(10), height=_px(28), bg=BAR_BG)
        bar_spacer.pack(side="left", fill="x", expand=True)

        _PillButton(
            bar, t("annotate.cancel"), _cancel,
            bg=CANCEL_BG, hover_bg=CANCEL_HOVER,
            fg=CANCEL_FG, hover_fg="#FFFFFF",
            parent_bg=BAR_BG, height=pill_h, radius=pill_r,
            padx=_px(9), min_w=_px(30), font=pill_font,
        ).pack(side="right", padx=(_px(2), 0))
        _PillButton(
            bar, t("annotate.done_mic"), _confirm_mic,
            bg=PILL_BG, hover_bg=PILL_HOVER, fg=FG,
            parent_bg=BAR_BG, height=pill_h, radius=pill_r,
            padx=_px(11), min_w=_px(68), font=pill_font,
        ).pack(side="right", padx=(_px(4), _px(2)))
        _PillButton(
            bar, t("annotate.done"), _confirm,
            bg=ACCENT, hover_bg=ACCENT_HOVER, fg="#FFFFFF",
            parent_bg=BAR_BG, height=pill_h, radius=pill_r,
            padx=_px(12), min_w=_px(56), font=pill_font,
        ).pack(side="right", padx=(_px(4), _px(2)))
        _PillButton(
            bar, t("annotate.clear"), _clear,
            bg=PILL_BG, hover_bg=PILL_HOVER, fg=FG,
            parent_bg=BAR_BG, height=pill_h, radius=pill_r,
            padx=_px(9), min_w=_px(42), font=("Segoe UI", 9),
        ).pack(side="right", padx=_px(2))
        _PillButton(
            bar, t("annotate.undo"), _undo,
            bg=PILL_BG, hover_bg=PILL_HOVER, fg=FG,
            parent_bg=BAR_BG, height=pill_h, radius=pill_r,
            padx=_px(9), min_w=_px(32), font=("Segoe UI", 9),
        ).pack(side="right", padx=_px(2))

        _select_tool("pen")
        _select_color(init_color)
        _select_width(init_width)

        root.update_idletasks()
        bar_h = max(_px(42), int(bar.winfo_reqheight()))
        bar_w = max(int(bar.winfo_reqwidth()), int(hint_bar.winfo_reqwidth()))
        hint_h = max(_px(22), int(hint_bar.winfo_reqheight()))
        win_w = max(disp_w, bar_w)
        win_h = disp_h + bar_h + hint_h + 2
        pos_x = ml + max(0, (mon_w - win_w) // 2)
        pos_y = mt + max(0, (mon_h - win_h) // 2)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        root.update_idletasks()
        _apply_round_region(root, _px(CORNER_R))

        # Allow dragging the frameless editor window by empty toolbar or hint bar areas.
        win_drag: dict[str, int] = {"active": 0, "x0": 0, "y0": 0, "wx": 0, "wy": 0}

        def _drag_start(event: Any) -> None:
            win_drag["active"] = 1
            win_drag["x0"] = int(event.x_root)
            win_drag["y0"] = int(event.y_root)
            win_drag["wx"] = int(root.winfo_x())
            win_drag["wy"] = int(root.winfo_y())

        def _drag_move(event: Any) -> None:
            if not win_drag["active"]:
                return
            nx = win_drag["wx"] + (int(event.x_root) - win_drag["x0"])
            ny = win_drag["wy"] + (int(event.y_root) - win_drag["y0"])
            root.geometry(f"+{nx}+{ny}")

        def _drag_end(_event: Any = None) -> None:
            win_drag["active"] = 0

        for handle in (bar, bar_spacer, hint_bar, hint_label):
            with contextlib.suppress(tk.TclError):
                handle.configure(cursor="fleur")
            handle.bind("<ButtonPress-1>", _drag_start, add="+")
            handle.bind("<B1-Motion>", _drag_move, add="+")
            handle.bind("<ButtonRelease-1>", _drag_end, add="+")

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
            stroke_w = max(1, int(state["width"]))
            if tool == "pen":
                if not state["stroke_pts"]:
                    return
                last_x, last_y = state["stroke_pts"][-1]
                if abs(cx - last_x) + abs(cy - last_y) < 2:
                    return
                cid = canvas.create_line(
                    last_x, last_y, cx, cy,
                    fill=color, width=stroke_w,
                    capstyle="round", joinstyle="round", smooth=True,
                )
                state["active_ids"].append(cid)
                state["stroke_pts"].append((cx, cy))
                state["stroke_img_pts"].append(_to_img(cx, cy))
            elif tool == "box":
                _clear_active()
                cid = canvas.create_rectangle(sx, sy, cx, cy, outline=color, width=stroke_w)
                state["active_ids"].append(cid)
            elif tool == "arrow":
                _clear_active()
                a_len = max(12, 10 + stroke_w)
                a_wing = max(16, 14 + stroke_w)
                a_half = max(6, 4 + stroke_w // 2)
                cid = canvas.create_line(
                    sx, sy, cx, cy, fill=color, width=stroke_w,
                    arrow="last", arrowshape=(a_len, a_wing, a_half),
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
            stroke_w = max(1, int(state["width"]))
            ids = list(state["active_ids"])
            state["active_ids"] = []

            if tool == "pen":
                pts = list(state["stroke_img_pts"])
                state["stroke_pts"] = []
                state["stroke_img_pts"] = []
                if not ids:
                    r = max(2, stroke_w // 2 + 1)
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
                                "width": stroke_w,
                            },
                            ids,
                        )
                    )
            elif tool == "box":
                p0 = _to_img(sx, sy)
                p1 = _to_img(cx, cy)
                rect = normalize_box(p0[0], p0[1], p1[0], p1[1], max_w=shot.width, max_h=shot.height)
                if rect is not None and ids:
                    state["history"].append(
                        (
                            {
                                "kind": "box",
                                "rect": rect,
                                "color": color,
                                "width": stroke_w,
                            },
                            ids,
                        )
                    )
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
                                "width": stroke_w,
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
        root.bind("<Control-Return>", _confirm_mic)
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
        out: dict[str, Any] = {
            "image": shot,
            "annotations": anns,
            "box": first_box,
            "points": points,
            "region": region_bbox,
            "with_mic": bool(result["with_mic"]),
        }
        if pick_meta.get("window_title"):
            out["window_title"] = pick_meta["window_title"]
        return out
    finally:
        if owns_root:
            with contextlib.suppress(tk.TclError):
                tk_parent.destroy()
