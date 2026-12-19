"""Pointer and screenshot annotation helpers for voice dictation.

Captures the screen (or a selected rectangle), renders a crisp highlight box
and pointer markers onto a PNG, saves it locally with bounded retention, and
builds a paste-ready prompt for coding agents such as OpenCode.

Pure image/file/prompt helpers have no Tk dependency so they run cleanly in
headless tests and CLI flows. ``AnnotationOverlay`` is created only when an
interactive capture is requested.
"""
from __future__ import annotations

import io
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageGrab

DEFAULT_HIGHLIGHT_COLOR = (255, 59, 48)  # #ff3b30
DEFAULT_BOX_WIDTH = 4
DEFAULT_POINT_RADIUS = 10
DEFAULT_MAX_SIDE = 1600
DEFAULT_MAX_FILES = 50
_SAFE_PREFIX_RE = re.compile(r"[^A-Za-z0-9_-]+")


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


def capture_screen(bbox: tuple[int, int, int, int] | None = None) -> Image.Image:
    """Grab the desktop (or ``bbox``) as an RGB Pillow image."""
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    return img.convert("RGB")


def draw_pointer_overlay(
    image: Image.Image,
    *,
    box: tuple[int, int, int, int] | None = None,
    points: Sequence[tuple[int, int]] = (),
    pointer: tuple[int, int] | None = None,
    color: tuple[int, int, int] = DEFAULT_HIGHLIGHT_COLOR,
    box_width: int = DEFAULT_BOX_WIDTH,
    point_radius: int = DEFAULT_POINT_RADIUS,
) -> Image.Image:
    """Return a copy of ``image`` with highlight rectangle and pointer markers."""
    out = image.convert("RGBA")
    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    if box is not None:
        norm = normalize_box(
            box[0], box[1], box[2], box[3], max_w=out.width, max_h=out.height
        )
        if norm is not None:
            left, top, right, bottom = norm
            draw.rectangle(
                [left, top, right, bottom],
                fill=(color[0], color[1], color[2], 32),
                outline=(color[0], color[1], color[2], 255),
                width=max(2, int(box_width)),
            )

    if pointer is not None:
        px = max(0, min(int(pointer[0]), out.width - 1))
        py = max(0, min(int(pointer[1]), out.height - 1))
        arm = max(10, int(point_radius) + 6)
        draw.line([(px - arm, py), (px + arm, py)], fill=(*color, 230), width=2)
        draw.line([(px, py - arm), (px, py + arm)], fill=(*color, 230), width=2)
        draw.ellipse(
            [px - 4, py - 4, px + 4, py + 4],
            fill=(*color, 255),
            outline=(255, 255, 255, 255),
            width=2,
        )

    for idx, pt in enumerate(points, start=1):
        px = max(0, min(int(pt[0]), out.width - 1))
        py = max(0, min(int(pt[1]), out.height - 1))
        r = max(6, int(point_radius))
        draw.ellipse(
            [px - r, py - r, px + r, py + r],
            fill=(color[0], color[1], color[2], 230),
            outline=(255, 255, 255, 255),
            width=2,
        )
        label = str(idx)
        draw.text((px - 3, py - 6), label, fill=(255, 255, 255, 255))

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


