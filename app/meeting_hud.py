"""Portrait floating Meetings HUD: rounded dark chrome matching Dictation HUD.

Lives on the main HUD Tk thread as a frameless topmost ``tk.Toplevel`` using
the same ``winfx.round_region`` corners, dark palette, slim scrollbar, and
pill-shaped buttons as the Dictation HUD. Switching back to Dictation pauses
any active meeting first, releasing the microphone cleanly so dictation never
conflicts with the meeting capture stream.
"""
from __future__ import annotations

import contextlib
import os
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

import help_links
import i18n
import meeting_notes
import meetings
import winfx

BG = "#16181D"
TEXT_BG = "#1D2027"
FIELD_BG = "#22262E"
FIELD_HOVER = "#2A2F39"
FG = "#D5D9E0"
DIM = "#7A8290"
LABEL_FG = "#9AA3B0"
PILL_BORDER = "#2D3340"
ACCENT = "#2E86DE"
ACCENT_HOVER = "#3D94EB"
REC_RED = "#E74C3C"
PAUSE_AMBER = "#F39C12"
PAUSE_HOVER = "#F5AD36"
STOP_BG = "#332226"
STOP_HOVER = "#B83B3B"
YOU_COLOR = "#3FA34D"
THEM_COLOR = "#5BE9FF"
TRACK_BG = "#272C35"
SCROLL_THUMB = "#2B313C"
SCROLL_HOVER = "#454E5E"
ERR_FG = "#F28B82"

PORTRAIT_W = 348
PORTRAIT_H = 560
CORNER_R = 14
POLL_MS = 180
LIST_REFRESH_TICKS = 10


def filter_segments(
    segments: list[meetings.MeetingSegment], query: str
) -> list[meetings.MeetingSegment]:
    """Return segments matching ``query`` (case-insensitive); empty keeps all."""
    needle = str(query or "").strip().casefold()
    if not needle:
        return list(segments)
    return [seg for seg in segments if needle in seg.text.casefold()]


def _draw_round_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    r: float,
    **kw: Any,
) -> int:
    """Draw a smooth rounded rectangle polygon onto ``canvas``."""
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


