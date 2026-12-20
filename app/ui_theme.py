"""Shared dark card palette and lightweight widget helpers for Settings UI.

Matches the visual language of the approved Settings redesign mockup:
deep recessed inputs (#111318), shell surface (#16181D), elevated bordered
cards (#1C2028 / #2A303C), subtle pill controls (#232833 / #394252), and
consistent accent blue (#3B8EEA). Strictly ASCII, stdlib + tkinter only.
"""
from __future__ import annotations

import contextlib
import os
import tkinter as tk
from collections.abc import Callable
from typing import Any

# Core surface hierarchy
INPUT_BG = "#111318"
BG = "#16181D"
SURFACE = BG
CARD_BG = "#1C2028"
SURFACE_3 = "#232833"
SURFACE_HOVER = "#2B3240"
SIDE_BG = "#13161B"
ROW_BG = "#181C24"

# Borders & dividers
EDGE = "#2A303C"
EDGE_STRONG = "#394252"
LINE = EDGE
ROW_LINE = "#252B36"

# Text hierarchy
FG = "#E2E7EF"
FG_SOFT = "#B6BFCD"
DIM = "#8D97A6"
GROUP_FG = "#727C8E"

# Semantic accents
ACCENT = "#3B8EEA"
ACCENT_HOVER = "#53A0F5"
ACCENT_ACTIVE = "#2B74CA"
ACCENT_SOFT = "#1B293C"
ACCENT_EDGE = "#2D588A"
OK = "#38B87C"
OK_SOFT = "#172A24"
OK_FG = "#7DE2B1"
WARN_FG = "#E6A84C"
BAD = "#E06161"
BAD_SOFT = "#2B1B1E"
BAD_FG = "#FF9C9C"

# Backward-compatible aliases used by existing tabs
FIELD_BG = INPUT_BG
BUTTON_BG = SURFACE_3
BUTTON_ACTIVE = SURFACE_HOVER
ACCENT_DARK = ACCENT_SOFT

# Subtle BMP Unicode icons for the 12 grouped Settings tabs (Segoe UI safe)
NAV_ICONS: dict[str, str] = {
    "record": "\u25cf",
    "keys": "\u2318",
    "model": "\u25c8",
    "dictionary": "Aa",
    "snippets": "\u25a4",
    "commands": "\u00bb",
    "history": "\u21ba",
    "meetings": "\u25ce",
    "stats": "\u25a5",
    "look": "\u25d0",
    "connect": "\u21c4",
    "system": "\u2699",
}

_BRAND_ICON_CACHE: dict[tuple[str, int], Any] = {}


def load_brand_icon(size: int) -> Any:
    """Load and resize ``app/assets/icon.png`` for Tkinter; None on failure."""
    px_size = max(16, int(size))
    key = ("icon", px_size)
    if key in _BRAND_ICON_CACHE:
        return _BRAND_ICON_CACHE[key]
    icon_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png"
    )
    if not os.path.isfile(icon_path):
        return None
    try:
        from PIL import Image, ImageTk

        with Image.open(icon_path) as src:
            img = src.convert("RGBA").resize(
                (px_size, px_size), Image.Resampling.LANCZOS
            )
        photo = ImageTk.PhotoImage(img)
        _BRAND_ICON_CACHE[key] = photo
        return photo
    except Exception:  # noqa: BLE001 - icon is decorative
        return None