def prune_old_captures(out_dir: str, *, max_files: int = DEFAULT_MAX_FILES) -> int:
    """Keep at most ``max_files`` newest PNG files in ``out_dir``."""
    keep = max(0, int(max_files))
    if not out_dir or not os.path.isdir(out_dir):
        return 0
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
    entries.sort(key=lambda item: item[0], reverse=True)
    removed = 0
    for _mtime, path in entries[keep:]:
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
    now: float | None = None,
) -> str:
    """Save ``image`` as a timestamped PNG in ``out_dir`` and return its path."""
    os.makedirs(out_dir, exist_ok=True)
    stamp_val = time.time() if now is None else float(now)
    safe_prefix = _SAFE_PREFIX_RE.sub("-", prefix).strip("-") or "shot"
    ms = int(stamp_val * 1000)
    filename = f"{safe_prefix}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(stamp_val))}-{ms % 1000:03d}.png"
    target = os.path.abspath(os.path.join(out_dir, filename))
    image.convert("RGB").save(target, format="PNG")
    if max_files > 0:
        prune_old_captures(out_dir, max_files=max_files)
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
    points: Sequence[tuple[int, int]] = (),
    pointer: tuple[int, int] | None = None,
    window_title: str = "",
    process_name: str = "",
    max_files: int = DEFAULT_MAX_FILES,
) -> tuple[AnnotatedCapture, bytes]:
    """Render annotations, save PNG, and return ``(capture, vision_png_bytes)``."""
    annotated = draw_pointer_overlay(image, box=box, points=points, pointer=pointer)
    now = time.time()
    path = save_capture(annotated, out_dir, max_files=max_files, now=now)
    capture = AnnotatedCapture(
        image_path=path,
        width=annotated.width,
        height=annotated.height,
        window_title=window_title,
        process_name=process_name,
        box=(
            normalize_box(
                box[0], box[1], box[2], box[3],
                max_w=annotated.width, max_h=annotated.height,
            )
            if box is not None
            else None
        ),
        points=tuple((int(x), int(y)) for x, y in points),
        created_at=now,
    )
    return capture, encode_png_bytes(annotated)


def run_interactive_overlay(
    image: Image.Image | None = None,
) -> dict[str, Any] | None:
    """Open a simple fullscreen Tk overlay to select a region or pointer points.

    Controls: drag = highlight box, click = place numbered pointer marker,
    Enter/Space = confirm, Esc/Right-click = cancel.
    Returns ``{"image", "box", "points"}`` or ``None`` if cancelled.
    """
    import tkinter as tk

    shot = capture_screen() if image is None else image.convert("RGB")
    result: dict[str, Any] = {"cancelled": True, "box": None, "points": []}

    root = tk.Tk()
    root.attributes("-fullscreen", True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.35)
    root.configure(bg="#111111", cursor="crosshair")

    canvas = tk.Canvas(root, bg="#111111", highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    state: dict[str, Any] = {"start": None, "rect_id": None}

    def on_down(event: Any) -> None:
        state["start"] = (int(event.x_root), int(event.y_root), int(event.x), int(event.y))
        if state["rect_id"] is not None:
            canvas.delete(state["rect_id"])
            state["rect_id"] = None

    def on_drag(event: Any) -> None:
        if state["start"] is None:
            return
        _rx0, _ry0, x0, y0 = state["start"]
        if state["rect_id"] is not None:
            canvas.delete(state["rect_id"])
        state["rect_id"] = canvas.create_rectangle(
            x0, y0, int(event.x), int(event.y),
            outline="#ff3b30", width=3,
        )

    def on_up(event: Any) -> None:
        if state["start"] is None:
            return
        rx0, ry0, _x0, _y0 = state["start"]
        rx1, ry1 = int(event.x_root), int(event.y_root)
        box = normalize_box(rx0, ry0, rx1, ry1, max_w=shot.width, max_h=shot.height)
        if box is not None:
            result["box"] = box
        else:
            result["points"].append((rx1, ry1))
            r = 8
            canvas.create_oval(
                int(event.x) - r, int(event.y) - r,
                int(event.x) + r, int(event.y) + r,
                fill="#ff3b30", outline="#ffffff", width=2,
            )
        state["start"] = None

    def confirm(_event: Any = None) -> None:
        result["cancelled"] = False
        root.destroy()

    def cancel(_event: Any = None) -> None:
        result["cancelled"] = True
        root.destroy()

    canvas.bind("<ButtonPress-1>", on_down)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_up)
    canvas.bind("<Button-3>", cancel)
    root.bind("<Return>", confirm)
    root.bind("<space>", confirm)
    root.bind("<Escape>", cancel)
    root.mainloop()

    if result["cancelled"]:
        return None
    return {"image": shot, "box": result["box"], "points": tuple(result["points"])}