class _PillButton(tk.Canvas):
    """Rounded dark/accent pill button rendered on a ``tk.Canvas``."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Any,
        *,
        bg: str = FIELD_BG,
        hover_bg: str = FIELD_HOVER,
        fg: str = FG,
        parent_bg: str = BG,
        border_color: str = "",
        height: int = 30,
        radius: int = 10,
        padx: int = 12,
        font: tuple[Any, ...] = ("Segoe UI", 9, "bold"),
        width: int | None = None,
    ) -> None:
        self._text = text
        self._command = command
        self._bg = bg
        self._hover_bg = hover_bg
        self._fg = fg
        self._border_color = border_color
        self._radius = radius
        self._padx = padx
        self._font = font
        self._enabled = True
        self._hovered = False
        self._fixed_w = width
        super().__init__(
            parent,
            height=height,
            width=width or 80,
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
        if self._fixed_w is not None:
            return
        with contextlib.suppress(tk.TclError):
            import tkinter.font as tkfont

            fobj = tkfont.Font(font=self._font)
            tw = int(fobj.measure(self._text))
            self.configure(width=max(44, tw + self._padx * 2))

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self._fit_width()
            self._redraw()

    def set_colors(self, bg: str, hover_bg: str | None = None, fg: str | None = None) -> None:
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
        if changed:
            self._redraw()

    def set_enabled(self, enabled: bool) -> None:
        flag = bool(enabled)
        if flag != self._enabled:
            self._enabled = flag
            self.configure(cursor="hand2" if flag else "arrow")
            self._redraw()

    def _on_enter(self, _evt: Any) -> None:
        self._hovered = True
        self._redraw()

    def _on_leave(self, _evt: Any) -> None:
        self._hovered = False
        self._redraw()

    def _on_click(self, _evt: Any) -> None:
        if self._enabled and callable(self._command):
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
            fill = self._bg
            fg = self._fg
            if not self._enabled:
                fg = DIM
            elif self._hovered:
                fill = self._hover_bg
            if self._border_color:
                _draw_round_rect(
                    self, 0.5, 0.5, w - 1.0, h - 1.0, self._radius,
                    fill=fill, outline=self._border_color, width=1,
                )
            else:
                _draw_round_rect(self, 0, 0, w, h, self._radius, fill=fill, outline="")
            self.create_text(
                w / 2.0, h / 2.0, text=self._text, fill=fg, font=self._font,
            )


def _apply_dark_styles(win: tk.Misc, px: Any) -> None:
    """Apply slim dark scrollbar and combobox styles matching SettingsWindow."""
    style = ttk.Style(win)
    with contextlib.suppress(tk.TclError):
        style.theme_use("clam")
    with contextlib.suppress(tk.TclError):
        style.layout(
            "Meeting.Vertical.TScrollbar",
            [
                (  # type: ignore[list-item]
                    "Vertical.Scrollbar.trough",
                    {
                        "sticky": "ns",
                        "children": [
                            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
                        ],
                    },
                )
            ],
        )
        style.configure(
            "Meeting.Vertical.TScrollbar",
            troughcolor=TEXT_BG,
            background=SCROLL_THUMB,
            bordercolor=TEXT_BG,
            darkcolor=SCROLL_THUMB,
            lightcolor=SCROLL_THUMB,
            relief="flat",
            width=px(5),
            gripcount=0,
        )
        style.map(
            "Meeting.Vertical.TScrollbar",
            background=[("active", SCROLL_HOVER), ("pressed", ACCENT)],
        )
        style.configure(
            "Meeting.TCombobox",
            fieldbackground=FIELD_BG,
            background=FIELD_BG,
            foreground=FG,
            arrowcolor=DIM,
            bordercolor=FIELD_BG,
            darkcolor=FIELD_BG,
            lightcolor=FIELD_BG,
            relief="flat",
            padding=px(4),
        )
        style.map(
            "Meeting.TCombobox",
            fieldbackground=[("readonly", FIELD_BG)],
            foreground=[("readonly", FG)],
            background=[("active", FIELD_HOVER)],
            arrowcolor=[("active", FG)],
        )


def _make_rounded_entry(
    parent: tk.Misc,
    var: tk.StringVar,
    px: Any,
    *,
    bg: str = FIELD_BG,
    parent_bg: str = BG,
    height: int = 30,
    radius: int = 10,
    font: tuple[Any, ...] = ("Segoe UI", 9),
) -> tuple[tk.Canvas, tk.Entry]:
    """Borderless rounded pill container holding a native ``tk.Entry``."""
    wrap = tk.Canvas(parent, height=height, bg=parent_bg, highlightthickness=0, bd=0)
    entry = tk.Entry(
        wrap, textvariable=var, bg=bg, fg=FG,
        insertbackground=FG, relief="flat", bd=0,
        highlightthickness=0, font=font,
    )
    win_id = wrap.create_window(px(10), height / 2.0, window=entry, anchor="w")

    def _sync(_evt: Any = None) -> None:
        with contextlib.suppress(tk.TclError):
            w = max(20, int(wrap.winfo_width()))
            h = max(12, int(wrap.winfo_height()))
            wrap.delete("bg_pill")
            _draw_round_rect(wrap, 0, 0, w, h, radius, fill=bg, outline="", tags=("bg_pill",))
            wrap.tag_lower("bg_pill")
            wrap.coords(win_id, px(10), h / 2.0)
            wrap.itemconfigure(win_id, width=max(10, w - px(20)))

    wrap.bind("<Configure>", _sync)
    return wrap, entry


class MeetingHud:
    """Portrait floating window for live dual-stream Meetings."""

    def __init__(
        self,
        parent: tk.Misc,
        svc: Any,
        log: Any,
        *,
        on_switch_dictation: Any,
        on_open_settings: Any | None = None,
    ) -> None:
        self._parent = parent
        self.svc = svc
        self.log = log
        self._on_switch_dictation = on_switch_dictation
        self._on_open_settings = on_open_settings
        self.win: tk.Toplevel | None = None
        self._visible = False
        self._after_id: str | None = None
        self._drag_x = 0
        self._drag_y = 0
        self._selected_id = ""
        self._meeting_map: dict[str, str] = {}
        self._rendered_sig: tuple[str, int, int, str] = ("", -1, -1, "")
        self._folder_cache: dict[str, str] = {}
        self._stopping = False
        self._busy = False
        self._tick_n = 0
        self._pos: tuple[int, int] | None = None
        self._widgets: dict[str, Any] = {}

    def _tr(self, key: str, **kw: Any) -> str:
        return str(self.svc.tr(key, **kw))

    def _px(self, n: float) -> int:
        target = self.win if self.win is not None else self._parent
        return int(round(n * winfx.dpi_factor(target)))

    def is_visible(self) -> bool:
        return self._visible and self.win is not None

    def show(self) -> None:
        """Open (or raise) the portrait Meetings HUD on the Tk thread."""
        if self.win is None or not self.win.winfo_exists():
            self._build()
        win = self.win
        if win is None:
            return
        alpha = max(0.55, min(1.0, float(self.svc.cfg.get("hud_alpha", 0.94) or 0.94)))
        with contextlib.suppress(tk.TclError):
            win.attributes("-alpha", alpha)
        self._visible = True
        self._place_window()
        win.deiconify()
        win.lift()
        with contextlib.suppress(Exception):
            winfx.round_region(win, self._px(CORNER_R))
        self._refresh_meeting_choices()
        self._tick()

    def hide(self) -> None:
        """Hide the portrait Meetings HUD and cancel polling."""
        self._visible = False
        if self._after_id is not None and self.win is not None:
            with contextlib.suppress(tk.TclError):
                self.win.after_cancel(self._after_id)
            self._after_id = None
        if self.win is not None and self.win.winfo_exists():
            with contextlib.suppress(tk.TclError):
                self._pos = (self.win.winfo_x(), self.win.winfo_y())
                self.win.withdraw()

    def destroy(self) -> None:
        self.hide()
        if self.win is not None and self.win.winfo_exists():
            with contextlib.suppress(tk.TclError):
                self.win.destroy()
        self.win = None

    def _place_window(self) -> None:
        win = self.win
        if win is None:
            return
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        w = min(self._px(PORTRAIT_W), max(1, sw - self._px(28)))
        h = min(self._px(PORTRAIT_H), max(1, sh - self._px(48)))
        if self._pos is not None:
            x, y = self._pos
        else:
            x = max(20, sw - w - self._px(28))
            y = max(20, (sh - h) // 2)
        win.geometry(f"{w}x{h}+{x}+{y}")

    def _build(self) -> None:
        win = tk.Toplevel(self._parent)
        self.win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=BG)
        px = self._px
        _apply_dark_styles(win, px)

        # Frameless rounded container matching the Dictation HUD (no boxy outline).
        outer = tk.Frame(win, bg=BG, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True)

        # -- Header (draggable) ----------------------------------------------
        head = tk.Frame(outer, bg=BG)
        head.pack(side="top", fill="x", padx=px(12), pady=(px(12), px(8)))

        back_btn = _PillButton(
            head, self._tr("mhud.back_dictation"), self._switch_back,
            bg=FIELD_BG, hover_bg=FIELD_HOVER, fg=FG,
            height=px(28), radius=px(14), padx=px(11),
            font=("Segoe UI", 9, "bold"),
        )
        back_btn.pack(side="left")

        status_dot = tk.Canvas(head, width=px(12), height=px(12), bg=BG, highlightthickness=0)
        dot_id = status_dot.create_oval(px(1), px(1), px(11), px(11), fill=ACCENT, outline="")
        status_dot.pack(side="left", padx=(px(10), px(5)))

        clock_lbl = tk.Label(
            head, text="00:00", font=("Consolas", 10, "bold"),
            fg=FG, bg=BG, anchor="w",
        )
        clock_lbl.pack(side="left")

        close_lbl = tk.Label(head, text="\u2715", font=("Segoe UI", 11), fg=DIM, bg=BG, cursor="hand2")
        close_lbl.pack(side="right", padx=(px(4), 0))
        close_lbl.bind("<Button-1>", lambda _e: self._switch_back())
        close_lbl.bind("<Enter>", lambda _e: close_lbl.configure(fg=FG))
        close_lbl.bind("<Leave>", lambda _e: close_lbl.configure(fg=DIM))

        open_settings = self._on_open_settings
        if callable(open_settings):
            def _open_gear(_e: Any) -> None:
                open_settings()

            gear_lbl = tk.Label(head, text="\u2699", font=("Segoe UI", 11), fg=DIM, bg=BG, cursor="hand2")
            gear_lbl.pack(side="right", padx=(px(2), px(6)))
            gear_lbl.bind("<Button-1>", _open_gear)
            gear_lbl.bind("<Enter>", lambda _e: gear_lbl.configure(fg=FG))
            gear_lbl.bind("<Leave>", lambda _e: gear_lbl.configure(fg=DIM))

        help_btn = help_links.make_help_button(
            head,
            "meetings",
            lambda: i18n.resolve(getattr(self.svc, "cfg", {}) or {}),
            self._px,
            bg=BG,
            fg=DIM,
        )
        help_btn.pack(side="right", padx=(px(2), px(4)))

        for wdg in (head, clock_lbl, status_dot):
            wdg.bind("<ButtonPress-1>", self._start_drag)
            wdg.bind("<B1-Motion>", self._do_drag)

        # -- Bottom pinned bar (packed FIRST so it is never clipped) ---------
        act_row = tk.Frame(outer, bg=BG)
        act_row.pack(side="bottom", fill="x", padx=px(12), pady=(px(4), px(12)))
        for idx, (key, cmd) in enumerate((
            ("mhud.md", lambda: self._export("md")),
            ("mhud.srt", lambda: self._export("srt")),
            ("mhud.notes", self._build_notes),
            ("mhud.folder", self._open_folder),
        )):
            pill = _PillButton(
                act_row, self._tr(key), cmd,
                bg=FIELD_BG, hover_bg=FIELD_HOVER, fg=FG,
                border_color=PILL_BORDER,
                height=px(26), radius=px(13), padx=px(8),
                font=("Segoe UI", 8, "bold"),
            )
            pad_r = 0 if idx == 3 else px(5)
            pill.pack(side="left", fill="x", expand=True, padx=(0, pad_r))

        v_pick = tk.StringVar(value="")
        picker_row = tk.Frame(outer, bg=BG)
        picker_row.pack(side="bottom", fill="x", padx=px(12), pady=(px(2), px(4)))
        picker = ttk.Combobox(
            picker_row, textvariable=v_pick, state="readonly",
            style="Meeting.TCombobox", font=("Segoe UI", 9),
        )
        picker.pack(fill="x")
        picker.bind("<<ComboboxSelected>>", self._on_pick_meeting)
        with contextlib.suppress(tk.TclError):
            win.option_add("*TCombobox*Listbox.background", FIELD_BG)
            win.option_add("*TCombobox*Listbox.foreground", FG)
            win.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
            win.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")

        # -- Rounded dual-channel audio meters card (auto-height for any DPI) -
        meters_card = tk.Canvas(outer, height=px(66), bg=BG, highlightthickness=0, bd=0)
        meters_card.pack(side="top", fill="x", padx=px(12), pady=(0, px(8)))
        meters_inner = tk.Frame(meters_card, bg=TEXT_BG, bd=0)
        mc_win = meters_card.create_window(0, 0, window=meters_inner, anchor="nw")

        def _sync_meters(_evt: Any = None) -> None:
            with contextlib.suppress(tk.TclError):
                w = max(20, int(meters_card.winfo_width()))
                req_h = max(px(48), int(meters_inner.winfo_reqheight()))
                target_h = req_h + px(16)
                if int(meters_card.cget("height") or 0) != target_h:
                    meters_card.configure(height=target_h)
                h = max(target_h, int(meters_card.winfo_height()))
                meters_card.delete("card_bg")
                _draw_round_rect(meters_card, 0, 0, w, h, px(11), fill=TEXT_BG, outline="", tags=("card_bg",))
                meters_card.tag_lower("card_bg")
                meters_card.coords(mc_win, px(12), px(8))
                meters_card.itemconfigure(mc_win, width=max(10, w - px(24)), height=req_h)

        meters_card.bind("<Configure>", _sync_meters)
        meters_inner.bind("<Configure>", _sync_meters)

        def _make_meter(label_key: str) -> tk.Canvas:
            row = tk.Frame(meters_inner, bg=TEXT_BG)
            row.pack(fill="x", pady=px(2))
            tk.Label(
                row, text=self._tr(label_key), font=("Segoe UI", 9, "bold"),
                fg=FG, bg=TEXT_BG, width=4, anchor="w",
            ).pack(side="left")
            bar = tk.Canvas(row, height=px(8), bg=TEXT_BG, highlightthickness=0, bd=0)
            bar.pack(side="left", fill="x", expand=True, padx=(px(4), 0))
            return bar

        bar_you = _make_meter("meetings.speaker_you")
        bar_them = _make_meter("meetings.speaker_them")

        # -- Rounded title field + pill primary controls ---------------------
        v_title = tk.StringVar(value="")
        title_row = tk.Frame(outer, bg=BG)
        title_row.pack(side="top", fill="x", padx=px(12), pady=(0, px(8)))
        tk.Label(
            title_row, text=self._tr("meetings.title_label"),
            font=("Segoe UI", 8), fg=LABEL_FG, bg=BG,
        ).pack(side="left", padx=(0, px(8)))
        title_wrap, _title_entry = _make_rounded_entry(
            title_row, v_title, px, height=px(30), radius=px(12),
        )
        title_wrap.pack(side="left", fill="x", expand=True)

        ctrl_btns = tk.Frame(outer, bg=BG)
        ctrl_btns.pack(side="top", fill="x", padx=px(12), pady=(0, px(6)))

        primary_btn = _PillButton(
            ctrl_btns, self._tr("meetings.start_btn"), self._on_primary,
            bg=ACCENT, hover_bg=ACCENT_HOVER, fg="#FFFFFF",
            height=px(34), radius=px(17), padx=px(16),
            font=("Segoe UI", 9, "bold"),
        )
        primary_btn.pack(side="left", fill="x", expand=True, padx=(0, px(8)))

        stop_btn = _PillButton(
            ctrl_btns, self._tr("mhud.stop_btn"), self._on_stop,
            bg=STOP_BG, hover_bg=STOP_HOVER, fg=FG,
            height=px(34), radius=px(17), padx=px(16),
            font=("Segoe UI", 9, "bold"),
        )
        stop_btn.set_enabled(False)
        stop_btn.pack(side="left")

        info_lbl = tk.Label(
            outer, text="", font=("Segoe UI", 8), fg=DIM, bg=BG,
            anchor="w", justify="left", wraplength=px(PORTRAIT_W - 28),
        )
        info_lbl.pack(side="top", fill="x", padx=px(12), pady=(0, px(4)))

        # -- Rounded search box ----------------------------------------------
        v_search = tk.StringVar(value="")
        search_row = tk.Frame(outer, bg=BG)
        search_row.pack(side="top", fill="x", padx=px(12), pady=(0, px(8)))
        tk.Label(
            search_row, text=self._tr("mhud.search_label"),
            font=("Segoe UI", 8), fg=LABEL_FG, bg=BG,
        ).pack(side="left", padx=(0, px(8)))
        search_wrap, _search_entry = _make_rounded_entry(
            search_row, v_search, px, height=px(28), radius=px(14),
        )
        search_wrap.pack(side="left", fill="x", expand=True)
        v_search.trace_add("write", lambda *_a: self._force_rerender())

        # -- Rounded vertical transcript feed with dark slim scrollbar -------
        feed_card = tk.Canvas(outer, bg=BG, highlightthickness=0, bd=0)
        feed_card.pack(side="top", fill="both", expand=True, padx=px(12), pady=(0, px(6)))
        feed_inner = tk.Frame(feed_card, bg=TEXT_BG, bd=0)
        fc_win = feed_card.create_window(0, 0, window=feed_inner, anchor="nw")

        def _sync_feed_card(_evt: Any = None) -> None:
            with contextlib.suppress(tk.TclError):
                w = max(20, int(feed_card.winfo_width()))
                h = max(20, int(feed_card.winfo_height()))
                feed_card.delete("feed_bg")
                _draw_round_rect(feed_card, 0, 0, w, h, px(12), fill=TEXT_BG, outline="", tags=("feed_bg",))
                feed_card.tag_lower("feed_bg")
                feed_card.coords(fc_win, px(8), px(8))
                feed_card.itemconfigure(fc_win, width=max(10, w - px(16)), height=max(10, h - px(16)))

        feed_card.bind("<Configure>", _sync_feed_card)

        feed = tk.Text(
            feed_inner, bg=TEXT_BG, fg=FG, relief="flat", bd=0,
            highlightthickness=0, wrap="word",
            font=("Segoe UI", 9), padx=px(4), pady=px(2), state="disabled",
            insertbackground=FG,
        )
        feed.tag_configure("you", foreground=YOU_COLOR, font=("Segoe UI", 9, "bold"))
        feed.tag_configure("them", foreground=THEM_COLOR, font=("Segoe UI", 9, "bold"))
        feed.tag_configure("time", foreground=DIM, font=("Segoe UI", 9))
        feed.tag_configure("hit", background="#3D4C66", foreground="white")
        scroll = ttk.Scrollbar(
            feed_inner, orient="vertical", command=feed.yview,
            style="Meeting.Vertical.TScrollbar",
        )
        feed.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", padx=(px(4), 0))
        feed.pack(side="left", fill="both", expand=True)

        self._widgets = {
            "status_dot": status_dot,
            "dot_id": dot_id,
            "clock_lbl": clock_lbl,
            "bar_you": bar_you,
            "bar_them": bar_them,
            "v_title": v_title,
            "primary_btn": primary_btn,
            "stop_btn": stop_btn,
            "info_lbl": info_lbl,
            "v_search": v_search,
            "feed": feed,
            "v_pick": v_pick,
            "picker": picker,
        }
        with contextlib.suppress(Exception):
            winfx.round_region(win, px(CORNER_R))
            winfx.keep_round_region(win, px(CORNER_R))
            winfx.hide_from_taskbar(win)

    def _start_drag(self, event: tk.Event[Any]) -> None:
        self._drag_x = int(event.x_root)
        self._drag_y = int(event.y_root)

    def _do_drag(self, event: tk.Event[Any]) -> None:
        if self.win is None:
            return
        dx = int(event.x_root) - self._drag_x
        dy = int(event.y_root) - self._drag_y
        self._drag_x = int(event.x_root)
        self._drag_y = int(event.y_root)
        x = self.win.winfo_x() + dx
        y = self.win.winfo_y() + dy
        self._pos = (x, y)
        self.win.geometry(f"+{x}+{y}")

    def _set_info(self, text: str, color: str = DIM) -> None:
        lbl = self._widgets.get("info_lbl")
        if lbl is not None:
            with contextlib.suppress(tk.TclError):
                lbl.configure(text=text, fg=color)

    def _store(self) -> meetings.MeetingStore:
        return meetings.MeetingStore(meetings.meetings_dir(self.svc.cfg))

    def _switch_back(self) -> None:
        """Auto-pause any active recording so Dictation gets the mic cleanly."""
        st = self._meeting_status()
        if st.get("active") and not st.get("paused"):
            pauser = getattr(self.svc, "pause_meeting", None)
            if callable(pauser):
                with contextlib.suppress(Exception):
                    pauser()
        self.hide()
        if callable(self._on_switch_dictation):
            self._on_switch_dictation()

    def _meeting_status(self) -> dict[str, Any]:
        getter = getattr(self.svc, "meeting_status", None)
        if callable(getter):
            with contextlib.suppress(Exception):
                return dict(getter())
        return {"active": False, "paused": False, "elapsed_s": 0.0}

    def _post_ui(self, fn: Any) -> None:
        win = self.win
        if win is None:
            return
        with contextlib.suppress(tk.TclError, RuntimeError):
            win.after(0, fn)

    def _on_primary(self) -> None:
        if self._busy or self._stopping:
            return
        st = self._meeting_status()
        primary: _PillButton = self._widgets["primary_btn"]
        if not st.get("active"):
            if not self.svc.cfg.get("meetings_enabled", False):
                self.svc.cfg["meetings_enabled"] = True
                setter = getattr(self.svc, "apply_settings", None)
                if callable(setter):
                    with contextlib.suppress(Exception):
                        setter(dict(self.svc.cfg))
            title = str(self._widgets["v_title"].get() or "").strip()
            starter = getattr(self.svc, "start_meeting", None)
            if not callable(starter):
                self._set_info(self._tr("meetings.unavailable"), ERR_FG)
                return
            self._busy = True
            primary.set_enabled(False)

            def _start_worker() -> None:
                res: dict[str, Any] = {"ok": False}
                err_msg = ""
                try:
                    out = starter(title=title)
                    if isinstance(out, dict):
                        res = out
                except Exception as exc:  # noqa: BLE001
                    err_msg = str(exc)

                def _done() -> None:
                    self._busy = False
                    if self.win is None or not self.win.winfo_exists():
                        return
                    primary.set_enabled(True)
                    if err_msg or not res.get("ok"):
                        self._set_info(
                            err_msg or str(res.get("error") or self._tr("meetings.start_failed")),
                            ERR_FG,
                        )
                        return
                    self._selected_id = str(res.get("meeting_id") or "")
                    warn = str(res.get("them_error") or "")
                    self._set_info(
                        self._tr("meetings.mic_only_warn", error=warn) if warn else self._tr("meetings.started_ok"),
                        PAUSE_AMBER if warn else YOU_COLOR,
                    )
                    self._refresh_meeting_choices()
                    self._force_rerender()

                self._post_ui(_done)

            threading.Thread(target=_start_worker, daemon=True).start()
            return

        if st.get("paused"):
            resumer = getattr(self.svc, "resume_meeting", None)
            if not callable(resumer):
                self._set_info(self._tr("meetings.start_failed"), ERR_FG)
                return
            self._busy = True
            primary.set_enabled(False)

            def _resume_worker() -> None:
                res: dict[str, Any] = {"ok": False}
                err_msg = ""
                try:
                    out = resumer()
                    if isinstance(out, dict):
                        res = out
                except Exception as exc:  # noqa: BLE001
                    err_msg = str(exc)

                def _done() -> None:
                    self._busy = False
                    if self.win is None or not self.win.winfo_exists():
                        return
                    primary.set_enabled(True)
                    if err_msg or not res.get("ok"):
                        self._set_info(
                            err_msg or str(res.get("error") or self._tr("meetings.start_failed")),
                            ERR_FG,
                        )
                    else:
                        self._set_info(self._tr("mhud.resumed_ok"), YOU_COLOR)

                self._post_ui(_done)

            threading.Thread(target=_resume_worker, daemon=True).start()
        else:
            pauser = getattr(self.svc, "pause_meeting", None)
            if not callable(pauser):
                return
            self._busy = True
            primary.set_enabled(False)

            def _pause_worker() -> None:
                err_msg = ""
                try:
                    pauser()
                except Exception as exc:  # noqa: BLE001
                    err_msg = str(exc)

                def _done() -> None:
                    self._busy = False
                    if self.win is None or not self.win.winfo_exists():
                        return
                    primary.set_enabled(True)
                    if err_msg:
                        self._set_info(err_msg, ERR_FG)
                    else:
                        self._set_info(self._tr("mhud.paused_ok"), PAUSE_AMBER)

                self._post_ui(_done)

            threading.Thread(target=_pause_worker, daemon=True).start()

    def _on_stop(self) -> None:
        if self._stopping:
            return
        stopper = getattr(self.svc, "stop_meeting", None)
        if not callable(stopper):
            return
        self._stopping = True
        self._widgets["stop_btn"].set_enabled(False)
        self._widgets["primary_btn"].set_enabled(False)
        self._set_info(self._tr("meetings.stopping"), DIM)

        def _worker() -> None:
            res: dict[str, Any] = {}
            err_msg = ""
            try:
                out = stopper()
                if isinstance(out, dict):
                    res = out
            except Exception as exc:  # noqa: BLE001
                err_msg = str(exc)

            def _done() -> None:
                self._stopping = False
                if self.win is None or not self.win.winfo_exists():
                    return
                self._widgets["primary_btn"].set_enabled(True)
                if err_msg:
                    self._set_info(err_msg, ERR_FG)
                else:
                    mid = str(res.get("meeting_id") or "")
                    if mid:
                        self._selected_id = mid
                    self._set_info(self._tr("meetings.stopped_ok"), YOU_COLOR)
                self._refresh_meeting_choices()
                self._force_rerender()

            self._post_ui(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_meeting_choices(self) -> None:
        picker = self._widgets.get("picker")
        if picker is None:
            return
        items = self._store().list_meetings()
        labels: list[str] = []
        mapping: dict[str, str] = {}
        for rec in items[:40]:
            stamp = time.strftime("%m-%d %H:%M", time.localtime(rec.started_at)) if rec.started_at > 0 else ""
            title = rec.title.strip() or rec.meeting_id
            label = f"{stamp}  {title}".strip()
            if label in mapping:
                label = f"{label} ({rec.meeting_id[:4]})"
            mapping[label] = rec.meeting_id
            labels.append(label)
        self._meeting_map = mapping
        picker.configure(values=labels)
        if not self._selected_id and items:
            self._selected_id = items[0].meeting_id
        if self._selected_id:
            for lbl, mid in mapping.items():
                if mid == self._selected_id:
                    self._widgets["v_pick"].set(lbl)
                    break

    def _on_pick_meeting(self, _evt: Any = None) -> None:
        label = str(self._widgets["v_pick"].get() or "")
        mid = self._meeting_map.get(label, "")
        if mid:
            self._selected_id = mid
            self._force_rerender()

    def _force_rerender(self) -> None:
        self._rendered_sig = ("", -1, -1, "")
        self._render_feed()

    def _transcript_stat(self, mid: str) -> tuple[int, int]:
        if not mid:
            return (-1, -1)
        folder = self._folder_cache.get(mid)
        if not folder or not os.path.isdir(folder):
            resolved = self._store()._folder_for_id(mid)
            if resolved:
                self._folder_cache[mid] = resolved
                folder = resolved
            else:
                return (-1, -1)
        tr_path = os.path.join(folder, "transcript.jsonl")
        try:
            st = os.stat(tr_path)
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return (0, 0)

    def _draw_meter(self, canvas: tk.Canvas, level: float, color: str) -> None:
        with contextlib.suppress(tk.TclError):
            w = max(8, int(canvas.winfo_width()))
            h = max(4, int(canvas.winfo_height()))
            r = h / 2.0
            canvas.delete("all")
            _draw_round_rect(canvas, 0, 0, w, h, r, fill=TRACK_BG, outline="")
            fill_w = int(round(max(0.0, min(1.0, level)) * w))
            if fill_w >= h:
                _draw_round_rect(canvas, 0, 0, fill_w, h, r, fill=color, outline="")
            elif fill_w > 0:
                canvas.create_oval(0, 0, fill_w, h, fill=color, outline="")

    def _render_feed(self) -> None:
        feed: tk.Text | None = self._widgets.get("feed")
        if feed is None:
            return
        query = str(self._widgets["v_search"].get() or "")
        mid = self._selected_id
        mtime_ns, size = self._transcript_stat(mid)
        needle = query.strip().casefold()
        sig = (mid, mtime_ns, size, needle)
        if sig == self._rendered_sig:
            return
        rec = self._store().load_meeting(mid) if mid else None
        segs = rec.segments if rec is not None else []
        self._rendered_sig = sig
        shown = filter_segments(segs, query)
        with contextlib.suppress(tk.TclError):
            feed.configure(state="normal")
            feed.delete("1.0", "end")
            if not shown:
                msg = self._tr("mhud.no_matches") if needle else self._tr("meetings.no_segments")
                feed.insert("end", msg, ("time",))
            else:
                for seg in shown:
                    spk_tag = "you" if seg.speaker == "you" else "them"
                    spk_lbl = self._tr("meetings.speaker_you" if seg.speaker == "you" else "meetings.speaker_them")
                    feed.insert("end", f"[{meetings.format_clock(seg.start_s)}] ", ("time",))
                    feed.insert("end", f"{spk_lbl}: ", (spk_tag,))
                    text = seg.text.strip()
                    if needle:
                        low = text.casefold()
                        pos = 0
                        while True:
                            idx = low.find(needle, pos)
                            if idx < 0:
                                feed.insert("end", text[pos:])
                                break
                            if idx > pos:
                                feed.insert("end", text[pos:idx])
                            feed.insert("end", text[idx: idx + len(needle)], ("hit",))
                            pos = idx + len(needle)
                        feed.insert("end", "\n\n")
                    else:
                        feed.insert("end", text + "\n\n")
                if not needle:
                    feed.see("end")
            feed.configure(state="disabled")

    def _export(self, fmt: str) -> None:
        if not self._selected_id or self.win is None:
            return
        rec = self._store().load_meeting(self._selected_id)
        if rec is None:
            return
        ext = f".{fmt}"
        path = filedialog.asksaveasfilename(
            parent=self.win,
            defaultextension=ext,
            initialfile=f"meeting_{self._selected_id}{ext}",
            filetypes=[(fmt.upper(), f"*{ext}"), ("All files", "*.*")],
        )
        if not path:
            return
        content = meetings.export_markdown(rec) if fmt == "md" else meetings.export_srt(rec)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
            self._set_info(self._tr("meetings.exported_ok", path=os.path.basename(path)), YOU_COLOR)
        except OSError as exc:
            messagebox.showerror(self._tr("tabs.meetings"), str(exc), parent=self.win)

    def _build_notes(self) -> None:
        if not self._selected_id or self.win is None:
            return
        rec = self._store().load_meeting(self._selected_id)
        if rec is None:
            return
        import meetings_ui

        writer = meetings_ui.writer_value_from_cfg(self.svc.cfg)
        if writer == "off":
            self._set_info(self._tr("meetings.notes_off"), DIM)
            return
        self._set_info(self._tr("meetings.notes_working"), DIM)

        def _worker() -> None:
            err_msg = ""
            notes = None
            try:
                local = meeting_notes.build_local_notes(rec)
                notes = (
                    meeting_notes.summarize_with_opencode(rec, self.svc.cfg, local_fallback=local)
                    if writer == "opencode"
                    else local
                )
                meeting_notes.save_notes(rec.folder, notes)
            except OSError as exc:
                err_msg = str(exc)

            def _done() -> None:
                if self.win is None or not self.win.winfo_exists():
                    return
                if err_msg or notes is None:
                    self._set_info(err_msg or self._tr("meetings.unavailable"), ERR_FG)
                else:
                    self._set_info(self._tr("meetings.notes_done", writer=notes.writer), YOU_COLOR)

            self._post_ui(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _open_folder(self) -> None:
        target = meetings.meetings_dir(self.svc.cfg)
        if self._selected_id:
            rec = self._store().load_meeting(self._selected_id)
            if rec is not None and os.path.isdir(rec.folder):
                target = rec.folder
        os.makedirs(target, exist_ok=True)
        opener = getattr(os, "startfile", None)
        if callable(opener):
            with contextlib.suppress(OSError):
                opener(target)

    def _tick(self) -> None:
        if not self._visible or self.win is None or not self.win.winfo_exists():
            return
        st = self._meeting_status()
        active = bool(st.get("active"))
        paused = bool(st.get("paused"))
        dot_c = self._widgets["status_dot"]
        dot_id = self._widgets["dot_id"]
        primary: _PillButton = self._widgets["primary_btn"]
        stop_btn: _PillButton = self._widgets["stop_btn"]
        if active and not paused:
            dot_c.itemconfigure(dot_id, fill=REC_RED)
            if not self._busy and not self._stopping:
                primary.set_text(self._tr("mhud.pause_btn"))
                primary.set_colors(PAUSE_AMBER, PAUSE_HOVER, "#16181D")
            stop_btn.set_enabled(not self._stopping)
            mid = str(st.get("meeting_id") or "")
            if mid:
                self._selected_id = mid
        elif active and paused:
            dot_c.itemconfigure(dot_id, fill=PAUSE_AMBER)
            if not self._busy and not self._stopping:
                primary.set_text(self._tr("mhud.resume_btn"))
                primary.set_colors(ACCENT, ACCENT_HOVER, "#FFFFFF")
            stop_btn.set_enabled(not self._stopping)
        else:
            dot_c.itemconfigure(dot_id, fill=ACCENT)
            if not self._busy and not self._stopping:
                primary.set_text(self._tr("meetings.start_btn"))
                primary.set_colors(ACCENT, ACCENT_HOVER, "#FFFFFF")
            stop_btn.set_enabled(False)

        self._widgets["clock_lbl"].configure(text=meetings.format_clock(float(st.get("elapsed_s") or 0.0)))
        self._draw_meter(self._widgets["bar_you"], float(st.get("you_level") or 0.0), YOU_COLOR)
        self._draw_meter(self._widgets["bar_them"], float(st.get("them_level") or 0.0), THEM_COLOR)
        self._render_feed()
        self._tick_n += 1
        if self._tick_n % LIST_REFRESH_TICKS == 0 and active:
            self._refresh_meeting_choices()
        self._after_id = self.win.after(POLL_MS, self._tick)
