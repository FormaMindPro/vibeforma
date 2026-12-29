"""Inline online-help links and compact '?' button factory for Settings UI.

All routes point to documented pages and explicit anchors in the published
documentation site. This module stays strictly ASCII and has zero runtime
dependencies beyond the Python standard library and tkinter.
"""
from __future__ import annotations

import contextlib
import tkinter as tk
import webbrowser
from collections.abc import Callable
from typing import Any

BASE_URL = "https://vibeforma.pro"
DEFAULT_ROUTE = "settings-reference/"

BG_DEFAULT = "#16181D"
FG_DEFAULT = "#B6BFCD"
BADGE_BG = "#232833"
BADGE_BORDER = "#394252"
HOVER_BG = "#1B293C"
HOVER_BORDER = "#3B8EEA"
HOVER_FG = "#FFFFFF"
ACTIVE_FG = "#53A0F5"
TIP_BG = "#101319"
TIP_FG = "#E2E7EF"
TIP_BORDER = "#394252"

HELP_ROUTES: dict[str, str] = {
    # Tab headers
    "record": "settings-reference/#recording",
    "keys": "hotkeys/",
    "model": "models/",
    "connect": "local-api/",
    "system": "settings-reference/#system",
    # Recording tab
    "record_source": "settings-reference/#record-source",
    "record_folder": "settings-reference/#record-folder",
    "record_quality": "settings-reference/#record-quality",
    "record_pauses": "settings-reference/#record-pauses",
    "record_sound": "settings-reference/#record-sound",
    "record_text_rules": "settings-reference/#record-text-rules",
    # Hotkeys tab
    "keys_dictation": "hotkeys/#dictation",
    "keys_panel": "hotkeys/#panel",
    "keys_paste": "hotkeys/#paste",
    "keys_settings": "hotkeys/#settings",
    "keys_history": "hotkeys/#history",
    # Model & language tab
    "model_lang": "models/#language",
    "model_engine": "models/#engine",
    "model_manager": "models/#manager",
    "model_others": "models/#others",
    "model_local": "models/#local",
    "model_gigaam": "models/#gigaam",
    "model_tinyasr": "models/#tinyasr",
    "model_updates": "models/#updates",
    # Dictionary & profiles tab
    "dictionary": "dictionary/#terms",
    "dictionary_frequent": "dictionary/#frequent",
    "profiles": "dictionary/#profiles",
    # Dedicated tabs
    "snippets": "snippets/",
    "commands": "dictation/#commands",
    "history": "history/",
    "meetings": "settings-reference/#meetings",
    "stats": "statistics/",
    "look_panel": "interface/",
    # Connection tab
    "connect_forms": "local-api/#forms",
    "connect_ai": "local-api/#ai",
    "connect_external_asr": "settings-reference/#external-asr",
    "connect_opencode": "settings-reference/#opencode",
    "connect_preview": "settings-reference/#preview",
    "connect_annotate": "settings-reference/#annotate",
    # System tab
    "system_paste": "settings-reference/#paste",
    "system_startup": "settings-reference/#startup",
    "system_hook": "settings-reference/#hook",
    "system_transform": "settings-reference/#transform",
    "system_updates": "settings-reference/#updates",
}


def help_url(key: str, lang: str = "en") -> str:
    """Resolve a help route key and UI language into a full docs URL."""
    route = HELP_ROUTES.get(str(key or "").strip(), DEFAULT_ROUTE)
    norm = str(lang or "").strip().lower()
    prefix = "/ru/" if norm.startswith("ru") else "/"
    return f"{BASE_URL}{prefix}{route}"


class _UrlTooltip:
    """Lightweight delayed hover tooltip that cleans up all Tk timers."""

    def __init__(self, widget: tk.Widget, text_getter: Callable[[], str], delay_ms: int = 450):
        self._widget = widget
        self._text_getter = text_getter
        self._delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip: tk.Toplevel | None = None

        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _cancel(self) -> None:
        if self._after_id is not None:
            with contextlib.suppress(tk.TclError):
                self._widget.after_cancel(self._after_id)
            self._after_id = None

    def _schedule(self, _event: Any = None) -> None:
        self._cancel()
        with contextlib.suppress(tk.TclError):
            self._after_id = self._widget.after(self._delay_ms, self._show)

    def _show(self) -> None:
        self._after_id = None
        try:
            if not self._widget.winfo_exists():
                return
            text = self._text_getter()
            if not text:
                return
            tip = tk.Toplevel(self._widget)
            tip.wm_overrideredirect(True)
            with contextlib.suppress(tk.TclError):
                tip.wm_attributes("-topmost", True)
            label = tk.Label(
                tip,
                text=text,
                font=("Segoe UI", 8),
                bg=TIP_BG,
                fg=TIP_FG,
                relief="solid",
                borderwidth=1,
                highlightthickness=1,
                highlightbackground=TIP_BORDER,
                padx=6,
                pady=3,
            )
            label.pack()
            x = self._widget.winfo_rootx() + self._widget.winfo_width() // 2
            y = self._widget.winfo_rooty() + self._widget.winfo_height() + 4
            tip.wm_geometry(f"+{x}+{y}")
            self._tip = tip
        except tk.TclError:
            self._hide()

    def _hide(self, _event: Any = None) -> None:
        self._cancel()
        if self._tip is not None:
            with contextlib.suppress(tk.TclError):
                self._tip.destroy()
            self._tip = None


def make_help_button(
    parent: Any,
    key: str,
    lang_getter: Callable[[], str],
    px: Callable[[float], int],
    *,
    bg: str | None = None,
    fg: str | None = None,
    open_url: Callable[[str], Any] | None = None,
) -> tk.Button:
    """Create a subtle circular '?' button that opens the matching docs URL."""
    _ = (bg, fg)
    opener = open_url if callable(open_url) else webbrowser.open

    def _resolve() -> str:
        lang = "en"
        if callable(lang_getter):
            with contextlib.suppress(Exception):
                lang = str(lang_getter() or "en")
        return help_url(key, lang)

    def _open() -> str:
        url = _resolve()
        with contextlib.suppress(Exception):
            opener(url)
        return url

    btn = tk.Button(
        parent,
        text="?",
        command=_open,
        font=("Segoe UI", 8, "bold"),
        bg=BADGE_BG,
        fg=FG_DEFAULT,
        activebackground=HOVER_BG,
        activeforeground=ACTIVE_FG,
        relief="flat",
        borderwidth=0,
        highlightthickness=1,
        highlightbackground=BADGE_BORDER,
        highlightcolor=HOVER_BORDER,
        width=2,
        padx=max(1, px(2)),
        pady=0,
        cursor="hand2",
        takefocus=False,
    )
    btn.bind(
        "<Enter>",
        lambda _e: btn.configure(
            bg=HOVER_BG, fg=HOVER_FG, highlightbackground=HOVER_BORDER
        ),
        add="+",
    )
    btn.bind(
        "<Leave>",
        lambda _e: btn.configure(
            bg=BADGE_BG, fg=FG_DEFAULT, highlightbackground=BADGE_BORDER
        ),
        add="+",
    )
    btn._help_key = key  # type: ignore[attr-defined]
    btn._help_tooltip = _UrlTooltip(btn, _resolve)  # type: ignore[attr-defined]
    return btn