def load_brand_mark(size: int) -> Any:
    """Render the colorful particle-orbital mark inside a dark rounded squircle."""
    px_size = max(24, int(size))
    key = ("mark", px_size)
    if key in _BRAND_ICON_CACHE:
        return _BRAND_ICON_CACHE[key]
    mark_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "assets", "brand-mark.png"
    )
    if not os.path.isfile(mark_path):
        return load_brand_icon(px_size)
    try:
        from PIL import Image, ImageDraw, ImageTk

        scale = 4
        big = px_size * scale
        tile = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        draw = ImageDraw.Draw(tile)
        pad = scale
        radius = int(big * 0.24)
        draw.rounded_rectangle(
            (pad, pad, big - pad, big - pad),
            radius=radius,
            fill=(15, 20, 30, 255),
            outline=(70, 92, 120, 220),
            width=max(2, int(scale * 1.1)),
        )
        mark_dim = int(big * 0.86)
        with Image.open(mark_path) as src:
            mark = src.convert("RGBA").resize(
                (mark_dim, mark_dim), Image.Resampling.LANCZOS
            )
        offset = (big - mark_dim) // 2
        tile.alpha_composite(mark, (offset, offset))
        small = tile.resize((px_size, px_size), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(small)
        _BRAND_ICON_CACHE[key] = photo
        return photo
    except Exception:  # noqa: BLE001 - mark is decorative
        return load_brand_icon(px_size)


def make_card(
    parent: tk.Widget,
    *,
    bg: str = CARD_BG,
    border: str = EDGE,
    border_width: int = 1,
) -> tk.Frame:
    """Return a crisp 1px-bordered dark card frame."""
    return tk.Frame(
        parent,
        bg=bg,
        highlightbackground=border,
        highlightcolor=border,
        highlightthickness=border_width,
        bd=0,
    )


def style_button(
    btn: tk.Button,
    *,
    kind: str = "secondary",
    px: Callable[[float], int] | None = None,
) -> tk.Button:
    """Apply consistent mockup button styling with gentle hover feedback."""
    pad_x = px(10) if callable(px) else 10
    pad_y = px(4) if callable(px) else 4
    if kind == "primary":
        normal_bg, hover_bg, fg, border = ACCENT, ACCENT_HOVER, "#FFFFFF", ACCENT
    elif kind == "danger":
        normal_bg, hover_bg, fg, border = BAD_SOFT, "#3C2126", BAD_FG, "#6E383D"
    elif kind == "ghost":
        normal_bg, hover_bg, fg, border = SIDE_BG, SURFACE_3, FG_SOFT, EDGE
    elif kind == "accent_soft":
        normal_bg, hover_bg, fg, border = ACCENT_SOFT, "#22344C", "#A9D1FF", ACCENT_EDGE
    else:
        normal_bg, hover_bg, fg, border = SURFACE_3, SURFACE_HOVER, FG, EDGE_STRONG

    with contextlib.suppress(tk.TclError):
        btn.configure(
            bg=normal_bg,
            fg=fg,
            activebackground=hover_bg,
            activeforeground="#FFFFFF" if kind == "primary" else fg,
            disabledforeground="#5E6776",
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=ACCENT,
            cursor="hand2",
            padx=pad_x,
            pady=pad_y,
        )

        def _enter(_e: Any) -> None:
            with contextlib.suppress(tk.TclError):
                if str(btn.cget("state")) != "disabled":
                    btn.configure(bg=hover_bg)

        def _leave(_e: Any) -> None:
            with contextlib.suppress(tk.TclError):
                if str(btn.cget("state")) != "disabled":
                    btn.configure(bg=normal_bg)

        btn.bind("<Enter>", _enter, add="+")
        btn.bind("<Leave>", _leave, add="+")
    return btn


def style_entry(entry: tk.Entry, *, bg: str = INPUT_BG) -> tk.Entry:
    """Apply recessed dark entry styling with crisp border and focus ring."""
    with contextlib.suppress(tk.TclError):
        entry.configure(
            bg=bg,
            fg=FG,
            insertbackground=FG,
            disabledbackground="#181B22",
            disabledforeground="#667082",
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=EDGE,
            highlightcolor=ACCENT,
        )
    return entry


def polish_widget_tree(root: tk.Widget, *, card_bg: str = CARD_BG) -> None:
    """Upgrade flat legacy widgets inside a container to the mockup palette.

    Skips Canvas-based custom controls (toggles, brand icons) and Help '?'
    buttons (which manage their own circular badge chrome).
    """
    old_bgs = {"#16181d"}
    old_fields = {"#22262e"}
    old_lines = {"#242830"}

    def _norm(val: Any) -> str:
        return str(val or "").strip().lower()

    stack: list[tk.Widget] = list(root.winfo_children())
    while stack:
        w = stack.pop()
        with contextlib.suppress(tk.TclError):
            if hasattr(w, "_help_key") or getattr(w, "_ui_skip_polish", False):
                continue
            cls = w.winfo_class()
            if cls == "Frame":
                cur = _norm(w.cget("bg"))
                if cur in old_bgs and w.cget("highlightthickness") in (0, "0"):
                    w.configure(bg=card_bg)
                elif cur in old_lines:
                    w.configure(bg=ROW_LINE)
            elif cls == "Label":
                cur = _norm(w.cget("bg"))
                if cur in old_bgs:
                    w.configure(bg=card_bg)
                fg = _norm(w.cget("fg"))
                if fg == "#9aa3b0":
                    w.configure(fg=DIM)
                elif fg == "#d5d9e0":
                    w.configure(fg=FG)
            elif cls == "Entry":
                cur = _norm(w.cget("bg"))
                if cur in old_fields or cur in old_bgs or cur == "#111318":
                    style_entry(w)  # type: ignore[arg-type]
            elif cls == "Text":
                cur = _norm(w.cget("bg"))
                if cur in old_fields or cur in old_bgs:
                    w.configure(
                        bg=INPUT_BG,
                        fg=FG,
                        insertbackground=FG,
                        relief="flat",
                        highlightthickness=1,
                        highlightbackground=EDGE,
                        highlightcolor=ACCENT,
                    )
            elif cls == "Listbox":
                w.configure(
                    bg=INPUT_BG,
                    fg=FG,
                    selectbackground=ACCENT_SOFT,
                    selectforeground="#FFFFFF",
                    relief="flat",
                    highlightthickness=1,
                    highlightbackground=EDGE,
                    highlightcolor=ACCENT,
                )
            elif cls == "Button":
                cur = _norm(w.cget("bg"))
                if cur in {"#2e86de", "#3b8eea"}:
                    style_button(w, kind="primary")  # type: ignore[arg-type]
                elif cur in old_fields or cur in old_bgs:
                    style_button(w, kind="secondary")  # type: ignore[arg-type]
            elif cls == "Menubutton":
                w.configure(
                    bg=INPUT_BG,
                    fg=FG,
                    activebackground=SURFACE_HOVER,
                    activeforeground="#FFFFFF",
                    relief="flat",
                    highlightthickness=1,
                    highlightbackground=EDGE,
                    highlightcolor=ACCENT,
                )
                with contextlib.suppress(Exception):
                    menu = w.nametowidget(w.cget("menu"))
                    menu.configure(
                        bg=CARD_BG,
                        fg=FG,
                        activebackground=ACCENT,
                        activeforeground="#FFFFFF",
                        bd=0,
                    )
            elif cls == "Scale":
                w.configure(
                    bg=card_bg,
                    fg=FG,
                    activebackground=ACCENT,
                    troughcolor=INPUT_BG,
                    highlightthickness=0,
                )
            elif cls == "Canvas" and hasattr(w, "var") and hasattr(w, "_draw"):
                # Settings _Toggle switch: match surrounding card background.
                w.configure(bg=card_bg)
            stack.extend(w.winfo_children())
