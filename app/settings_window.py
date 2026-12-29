"""Settings dialog (tkinter Toplevel) — lives on the HUD main thread.

Localized through i18n (en/ru shipped). A sidebar of twelve sections
(Recording / Hotkeys / Model & language / Dictionary / Snippets /
Voice commands / History / Meetings / Statistics / Appearance /
Connection / System) keeps the window compact no matter how many
settings land. The model tab switches models through a progress dialog (download ->
load -> remove old on request). Dictionary, snippets and history are local:
no cloud, no account.
"""
import contextlib
import ctypes
import gc
import os
import shutil
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import archive as archive_mod
import commands_ui
import dictionary
import dictlearn
import engine_catalog
import external_asr
import help_links
import history
import hook
import i18n
import meetings_ui
import model_catalog
import model_folders
import model_store
import onboarding
import opencode_client
import snippets
import snippets_ui
import stats_ui
import sys_metrics
import system_recording
import textclean
import textrules
import ui_theme
import update_control
import window_layout
import winfx
from config import (
    DATA_DIR,
    DEFAULT_MODEL,
    DEFAULTS,
    INSTALL_DIR,
    LANG_NAMES,
    LANGS,
    MAX_APP_PROFILES,
    MODEL_GB,
    MODELS,
    MODELS_DIR,
    VERSION,
    normalize_app_profiles,
)
from vibeforma import (
    STATE_LOADING,
    STATE_PROCESSING,
    STATE_RECORDING,
    STATE_UPDATING,
    api_engines,
    connect,
)

BG = ui_theme.SURFACE
CARD_BG = ui_theme.CARD_BG
INPUT_BG = ui_theme.INPUT_BG
FG = ui_theme.FG
FG_SOFT = ui_theme.FG_SOFT
DIM = ui_theme.DIM
FIELD_BG = ui_theme.SURFACE_3
SIDE_BG = ui_theme.SIDE_BG
LINE = ui_theme.EDGE
ACCENT = ui_theme.ACCENT
ACCENT_DARK = ui_theme.ACCENT_SOFT
# The active model sits in a pill in the middle of the header: one big line
# for the engine and its model, one small line for the device and language.
HEADER_MODEL_FONT = ("Segoe UI", 13, "bold")
HEADER_FACT_FONT = ("Segoe UI", 9)
PILL_BG = ui_theme.CARD_BG
PILL_FG = "#FFFFFF"
PILL_FACT_FG = ui_theme.DIM


def engines_note(port, ids, label):
    """The pinned channels one line, without Tk.

    Each engine that can answer names its own pinned address; the common
    ``/v1`` is published beside them and follows the engine chosen in
    Settings. A missing engine is not promised here: the tab draws its grey
    "not installed" line instead.
    """
    entries = [
        f"{label(engine_id)} - {connect.channel_endpoint(port, engine_id)}"
        for engine_id in ids]
    if not entries:
        return connect.api_endpoint(port)
    return "; ".join(entries)


def history_row(record):
    """Table cells for one saved dictation: when, chars, app, one-line text."""
    text = str(record.get("text") or "")
    stamp = time.strftime("%Y-%m-%d %H:%M",
                          time.localtime(float(record.get("ts") or 0)))
    return (stamp, int(record.get("chars") or len(text)),
            str(record.get("app") or ""), text.replace("\n", " "))


def history_matches(record, query):
    """True when the phrase is in the text or in the application name."""
    return history.history_filters(record, query=query)

_k32 = ctypes.WinDLL("kernel32")


class _PMC(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


_k32.GetCurrentProcess.restype = ctypes.c_void_p
_k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p,
                                         ctypes.POINTER(_PMC), ctypes.c_ulong]


def process_ram_mb():
    """Private memory of the service process (model included), MB."""
    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    if _k32.K32GetProcessMemoryInfo(_k32.GetCurrentProcess(),
                                    ctypes.byref(pmc), pmc.cb):
        return int(pmc.PagefileUsage / (1024 * 1024))
    return 0


def phase_text(tr, p):
    """Localized model-switch phase for the inline status label."""
    ph = p.get("phase")
    if ph == "download":
        name = p.get("name", "")
        if model_folders.folder_of(name) is not None:
            # A local folder is validated and loaded, never downloaded.
            return tr("dlg.phase_folder", name=name)
        return tr("dlg.phase_download", name=name, gb=MODEL_GB.get(name, "?"))
    if ph == "load":
        return tr("dlg.phase_load", name=p.get("name", ""))
    if ph == "remove":
        return tr("dlg.phase_remove", name=p.get("name", ""))
    if ph == "done":
        text = tr("dlg.phase_done", name=p.get("name", ""))
        if p.get("cache_note"):
            text += "\n" + tr("dlg.cache_note", name=p["cache_note"])
        if p.get("local_note"):
            text += "\n" + tr("dlg.local_note", name=p["local_note"])
        return text
    if ph == "busy":
        return tr("dlg.phase_busy")
    if ph == "error":
        return tr("dlg.phase_error", detail=p.get("detail", ""))
    return "…"


def cuda_available():
    """Whether this machine's torch can run CUDA; an absent torch is no.

    The venv may hold a cpu build or no torch at all, so the probe never
    raises: the header states what runs, not what the config asked for.
    """
    with contextlib.suppress(Exception):
        import torch
        return bool(torch.cuda.is_available())
    return False


def whisper_cuda_devices():
    """How many CUDA devices CTranslate2 sees -- the runtime Whisper uses.

    Whisper does not run on torch: faster-whisper loads its model through
    CTranslate2, whose CUDA support is independent of the torch build. The
    header must ask that runtime, not torch, what Whisper will use.
    """
    with contextlib.suppress(Exception):
        import ctranslate2
        return int(ctranslate2.get_cuda_device_count())
    return 0


# CTranslate2's CPU kernels cover these; float16 and bfloat16 are GPU-only,
# so a CPU line never claims one of them.
CPU_COMPUTE_TYPES = frozenset({"float32", "int8", "int16", "int8_float32"})


def engine_accel_label(cfg, torch_cuda=None, cuda_devices=None):
    """The device the active engine really uses, in the header's words.

    GigaAM runs on the torch build the installer ships (a CPU build today);
    Whisper runs on CTranslate2, which may see CUDA even when torch cannot.
    A config that asks for cuda where the runtime has no device is printed
    as the CPU it will use, never as the wish.
    """
    cfg = cfg or {}
    engine = str(cfg.get("engine") or "").strip().lower()
    if engine == engine_catalog.GIGAAM:
        if torch_cuda is None:
            torch_cuda = cuda_available()
        return "CUDA" if torch_cuda else "CPU"
    if engine == engine_catalog.TINYASR:
        return "CPU"
    if cuda_devices is None:
        cuda_devices = whisper_cuda_devices()
    wanted = str(cfg.get("device") or "").strip().lower()
    kind = str(cfg.get("compute_type") or "").strip()
    if wanted == "cuda" and cuda_devices > 0:
        return f"CUDA {kind}" if kind else "CUDA"
    if kind in CPU_COMPUTE_TYPES:
        return f"CPU {kind}"
    return "CPU"


GIGAAM_HEADER_NAMES = {
    "v4_rnnt": "GigaAM 4 \u00b7 RNNT",
    "v4_ctc": "GigaAM 4 \u00b7 CTC",
    # The third checkpoint: the header names it, never "GigaAM 4".
    "multilingual_v2_rnnt": "GigaAM Multilingual-v2 \u00b7 RNNT",
}
TINYASR_HEADER_NAMES = {
    "en-ru-uk": "TinyASR \u00b7 EN/RU/UK",
    "en-es-it-pt": "TinyASR \u00b7 EN/ES/IT/PT",
    "fr-de": "TinyASR \u00b7 FR/DE",
    "zh": "TinyASR \u00b7 ZH",
    "ja": "TinyASR \u00b7 JA",
    "ko": "TinyASR \u00b7 KO",
}
WHISPER_HEADER_NAMES = {
    "large-v3-turbo": "Whisper \u00b7 Large 3 Turbo",
    "large-v3": "Whisper \u00b7 Large 3",
    "medium": "Whisper \u00b7 Medium",
    "small": "Whisper \u00b7 Small",
}


def header_model_name(cfg):
    """The active model in human words for the header.

    GigaAM names its checkpoint, Whisper its catalog entry; a local folder or
    a repo id shows its own last segment, since the catalog has no blurb for
    it. An unknown engine takes the Whisper branch, exactly as
    ``engine_catalog`` falls back to Whisper for every id it does not know.
    """
    cfg = cfg or {}
    engine = str(cfg.get("engine") or "").strip().lower()
    if engine == engine_catalog.GIGAAM:
        name = str(cfg.get("gigaam_model") or "").strip()
        return GIGAAM_HEADER_NAMES.get(name, "GigaAM 4")
    if engine == engine_catalog.TINYASR:
        name = str(cfg.get("tinyasr_model") or "").strip()
        return TINYASR_HEADER_NAMES.get(name, "TinyASR")
    name = str(cfg.get("model") or "").strip() or DEFAULT_MODEL
    if name in WHISPER_HEADER_NAMES:
        return WHISPER_HEADER_NAMES[name]
    return name.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or name


def model_on_disk(name, engine=None):
    """Whether the engine's files for this model are on disk already.

    A folder value is on disk when ``model_folders.folder_problem`` finds
    nothing wrong; a catalog name when VibeForma's own copy under
    ``MODELS_DIR`` is there; a GigaAM checkpoint when its weights sit in the
    shared ``MODELS_DIR/gigaam``. The row asks the disk, never the network.
    """
    value = str(name or "").strip()
    if not value:
        return False
    if engine == engine_catalog.GIGAAM:
        try:
            import asr_gigaam
            return asr_gigaam.weights_ready(value)
        except Exception:  # noqa: BLE001 - no package, no weights
            return False
    if engine == engine_catalog.TINYASR:
        try:
            import asr_tinyasr
            return asr_tinyasr.weights_ready(value)
        except Exception:  # noqa: BLE001 - no package, no weights
            return False
    folder = model_folders.folder_of(value)
    if folder is None:
        folder = os.path.join(MODELS_DIR, value)
    return model_folders.folder_problem(folder) is None


def model_state_key(name, engine=None):
    """The state key of one model row: on disk, or still to be downloaded."""
    return ("model.state_on_disk" if model_on_disk(name, engine)
            else "model.state_download")


# The causes the window can name on its own. A download that never finished
# keeps the download-error wording; any other reason is journal text.
SWITCH_REASON_KEYS = ("notify.model_download_failed",
                      "model.whisper_not_installed")


def switch_failed_line(tr, switch):
    """The line a failed model switch leaves in the model block.

    ``switch`` is the service's ``live["model_switch"]``: the pick, whether it
    loaded and the reason. A reason that is a shipped key is spelled out
    above the line; raw text stays in the journal, where the line points.
    """
    name = str(switch.get("name") or "")
    current = str(switch.get("current") or "")
    text = tr("model.switch_failed", name=name, current=current)
    reason = str(switch.get("reason") or "")
    if reason in SWITCH_REASON_KEYS:
        text = tr(reason, name=name) + "\n" + text
    return text


def retranscription_confidence(segments):
    """A wide pass's confidence: the mean word probability, or None.

    The history record keeps one number instead of the whole segment shape.
    A pass that returned no word readings stores None, so the entry never
    claims a certainty the engine did not give.
    """
    values = []
    for segment in segments or ():
        for word in getattr(segment, "words", None) or ():
            probability = getattr(word, "probability", None)
            if probability is not None:
                values.append(float(probability))
    if not values:
        return None
    return round(sum(values) / len(values), 4)


class Hint:
    """A short localized hint above a widget, shown while the pointer rests.

    A disabled Tk button still receives Enter and Leave, so the reason an
    action is unavailable travels with the action itself. The owner sets
    ``text``; an empty text never draws anything.
    """

    def __init__(self, widget, px):
        self.widget = widget
        self._px = px
        self.text = ""
        self._tip = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _event=None):
        if not self.text or self._tip is not None:
            return
        try:
            self._tip = tk.Toplevel(self.widget)
            self._tip.overrideredirect(True)
            self._tip.attributes("-topmost", True)
            tk.Label(self._tip, text=self.text, font=("Segoe UI", 9),
                     fg=FG, bg=FIELD_BG, padx=self._px(6),
                     pady=self._px(3), justify="left",
                     wraplength=self._px(360)).pack()
            x = self.widget.winfo_rootx() + self._px(4)
            y = (self.widget.winfo_rooty()
                 + self.widget.winfo_height() + self._px(4))
            self._tip.geometry(f"+{x}+{y}")
        except tk.TclError:
            self._tip = None

    def _hide(self, _event=None):
        if self._tip is None:
            return
        with contextlib.suppress(tk.TclError):
            self._tip.destroy()
        self._tip = None


class _ScrollPane:
    """A tab body (or sidebar) that scrolls instead of clipping when short."""

    def __init__(self, parent, px, bg=BG, max_w=0):
        self.px = px
        self._bg = bg
        self._max_w = max_w
        self._bar_shown = False
        self.host = tk.Frame(parent, bg=bg)
        self.canvas = tk.Canvas(self.host, bg=bg, highlightthickness=0, bd=0)
        self.bar = ttk.Scrollbar(self.host, orient="vertical",
                                 style="Vibe.Vertical.TScrollbar",
                                 command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._item = self.canvas.create_window((0, 0), window=self.inner,
                                               anchor="nw")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner.bind("<Configure>", self._grow)
        self.canvas.bind("<Configure>", self._wide)
        self.host.bind("<Enter>", self._grab_wheel)
        self.host.bind("<Leave>", self._drop_wheel)
        self.host.bind("<Destroy>", self._on_destroy, add="+")

    def _grow(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._sync_bar()

    def _wide(self, event):
        target_w = event.width
        if self._max_w > 0:
            cap = self.px(self._max_w)
            target_w = min(target_w, cap)
        self.canvas.itemconfigure(self._item, width=max(1, target_w))
        self._sync_bar()

    def _sync_bar(self):
        need = self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1
        if need and not self._bar_shown:
            self.bar.pack(side="right", fill="y")
            self._bar_shown = True
        elif not need and self._bar_shown:
            self.bar.pack_forget()
            self._bar_shown = False

    def _grab_wheel(self, _event):
        with contextlib.suppress(tk.TclError):
            self.canvas.bind_all("<MouseWheel>", self._wheel)

    def _drop_wheel(self, _event=None):
        with contextlib.suppress(tk.TclError):
            self.canvas.unbind_all("<MouseWheel>")

    def _on_destroy(self, event=None):
        if event is None or event.widget is self.host:
            self._drop_wheel()

    def _wheel(self, event):
        if not self.canvas.winfo_exists():
            return
        # the list boxes and text fields keep their own wheel behaviour
        if isinstance(event.widget, (tk.Listbox, tk.Text)):
            return
        with contextlib.suppress(tk.TclError):
            if self.inner.winfo_reqheight() <= self.canvas.winfo_height() + 1:
                return
            self.canvas.yview_scroll(int(-event.delta / 120), "units")


class _FillPane:
    """A section that fills the content area; its table scrolls inside."""

    def __init__(self, parent, px):
        self.host = tk.Frame(parent, bg=BG)
        self.inner = self.host


class _Toggle(tk.Canvas):
    """A switch drawn on a canvas: a pill track and a round knob."""

    TRACK_W = 40
    TRACK_H = 22
    KNOB = 16

    def __init__(self, parent, var, px):
        self.px = px
        self.var = var
        super().__init__(parent, width=px(self.TRACK_W),
                         height=px(self.TRACK_H), bg=BG,
                         highlightthickness=0, bd=0, cursor="hand2",
                         takefocus=1)
        self.bind("<Button-1>", self.invoke)
        self.bind("<space>", self.invoke)
        self.bind("<Return>", self.invoke)
        var.trace_add("write", self._sync)
        self._draw()

    def invoke(self, _event=None):
        self.var.set(not bool(self.var.get()))

    def _sync(self, *_args):
        with contextlib.suppress(tk.TclError):
            self._draw()

    def _draw(self):
        s = self.px
        on = bool(self.var.get())
        self.delete("all")
        track = ACCENT if on else "#2F3542"
        outline = ACCENT if on else ui_theme.EDGE_STRONG
        h = s(self.TRACK_H)
        w = s(self.TRACK_W)
        self.create_oval(1, 1, h - 1, h - 1, fill=track, outline=outline)
        self.create_oval(w - h + 1, 1, w - 1, h - 1, fill=track, outline=outline)
        self.create_rectangle(h / 2, 1, w - h / 2, h - 1, fill=track, outline="")
        self.create_line(h / 2, 1, w - h / 2, 1, fill=outline)
        self.create_line(h / 2, h - 1, w - h / 2, h - 1, fill=outline)
        left = s(self.TRACK_W - self.KNOB - 3) if on else s(3)
        top = s((self.TRACK_H - self.KNOB) / 2)
        self.create_oval(left, top, left + s(self.KNOB),
                         top + s(self.KNOB), fill="#EEF2F7", outline="")


class SettingsWindow:
    def __init__(self, master, svc, log, tab=None):
        self.svc = svc
        self.cfg = svc.cfg
        self.log = log
        self.master = master
        tr = lambda key, **kw: svc.tr(key, **kw)  # noqa: E731
        self.tr = tr
        self._px = lambda n: int(round(n * winfx.dpi_factor(self.win)))

        self.win = tk.Toplevel(master)
        self.win.title(self.tr("settings.title"))
        self.win.configure(bg=BG)
        self.win.resizable(True, True)
        _min_w, _min_h = window_layout.fit_size(
            0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight(),
            winfx.dpi_factor(self.win))
        self.win.minsize(_min_w, _min_h)

        self.rows = {}   # shared by the row helpers below
        self._search_index = []   # (text, section key, label or None, fg)
        self._nav = {}
        self._shown = None
        self.snippets = snippets.normalize(self.cfg.get("snippets"))
        self.actions = hook.normalize_actions(self.cfg.get("actions"))

        self._style_scrollbar()
        self._build_header()
        self._build_search()
        self.update_control = update_control.UpdateControl(
            self._header_right, svc=self.svc, tr=self.tr, px=self._px,
            version=VERSION, bg="#181C24", fg=FG, dim=DIM, field_bg=FIELD_BG,
            accent=ACCENT, before=self._search_row,
            row_parent=self.win)
        frames = self._create_panes()
        self._build_record_tab(frames["record"])
        self._build_keys_tab(frames["keys"])
        self._build_model_tab(frames["model"])
        self._build_dictionary_tab(frames["dictionary"])
        self.snippets_tab = snippets_ui.build_snippets_tab(
            self.win, frames["snippets"], self._px, self.tr, self.cfg,
            self._set_snippets)
        self._commands_ui = commands_ui.build_commands_tab(
            frames["commands"], self.tr, self._px, self.cfg,
            on_actions_change=self._set_actions)
        self._build_history_tab(frames["history"])
        self._meetings_ui = meetings_ui.build_meetings_tab(
            frames["meetings"], self.svc, self.cfg, self.tr, self._px)
        self._refresh_stats = stats_ui.build_stats_tab(
            frames["stats"], self.tr, self._px,
            getattr(self.svc, "stats", None), cfg=self.cfg)
        self._build_look_tab(frames["look"])
        self._build_connect_tab(frames["connect"])
        self._build_system_tab(frames["system"])
        for _tab_key in (
                "record", "keys", "model", "dictionary", "look",
                "connect", "system"):
            ui_theme.polish_widget_tree(frames[_tab_key], card_bg=CARD_BG)
        self._build_footer()
        self._fit_to_content(frames)
        self._show(tab if tab in self._scrolls else "record")

        self._install_shortcuts()
        self.win.bind("<Escape>", lambda _e: self.win.destroy())
        self.win.bind("<Configure>", self._on_win_resize, add="+")
        self._apply_responsive_layout(
            self.win.winfo_width() or self._px(window_layout.MIN_W),
            self.win.winfo_height() or self._px(window_layout.PREFERRED_H),
            force=True)
        with contextlib.suppress(Exception):
            winfx.brand_icon(self.win)
            winfx.show_in_taskbar(self.win)
            winfx.round_native(self.win)
            winfx.dark_title(self.win)

    # -- construction steps ------------------------------------------------
    def _style_scrollbar(self):
        style = ttk.Style(self.win)
        with contextlib.suppress(tk.TclError):
            style.theme_use("clam")
        # clam draws the scrollbar from these elements; without the dark
        # border/light colors it falls back to a light native-looking track
        style.configure("Vibe.Vertical.TScrollbar", troughcolor=BG,
                        background="#2C3340", bordercolor=BG,
                        darkcolor=BG, lightcolor=BG, arrowcolor=DIM,
                        relief="flat", arrowsize=self._px(9))
        style.map("Vibe.Vertical.TScrollbar",
                  background=[("active", "#414B5E")])
        style.configure("Vibe.Treeview", background=INPUT_BG,
                        fieldbackground=INPUT_BG,
                        foreground=FG, rowheight=self._px(26),
                        bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                        borderwidth=1, font=("Segoe UI", 9))
        style.configure("Vibe.Treeview.Heading", background=CARD_BG,
                        foreground=DIM, relief="flat", borderwidth=0,
                        font=("Segoe UI", 8, "bold"))
        style.map("Vibe.Treeview",
                  background=[("selected", ACCENT_DARK)],
                  foreground=[("selected", "#FFFFFF")])
        style.map("Vibe.Treeview.Heading",
                  background=[("active", ui_theme.SURFACE_3)])
        style.configure("Vibe.TCombobox", fieldbackground=INPUT_BG,
                        background=INPUT_BG, foreground=FG, arrowcolor=DIM,
                        bordercolor=LINE, lightcolor=INPUT_BG,
                        darkcolor=INPUT_BG, padding=self._px(3),
                        font=("Segoe UI", 9))
        style.map("Vibe.TCombobox",
                  fieldbackground=[("readonly", INPUT_BG)],
                  foreground=[("readonly", FG)],
                  selectbackground=[("readonly", INPUT_BG)],
                  selectforeground=[("readonly", FG)])
        style.configure("Vibe.Horizontal.TProgressbar", troughcolor=INPUT_BG,
                        background=ACCENT, bordercolor=BG,
                        lightcolor=ACCENT, darkcolor=ACCENT, borderwidth=0)
        self.win.option_add("*TCombobox*Listbox.background", CARD_BG)
        self.win.option_add("*TCombobox*Listbox.foreground", FG)
        self.win.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.win.option_add("*TCombobox*Listbox.selectForeground", "white")

    def _build_header(self):
        head_bg = "#181C24"
        head = self._header = tk.Frame(self.win, bg=head_bg)
        head.pack(fill="x")
        inner = tk.Frame(head, bg=head_bg)
        inner.pack(fill="x", padx=self._px(18), pady=(self._px(11), self._px(10)))
        tk.Frame(head, bg=LINE, height=self._px(1)).pack(fill="x")
        # Three columns with equal side weights: the model pill stays in the
        # true middle whatever the width of the left and right clusters.
        inner.columnconfigure(0, weight=1, uniform="sides")
        inner.columnconfigure(2, weight=1, uniform="sides")
        left = tk.Frame(inner, bg=head_bg)
        left.grid(row=0, column=0, sticky="w")
        icon_photo = ui_theme.load_brand_mark(self._px(44))
        if icon_photo is not None:
            icon_lbl = tk.Label(left, image=icon_photo, bg=head_bg, bd=0)
            icon_lbl._ui_skip_polish = True
            icon_lbl.image = icon_photo
            icon_lbl.pack(side="left")
        else:
            logo = tk.Canvas(left, width=self._px(34), height=self._px(34),
                             bg=head_bg, highlightthickness=0)
            logo.create_oval(0, 0, self._px(34), self._px(34),
                             fill=ACCENT, outline="")
            logo.create_text(self._px(17), self._px(17), text="V",
                             fill="white", font=("Segoe UI", 12, "bold"))
            logo.pack(side="left")
        brand_col = tk.Frame(left, bg=head_bg)
        brand_col.pack(side="left", padx=(self._px(11), 0))
        brand_top = tk.Frame(brand_col, bg=head_bg)
        brand_top.pack(anchor="w")
        tk.Label(brand_top, text="VibeForma",
                 font=("Segoe UI", 14, "bold"), fg="#FFFFFF", bg=head_bg).pack(
                     side="left")
        tk.Label(brand_top, text=VERSION, font=("Consolas", 8), fg=FG_SOFT,
                 bg=ui_theme.SURFACE_3, padx=self._px(7), pady=self._px(1),
                 highlightthickness=1, highlightbackground=LINE).pack(
                     side="left", padx=(self._px(8), 0))
        tagline_text = self.tr("settings.tagline")
        if not tagline_text or tagline_text == "settings.tagline":
            tagline_text = (
                "\u041e\u0442 \u0433\u043e\u043b\u043e\u0441\u0430 \u2014 "
                "\u043a \u0436\u0438\u0432\u043e\u0439 \u0444\u043e\u0440\u043c\u0435."
                if i18n.resolve(self.cfg).startswith("ru")
                else "From voice vibe to sharp form."
            )
        tk.Label(brand_col, text=tagline_text,
                 font=("Segoe UI", 8), fg=DIM, bg=head_bg,
                 anchor="w").pack(anchor="w", pady=(0, self._px(1)))
        # Center block: two separate clickable engine cards (no redundant caption).
        center = tk.Frame(inner, bg=head_bg)
        center.grid(row=0, column=1, padx=self._px(10))
        cards_row = tk.Frame(center, bg=head_bg)
        cards_row.pack(side="top")
        self._header_engine = str(self.cfg.get("engine") or "")
        self._header_device = engine_accel_label(self.cfg)
        self._header_engine_btns = {}
        self._header_engine_cards = {}
        self._header_engine_enabled = {}
        choices = {eid: ok for eid, _lbl, ok in self._engine_choices()}
        badge_txt = self.tr("settings.active_badge")
        if not badge_txt or badge_txt == "settings.active_badge":
            badge_txt = (
                "\u0410\u041a\u0422"
                if i18n.resolve(self.cfg).startswith("ru")
                else "ACT"
            )
        # Build three independent clickable cards (GigaAM, Whisper/VoiceStudio, TinyASR).
        header_engines = (
            engine_catalog.GIGAAM,
            engine_catalog.WHISPER,
            engine_catalog.TINYASR,
        )
        for idx, eid in enumerate(header_engines):
            is_enabled = bool(choices.get(eid, True))
            self._header_engine_enabled[eid] = is_enabled
            card = tk.Frame(
                cards_row, bg=PILL_BG, highlightbackground=LINE,
                highlightthickness=1,
                cursor="hand2" if is_enabled else "arrow",
            )
            card.pack(
                side="left",
                padx=(0, self._px(6) if idx < len(header_engines) - 1 else 0),
            )
            top_row = tk.Frame(card, bg=PILL_BG, cursor="hand2" if is_enabled else "arrow")
            top_row.pack(padx=self._px(10), pady=(self._px(5), 0))
            title_lbl = tk.Label(
                top_row, text="", font=HEADER_MODEL_FONT,
                fg=PILL_FG, bg=PILL_BG,
                cursor="hand2" if is_enabled else "arrow",
            )
            title_lbl.pack(side="left")
            badge_lbl = tk.Label(
                top_row, text=badge_txt, font=("Segoe UI", 7, "bold"),
                fg="#69E6A6", bg="#163529",
                highlightbackground="#2B7A54", highlightthickness=1,
                padx=self._px(5), pady=0,
                cursor="hand2" if is_enabled else "arrow",
            )
            sub_lbl = tk.Label(
                card, text="", font=HEADER_FACT_FONT,
                fg=PILL_FACT_FG, bg=PILL_BG,
                cursor="hand2" if is_enabled else "arrow",
            )
            sub_lbl.pack(padx=self._px(10), pady=(0, self._px(5)))
            self._header_engine_cards[eid] = (card, top_row, title_lbl, badge_lbl, sub_lbl)
            self._header_engine_btns[eid] = title_lbl
            for _w in (card, top_row, title_lbl, badge_lbl, sub_lbl):
                _w.bind(
                    "<Button-1>",
                    lambda _e, e_id=eid: self._header_card_click(e_id),
                )
                _w.bind(
                    "<Enter>",
                    lambda _e, e_id=eid: self._header_card_hover(e_id, True),
                    add="+",
                )
                _w.bind(
                    "<Leave>",
                    lambda _e, e_id=eid: self._header_card_hover(e_id, False),
                    add="+",
                )
        active_id = self._engine_code()
        if active_id not in self._header_engine_cards:
            active_id = engine_catalog.WHISPER
        _c, _tr, self.header_model, _b, self.header_fact = self._header_engine_cards[active_id]
        self._sync_header_engine_buttons()
        right = self._header_right = tk.Frame(inner, bg=head_bg)
        right.grid(row=0, column=2, sticky="e")
        dot = tk.Canvas(right, width=self._px(10), height=self._px(10),
                        bg=head_bg, highlightthickness=0)
        dot.create_oval(self._px(1), self._px(1), self._px(9),
                        self._px(9), fill=ui_theme.OK, outline="")
        dot.pack(side="right", padx=(self._px(8), 0))

    def _header_fact_text(self):
        """The pill's second line: the device the engine really uses + language."""
        lang = LANG_NAMES.get(str(self.cfg.get("language", "en")),
                              str(self.cfg.get("language", "en")))
        return f"{getattr(self, '_header_device', '')}  ·  {lang}"

    def _refresh_header_model(self):
        """Keep the header's model and its device true to the live config.

        The config dict is shared with the service and written only after a
        switch succeeded, so reading it here makes the header honest during
        a load and after a tray switch; the lines are set only when changed.
        """
        label = getattr(self, "header_model", None)
        if label is None:
            return
        text = header_model_name(self.cfg)
        if str(label.cget("text")) != text:
            label.configure(text=text)
        fact = getattr(self, "header_fact", None)
        if fact is None:
            return
        engine = str(self.cfg.get("engine") or "")
        if engine != getattr(self, "_header_engine", ""):
            self._header_engine = engine
            self._header_device = engine_accel_label(self.cfg)
        line = self._header_fact_text()
        if str(fact.cget("text")) != line:
            fact.configure(text=line)
        self._sync_header_engine_buttons()

    def _engine_card_texts(self, eid):
        """Return ``(title, subtitle)`` for one independent header engine card."""
        lang_code = str(self.cfg.get("language", "en"))
        lang_name = LANG_NAMES.get(lang_code, lang_code)
        if eid == engine_catalog.GIGAAM:
            name = str(self.cfg.get("gigaam_model") or "").strip()
            title = GIGAAM_HEADER_NAMES.get(name, "GigaAM 4")
            dev = engine_accel_label({**self.cfg, "engine": engine_catalog.GIGAAM})
            return title, f"{dev}  \u00b7  {lang_name}"
        if eid == engine_catalog.TINYASR:
            name = str(self.cfg.get("tinyasr_model") or "").strip()
            title = TINYASR_HEADER_NAMES.get(name, "TinyASR")
            dev = engine_accel_label({**self.cfg, "engine": engine_catalog.TINYASR})
            return title, f"{dev}  \u00b7  {lang_name}"
        ext_url = str(self.cfg.get("external_asr_url") or "").strip()
        if ext_url:
            ext_model = str(self.cfg.get("external_asr_model") or "").strip()
            host = ext_url.replace("https://", "").replace("http://", "").rstrip("/")
            title = f"VoiceStudio \u00b7 {ext_model}" if ext_model else "VoiceStudio"
            return title, host or lang_name
        title = header_model_name({**self.cfg, "engine": engine_catalog.WHISPER})
        dev = engine_accel_label({**self.cfg, "engine": engine_catalog.WHISPER})
        return title, f"{dev}  \u00b7  {lang_name}"

    def _header_card_hover(self, engine_id, inside):
        """Tactile button hover feedback for both header engine cards."""
        cards = getattr(self, "_header_engine_cards", None)
        if not cards or engine_id not in cards:
            return
        card, top_row, title_lbl, _badge_lbl, sub_lbl = cards[engine_id]
        active = str(
            getattr(self, "_engine_pending", None)
            or self.cfg.get("engine")
            or engine_catalog.DEFAULT_ENGINE
        ).strip().lower()
        is_on = engine_id == active
        is_ok = bool(getattr(self, "_header_engine_enabled", {}).get(engine_id, True))
        if not is_on and not is_ok:
            return
        if is_on:
            bg = "#22344D" if inside else ui_theme.ACCENT_SOFT
            border = "#6BB2FF" if inside else ACCENT
            fg_title = "#FFFFFF"
            fg_sub = "#D2E6FF" if inside else "#B7D6FA"
        else:
            bg = "#1E2634" if inside else "#141820"
            border = "#4F8EDB" if inside else LINE
            fg_title = "#FFFFFF" if inside else DIM
            fg_sub = "#A9C2E3" if inside else "#626C7D"
        with contextlib.suppress(tk.TclError):
            card.configure(bg=bg, highlightbackground=border)
            top_row.configure(bg=bg)
            title_lbl.configure(bg=bg, fg=fg_title)
            sub_lbl.configure(bg=bg, fg=fg_sub)

    def _header_card_click(self, engine_id):
        """Clicking the inactive card switches engine; clicking active opens Models."""
        if engine_id == self._engine_code():
            self._show("model")
            return
        if not self._header_engine_enabled.get(engine_id, True):
            return
        self._header_switch_engine(engine_id)

    def _sync_header_engine_buttons(self):
        cards = getattr(self, "_header_engine_cards", None)
        if not cards:
            return
        active = str(
            getattr(self, "_engine_pending", None)
            or self.cfg.get("engine")
            or engine_catalog.DEFAULT_ENGINE
        ).strip().lower()
        enabled_map = getattr(self, "_header_engine_enabled", {})
        for eid, (card, top_row, title_lbl, badge_lbl, sub_lbl) in cards.items():
            title, subtitle = self._engine_card_texts(eid)
            is_on = eid == active
            is_ok = bool(enabled_map.get(eid, True))
            if is_on:
                bg = ui_theme.ACCENT_SOFT
                border = ACCENT
                fg_title = "#FFFFFF"
                fg_sub = "#B7D6FA"
            elif is_ok:
                bg = "#141820"
                border = LINE
                fg_title = DIM
                fg_sub = "#626C7D"
            else:
                bg = "#13161C"
                border = "#1F242E"
                fg_title = "#505968"
                fg_sub = "#434B58"
            with contextlib.suppress(tk.TclError):
                card.configure(bg=bg, highlightbackground=border)
                top_row.configure(bg=bg)
                title_lbl.configure(
                    text=title, bg=bg, fg=fg_title,
                    font=("Segoe UI", 12, "bold") if is_on else ("Segoe UI", 10),
                )
                sub_lbl.configure(text=subtitle, bg=bg, fg=fg_sub)
                if is_on:
                    badge_lbl.pack(side="left", padx=(self._px(8), 0))
                else:
                    badge_lbl.pack_forget()
        if active in cards:
            _c, _tr, self.header_model, _b, self.header_fact = cards[active]
            with contextlib.suppress(tk.TclError):
                self.header_model.configure(
                    text=header_model_name(self.cfg), font=HEADER_MODEL_FONT
                )
                self.header_fact.configure(
                    text=self._header_fact_text(), font=HEADER_FACT_FONT
                )

    def _header_switch_engine(self, engine_id):
        """Quick-switch active dictation engine right from the Settings header."""
        if not engine_id or engine_id == self._engine_code():
            return
        if hasattr(self, "v_engine"):
            self.v_engine.set(engine_id)
            self._on_engine_pick()
        else:
            svc = getattr(self, "svc", None)
            setter = getattr(svc, "set_engine", None)
            if callable(setter):
                setter(engine_id)
                self._engine_pending = engine_id
        self._sync_header_engine_buttons()

    def _build_search(self):
        row = self._search_row = tk.Frame(self.win, bg=BG)
        row.pack(fill="x")
        bar = tk.Frame(row, bg=BG)
        bar.pack(fill="x", padx=self._px(18), pady=(self._px(8), self._px(8)))
        tk.Frame(row, bg=LINE, height=self._px(1)).pack(fill="x")
        box = tk.Frame(bar, bg=INPUT_BG, highlightbackground=LINE,
                       highlightcolor=ACCENT, highlightthickness=1)
        box.pack(side="left")
        tk.Label(box, text="\u2315", font=("Segoe UI", 11), fg=DIM,
                 bg=INPUT_BG, padx=self._px(8)).pack(side="left")
        self.v_search = tk.StringVar(value="")
        entry = self.search_entry = tk.Entry(
            box, textvariable=self.v_search, width=34, bg=INPUT_BG, fg=FG,
            insertbackground=FG, relief="flat", bd=0, highlightthickness=0,
            font=("Segoe UI", 9))
        entry.pack(side="left", ipady=self._px(4), padx=(0, self._px(6)))
        entry.bind("<Return>", lambda _e: self._search())
        entry.bind("<FocusIn>", lambda _e: box.configure(highlightbackground=ACCENT))
        entry.bind("<FocusOut>", lambda _e: box.configure(highlightbackground=LINE))
        tk.Label(box, text="Ctrl+K", font=("Consolas", 8), fg=DIM,
                 bg=ui_theme.SURFACE_3, padx=self._px(5), pady=self._px(1),
                 highlightthickness=1, highlightbackground=LINE).pack(
                     side="left", padx=(0, self._px(6)), pady=self._px(3))
        self.v_search.trace_add("write", lambda *_a: self._update_search_results())
        is_ru = i18n.resolve(self.cfg).startswith("ru")
        docs_label = "\u0421\u043f\u0440\u0430\u0432\u043a\u0430 \u2197" if is_ru else "Docs \u2197"
        docs_btn = tk.Button(
            bar,
            text=docs_label,
            command=lambda: self._open_docs_home(),
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        ui_theme.style_button(docs_btn, kind="accent_soft", px=self._px)
        docs_btn.configure(pady=self._px(2), padx=self._px(10))
        docs_btn.pack(side="right")
        self._search_results_bar = tk.Frame(self.win, bg=SIDE_BG)

    def _open_docs_home(self):
        import webbrowser

        with contextlib.suppress(Exception):
            webbrowser.open(help_links.help_url("record", i18n.resolve(self.cfg)))

    def _create_panes(self):
        main = self._main = tk.Frame(self.win, bg=BG)
        main.pack(fill="both", expand=True)
        rail = self._rail = tk.Frame(
            main, bg=SIDE_BG, width=self._px(window_layout.SIDEBAR_WIDE_W))
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)
        self._layout_mode = None
        self._local_card_widget = None
        self._local_card_note = None
        self._local_card_widget = self._local_card(rail)
        nav_pane = self._nav_pane = _ScrollPane(rail, self._px, bg=SIDE_BG)
        nav_pane.host.pack(side="top", fill="both", expand=True)
        nav = nav_pane.inner
        self._nav_groups = []
        nav_groups = (
            ("settings.nav_group_core", (
                ("record", "tabs.record"),
                ("keys", "tabs.keys"),
                ("model", "tabs.model"),
            )),
            ("settings.nav_group_text", (
                ("dictionary", "tabs.dictionary"),
                ("snippets", "tabs.snippets"),
                ("commands", "tabs.commands"),
            )),
            ("settings.nav_group_data", (
                ("history", "tabs.history"),
                ("meetings", "tabs.meetings"),
                ("stats", "tabs.stats"),
            )),
            ("settings.nav_group_system", (
                ("look", "tabs.look"),
                ("connect", "tabs.connect"),
                ("system", "tabs.system"),
            )),
        )
        tk.Frame(nav, bg=SIDE_BG, height=self._px(6)).pack(fill="x")
        for group_idx, (group_key, items) in enumerate(nav_groups):
            top_pad = self._px(1 if group_idx == 0 else 5)
            hdr = tk.Label(
                nav, text=self.tr(group_key).upper(), anchor="w",
                font=("Segoe UI", 8, "bold"), fg="#6F798A", bg=SIDE_BG,
                padx=self._px(14), pady=self._px(0))
            hdr.pack(fill="x", pady=(top_pad, self._px(1)))
            self._nav_groups.append(hdr)
            for key, title_key in items:
                self._nav_item(nav, key, self.tr(title_key))
        tk.Frame(main, bg=LINE, width=self._px(1)).pack(side="left", fill="y")
        content = tk.Frame(main, bg=BG)
        content.pack(side="left", fill="both", expand=True)
        frames = {}
        self._scrolls = {}
        for key, _title in (
                ("record", None), ("keys", None), ("model", None),
                ("dictionary", None), ("snippets", None),
                ("commands", None),
                ("history", None), ("meetings", None), ("stats", None),
                ("look", None), ("connect", None), ("system", None)):
            if key in ("history", "meetings", "stats"):
                # The history, meetings and stats layouts fill the pane;
                # the page itself must not scroll.
                pane = _FillPane(content, self._px)
            else:
                pane = _ScrollPane(
                    content, self._px, bg=CARD_BG,
                    max_w=window_layout.CONTENT_MAX_W)
                pane.inner.configure(bg=CARD_BG, highlightbackground=LINE,
                                     highlightthickness=1)
                pane.canvas.configure(bg=BG)
                pane.inner.columnconfigure(0, weight=1)
            self._scrolls[key] = pane
            frames[key] = pane.inner
        self._frame_key = {p.inner: key for key, p in self._scrolls.items()}
        return frames

    def _nav_item(self, parent, key, title):
        item = tk.Frame(parent, bg=SIDE_BG, cursor="hand2")
        item.pack(fill="x", padx=self._px(6), pady=self._px(1))
        bar = tk.Frame(item, bg=SIDE_BG, width=self._px(3))
        bar.pack(side="left", fill="y", pady=self._px(3))
        ico_txt = ui_theme.NAV_ICONS.get(key, "\u2022")
        icon_lbl = tk.Label(item, text=ico_txt, anchor="center",
                            width=2, font=("Segoe UI", 9),
                            fg=DIM, bg=SIDE_BG, cursor="hand2")
        icon_lbl.pack(side="left", padx=(self._px(6), 0))
        label = tk.Label(item, text=title, anchor="w", font=("Segoe UI", 9),
                         fg=FG_SOFT, bg=SIDE_BG, padx=self._px(8),
                         pady=self._px(2), cursor="hand2")
        label.pack(side="left", fill="x", expand=True)
        self._nav[key] = (item, bar, label)
        label._nav_icon = icon_lbl
        for widget in (item, icon_lbl, label):
            widget.bind("<Button-1>", lambda _e, k=key: self._show(k))
            widget.bind("<Enter>", lambda _e, k=key: self._nav_hover(k, True))
            widget.bind("<Leave>", lambda _e, k=key: self._nav_hover(k, False))
        self._search_index.append((title, key, None, None))

    def _local_card(self, rail):
        card = ui_theme.make_card(rail, bg=CARD_BG, border=LINE)
        card.pack(side="bottom", fill="x", padx=self._px(10),
                  pady=(self._px(6), self._px(8)))
        top = tk.Frame(card, bg=CARD_BG)
        top.pack(fill="x", padx=self._px(10), pady=(self._px(6), 0))
        dot = tk.Canvas(top, width=self._px(8), height=self._px(8),
                        bg=CARD_BG, highlightthickness=0)
        dot.create_oval(0, 0, self._px(8), self._px(8),
                        fill=ui_theme.OK, outline="")
        dot.pack(side="left", padx=(0, self._px(6)))
        tk.Label(top, text=self.tr("settings.local_title"),
                 font=("Segoe UI", 9, "bold"), fg=FG, bg=CARD_BG,
                 anchor="w").pack(side="left")
        note = tk.Label(card, text=self.tr("settings.local_note"),
                        font=("Segoe UI", 8), fg=DIM, bg=CARD_BG, anchor="w",
                        justify="left", wraplength=self._px(168))
        note.pack(fill="x", padx=self._px(10), pady=(self._px(2), self._px(6)))
        self._local_card_note = note
        return card

    def _on_win_resize(self, event=None):
        if event is not None and event.widget is not self.win:
            return
        with contextlib.suppress(tk.TclError):
            self._apply_responsive_layout(event.width, event.height)

    def _apply_responsive_layout(self, width, height, force=False):
        if not hasattr(self, "_rail"):
            return
        scale = winfx.dpi_factor(self.win)
        compact_w, compact_h, sidebar_w = window_layout.layout_mode(
            width, height, scale)
        mode = (compact_w, compact_h, sidebar_w)
        if not force and mode == self._layout_mode:
            if hasattr(self, "_nav_pane"):
                self._nav_pane._sync_bar()
            return
        self._layout_mode = mode
        with contextlib.suppress(tk.TclError):
            self._rail.configure(width=sidebar_w)
            nav_pady = self._px(2)
            nav_padx = self._px(10 if compact_w else 14)
            for _item, _bar, label in self._nav.values():
                label.configure(padx=nav_padx, pady=nav_pady)
            for idx, hdr in enumerate(getattr(self, "_nav_groups", ())):
                top_pad = self._px(1 if idx == 0 else (3 if compact_h else 5))
                hdr.configure(padx=nav_padx)
                hdr.pack_configure(pady=(top_pad, self._px(1 if compact_h else 2)))
            card = getattr(self, "_local_card_widget", None)
            if card is not None:
                if compact_h:
                    card.pack_forget()
                else:
                    card.pack(side="bottom", fill="x",
                              padx=self._px(10 if compact_w else 12),
                              pady=self._px(10 if compact_w else 12),
                              before=self._nav_pane.host)
            note = getattr(self, "_local_card_note", None)
            if note is not None:
                note.configure(wraplength=max(self._px(100), sidebar_w - self._px(44)))
            if hasattr(self, "_nav_pane"):
                self._nav_pane._grow()
                self._nav_pane._sync_bar()

    def _nav_hover(self, key, inside):
        if key == self._shown:
            return
        bg = CARD_BG if inside else SIDE_BG
        item, _bar, label = self._nav[key]
        item.configure(bg=bg)
        label.configure(bg=bg, fg=FG if inside else FG_SOFT)
        ico = getattr(label, "_nav_icon", None)
        if ico is not None:
            ico.configure(bg=bg, fg=FG if inside else DIM)

    def _paint_nav(self, key):
        for name, (item, bar, label) in self._nav.items():
            on = name == key
            bg = ACCENT_DARK if on else SIDE_BG
            item.configure(bg=bg)
            label.configure(bg=bg, fg="#FFFFFF" if on else FG_SOFT)
            bar.configure(bg=ACCENT if on else bg)
            ico = getattr(label, "_nav_icon", None)
            if ico is not None:
                ico.configure(bg=bg, fg=ui_theme.ACCENT_HOVER if on else DIM)

    def _show(self, key):
        if key not in self._scrolls or key == self._shown:
            return
        for pane in self._scrolls.values():
            pane.host.pack_forget()
        self._scrolls[key].host.pack(side="left", fill="both", expand=True)
        self._shown = key
        if key == "commands" and getattr(self, "_commands_ui", None):
            self._commands_ui["refresh"]()
        if key == "stats" and getattr(self, "_refresh_stats", None):
            self._refresh_stats()
        if key == "meetings" and getattr(self, "_meetings_ui", None):
            self._meetings_ui["refresh"]()
        if key == "system":
            self._start_sys_metrics_poll()
        else:
            self._stop_sys_metrics_poll()
        self._paint_nav(key)

    # -- row helpers -------------------------------------------------------
    def _pane_heading(self, f, title_key, sub_key, help_key=None):
        self.rows[f] = 0
        bar = tk.Frame(f, bg=CARD_BG)
        bar.grid(row=0, column=0, columnspan=2, sticky="we",
                 padx=self._px(20), pady=(self._px(18), self._px(2)))
        title = tk.Label(bar, text=self.tr(title_key),
                         font=("Segoe UI", 16, "bold"), fg="#FFFFFF", bg=CARD_BG)
        title.pack(side="left")
        if help_key:
            help_links.make_help_button(
                bar, help_key, lambda: i18n.resolve(self.cfg), self._px,
                bg=CARD_BG, fg=DIM,
            ).pack(side="right")
        tk.Label(f, text=self.tr(sub_key), font=("Segoe UI", 9), fg=DIM,
                 bg=CARD_BG, wraplength=self._px(580), justify="left").grid(
                     row=1, column=0, columnspan=2, sticky="w",
                     padx=self._px(20), pady=(0, self._px(8)))
        tk.Frame(f, bg=LINE, height=self._px(1)).grid(
            row=2, column=0, columnspan=2, sticky="we",
            padx=self._px(20), pady=(0, self._px(4)))
        self.rows[f] = 3

    def _head(self, f, text, help_key=None):
        if help_key is None and text == self.tr("profiles.g"):
            help_key = "profiles"
        rows = self.rows.get(f, 0)
        hdr_bg = "#212733"
        bar = tk.Frame(f, bg=hdr_bg, highlightbackground=LINE,
                       highlightthickness=1)
        bar.grid(row=rows, column=0, columnspan=2, sticky="we",
                 padx=self._px(18), pady=(self._px(12), self._px(6)))
        label = tk.Label(bar, text=text, font=("Segoe UI", 9, "bold"),
                         fg="#D7E0EE", bg=hdr_bg, padx=self._px(10),
                         pady=self._px(5))
        label.pack(side="left")
        if help_key:
            help_links.make_help_button(
                bar, help_key, lambda: i18n.resolve(self.cfg), self._px,
                bg=hdr_bg, fg=DIM,
            ).pack(side="right", padx=(0, self._px(8)))
        self.rows[f] = rows + 1
        self._search_index.append(
            (text, self._frame_key[f], label, "#D7E0EE"))

    def _auto_wrap(self, label, limit=430):
        label.configure(wraplength=self._px(limit), justify="left")

        def resize(event):
            target = max(self._px(160), event.width - self._px(2))
            if int(label.cget("wraplength") or 0) != target:
                label.configure(wraplength=target)

        label.bind("<Configure>", resize, add="+")

    def _row(self, f, label_text, widget):
        self.rows[f] = self.rows.get(f, 0)
        label = tk.Label(f, text=label_text, font=("Segoe UI", 10),
                         fg=FG, bg=BG)
        self._auto_wrap(label)
        label.grid(row=self.rows[f], column=0, sticky="w",
                   padx=self._px(18), pady=self._px(4))
        widget.grid(row=self.rows[f], column=1, sticky="e",
                    padx=self._px(18), pady=self._px(4))
        self.rows[f] += 1
        self._search_index.append(
            (label_text, self._frame_key[f], label, FG))

    def _full(self, f, widget):
        self.rows[f] = self.rows.get(f, 0)
        widget.grid(row=self.rows[f], column=0, columnspan=2, sticky="w",
                    padx=self._px(18), pady=self._px(4))
        self.rows[f] += 1

    def _note(self, f, text):
        self.rows[f] = self.rows.get(f, 0)
        note = tk.Label(f, text=text, font=("Segoe UI", 9), fg=DIM,
                        bg=BG, wraplength=self._px(470), justify="left")
        note.grid(row=self.rows[f], column=0, columnspan=2, sticky="w",
                  padx=self._px(18), pady=(0, self._px(2)))
        self.rows[f] += 1
        return note

    def _install_shortcuts(self):
        """Intercept Ctrl+F/K/S before Entry/Text class bindings (e.g. kill-line)."""
        tag = f"VibeSettingsKeys_{id(self)}"

        def _break(fn):
            def _handler(_event):
                fn()
                return "break"
            return _handler

        bindings = (
            ("<Control-f>", _break(self._focus_search)),
            ("<Control-F>", _break(self._focus_search)),
            ("<Control-k>", _break(lambda: self._focus_search(global_jump=True))),
            ("<Control-K>", _break(lambda: self._focus_search(global_jump=True))),
            ("<Control-s>", _break(self._save)),
            ("<Control-S>", _break(self._save)),
        )
        for seq, handler in bindings:
            self.win.bind(seq, handler)
            self.win.bind_class(tag, seq, handler)

        stack = [self.win]
        while stack:
            w = stack.pop()
            if isinstance(w, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text)):
                tags = list(w.bindtags())
                if tag not in tags:
                    tags.insert(1, tag)
                    w.bindtags(tuple(tags))
            stack.extend(w.winfo_children())

    def _copy_api(self, text, sensitive=False):
        """Put a connection fact on the clipboard and say so."""
        self.win.clipboard_clear()
        self.win.clipboard_append(str(text))
        if sensitive:
            with contextlib.suppress(Exception):
                self.win.update_idletasks()
                import insert as insert_mod

                insert_mod.exclude_from_clipboard_history()
        if hasattr(self, "ai_status"):
            self.ai_status.configure(text=self.tr("settings.ai_copied"))

    def _ai_actual_port(self):
        """The port the API really listens on; the configured one before it starts."""
        port = int(self.cfg.get("http_port", 8787))
        server = getattr(self.svc, "http_server", None)
        if server is not None:
            with contextlib.suppress(AttributeError, IndexError, TypeError,
                                     ValueError):
                port = int(server.server_address[1])
        return port

    def _ai_engines_text(self, port):
        """The recognition channels available now, in the API's own order."""
        return engines_note(
            port, api_engines.available(self.cfg),
            lambda engine_id: self.tr("engine." + engine_id))

    def _ai_instruction(self):
        """The copyable agent text, read live: a token minted by Save is in
        the config the moment apply_settings returns, never a stale "-".
        """
        return self.tr("settings.ai_instruction",
                       endpoint=connect.endpoint(self._ai_actual_port()),
                       token=str(self.cfg.get("http_token") or "") or "-",
                       command=connect.mcp_command(INSTALL_DIR))

    def _refresh_ai_block(self):
        """After Save the notes and the port follow the live API state.

        apply_settings may mint the token and the listener may have fallen
        back to a free port; the block was captured when the tab was built,
        so it is refreshed here instead of keeping "Key: -" and the ai_off
        note after the API went on.
        """
        if not hasattr(self, "_ai_off_note"):
            return
        api_port = self._ai_actual_port()
        api_url = connect.api_endpoint(api_port)
        self._ai_http_note.configure(
            text=self.tr("settings.note_http_api", port=api_port))
        self._ai_endpoint_note.configure(
            text=self.tr("settings.note_ai_endpoint", endpoint=api_url))
        if hasattr(self, "_ai_engines_note"):
            self._ai_engines_note.configure(
                text=self.tr("settings.note_ai_engines",
                             engines=self._ai_engines_text(api_port)))
        if bool(self.cfg.get("http_api")):
            self._ai_off_note.grid_remove()
        else:
            self._ai_off_note.grid()
        if str(self.cfg.get("http_token") or "").strip():
            self._ai_no_key_note.grid_remove()
        else:
            self._ai_no_key_note.grid()

    def _scale(self, f, from_, to, resolution, var, command=None):
        return tk.Scale(f, from_=from_, to=to, resolution=resolution,
                        orient="horizontal", length=self._px(210),
                        width=self._px(14),
                        showvalue=True, variable=var, bg=FIELD_BG, fg=FG,
                        highlightthickness=0, troughcolor="#2A2F38",
                        font=("Segoe UI", 9), command=command)

    def _opt(self, f, var, values, width=None):
        m = tk.OptionMenu(f, var, *values)
        m.configure(bg=FIELD_BG, fg=FG, activebackground="#2A2F38",
                    activeforeground=FG, relief="flat",
                    highlightthickness=0, anchor="w" if not width else "e")
        m["menu"].configure(bg=FIELD_BG, fg=FG, activebackground="#2E86DE",
                            activeforeground="white", font=("Segoe UI", 10))
        if width:
            m.configure(width=width)
        return m


    def _build_record_tab(self, f):
        c = self.cfg
        self._pane_heading(f, "tabs.record", "settings.sub_record", help_key="record")
        self._head(f, self.tr("settings.g_source"), help_key="record_source")
        self._source_by_name = {
            self.tr("settings.source_mic"): "microphone",
            self.tr("settings.source_system"): "system",
        }
        self.v_source = tk.StringVar(
            value=self._source_display(c.get("audio_source", "microphone")))
        self._row(f, self.tr("settings.source"),
                  self._opt(f, self.v_source, list(self._source_by_name)))
        self._note(f, self.tr("settings.note_source"))
        # The input device belongs beside the sound source: it is chosen for
        # this take, and the System tab no longer repeats it. The
        # tab builds against a service without audio too, where the system
        # default is the only truthful entry.
        getter = getattr(getattr(self, "svc", None), "input_device_names", None)
        names = list(getter() or []) if callable(getter) else []
        default_label = self.tr("settings.device_default")
        self._device_default = default_label
        self._device_by_name = {default_label: ""}
        self._device_by_name.update({name: name for name in names})
        current = str(c.get("input_device", ""))
        if current and current not in names:
            # A saved device that is not present right now keeps its own
            # entry: Save carries it over instead of erasing the choice to
            # the system default, so reconnecting it restores the pick.
            self._device_by_name[current] = current
        shown = next((disp for disp, val in self._device_by_name.items()
                      if val == current), default_label)
        self.v_device = tk.StringVar(value=shown)
        self._row(f, self.tr("settings.device"),
            self._opt(f, self.v_device, list(self._device_by_name), width=24))
        # The field shows the effective path, so an empty key reads as the
        # default folder and a redirected Documents profile still shows the
        # real place a take lands in.
        self._head(f, self.tr("settings.g_recordings_folder"), help_key="record_folder")
        self.v_recordings_folder = tk.StringVar(
            value=system_recording.folder_for(c))
        self._row(f, self.tr("settings.recording_folder"),
                  tk.Entry(f, textvariable=self.v_recordings_folder, width=46,
                           bg=FIELD_BG, fg=FG, insertbackground=FG,
                           relief="flat"))
        self.recordings_folder_btns = tk.Frame(f, bg=BG)
        for text, command in (
                (self.tr("settings.recording_folder_change"),
                 self._change_recordings_folder),
                (self.tr("settings.recording_folder_open"),
                 self._open_recordings_folder),
                (self.tr("settings.recording_folder_default"),
                 self._default_recordings_folder)):
            tk.Button(self.recordings_folder_btns, text=text, command=command,
                      bg="#22262E", fg=FG, relief="flat",
                      activebackground="#2A2F38", activeforeground=FG,
                      cursor="hand2").pack(side="left", padx=(0, 6))
        self._full(f, self.recordings_folder_btns)
        self._note(f, self.tr("settings.note_recordings_folder"))
        # The preset owns the final dictation pass's beam and temperature;
        # the window shows no raw temperature, so nothing here
        # can override the chosen preset.
        self._head(f, self.tr("settings.g_quality"), help_key="record_quality")
        self._quality_by_name = {
            self.tr("settings.quality_normal"): "normal",
            self.tr("settings.quality_accurate"): "accurate",
            self.tr("settings.quality_fast"): "fast",
        }
        self.v_quality = tk.StringVar(
            value=self._quality_label(c.get("quality_preset", "normal")))
        self._row(f, self.tr("settings.quality"),
                  self._opt(f, self.v_quality,
                            list(self._quality_by_name), width=26))
        self._note(f, self.tr("settings.note_quality"))
        # -- tab: recording --------------------------------------------------
        self._head(f, self.tr("settings.g_pauses"), help_key="record_pauses")
        self.v_silence = tk.IntVar(value=int(c.get("silence_ms", 2000)))
        self._row(f, self.tr("settings.silence"), self._scale(f, 500, 8000, 100,
                                                 self.v_silence))
        self._note(f, self.tr("settings.note_silence"))
        self.v_autostop = tk.BooleanVar(value=bool(c.get("auto_stop", True)))
        self._bind(f, self.v_autostop, self.tr("settings.autostop"))
        self.v_partial = tk.DoubleVar(value=float(c.get("partial_every_s", 1.5)))
        self._row(f, self.tr("settings.partial"), self._scale(f, 0.5, 5.0, 0.5,
                                                 self.v_partial))
        self._note(f, self.tr("settings.note_partial"))
        self.v_maxrec = tk.IntVar(value=int(c.get("max_record_s", 120)))
        self._row(f, self.tr("settings.maxrec"), self._scale(f, 30, 600, 30, self.v_maxrec))
        self._head(f, self.tr("settings.g_sound"), help_key="record_sound")
        self.v_beep_on = tk.BooleanVar(value=bool(c.get("beep_on", True)))
        self._bind(f, self.v_beep_on, self.tr("settings.beep_on"))
        self.v_beep_off = tk.BooleanVar(value=bool(c.get("beep_off", True)))
        self._bind(f, self.v_beep_off, self.tr("settings.beep_off"))
        self._head(f, self.tr("settings.g_text_rules"), help_key="record_text_rules")
        self.v_text_rules = tk.BooleanVar(value=bool(c.get("text_rules", False)))
        self._bind(f, self.v_text_rules, self.tr("settings.text_rules"))
        self._note(f, self.tr("settings.note_text_rules"))


    def _source_display(self, code):
        """The localized label for a stored audio_source code."""
        key = ("settings.source_system" if str(code or "") == "system"
               else "settings.source_mic")
        return self.tr(key)


    def _change_recordings_folder(self):
        """Pick the folder a system take writes to; the field follows."""
        current = self.v_recordings_folder.get().strip()
        options = {"parent": self.win,
                   "title": self.tr("settings.recording_folder_change")}
        if os.path.isdir(current):
            options["initialdir"] = current
        path = filedialog.askdirectory(**options)
        if path:
            self.v_recordings_folder.set(os.path.abspath(path))


    def _open_recordings_folder(self):
        """Open the field's effective folder in Explorer."""
        path = system_recording.folder_for(
            {"system_recordings_dir": self.v_recordings_folder.get()})
        try:
            # The folder is created by the first take, not at install, so on
            # a clean setup it does not exist yet and startfile would fail;
            # the writer's own rule creates it here first.
            system_recording.ensure_folder(path)
            os.startfile(path)  # noqa: S606 - opens the user's own folder
        except (system_recording.RecordingsFolderError, OSError):
            self.save_status.configure(text=self.tr(
                "settings.recording_folder_open_failed", path=path))


    def _default_recordings_folder(self):
        """Show the default path; Save writes an empty key for it."""
        self.v_recordings_folder.set(system_recording.default_folder())


    def _recordings_folder_value(self):
        """The key value the field means: empty when it shows the default."""
        folder = self.v_recordings_folder.get().strip().strip('"')
        if not folder:
            return ""
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(folder)))
        default = system_recording.default_folder()
        if os.path.normcase(path) == os.path.normcase(
                os.path.abspath(default)):
            return ""
        return path


    def _build_keys_tab(self, f):
        c = self.cfg
        self._pane_heading(f, "tabs.keys", "settings.sub_keys", help_key="keys")
        # -- tab: hotkeys -----------------------------------------------------
        self._head(f, self.tr("settings.g_keys_dictation"), help_key="keys_dictation")
        self.v_hotkey = tk.StringVar(value=c.get("hotkey", "ctrl+alt+space"))
        self._row(f, self.tr("settings.hotkey"),
                  tk.Entry(f, textvariable=self.v_hotkey, width=18,
                           bg=FIELD_BG, fg=FG, insertbackground=FG,
                           relief="flat"))
        self._note(f, self.tr("settings.note_hotkey"))
        self.v_hold = tk.BooleanVar(value=bool(c.get("hold_to_talk", False)))
        self._bind(f, self.v_hold, self.tr("settings.hold_to_talk"))
        self._note(f, self.tr("settings.note_hold_to_talk"))
        self._head(f, self.tr("settings.g_keys_panel"), help_key="keys_panel")
        self._key_row(f, "Esc", self.tr("keys.esc_cancel"))
        self._key_row(f, "Esc", self.tr("keys.esc_panel"))
        self._key_row(f, "Ctrl+Enter", self.tr("keys.ctrl_enter"))
        self._head(f, self.tr("settings.g_keys_paste"), help_key="keys_paste")
        self._key_row(f, "Shift+Insert", self.tr("keys.paste_shift_insert"))
        self._key_row(f, "Ctrl+V", self.tr("keys.paste_ctrl_v"))
        self._head(f, self.tr("settings.g_keys_settings"), help_key="keys_settings")
        self._key_row(f, "Ctrl+F", self.tr("keys.ctrl_f"))
        self._key_row(f, "Ctrl+S", self.tr("keys.ctrl_s"))
        self._key_row(f, "Esc", self.tr("keys.esc_settings"))
        self._head(f, self.tr("settings.g_keys_history"), help_key="keys_history")
        self._key_row(f, "Delete", self.tr("keys.delete_history"))
        self._key_row(f, "Ctrl+A", self.tr("keys.ctrl_a_history"))
        self._note(f, self.tr("keys.fixed_note"))


    def _key_row(self, f, keys_text, action_text):
        """A fixed key combination and what it does, the combo in bold mono."""
        rows = self.rows
        rows[f] = rows.get(f, 0)
        row = tk.Frame(f, bg=BG)
        row.grid(row=rows[f], column=0, columnspan=2, sticky="we",
                 padx=self._px(18), pady=self._px(3))
        combo = tk.Label(row, text=keys_text, font=("Consolas", 9, "bold"),
                         fg="#9ECBFF", bg=INPUT_BG, padx=self._px(8),
                         pady=self._px(2), width=14, anchor="center",
                         highlightthickness=1,
                         highlightbackground=ui_theme.EDGE_STRONG)
        combo.pack(side="left")
        description = tk.Label(row, text=action_text, font=("Segoe UI", 9),
                               fg=FG, bg=BG, justify="left",
                               wraplength=self._px(560))
        description.pack(side="left", padx=(self._px(12), 0))
        rows[f] += 1
        self._search_index.append(
            (keys_text + " " + action_text, self._frame_key[f],
             description, FG))


    def _build_model_tab(self, f):
        c = self.cfg
        self._pane_heading(f, "tabs.model", "settings.sub_model", help_key="model")
        # -- tab: model & language --------------------------------------------
        self._build_engine_block(f)
        # One dropdown per engine, each marking the model that lies on disk
        # and goes into dictation, plus the leftovers of older installs.
        # This is the settings' view of the installer's own store.
        self._build_language_models_block(f)
        # The selected engine's own model sits right under the engine row: one
        # block, and a switch redraws only that block.
        self._build_model_block(f)
        # Files, the HTTP API and history re-recognition stay on Whisper even
        # while dictation runs on GigaAM: the fact belongs to the tab, not to
        # one engine's block.
        self._note(f, self.tr("model.scope_whisper"))
        self._head(f, self.tr("settings.g_lang"), help_key="model_lang")
        lang_pairs = [(LANG_NAMES.get(x, x), x) for x in LANGS]
        # The tags beyond LANGS that the GigaAM checkpoints accept (kk, ky,
        # etc.): the label-to-code map _save writes must carry them
        # too, or a pinned Multilingual-v2 language could not reach the
        # dictation.
        for codes in engine_catalog.GIGAAM_MODEL_LANGUAGES.values():
            lang_pairs.extend((LANG_NAMES.get(code, code), code)
                              for code in codes)
        self._lang_by_name = dict(lang_pairs)
        cur_l = str(c.get("language", "en"))
        cur_l_disp = next((d for d, cd in lang_pairs if cd == cur_l), cur_l)
        self.v_lang = tk.StringVar(value=cur_l_disp)
        # A menu, not an OptionMenu: an engine that cannot take a language
        # keeps the entry visible and disabled with its reason.
        self.lang_button = tk.Menubutton(
            f, text=cur_l_disp, font=("Segoe UI", 10), fg=FG, bg=FIELD_BG,
            activebackground="#2A2F38", activeforeground=FG, relief="flat",
            highlightthickness=0, bd=0, anchor="w", width=20,
            indicatoron=True, padx=self._px(6), pady=self._px(2),
            cursor="hand2")
        self.lang_menu = tk.Menu(self.lang_button, tearoff=0, bg=FIELD_BG,
                                 fg=FG, activebackground=ACCENT,
                                 activeforeground="white",
                                 font=("Segoe UI", 10))
        self.lang_button.configure(menu=self.lang_menu)
        self._row(f, self.tr("settings.recog_lang"), self.lang_button)
        self.lang_note = self._note(f, self.tr("settings.note_recog"))
        self.v_lang.trace_add("write", lambda *a: self._sync_lang_button())
        self._build_lang_menu()
        ui_pairs = [("auto", "auto")] + [
            (LANG_NAMES.get(x, x), x) for x in i18n.available_locales()]
        self._ui_by_name = dict(ui_pairs)
        cur_ui = str(c.get("locale", "auto"))
        cur_ui_disp = next((d for d, cd in ui_pairs if cd == cur_ui), cur_ui)
        self.v_ui = tk.StringVar(value=cur_ui_disp)
        self._row(f, self.tr("settings.ui_lang"),
            self._opt(f, self.v_ui, [d for d, _ in ui_pairs], width=16))
        self._note(f, self.tr("settings.note_ui"))
        self._refresh_dictation_rows(force=True)
        self.win.after(700, self._poll_dictation_rows)


    # -- the language-model store --------------------------------------------
    def _gigaam_ckpt(self):
        """The checkpoint the config pins; the default when it names none."""
        return str(self.cfg.get("gigaam_model") or DEFAULTS["gigaam_model"])

    def _tinyasr_model(self):
        """The TinyASR pack the config pins; the default when it names none."""
        return str(self.cfg.get("tinyasr_model")
                   or DEFAULTS.get("tinyasr_model")
                   or engine_catalog.DEFAULT_TINYASR_MODEL)

    def _language_model_names(self):
        """Row names straight from the catalogs: no per-model keys to ship.

        Whisper rows take the shipped ``models.desc.<id>`` blurbs, GigaAM
        rows the shipped ``gigaam.model.<id>`` labels, TinyASR rows the
        shipped ``tinyasr.model.<id>`` labels.
        """
        names = {}
        for entry in model_catalog.LANGUAGE_MODELS:
            if entry.engine == engine_catalog.GIGAAM:
                names[entry.id] = self.tr("gigaam.model." + entry.id)
            elif entry.engine == engine_catalog.TINYASR:
                names[entry.id] = self.tr("tinyasr.model." + entry.id)
            else:
                names[entry.id] = (
                    model_catalog.description(entry.id,
                                              i18n.resolve(self.cfg))
                    or self.tr("models.desc." + entry.id))
        return names

    def _language_model_title(self, entry):
        """The row's name: the catalog blurb or the checkpoint label."""
        return self._language_model_names()[entry.id]

    def _language_model_short(self, entry):
        """The compact dropdown line of one entry: its id and its size."""
        return f"{entry.id} \u2014 {self.tr('model.size_gb', gb=entry.gb)}"

    def _engine_active_id(self, engine):
        """The one model of this engine the surface marks.

        The config's own choice wins while its files are usable (on this
        disk or in the shared cache): it is the model the next dictation
        would load. With no usable choice, a single model of that engine
        lying on disk is marked. An empty value written by a delete marks
        nothing: the engine stays unavailable until a model is picked.
        """
        if engine == engine_catalog.WHISPER:
            key = "model"
        elif engine == engine_catalog.TINYASR:
            key = "tinyasr_model"
        else:
            key = "gigaam_model"
        value = str(self.cfg.get(key) or "").strip()
        if value:
            for entry in model_catalog.for_engine(engine):
                if (entry.id == value or entry.source == value) and (
                        model_store.state(entry, MODELS_DIR) != "absent"):
                    return entry.id
        if key in self.cfg and not value:
            return ""
        on_disk = [entry for entry in model_catalog.for_engine(engine)
                   if model_store.state(entry, MODELS_DIR) == "on_disk"]
        return on_disk[0].id if len(on_disk) == 1 else ""

    def _language_model_active(self, entry):
        """Whether this entry is the one model its engine marks."""
        return entry.id == self._engine_active_id(entry.engine)

    def _build_language_models_block(self, f):
        """One dropdown per engine, then the models left over on disk.

        Each dropdown lists the engine's catalog with sizes and marks the
        model that lies on disk and goes into dictation; picking an absent
        model is a download through the model store, picking a present one
        makes it the engine's choice. Leftovers of older installs stay on
        their own list and are only ever removed by hand.
        """
        self._head(f, self.tr("model.manager_g"), help_key="model_manager")
        self._note(f, self.tr("model.manager_note"))
        self._model_download = ""
        self._model_progress = None
        self.language_pickers = {}
        box = tk.Frame(f, bg=BG)
        for engine, label_key in (
                (engine_catalog.WHISPER, "model.pick_whisper"),
                (engine_catalog.GIGAAM, "model.pick_gigaam"),
                (engine_catalog.TINYASR, "model.pick_tinyasr")):
            row = tk.Frame(box, bg=BG)
            tk.Label(row, text=self.tr(label_key), font=("Segoe UI", 10),
                     fg=FG, bg=BG, width=18, anchor="w").pack(side="left")
            button = tk.Menubutton(
                row, text=self.tr("model.choose_entry"),
                font=("Segoe UI", 10), fg=FG, bg=FIELD_BG,
                activebackground="#2A2F38", activeforeground=FG,
                relief="flat", highlightthickness=0, bd=0, anchor="w",
                indicatoron=True, padx=self._px(6), pady=self._px(2),
                cursor="hand2")
            menu = tk.Menu(button, tearoff=0, bg=FIELD_BG, fg=FG,
                           activebackground=ACCENT, activeforeground="white",
                           font=("Segoe UI", 10))
            button.configure(menu=menu)
            button.pack(side="left", padx=(self._px(8), 0))
            delete = tk.Button(
                row, text=self.tr("model.delete"),
                command=lambda e=engine: self._delete_engine_model(e),
                bg=FIELD_BG, fg=FG, relief="flat",
                activebackground="#2A2F38", activeforeground=FG,
                disabledforeground=DIM, font=("Segoe UI", 9),
                padx=self._px(10), pady=self._px(1), cursor="hand2",
                state="disabled")
            delete.pack(side="right", padx=(self._px(6), 0))
            row.pack(anchor="w", fill="x", pady=1)
            self.language_pickers[engine] = {
                "button": button, "menu": menu, "delete": delete,
                "hint": Hint(delete, self._px), "labels": None,
            }
        self._full(f, box)
        self._head(f, self.tr("model.others_g"), help_key="model_others")
        self._note(f, self.tr("model.others_note"))
        self.other_model_box = tk.Frame(f, bg=BG)
        self._full(f, self.other_model_box)
        status_row = tk.Frame(f, bg=BG)
        self.model_manager_status = tk.Label(
            status_row, text="", font=("Segoe UI", 9), fg="#9FE0A8", bg=BG,
            wraplength=self._px(420), justify="left", anchor="w")
        self.model_manager_status.pack(side="left")
        self.model_cancel_button = tk.Button(
            status_row, text=self.tr("model.cancel_download"),
            command=self._cancel_language_model, bg=FIELD_BG, fg=FG,
            relief="flat", activebackground="#2A2F38",
            activeforeground=FG, disabledforeground=DIM,
            font=("Segoe UI", 9), padx=self._px(10), pady=self._px(1),
            cursor="hand2", state="disabled")
        self.model_cancel_button.pack(side="right", padx=(self._px(6), 0))
        self._full(f, status_row)
        self.other_model_rows = {}
        self._other_signature = None
        self._refresh_language_models()

    def _fill_picker(self, engine, options, active_id):
        """Fill one dropdown; rebuild only when its lines really changed.

        The poller calls this every cycle, so a menu the person is reading
        must stay as it is: the rebuilt labels are compared first.
        """
        cells = self.language_pickers[engine]
        labels = []
        for entry in options:
            mark = "\u2022  " if entry.id == active_id else "     "
            labels.append(mark + self._language_model_short(entry))
        signature = (tuple(labels), str(active_id or ""))
        if cells.get("labels") == signature:
            return
        cells["labels"] = signature
        menu = cells["menu"]
        menu.delete(0, "end")
        for entry, label in zip(options, labels, strict=True):
            menu.add_command(
                label=label,
                command=lambda e=entry: self._on_language_model_pick(e))
        active = model_catalog.by_id(active_id) if active_id else None
        cells["button"].configure(
            text=(("\u2022  " + self._language_model_short(active))
                  if active is not None else self.tr("model.choose_entry")))

    def _refresh_language_models(self):
        """Redraw both pickers and the leftover list from disk and config.

        A download, a delete, a switch made here or in the tray all move the
        same facts; the widgets re-read ``model_store`` and the config
        instead of trusting what they showed a minute ago.
        """
        pickers = getattr(self, "language_pickers", None)
        if not pickers:
            return
        busy = str(getattr(self, "_model_download", "") or "")
        actives = {engine: self._engine_active_id(engine)
                   for engine in pickers}
        pair = {value for value in actives.values() if value}
        others = [entry for entry in model_store.models_on_disk(MODELS_DIR)
                  if entry.id not in pair]
        other_ids = {entry.id for entry in others}
        for engine, cells in pickers.items():
            options = [entry for entry in model_catalog.for_engine(engine)
                       if entry.id not in other_ids]
            self._fill_picker(engine, options, actives[engine])
            self._refresh_engine_delete(cells, actives[engine], busy)
            with contextlib.suppress(tk.TclError):
                cells["button"].configure(
                    state="normal" if not busy else "disabled")
        self._refresh_other_models(others, busy)
        with contextlib.suppress(tk.TclError):
            self.model_cancel_button.configure(
                state="normal" if busy else "disabled")
        self._sync_active_model_rows()

    def _refresh_engine_delete(self, cells, active_id, busy):
        """The row's Delete: aimed at the model this engine marks.

        The click goes to the service, which refuses the model of the
        current dictation with ``ModelInUse`` and the advice to switch the
        engine; the hint already carries that advice.
        """
        entry = model_catalog.by_id(active_id) if active_id else None
        hint = cells["hint"]
        hint.text = ""
        if entry is None:
            state = "disabled"
        else:
            if self._is_dictation_model(entry):
                hint.text = self.tr(
                    "model.delete_active",
                    name=self._language_model_title(entry))
            state = "normal" if not busy else "disabled"
        with contextlib.suppress(tk.TclError):
            cells["delete"].configure(state=state)

    def _is_dictation_model(self, entry):
        """Whether this entry is the model the current dictation holds."""
        eng = self._engine_code()
        if eng == engine_catalog.GIGAAM:
            value = str(self.cfg.get("gigaam_model") or "")
        elif eng == engine_catalog.TINYASR:
            value = str(self.cfg.get("tinyasr_model") or "")
        else:
            value = str(self.cfg.get("model") or "")
        return value in (str(entry.id), str(entry.source))

    def _delete_engine_model(self, engine):
        """The row's Delete: remove the one model this engine marks."""
        active_id = self._engine_active_id(engine)
        entry = model_catalog.by_id(active_id) if active_id else None
        if entry is not None:
            self._delete_language_model(entry)

    def _refresh_other_models(self, others, busy):
        """Rebuild the leftovers list: name, engine, size and a delete."""
        box = getattr(self, "other_model_box", None)
        if box is None:
            return
        signature = (tuple(entry.id for entry in others), busy)
        if getattr(self, "_other_signature", None) == signature:
            return
        self._other_signature = signature
        for child in box.winfo_children():
            child.destroy()
        self.other_model_rows = {}
        if not others:
            tk.Label(box, text=self.tr("model.others_empty"),
                     font=("Segoe UI", 9), fg=DIM, bg=BG,
                     anchor="w").pack(anchor="w")
            return
        for entry in others:
            row = tk.Frame(box, bg=BG)
            name = tk.Label(row, text=self._language_model_title(entry),
                            font=("Segoe UI", 10), fg=FG, bg=BG,
                            width=24, anchor="w")
            engine_name = tk.Label(row,
                                   text=self.tr("engine." + entry.engine),
                                   font=("Segoe UI", 9), fg=DIM, bg=BG,
                                   width=9, anchor="w")
            size = tk.Label(row, text=self.tr("model.size_gb", gb=entry.gb),
                            font=("Segoe UI", 9), fg=DIM, bg=BG,
                            width=9, anchor="w")
            button = tk.Button(
                row, text=self.tr("model.delete"),
                command=lambda e=entry: self._delete_language_model(e),
                bg=FIELD_BG, fg=FG, relief="flat",
                activebackground="#2A2F38", activeforeground=FG,
                disabledforeground=DIM, font=("Segoe UI", 9),
                padx=self._px(10), pady=self._px(1), cursor="hand2",
                state="normal" if not busy else "disabled")
            for widget in (name, engine_name, size):
                widget.pack(side="left")
            button.pack(side="right", padx=(self._px(6), 0))
            row.pack(anchor="w", fill="x", pady=1)
            self.other_model_rows[entry.id] = {
                "name": name, "engine": engine_name, "size": size,
                "button": button,
            }

    def _sync_active_model_rows(self):
        """Mirror the config into the active-model rows of the tab."""
        if hasattr(self, "v_model"):
            value = str(self.cfg.get("model", DEFAULT_MODEL) or "")
            if self.v_model.get() != value:
                self.v_model.set(value)
        if hasattr(self, "model_desc"):
            self._update_model_desc()
        self._refresh_gigaam_row()
        self._refresh_tinyasr_row()

    def _on_language_model_pick(self, entry):
        """A pick in one dropdown: adopt a present model, fetch an absent one."""
        if str(getattr(self, "_model_download", "") or ""):
            return
        if entry.id == self._engine_active_id(entry.engine):
            return
        if model_store.state(entry, MODELS_DIR) == "absent":
            self._download_language_model(entry)
            return
        self._select_language_model(entry)

    def _select_language_model(self, entry):
        """Make a present model the engine's choice through its own path.

        Dictation on that engine swaps it through the service (the same
        gated switch the settings always had); the other engine's value is
        written for the next switch, since its switch refuses while it does
        not dictate.
        """
        svc = getattr(self, "svc", None)
        engine = entry.engine
        if engine == self._engine_code():
            if engine == engine_catalog.WHISPER:
                setter_name = "set_model"
            elif engine == engine_catalog.TINYASR:
                setter_name = "set_tinyasr_model"
            else:
                setter_name = "set_gigaam_model"
            setter = getattr(svc, setter_name, None)
            if callable(setter):
                try:
                    setter(entry.id)
                except Exception as e:
                    self.log.exception("Model choice request: %s", e)
                return
        if engine == engine_catalog.WHISPER:
            cfg_key = "model"
        elif engine == engine_catalog.TINYASR:
            cfg_key = "tinyasr_model"
        else:
            cfg_key = "gigaam_model"
        self.cfg[cfg_key] = entry.id
        apply = getattr(svc, "apply_settings", None)
        if callable(apply):
            try:
                apply({cfg_key: entry.id})
            except Exception as e:
                self.log.exception("Model choice save: %s", e)
        self._refresh_language_models()

    def _download_language_model(self, entry):
        svc = getattr(self, "svc", None)
        downloader = getattr(svc, "download_model", None)
        if not callable(downloader):
            return
        progress = {"phase": "download", "name": entry.id}
        self._model_progress = progress
        self._model_download = entry.id
        self.model_manager_status.configure(text="")
        self._refresh_language_models()
        try:
            downloader(entry.id, progress)
        except Exception as e:
            self.log.exception("Model download request: %s", e)
            self._model_download = ""
            self._model_progress = None
            self.model_manager_status.configure(
                text=self.tr("model.download_failed",
                             name=self._language_model_title(entry),
                             detail=str(e)))
            self._refresh_language_models()
            return
        self._poll_language_models(progress)

    def _cancel_language_model(self):
        """Pull the service's cancel event; the poll draws the aftermath."""
        svc = getattr(self, "svc", None)
        cancel = getattr(svc, "cancel_download", None)
        if callable(cancel):
            cancel()

    def _poll_language_models(self, progress):
        """Follow the fetch the way ``_poll_model`` follows a switch."""
        try:
            if not self.win.winfo_exists():
                return
            p = dict(progress)
            phase = str(p.get("phase") or "")
            if phase == "download":
                total = int(p.get("total") or 0)
                done = int(p.get("done") or 0)
                self.model_manager_status.configure(text=self.tr(
                    "model.progress", name=str(p.get("name") or ""),
                    done=done // 1048576, total=total // 1048576,
                    percent=(done * 100 // total) if total else 0))
                self.win.after(400,
                               lambda: self._poll_language_models(progress))
                return
            self._model_download = ""
            self._model_progress = None
            self.model_manager_status.configure(
                text=self._model_result_line(phase, p))
            self._refresh_language_models()
            self._refresh_gigaam_row()
            self._refresh_tinyasr_row()
        except tk.TclError:
            pass

    def _model_result_line(self, phase, p):
        """One settled fetch, in the person's words."""
        if phase == "busy":
            return self.tr("dlg.phase_busy")
        if phase == "error":
            if str(p.get("code") or "") == "slot_taken":
                return self._slot_taken_line(p)
            return self.tr("model.download_failed",
                           name=str(p.get("name") or ""),
                           detail=str(p.get("detail") or ""))
        if phase == "cancelled":
            return self.tr("model.state_absent")
        live = getattr(getattr(self, "svc", None), "live", None) or {}
        manager = dict(live.get("model_manager") or {})
        if str(manager.get("code") or "") == "already":
            return self.tr("model.already_on_disk")
        return self.tr("model.state_on_disk")

    def _slot_taken_line(self, p):
        """The named refusal of a full slot: which engine, what to remove."""
        occupant = str(p.get("occupant") or "")
        if str(p.get("reason") or "") == "two_on_disk":
            return self.tr("model.slot_taken_two", occupant=occupant)
        return self.tr(
            "model.slot_taken_engine",
            engine=self.tr("engine." + str(p.get("engine") or "")),
            occupant=occupant)

    def _delete_language_model(self, entry):
        svc = getattr(self, "svc", None)
        remover = getattr(svc, "delete_model", None)
        if not callable(remover):
            return
        try:
            result = dict(remover(entry.id) or {})
        except Exception as e:
            self.log.exception("Model delete request: %s", e)
            return
        self.model_manager_status.configure(
            text=self._delete_result_line(entry, result))
        self._refresh_language_models()
        self._refresh_gigaam_row()
        self._refresh_tinyasr_row()

    def _delete_result_line(self, entry, result):
        """The refusal or the freed bytes, named on the row's status line."""
        code = str(result.get("code") or "")
        name = self._language_model_title(entry)
        if code == "ModelInUse":
            return self.tr("model.delete_active", name=name)
        if code == "CacheOnly":
            return self.tr("model.delete_cache_only", name=name)
        if code in ("ModelNotOnDisk", "UnknownModel"):
            return self.tr("model.state_absent")
        if code == "Busy":
            return self.tr("dlg.phase_busy")
        if result.get("ok"):
            return self.tr("model.delete_done", name=name,
                           mb=int(result.get("freed") or 0) // 1048576)
        return ""


    # -- dictation engine ----------------------------------------------------
    def _cfg_language(self):
        """The language the config pins; the shared dictation/file language."""
        return str(self.cfg.get("language") or "en")

    def _engine_code(self):
        """The engine the config pins; dictation follows it."""
        return str(self.cfg.get("engine") or engine_catalog.DEFAULT_ENGINE)

    def _engine_choices(self):
        """(id, label, enabled) for the window; an unavailable one names why.

        The service answers this for the tray (packages and their reason);
        the window narrows it further by the pinned language, because a
        switch to an engine that cannot take that language would be refused
        at the load - the row says so before the click.
        """
        entries = []
        svc = getattr(self, "svc", None)
        getter = getattr(svc, "engine_choices", None)
        if callable(getter):
            try:
                entries = [(str(i), str(label), bool(ok))
                           for i, label, ok in getter()]
            except Exception as e:  # noqa: BLE001 - the tab must still build
                self.log.debug("Engine choices: %s", e)
        if not entries:
            for item in engine_catalog.ENGINES:
                ok, reason = engine_catalog.probe(item.id)
                label = self.tr(item.label_key)
                if not ok:
                    label += " \u2014 " + self.tr(reason)
                entries.append((item.id, label, ok))
        language = self._cfg_language()
        out = []
        for engine_id, label, enabled in entries:
            eng_model = (
                self._tinyasr_model() if engine_id == engine_catalog.TINYASR
                else self._gigaam_ckpt()
            )
            if enabled and not engine_catalog.supports_language(
                    engine_id, language, eng_model):
                enabled = False
                label += " \u2014 " + self.tr("engine.reason.language")
            out.append((engine_id, label, enabled))
        return out

    def _build_engine_block(self, f):
        """The dictation engine row: the current one marked, the rest named."""
        self._head(f, self.tr("settings.g_engine"), help_key="model_engine")
        self.v_engine = tk.StringVar(value=self._engine_code())
        self.engine_box = tk.Frame(f, bg=BG)
        self.engine_buttons = {}
        for engine_id, label, enabled in self._engine_choices():
            button = tk.Radiobutton(
                self.engine_box, text=label, value=engine_id,
                variable=self.v_engine, command=self._on_engine_pick, bg=BG,
                fg=FG, activebackground=BG, activeforeground=FG,
                selectcolor=FIELD_BG, disabledforeground=DIM,
                highlightthickness=0, bd=0, anchor="w", justify="left",
                wraplength=self._px(560), font=("Segoe UI", 10),
                cursor="hand2", state="normal" if enabled else "disabled")
            button.pack(anchor="w")
            self.engine_buttons[engine_id] = button
        self._full(f, self.engine_box)
        self._note(f, self.tr("settings.note_engine"))
        ext_bar = tk.Frame(f, bg=FIELD_BG)
        self._voicestudio_banner_lbl = tk.Label(
            ext_bar, text="", font=("Segoe UI", 9),
            fg=DIM, bg=FIELD_BG,
            anchor="w", justify="left", wraplength=self._px(390),
        )
        self._voicestudio_banner_lbl.pack(
            side="left", fill="x", expand=True,
            padx=(self._px(10), self._px(6)), pady=self._px(6))
        tk.Button(
            ext_bar, text=self.tr("settings.open_connect_btn"),
            command=lambda: self._show("connect"),
            bg="#22262E", fg=FG, relief="flat", activebackground="#2A2F38",
            cursor="hand2", padx=self._px(8), pady=self._px(2),
        ).pack(side="right", padx=(0, self._px(8)), pady=self._px(6))
        self._full(f, ext_bar)
        self._refresh_voicestudio_banner()
        self._engine_drawn = self._engine_code()

    def _refresh_voicestudio_banner(self):
        lbl = getattr(self, "_voicestudio_banner_lbl", None)
        if lbl is None:
            return
        ext_url = str(self.cfg.get("external_asr_url") or "").strip()
        ext_msg = (
            self.tr("settings.voicestudio_slot_active", url=ext_url)
            if ext_url
            else self.tr("settings.voicestudio_slot_hint")
        )
        with contextlib.suppress(tk.TclError):
            lbl.configure(text=ext_msg, fg="#9FE0A8" if ext_url else DIM)

    def _on_engine_pick(self):
        """A click on the engine row: the service loads it in its own thread."""
        engine_id = str(self.v_engine.get() or "")
        current = self._engine_code()
        if not engine_id or engine_id == current:
            return
        svc = getattr(self, "svc", None)
        setter = getattr(svc, "set_engine", None)
        if not callable(setter):
            self.v_engine.set(current)
            return
        try:
            setter(engine_id)
        except Exception as e:
            self.log.exception("Engine switch request: %s", e)
            self.v_engine.set(current)
        else:
            # The load may take minutes (the first GigaAM download): the mark
            # follows the choice in flight until the service settles.
            self._engine_pending = engine_id

    def _build_model_block(self, f):
        """The chosen engine's model, one block under the engine row.

        Both variants are built once and only the current engine's is
        gridded, so a switch is a regrid, never a rebuild: the rows keep
        their state and the window keeps its size.
        """
        self.whisper_box = tk.Frame(f, bg=BG)
        self._full(f, self.whisper_box)
        self._frame_key[self.whisper_box] = "model"
        self.rows[self.whisper_box] = 0
        self._build_whisper_model_block(self.whisper_box)
        self.gigaam_box = tk.Frame(f, bg=BG)
        self._full(f, self.gigaam_box)
        self._frame_key[self.gigaam_box] = "model"
        self.rows[self.gigaam_box] = 0
        self._build_gigaam_block(self.gigaam_box)
        self.tinyasr_box = tk.Frame(f, bg=BG)
        self._full(f, self.tinyasr_box)
        self._frame_key[self.tinyasr_box] = "model"
        self.rows[self.tinyasr_box] = 0
        self._build_tinyasr_block(self.tinyasr_box)
        self._show_engine_model(self._engine_code())

    def _show_engine_model(self, engine=None):
        """Grid only the chosen engine's model block; the others hide.

        The engine may be switched from the tray as well, so the caller passes
        the service's current engine when it polls.
        """
        if not hasattr(self, "whisper_box"):
            return
        engine = engine or self._engine_code()
        with contextlib.suppress(tk.TclError):
            if engine == engine_catalog.GIGAAM:
                self.whisper_box.grid_remove()
                self.tinyasr_box.grid_remove()
                self.gigaam_box.grid()
            elif engine == engine_catalog.TINYASR:
                self.whisper_box.grid_remove()
                self.gigaam_box.grid_remove()
                self.tinyasr_box.grid()
            else:
                self.gigaam_box.grid_remove()
                self.tinyasr_box.grid_remove()
                self.whisper_box.grid()

    def _build_whisper_model_block(self, f):
        """Whisper's active model, its folders and the revision updates.

        The choice itself lives in the Whisper dropdown above:
        this block only names the model the config holds, its files and the
        folders a person may add, so one engine never shows two choosers.
        """
        c = self.cfg
        self._head(f, self.tr("model.g"), help_key="model_manager")
        self.v_model = tk.StringVar(
            value=str(c.get("model", DEFAULT_MODEL) or ""))
        self.model_desc = tk.Label(f, text="", font=("Segoe UI", 9),
                                   fg=DIM, bg=BG, wraplength=self._px(400),
                                   justify="left")
        self.model_desc.grid(row=self.rows.get(f, 0), column=0, columnspan=2,
                             sticky="w", padx=self._px(16))
        self.rows[f] = self.rows.get(f, 0) + 1
        # The row says whether these files are already here: a pick that still
        # has to download is the fact behind a first switch that takes minutes.
        self.model_state = tk.Label(f, text="", font=("Segoe UI", 9),
                                    fg=DIM, bg=BG, wraplength=self._px(400),
                                    justify="left", anchor="w")
        self._full(f, self.model_state)
        self._update_model_desc()
        self.v_model.trace_add("write", lambda *a: self._update_model_desc())
        self.v_keep = tk.BooleanVar(value=bool(c.get("model_keep_old", True)))
        self._bind(f, self.v_keep, self.tr("model.keep"))
        self.model_folders = model_folders.normalize(c.get("model_folders"))
        self._head(f, self.tr("model.local_g"), help_key="model_local")
        self._note(f, self.tr("model.local_note"))
        self.folder_list = tk.Listbox(f, height=4, width=46, bg=FIELD_BG,
                                      fg=FG, relief="flat",
                                      highlightthickness=0,
                                      selectbackground="#2E86DE",
                                      exportselection=False,
                                      font=("Segoe UI", 9))
        self._full(f, self.folder_list)
        folder_btns = tk.Frame(f, bg=BG)
        for text, command in (
                (self.tr("model.folder_add"), self._add_model_folder),
                (self.tr("model.folder_use"), self._use_model_folder),
                (self.tr("model.folder_remove"), self._remove_model_folder),
                (self.tr("model.folder_builtin"), self._use_builtin_model)):
            tk.Button(folder_btns, text=text, command=command, bg="#22262E",
                      fg=FG, relief="flat", activebackground="#2A2F38",
                      activeforeground=FG, cursor="hand2").pack(
                          side="left", padx=(0, 6))
        self._full(f, folder_btns)
        self.model_folder_status = tk.Label(
            f, text="", font=("Segoe UI", 9), fg="#9FE0A8", bg=BG,
            wraplength=self._px(420), justify="left", anchor="w")
        self._full(f, self.model_folder_status)
        self._refresh_model_folders()
        self.model_status = tk.Label(f, text="", font=("Segoe UI", 9),
                                     fg="#9FE0A8", bg=BG, wraplength=self._px(420),
                                     justify="left", anchor="w")
        self._full(f, self.model_status)
        self._build_model_update_block(f)

    def _gigaam_model_ids(self):
        """The GigaAM checkpoints this product offers (``asr_gigaam.MODELS``)."""
        try:
            import asr_gigaam
        except Exception as e:  # noqa: BLE001 - the tab still builds without it
            self.log.debug("GigaAM checkpoints: %s", e)
            return ["v4_rnnt", "v4_ctc"]
        return [str(name) for name in asr_gigaam.MODELS]

    def _gigaam_label(self, code):
        """The localized label for a stored checkpoint id."""
        for label, value in self._gigaam_by_name.items():
            if value == code:
                return label
        if self._gigaam_by_name:
            return next(iter(self._gigaam_by_name))
        return str(code)

    def _build_gigaam_block(self, f):
        """GigaAM's active checkpoint: its name, state and availability.

        The choice lives in the GigaAM dropdown above; this block
        only names the checkpoint the config holds and whether its weights
        are here, so both engines show one chooser in one place.
        """
        self._head(f, self.tr("settings.gigaam_g"), help_key="model_gigaam")
        self._gigaam_by_name = {
            self.tr("gigaam.model." + name): name
            for name in self._gigaam_model_ids()
        }
        self.gigaam_name = tk.Label(f, text="", font=("Segoe UI", 10),
                                    fg=FG, bg=BG, anchor="w",
                                    wraplength=self._px(400), justify="left")
        self._full(f, self.gigaam_name)
        self._note(f, self.tr("settings.note_gigaam_model"))
        self.v_gigaam = tk.StringVar(value="")
        self.gigaam_state = tk.Label(f, text="", font=("Segoe UI", 9),
                                     fg=DIM, bg=BG, wraplength=self._px(400),
                                     justify="left", anchor="w")
        self._full(f, self.gigaam_state)
        self._gigaam_drawn = self._gigaam_ckpt()
        self._refresh_gigaam_row()

    def _refresh_gigaam_row(self):
        """The active checkpoint's name and state follow the config."""
        if not hasattr(self, "gigaam_name"):
            return
        raw = self.cfg.get("gigaam_model")
        if "gigaam_model" in self.cfg and not str(raw or "").strip():
            name = ""
            state = self.tr("settings.gigaam_not_selected")
        else:
            pinned = str(raw or DEFAULTS["gigaam_model"])
            name = self._gigaam_label(pinned)
            state = self.tr(model_state_key(pinned, engine_catalog.GIGAAM))
        with contextlib.suppress(tk.TclError):
            self.gigaam_name.configure(text=name)
            if self.v_gigaam.get() != name:
                self.v_gigaam.set(name)
            self.gigaam_state.configure(text=state)

    def _tinyasr_model_ids(self):
        """The TinyASR model packs this product offers."""
        return [str(name) for name in engine_catalog.TINYASR_MODELS]

    def _tinyasr_label(self, code):
        """The localized label for a stored TinyASR model id."""
        for label, value in self._tinyasr_by_name.items():
            if value == code:
                return label
        if self._tinyasr_by_name:
            return next(iter(self._tinyasr_by_name))
        return str(code)

    def _build_tinyasr_block(self, f):
        """TinyASR's active pack: its name, state and availability."""
        self._head(f, self.tr("settings.tinyasr_g"), help_key="model_manager")
        self._tinyasr_by_name = {
            self.tr("tinyasr.model." + name): name
            for name in self._tinyasr_model_ids()
        }
        self.tinyasr_name = tk.Label(f, text="", font=("Segoe UI", 10),
                                     fg=FG, bg=BG, anchor="w",
                                     wraplength=self._px(400), justify="left")
        self._full(f, self.tinyasr_name)
        self._note(f, self.tr("settings.note_tinyasr_model"))
        self.v_tinyasr = tk.StringVar(value="")
        self.tinyasr_state = tk.Label(f, text="", font=("Segoe UI", 9),
                                      fg=DIM, bg=BG, wraplength=self._px(400),
                                      justify="left", anchor="w")
        self._full(f, self.tinyasr_state)
        self._tinyasr_drawn = self._tinyasr_model()
        self._refresh_tinyasr_row()

    def _refresh_tinyasr_row(self):
        """The active TinyASR pack's name and state follow the config."""
        if not hasattr(self, "tinyasr_name"):
            return
        raw = self.cfg.get("tinyasr_model")
        if "tinyasr_model" in self.cfg and not str(raw or "").strip():
            name = ""
            state = self.tr("settings.tinyasr_not_selected")
        else:
            pinned = str(raw or self._tinyasr_model())
            name = self._tinyasr_label(pinned)
            state = self.tr(model_state_key(pinned, engine_catalog.TINYASR))
        with contextlib.suppress(tk.TclError):
            self.tinyasr_name.configure(text=name)
            if self.v_tinyasr.get() != name:
                self.v_tinyasr.set(name)
            self.tinyasr_state.configure(text=state)

    def _sync_lang_button(self):
        """The menubutton shows the chosen language; the trace keeps it live."""
        if not hasattr(self, "lang_button"):
            return
        with contextlib.suppress(tk.TclError):
            self.lang_button.configure(text=self.v_lang.get())

    def _lang_code(self):
        """The language code the row means; an unknown label keeps the config's."""
        return self._lang_by_name.get(self.v_lang.get(),
                                      self.cfg.get("language", "en"))

    def _build_lang_menu(self):
        """Fill the language menu with exactly the checkpoint's set.

        GigaAM lists the languages of the chosen checkpoint — twenty-one on
        Multilingual-v2, two on v4: the global ``LANGS`` frame
        would hide tags the API already accepts. Whisper keeps ``LANGS``.
        A pinned language outside the drawn set stays visible and disabled
        with its reason: a checkpoint switch never erases it silently.
        """
        if not hasattr(self, "lang_menu"):
            return
        self.lang_menu.delete(0, "end")
        eng = self._engine_code()
        gigaam = eng == engine_catalog.GIGAAM
        tinyasr = eng == engine_catalog.TINYASR
        if gigaam:
            model = self._gigaam_ckpt()
            codes = list(engine_catalog.gigaam_languages(model))
        elif tinyasr:
            model = self._tinyasr_model()
            codes = list(engine_catalog.tinyasr_languages(model))
        else:
            model = self._gigaam_ckpt()
            codes = list(LANGS)
        current = self._lang_code()
        if (gigaam or tinyasr) and current and current not in codes:
            codes.append(current)
        blocked_key = ("settings.lang_blocked_tinyasr" if tinyasr
                       else "settings.lang_blocked")
        for code in codes:
            display = LANG_NAMES.get(code, code)
            if engine_catalog.supports_language(eng, code, model):
                mark = "\u2022  " if code == current else ""
                self.lang_menu.add_command(
                    label=mark + display,
                    command=lambda c=code: self._pick_language(c))
            else:
                self.lang_menu.add_command(
                    label=display + " \u2014 " + self.tr(blocked_key),
                    state="disabled", foreground=DIM)
        self._refresh_lang_note()
        self._gigaam_drawn = self._gigaam_ckpt()
        self._tinyasr_drawn = self._tinyasr_model()

    def _refresh_lang_note(self):
        """The note under the language row, in the engine's own words."""
        if not hasattr(self, "lang_note"):
            return
        eng = self._engine_code()
        if eng == engine_catalog.GIGAAM:
            key = "settings.note_lang_gigaam"
        elif eng == engine_catalog.TINYASR:
            key = "settings.note_lang_tinyasr"
        else:
            key = "settings.note_recog"
        self.lang_note.configure(text=self.tr(key))

    def _pick_language(self, code):
        """A menu choice: only a language the live checkpoint can take.

        The check follows the chosen checkpoint, not just the engine: kk
        reaches the row on Multilingual-v2 and never on v4.
        """
        eng = self._engine_code()
        model = (self._tinyasr_model() if eng == engine_catalog.TINYASR
                 else self._gigaam_ckpt())
        if not engine_catalog.supports_language(eng, code, model):
            return
        self.v_lang.set(LANG_NAMES.get(code, code))
        self._build_lang_menu()

    def _sync_lang_value(self):
        """The row follows the config's language after a live engine switch."""
        display = LANG_NAMES.get(self._cfg_language(), self._cfg_language())
        if self.v_lang.get() != display:
            self.v_lang.set(display)

    def _refresh_dictation_rows(self, force=False):
        """Redraw the engine, language and GigaAM rows after a live switch.

        A switch runs in the service's own thread and may come from the tray
        as well, so the window polls instead of waiting on its own click; the
        open tab is never rebuilt, only its rows are reconfigured.
        """
        if not hasattr(self, "v_engine") or not hasattr(self, "lang_menu"):
            return
        engine = self._engine_code()
        pending = str(getattr(self, "_engine_pending", "") or "")
        svc = getattr(self, "svc", None)
        if pending and str(getattr(svc, "state", "")) == STATE_LOADING:
            engine = pending      # the load in flight, not a lie about it
        else:
            self._engine_pending = ""
        changed = force or engine != getattr(self, "_engine_drawn", None)
        self._engine_drawn = engine
        self._show_engine_model(engine)
        self._refresh_language_models()
        if not changed:
            self._refresh_gigaam_row()
            self._refresh_tinyasr_row()
            # The checkpoint can move while the engine stays GigaAM or
            # TinyASR (a switch here or in the tray): the language set
            # belongs to the model, so a moved one rebuilds the menu.
            if ((engine == engine_catalog.GIGAAM
                    and getattr(self, "_gigaam_drawn", None)
                    != self._gigaam_ckpt())
                    or (engine == engine_catalog.TINYASR
                        and getattr(self, "_tinyasr_drawn", None)
                        != self._tinyasr_model())):
                self._build_lang_menu()
            return
        if str(self.v_engine.get()) != engine:
            self.v_engine.set(engine)
        self._sync_lang_value()
        for engine_id, label, enabled in self._engine_choices():
            button = self.engine_buttons.get(engine_id)
            if button is None:
                continue
            try:
                button.configure(text=label,
                                 state="normal" if enabled else "disabled")
            except tk.TclError:
                return
        self._build_lang_menu()
        self._refresh_lang_note()
        self._refresh_gigaam_row()
        self._refresh_tinyasr_row()

    def _poll_dictation_rows(self):
        """Follow a switch made here or in the tray without closing the tab."""
        try:
            if not self.win.winfo_exists():
                return
            self._refresh_dictation_rows()
            self._refresh_header_model()
        except tk.TclError:
            return
        self.win.after(600, self._poll_dictation_rows)


    # -- model revision updates ----------------------------------------------
    def _build_model_update_block(self, f):
        """The revision proposal, the Update button and the manual check."""
        self._head(f, self.tr("model.update_g"), help_key="model_updates")
        self.model_update_label = tk.Label(
            f, text="", font=("Segoe UI", 9, "bold"), fg="#E5C07B", bg=BG,
            wraplength=self._px(440), justify="left", anchor="w")
        self._full(f, self.model_update_label)
        row = tk.Frame(f, bg=BG)
        self.model_update_button = tk.Button(
            row, text=self.tr("model.update_now"), command=self._update_model_now,
            bg="#22262E", fg=FG, relief="flat", activebackground="#2A2F38",
            activeforeground=FG, disabledforeground=DIM, font=("Segoe UI", 9),
            padx=self._px(10), cursor="hand2")
        self.model_update_button.pack(side="left", padx=(0, 6))
        self.model_decline_button = tk.Button(
            row, text=self.tr("model.update_later"),
            command=self._decline_model_update,
            bg="#22262E", fg=FG, relief="flat", activebackground="#2A2F38",
            activeforeground=FG, disabledforeground=DIM, font=("Segoe UI", 9),
            padx=self._px(10), cursor="hand2")
        self.model_decline_button.pack(side="left", padx=(0, 6))
        self.model_check_button = tk.Button(
            row, text=self.tr("model.update_check"),
            command=self._check_model_updates,
            bg="#22262E", fg=FG, relief="flat", activebackground="#2A2F38",
            activeforeground=FG, font=("Segoe UI", 9), padx=self._px(10),
            cursor="hand2")
        self.model_check_button.pack(side="left")
        self._full(f, row)
        self.model_update_status = tk.Label(
            f, text="", font=("Segoe UI", 9), fg=DIM, bg=BG,
            wraplength=self._px(440), justify="left", anchor="w")
        self._full(f, self.model_update_status)
        self._refresh_model_update()
        self.win.after(700, self._poll_model_update)

    def _model_update_offer(self):
        svc = getattr(self, "svc", None)
        offers = getattr(svc, "pending_model_update", None) or {}
        return next(iter(offers), "")

    def _refresh_model_update(self):
        svc = getattr(self, "svc", None)
        offers = getattr(svc, "pending_model_update", None) or {}
        state = str(getattr(svc, "model_update_state", "idle") or "idle")
        model = next(iter(offers), "")
        updating = state == "updating"
        self.model_update_label.configure(
            text=self.tr("model.update_found", model=model) if model else "")
        flag = "disabled" if updating or not model else "normal"
        self.model_update_button.configure(
            state=flag,
            text=self.tr("model.updating") if updating
            else self.tr("model.update_now"))
        self.model_decline_button.configure(state=flag)
        status_key = {
            "checking": "model.update_checking",
            "latest": "model.update_latest",
            "updating": "model.update_downloading",
            "done": "model.update_done",
            "error": "model.update_failed",
        }.get(state, "")
        self.model_update_status.configure(
            text=self.tr(status_key) if status_key else "")

    def _check_model_updates(self):
        svc = getattr(self, "svc", None)
        if svc is not None:
            try:
                svc.check_model_updates_now()
            except Exception as e:
                self.log.exception("Model update check request: %s", e)
        self._refresh_model_update()

    def _update_model_now(self):
        model = self._model_update_offer()
        svc = getattr(self, "svc", None)
        if not model or svc is None:
            return
        state = str(getattr(svc, "model_update_state", "idle") or "idle")
        if state == "updating":
            return
        ok = False
        try:
            ok = bool(svc.apply_pending_model_update(model))
        except Exception as e:
            self.log.exception("Model update request: %s", e)
        self._refresh_model_update()
        if not ok:
            self.model_update_status.configure(text=self.tr("model.update_busy"))

    def _decline_model_update(self):
        model = self._model_update_offer()
        svc = getattr(self, "svc", None)
        if not model or svc is None:
            return
        try:
            svc.decline_pending_model_update(model)
        except Exception as e:
            self.log.exception("Model update decline: %s", e)
        self._refresh_model_update()

    def _poll_model_update(self):
        try:
            if not self.win.winfo_exists():
                return
            self._refresh_model_update()
        except tk.TclError:
            return
        self.win.after(700, self._poll_model_update)



    # -- local model folders -------------------------------------------------
    def _folder_state(self, problem):
        """The localized validity mark for a folder problem code."""
        if problem is None:
            return self.tr("model.folder_valid")
        if problem == "missing_model_bin":
            return self.tr("model.folder_missing_bin")
        if problem == "not_a_folder":
            return self.tr("model.folder_missing_dir")
        return self.tr("model.folder_invalid")

    def _refresh_model_folders(self, select=None):
        """Redraw the folder list: name, path, validity, current mark.

        Validity is computed here, every time the list is drawn, so a folder
        that lost its model.bin turns invalid instead of keeping a mark.
        """
        self.folder_list.delete(0, "end")
        current = str(self.cfg.get("model") or "")
        for entry in self.model_folders:
            state = self._folder_state(
                model_folders.folder_problem(entry["path"]))
            mark = ""
            if model_folders.is_current(current, entry["path"]):
                mark = self.tr("model.folder_current")
            self.folder_list.insert("end", self.tr(
                "model.folder_row", name=entry["name"], path=entry["path"],
                state=state, current=mark))
        if select is not None and 0 <= select < len(self.model_folders):
            self.folder_list.selection_set(select)
            self.folder_list.see(select)

    def _selected_model_folder(self):
        """The index under the folder list's cursor, or None with a hint."""
        selected = self.folder_list.curselection()
        if not selected:
            self.model_folder_status.configure(
                text=self.tr("model.folder_select"))
            return None
        index = int(selected[0])
        if not 0 <= index < len(self.model_folders):
            return None
        return index

    def _add_model_folder(self):
        """Pick a directory; a folder without model.bin is refused, not added."""
        path = filedialog.askdirectory(
            parent=self.win, title=self.tr("model.folder_add"))
        if not path:
            return
        path = model_folders.absolute(path)
        problem = model_folders.folder_problem(path)
        if problem:
            self.model_folder_status.configure(text=self.tr(
                "model.folder_bad", path=path,
                reason=self._folder_state(problem)))
            return
        if any(model_folders.same_path(entry["path"], path)
               for entry in self.model_folders):
            self.model_folder_status.configure(
                text=self.tr("model.folder_dup", path=path))
            return
        if len(self.model_folders) >= model_folders.MAX_MODEL_FOLDERS:
            self.model_folder_status.configure(text=self.tr(
                "model.folder_limit", n=model_folders.MAX_MODEL_FOLDERS))
            return
        name = model_folders.name_for(path)
        self.model_folders.append({"name": name, "path": path})
        self._refresh_model_folders(select=len(self.model_folders) - 1)
        self.model_folder_status.configure(
            text=self.tr("model.folder_added", name=name))

    def _use_model_folder(self):
        """Switch to the selected folder through the one existing flow.

        The folder is checked before anything is applied: a row that lost its
        model.bin never becomes current, so the model in use stays as it was.
        Save applies the settings and starts the switch with its progress.
        """
        index = self._selected_model_folder()
        if index is None:
            return
        entry = self.model_folders[index]
        problem = model_folders.folder_problem(entry["path"])
        if problem:
            self.model_folder_status.configure(text=self.tr(
                "model.folder_bad", path=entry["path"],
                reason=self._folder_state(problem)))
            return
        self.v_model.set(entry["path"])
        self._save()

    def _remove_model_folder(self):
        """Drop the record; the folder and its files are never touched."""
        index = self._selected_model_folder()
        if index is None:
            return
        entry = self.model_folders[index]
        if model_folders.is_current(self.cfg.get("model"), entry["path"]):
            self.model_folder_status.configure(
                text=self.tr("model.folder_current_keep", name=entry["name"]))
            return
        del self.model_folders[index]
        self._refresh_model_folders()
        self.model_folder_status.configure(text=self.tr(
            "model.folder_removed", name=entry["name"], path=entry["path"]))

    def _use_builtin_model(self):
        """Select a catalog model again; a local folder stops being current."""
        name = str(self.v_model.get() or "")
        if name in MODELS:
            self.model_folder_status.configure(
                text=self.tr("model.folder_builtin_already", name=name))
            return
        self.v_model.set(DEFAULT_MODEL)
        self._save()


    def _quality_label(self, code):
        """The localized preset label for a stored code; unknown -> normal."""
        for label, value in self._quality_by_name.items():
            if value == code:
                return label
        return self.tr("settings.quality_normal")


    def _quality_code(self):
        """The preset code Save writes; an unknown label reads as normal."""
        return self._quality_by_name.get(
            self.v_quality.get(), DEFAULTS["quality_preset"])


    def _build_dictionary_tab(self, f):
        c = self.cfg
        self._pane_heading(f, "tabs.dictionary", "settings.sub_dictionary", help_key="dictionary")
        # -- tab: dictionary -----------------------------------------------------
        self.dictionary = dictionary.normalize(c.get("dictionary"))
        self._head(f, self.tr("dictionary.g"), help_key="dictionary")
        self._note(f, self.tr("dictionary.note"))
        self.dic_list = tk.Listbox(f, height=6, width=46, bg=FIELD_BG,
                                   fg=FG, relief="flat", highlightthickness=0,
                                   selectbackground="#2E86DE",
                                   font=("Segoe UI", 9))
        self._full(f, self.dic_list)
        self.v_dic_from = tk.StringVar(value="")
        self.v_dic_to = tk.StringVar(value="")
        self._row(f, self.tr("dictionary.from"),
            tk.Entry(f, textvariable=self.v_dic_from, width=26,
                     bg=FIELD_BG, fg=FG, insertbackground=FG, relief="flat"))
        self._row(f, self.tr("dictionary.to"),
            tk.Entry(f, textvariable=self.v_dic_to, width=26,
                     bg=FIELD_BG, fg=FG, insertbackground=FG, relief="flat"))
        dic_btns = tk.Frame(f, bg=BG)
        for text, command in (
                (self.tr("dictionary.add"), self._add_entry),
                (self.tr("dictionary.remove"), self._remove_entry),
                (self.tr("dictionary.import"), self._import_entries),
                (self.tr("dictionary.export"), self._export_entries)):
            tk.Button(dic_btns, text=text, command=command, bg="#22262E",
                      fg=FG, relief="flat", activebackground="#2A2F38",
                      activeforeground=FG, cursor="hand2").pack(
                          side="left", padx=(0, 6))
        self._full(f, dic_btns)
        preview_row = tk.Frame(f, bg=BG)
        tk.Button(preview_row, text=self.tr("dictionary.preview"),
                  command=self._preview, bg="#22262E", fg=FG, relief="flat",
                  activebackground="#2A2F38", activeforeground=FG,
                  cursor="hand2").pack(side="left")
        self.v_dic_sample = tk.StringVar(value="")
        tk.Entry(preview_row, textvariable=self.v_dic_sample, width=30,
                 bg=FIELD_BG, fg=FG, insertbackground=FG,
                 relief="flat").pack(side="left", padx=(8, 0))
        self._full(f, preview_row)
        self._head(f, self.tr("dictionary.frequent"), help_key="dictionary_frequent")
        self._note(f, self.tr("dictionary.frequent_note"))
        self.sug_list = tk.Listbox(f, height=4, width=46, bg=FIELD_BG,
                                   fg=FG, relief="flat", highlightthickness=0,
                                   selectbackground="#2E86DE",
                                   font=("Segoe UI", 9))
        self._full(f, self.sug_list)
        sug_btns = tk.Frame(f, bg=BG)
        tk.Button(sug_btns, text=self.tr("dictionary.frequent_add"),
                  command=self._add_suggestion, bg="#22262E", fg=FG,
                  relief="flat", activebackground="#2A2F38",
                  activeforeground=FG, cursor="hand2").pack(side="left")
        self._full(f, sug_btns)
        self.dic_status = tk.Label(f, text="", font=("Segoe UI", 9),
                                   fg="#9FE0A8", bg=BG, wraplength=self._px(420),
                                   justify="left", anchor="w")
        self._full(f, self.dic_status)
        self._refresh_dictionary()
        self._refresh_suggestions()
        self._build_profiles_section(f)


    def _build_profiles_section(self, f):
        """By-app profiles: their own terms and snippets per window (F14)."""
        self._head(f, self.tr("profiles.g"))
        self._note(f, self.tr("profiles.note"))
        self.app_profiles = normalize_app_profiles(
            self.cfg.get("app_profiles"))
        self.profile_list = tk.Listbox(f, height=5, width=46, bg=FIELD_BG,
                                       fg=FG, relief="flat",
                                       highlightthickness=0,
                                       selectbackground="#2E86DE",
                                       exportselection=False,
                                       font=("Segoe UI", 9))
        self._full(f, self.profile_list)
        self.profile_list.bind("<<ListboxSelect>>", self._load_profile)
        self.v_profile_name = tk.StringVar(value="")
        self.v_profile_process = tk.StringVar(value="")
        self.v_profile_window = tk.StringVar(value="")
        self.v_profile_transform_cmd = tk.StringVar(value="")
        self.v_profile_transform_timeout = tk.StringVar(value="")
        for key, var in (("profiles.name", self.v_profile_name),
                         ("profiles.process", self.v_profile_process),
                         ("profiles.window", self.v_profile_window),
                         ("profiles.transform_command", self.v_profile_transform_cmd)):
            self._row(f, self.tr(key),
                tk.Entry(f, textvariable=var, width=26, bg=FIELD_BG,
                         fg=FG, insertbackground=FG, relief="flat"))
        self._row(f, self.tr("profiles.transform_timeout"),
            tk.Entry(f, textvariable=self.v_profile_transform_timeout, width=10,
                     bg=FIELD_BG, fg=FG, insertbackground=FG, relief="flat"))
        self.profile_status = tk.Label(f, text="", font=("Segoe UI", 9),
                                       fg="#9FE0A8", bg=BG,
                                       wraplength=self._px(420),
                                       justify="left", anchor="w")
        profile_btns = tk.Frame(f, bg=BG)
        for text, command in (
                (self.tr("profiles.add"), self._add_profile),
                (self.tr("profiles.apply"), self._apply_profile),
                (self.tr("profiles.remove"), self._remove_profile)):
            tk.Button(profile_btns, text=text, command=command, bg="#22262E",
                      fg=FG, relief="flat", activebackground="#2A2F38",
                      activeforeground=FG, cursor="hand2").pack(
                          side="left", padx=(0, 6))
        self._full(f, profile_btns)
        self._full(f, self.profile_status)

        self._head(f, self.tr("profiles.terms"), help_key="profiles")
        self.profile_term_list = tk.Listbox(
            f, height=4, width=46, bg=FIELD_BG, fg=FG, relief="flat",
            highlightthickness=0, selectbackground="#2E86DE",
            exportselection=False, font=("Segoe UI", 9))
        self._full(f, self.profile_term_list)
        self.v_profile_from = tk.StringVar(value="")
        self.v_profile_to = tk.StringVar(value="")
        for key, var in (("dictionary.from", self.v_profile_from),
                         ("dictionary.to", self.v_profile_to)):
            self._row(f, self.tr(key),
                tk.Entry(f, textvariable=var, width=26, bg=FIELD_BG,
                         fg=FG, insertbackground=FG, relief="flat"))
        term_btns = tk.Frame(f, bg=BG)
        for text, command in (
                (self.tr("dictionary.add"), self._add_profile_term),
                (self.tr("dictionary.remove"), self._remove_profile_term)):
            tk.Button(term_btns, text=text, command=command, bg="#22262E",
                      fg=FG, relief="flat", activebackground="#2A2F38",
                      activeforeground=FG, cursor="hand2").pack(
                          side="left", padx=(0, 6))
        self._full(f, term_btns)
        self.profile_term_status = tk.Label(
            f, text="", font=("Segoe UI", 9), fg="#9FE0A8", bg=BG,
            wraplength=self._px(420), justify="left", anchor="w")
        self._full(f, self.profile_term_status)

        self._head(f, self.tr("profiles.snippets"), help_key="profiles")
        self.profile_snippet_list = tk.Listbox(
            f, height=4, width=46, bg=FIELD_BG, fg=FG, relief="flat",
            highlightthickness=0, selectbackground="#2E86DE",
            exportselection=False, font=("Segoe UI", 9))
        self._full(f, self.profile_snippet_list)
        self.v_profile_trigger = tk.StringVar(value="")
        self.v_profile_text = tk.StringVar(value="")
        for key, var in (("snippets.trigger", self.v_profile_trigger),
                         ("snippets.text", self.v_profile_text)):
            self._row(f, self.tr(key),
                tk.Entry(f, textvariable=var, width=26, bg=FIELD_BG,
                         fg=FG, insertbackground=FG, relief="flat"))
        snippet_btns = tk.Frame(f, bg=BG)
        for text, command in (
                (self.tr("snippets.add"), self._add_profile_snippet),
                (self.tr("snippets.remove"), self._remove_profile_snippet)):
            tk.Button(snippet_btns, text=text, command=command, bg="#22262E",
                      fg=FG, relief="flat", activebackground="#2A2F38",
                      activeforeground=FG, cursor="hand2").pack(
                          side="left", padx=(0, 6))
        self._full(f, snippet_btns)
        self.profile_snippet_status = tk.Label(
            f, text="", font=("Segoe UI", 9), fg="#9FE0A8", bg=BG,
            wraplength=self._px(420), justify="left", anchor="w")
        self._full(f, self.profile_snippet_status)
        self._refresh_profiles()


    def _build_history_tab(self, f):
        c = self.cfg
        header = tk.Frame(f, bg=BG)
        header.pack(fill="x", padx=self._px(18),
                    pady=(self._px(18), self._px(2)))
        title = tk.Label(header, text=self.tr("tabs.history"),
                         font=("Segoe UI", 15, "bold"), fg=FG, bg=BG)
        title.pack(side="left")
        help_links.make_help_button(
            header, "history", lambda: i18n.resolve(self.cfg), self._px,
            bg=BG, fg=DIM,
        ).pack(side="right")
        subtitle = tk.Label(f, text=self.tr("settings.sub_history"),
                            font=("Segoe UI", 9), fg=DIM, bg=BG)
        subtitle.pack(anchor="w", padx=self._px(18),
                      pady=(0, self._px(8)))
        self._search_index.append((self.tr("tabs.history"), "history",
                                   title, None))
        self._search_index.append((self.tr("settings.sub_history"), "history",
                                   subtitle, DIM))

        # -- bottom: history settings ---------------------------------------
        settings = tk.Frame(f, bg=FIELD_BG)
        settings.pack(side="bottom", fill="x", padx=self._px(18),
                      pady=(self._px(8), self._px(12)))
        tk.Frame(settings, bg=LINE, height=self._px(1)).pack(fill="x")
        self.v_history = tk.BooleanVar(value=bool(c.get("history", False)))
        self.v_history_app = tk.BooleanVar(
            value=bool(c.get("history_app", False)))
        for var, text in ((self.v_history, self.tr("history.enable")),
                          (self.v_history_app, self.tr("history.app"))):
            row = tk.Frame(settings, bg=FIELD_BG)
            row.pack(fill="x", padx=self._px(10), pady=(self._px(8), 0))
            label = tk.Label(row, text=text, font=("Segoe UI", 10), fg=FG,
                             bg=FIELD_BG, anchor="w", cursor="hand2",
                             justify="left")
            label.pack(side="left", fill="x", expand=True)
            toggle = _Toggle(row, var, self._px)
            toggle.pack(side="right")
            label.bind("<Button-1>", toggle.invoke)
            self._search_index.append((text, "history", label, FG))
        note = tk.Label(settings, text=self.tr("history.note",
                                               n=history.MAX_RECORDS),
                        font=("Segoe UI", 8), fg=DIM, bg=FIELD_BG,
                        anchor="w", justify="left")
        note.pack(fill="x", padx=self._px(10),
                  pady=(self._px(6), self._px(8)))
        self._auto_wrap(note, 760)

        # -- compact JSONL phrase archive card ------------------------------
        archive_card = tk.Frame(f, bg=FIELD_BG)
        archive_card.pack(side="bottom", fill="x", padx=self._px(18),
                          pady=(self._px(4), 0))
        tk.Frame(archive_card, bg=LINE, height=self._px(1)).pack(fill="x")
        self._archive_layout_map = {
            self.tr("archive.layout_monthly"): "monthly",
            self.tr("archive.layout_single"): "single",
        }
        self._archive_retention_map = {
            self.tr("archive.retention_30d"): "30d",
            self.tr("archive.retention_90d"): "90d",
            self.tr("archive.retention_365d"): "365d",
            self.tr("archive.retention_forever"): "forever",
        }
        self.v_archive_enabled = tk.BooleanVar(
            value=bool(c.get("archive_enabled", False)))
        self.v_archive_save_raw = tk.BooleanVar(
            value=bool(c.get("archive_save_raw", True)))
        self.v_archive_layout = tk.StringVar(
            value=self._choice_label(
                self._archive_layout_map,
                archive_mod.normalize_layout(c.get("archive_layout")),
                archive_mod.DEFAULT_LAYOUT))
        self.v_archive_retention = tk.StringVar(
            value=self._choice_label(
                self._archive_retention_map,
                archive_mod.normalize_retention(c.get("archive_retention")),
                archive_mod.DEFAULT_RETENTION))
        arch_top = tk.Frame(archive_card, bg=FIELD_BG)
        arch_top.pack(fill="x", padx=self._px(10), pady=(self._px(6), self._px(4)))
        arch_title = tk.Label(
            arch_top, text=self.tr("archive.title"),
            font=("Segoe UI", 9, "bold"), fg=DIM, bg=FIELD_BG)
        arch_title.pack(side="left", padx=(0, self._px(10)))
        self._search_index.append(
            (self.tr("archive.title"), "history", arch_title, DIM))
        for var, key in ((self.v_archive_enabled, "archive.enable"),
                         (self.v_archive_save_raw, "archive.save_raw")):
            text = self.tr(key)
            chk = tk.Checkbutton(
                arch_top, text=text, variable=var,
                bg=FIELD_BG, fg=FG, selectcolor=BG,
                activebackground=FIELD_BG, activeforeground=FG,
                font=("Segoe UI", 9), highlightthickness=0, cursor="hand2")
            chk.pack(side="left", padx=(0, self._px(10)))
            self._search_index.append((text, "history", chk, FG))
        for label_key, var, mapping, width in (
                ("archive.retention", self.v_archive_retention,
                 self._archive_retention_map, 11),
                ("archive.layout", self.v_archive_layout,
                 self._archive_layout_map, 11)):
            combo = ttk.Combobox(
                arch_top, textvariable=var, state="readonly", width=width,
                values=list(mapping), style="Vibe.TCombobox")
            combo.pack(side="right", padx=(self._px(4), 0))
            tk.Label(arch_top, text=self.tr(label_key), font=("Segoe UI", 8),
                     fg=DIM, bg=FIELD_BG).pack(side="right", padx=(self._px(8), 0))
        arch_btns = tk.Frame(archive_card, bg=FIELD_BG)
        arch_btns.pack(fill="x", padx=self._px(10), pady=(0, self._px(6)))
        for text_key, command in (
                ("archive.open_file", self._open_archive_file),
                ("archive.open_folder", self._open_archive_folder),
                ("archive.export_md", lambda: self._export_archive("md")),
                ("archive.export_txt", lambda: self._export_archive("txt")),
                ("archive.export_csv", lambda: self._export_archive("csv"))):
            tk.Button(
                arch_btns, text=self.tr(text_key), command=command,
                bg="#2A2F38", fg=FG, relief="flat",
                activebackground="#343B46", activeforeground=FG,
                font=("Segoe UI", 8), padx=self._px(8), pady=self._px(2),
                cursor="hand2").pack(side="left", padx=(0, self._px(6)))
        self.archive_status = tk.Label(
            arch_btns, text="", font=("Segoe UI", 8), fg="#9FE0A8",
            bg=FIELD_BG, anchor="e", justify="right")
        self.archive_status.pack(side="right", fill="x", expand=True)

        # -- status line, above the settings strip ---------------------------
        status_row = tk.Frame(f, bg=BG)
        status_row.pack(side="bottom", fill="x", padx=self._px(18),
                        pady=(0, self._px(2)))
        self.his_status = tk.Label(status_row, text="", font=("Segoe UI", 9),
                                   fg="#9FE0A8", bg=BG, anchor="w",
                                   justify="left")
        self.his_status.pack(side="left", fill="x", expand=True)
        # The wider pass runs in the background; this bar is the window's
        # only visible sign of it until the row is redrawn.
        self._his_progress = ttk.Progressbar(
            status_row, mode="indeterminate", length=self._px(140),
            style="Vibe.Horizontal.TProgressbar")

        # -- top: search + refresh ------------------------------------------
        tools = tk.Frame(f, bg=BG)
        tools.pack(fill="x", padx=self._px(18), pady=(0, self._px(4)))
        tk.Label(tools, text=self.tr("history.search"), font=("Segoe UI", 9),
                 fg=DIM, bg=BG).pack(side="left")
        self.v_history_search = tk.StringVar(value="")
        self.his_search = tk.Entry(
            tools, textvariable=self.v_history_search, width=24,
            bg=FIELD_BG, fg=FG, insertbackground=FG, relief="flat",
            highlightthickness=1, highlightbackground="#3A4048",
            highlightcolor=ACCENT)
        self.his_search.pack(side="left", padx=(self._px(8), 0),
                             ipady=self._px(2))
        self.his_search.bind("<KeyRelease>",
                             lambda _e: self._refresh_history())
        refresh = tk.Button(
            tools, text=self.tr("history.refresh"),
            command=self._refresh_history, bg=FIELD_BG, fg=FG,
            relief="flat", activebackground="#2A2F38",
            activeforeground=FG, cursor="hand2", padx=self._px(8))
        refresh.pack(side="right")
        self._his_buttons = {"refresh": refresh}
        self._retry_busy = False
        self._retry_outcome = None
        self._retry_ts = 0.0

        # -- filters: application, date, direction ---------------------------
        filters = tk.Frame(f, bg=BG)
        filters.pack(fill="x", padx=self._px(18), pady=(0, self._px(4)))
        self._his_filter_maps = {}
        for key, caption, width, choices in (
                ("app", "history.filter_app", 16,
                 [(self.tr("history.filter_all"), "")]),
                ("date", "history.filter_date", 12,
                 [(self.tr("history.filter_all"), 0),
                  (self.tr("history.filter_today"), 1),
                  (self.tr("history.filter_7"), 7),
                  (self.tr("history.filter_30"), 30)]),
                ("way", "history.filter_way", 13,
                 [(self.tr("history.filter_all"), ""),
                  (self.tr("history.filter_insert"), "insert"),
                  (self.tr("history.filter_copy"), "copy")])):
            tk.Label(filters, text=self.tr(caption), font=("Segoe UI", 9),
                     fg=DIM, bg=BG).pack(side="left")
            combo = ttk.Combobox(
                filters, state="readonly", width=width,
                values=[label for label, _value in choices],
                style="Vibe.TCombobox")
            combo.set(choices[0][0])
            combo.pack(side="left", padx=(self._px(6), self._px(14)),
                       ipady=self._px(1))
            combo.bind("<<ComboboxSelected>>",
                       lambda _e: self._refresh_history())
            self._his_filter_maps[key] = (combo, dict(choices))

        # -- actions ---------------------------------------------------------
        actions = tk.Frame(f, bg=BG)
        actions.pack(fill="x", padx=self._px(18), pady=(0, self._px(2)))
        actions_top = tk.Frame(actions, bg=BG)
        actions_top.pack(fill="x", pady=(0, self._px(3)))
        actions_bottom = tk.Frame(actions, bg=BG)
        actions_bottom.pack(fill="x")
        for key, text, command in (
                ("copy", "history.copy", self._copy_selected),
                ("paste", "history.paste_again", self._paste_again_selected),
                ("retry", "history.retry", self._retranscribe_selected),
                ("dict", "history.to_dictionary", self._pair_from_selected)):
            button = tk.Button(actions_top, text=self.tr(text), command=command,
                               bg="#22262E", fg=FG, relief="flat",
                               activebackground="#2A2F38",
                               activeforeground=FG, cursor="hand2",
                               padx=self._px(6))
            button.pack(side="left", padx=(0, self._px(6)))
            self._his_buttons[key] = button
        for key, text, command in (
                ("delete", "history.delete", self._delete_selected),
                ("clear", "history.clear", self._clear_history)):
            button = tk.Button(actions_bottom, text=self.tr(text), command=command,
                               bg="#22262E", fg=FG, relief="flat",
                               activebackground="#2A2F38",
                               activeforeground=FG, cursor="hand2",
                               padx=self._px(6))
            button.pack(side="left", padx=(0, self._px(6)))
            self._his_buttons[key] = button
        # A disabled button still receives Enter/Leave, so the reason a
        # record cannot be recognized again is attached to the button.
        self._retry_hint = Hint(self._his_buttons["retry"], self._px)
        for key, text, command in (
                ("undo", "history.undo", self._undo_last),
                ("restore", "history.restore", self._restore_clipboard)):
            button = tk.Button(actions_bottom, text=self.tr(text), command=command,
                               bg="#22262E", fg=FG, relief="flat",
                               activebackground="#2A2F38",
                               activeforeground=FG, cursor="hand2",
                               padx=self._px(6))
            button.pack(side="right", padx=(self._px(6), 0))
            self._his_buttons[key] = button

        # -- table -----------------------------------------------------------
        table_host = tk.Frame(f, bg=BG)
        table_host.pack(fill="both", expand=True, padx=self._px(18),
                        pady=(self._px(4), 0))
        columns = ("when", "chars", "app", "text")
        self.his_tree = ttk.Treeview(
            table_host, columns=columns, show="headings", height=16,
            style="Vibe.Treeview", selectmode="extended")
        for column, key, width, anchor in (
                ("when", "history.col_when", 120, "w"),
                ("chars", "history.col_chars", 55, "e"),
                ("app", "history.col_app", 130, "w"),
                ("text", "history.col_text", 420, "w")):
            self.his_tree.heading(column, text=self.tr(key), anchor=anchor)
            self.his_tree.column(
                column, width=self._px(width), minwidth=self._px(45),
                stretch=(column == "text"), anchor=anchor)
        self.his_tree.tag_configure("odd", background=BG, foreground=FG)
        self.his_tree.tag_configure("even", background="#1B1E24",
                                    foreground=FG)
        bar = ttk.Scrollbar(table_host, orient="vertical",
                            style="Vibe.Vertical.TScrollbar",
                            command=self.his_tree.yview)
        self.his_tree.configure(yscrollcommand=bar.set)
        self.his_tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.his_tree.bind("<<TreeviewSelect>>",
                           lambda _e: self._sync_history_actions())
        self.his_tree.bind("<Delete>", lambda _e: self._delete_selected())
        self.his_tree.bind("<Control-a>", self._select_all_history)
        self.his_tree.bind("<Double-1>", lambda _e: self._copy_selected())
        self.his_tree.bind("<MouseWheel>", self._wheel_history)

        self.v_history.trace_add("write",
                                 lambda *_a: self._refresh_history())
        self._history_items = []
        self._refresh_history()


    def _build_look_tab(self, f):
        c = self.cfg
        self._pane_heading(f, "tabs.look", "settings.sub_look", help_key="look_panel")
        # -- tab: appearance ---------------------------------------------------
        self._head(f, self.tr("settings.g_panel"), help_key="look_panel")
        self.v_alpha = tk.DoubleVar(value=float(c.get("hud_alpha", 0.94)))
        self._row(f, self.tr("settings.alpha"),
            self._scale(f, 0.4, 1.0, 0.05, self.v_alpha,
                  command=lambda v: self.svc.live.__setitem__("alpha", float(v))))
        self._note(f, self.tr("settings.note_alpha"))
        self.v_autogrow = tk.BooleanVar(value=bool(c.get("hud_autogrow", True)))
        self._bind(f, self.v_autogrow, self.tr("settings.autogrow"))
        self.v_hud = tk.BooleanVar(value=bool(c.get("hud", True)))
        self._bind(f, self.v_hud, self.tr("settings.show_panel"))


    def _build_connect_tab(self, f):
        """The one listening API and the three addresses a client may call.

        The block moved here from System, it is not copied: the switch, the
        key and the MCP command live beside the addresses they belong to. Each
        engine that can answer shows its pinned address with a copy button; a
        missing engine is a grey line, never a promise.
        """
        c = self.cfg
        self._pane_heading(f, "tabs.connect", "settings.sub_connect", help_key="connect")
        self._head(f, self.tr("settings.g_voice_forms"), help_key="connect_forms")
        self.v_http = tk.BooleanVar(value=bool(c.get("http_api", False)))
        self._bind(f, self.v_http, self.tr("settings.http_api"))
        api_port = self._ai_actual_port()
        self._ai_http_note = self._note(
            f, self.tr("settings.note_http_api", port=api_port))
        self._head(f, self.tr("settings.g_ai"), help_key="connect_ai")
        self._ai_endpoint_note = self._note(
            f, self.tr("settings.note_ai_endpoint",
                       endpoint=connect.api_endpoint(api_port)))
        self._note(f, self.tr(
            "settings.note_connect_engine",
            engine=self.tr("engine." + api_engines.active_engine(c))))
        self._ai_engines_note = self._note(
            f, self.tr("settings.note_ai_engines",
                       engines=self._ai_engines_text(api_port)))
        available = api_engines.available(c)
        for engine_id in (api_engines.WHISPER, api_engines.GIGAAM):
            label = self.tr("engine." + engine_id)
            if engine_id not in available:
                self._note(f, self.tr("settings.channel_missing",
                                      engine=label))
                continue
            button = tk.Button(
                f, text=self.tr("settings.copy_channel", engine=label),
                command=lambda e=engine_id: self._copy_api(
                    connect.channel_endpoint(self._ai_actual_port(), e)),
                width=30, bg="#22262E", fg=FG, relief="flat",
                activebackground="#2A2F38", cursor="hand2")
            self._full(f, button)
        mcp_cmd = connect.mcp_command(INSTALL_DIR)
        self._note(f, self.tr("settings.note_ai_mcp", command=mcp_cmd))
        # Both condition notes are always built so Save can show or hide them
        # in place: the token is minted by apply_settings and the API switch
        # can flip here, and a grid row empty of widgets takes no space.
        self._ai_off_note = self._note(f, self.tr("settings.ai_off"))
        self._ai_no_key_note = self._note(f, self.tr("settings.ai_no_key"))
        if bool(c.get("http_api", False)):
            self._ai_off_note.grid_remove()
        if str(c.get("http_token") or "").strip():
            self._ai_no_key_note.grid_remove()
        self.ai_status = tk.Label(f, text="", font=("Segoe UI", 9),
                                  fg="#9FE0A8", bg=BG, anchor="w")
        self._full(f, self.ai_status)
        for text_key, action in (
            ("settings.copy_endpoint",
             lambda: self._copy_api(
                 connect.api_endpoint(self._ai_actual_port()))),
            ("settings.copy_token",
             lambda: self._copy_api(
                 str(self.cfg.get("http_token") or ""), sensitive=True)),
        ):
            button = tk.Button(f, text=self.tr(text_key), command=action,
                               padx=self._px(14), pady=self._px(4),
                               bg="#22262E", fg=FG, relief="flat",
                               activebackground="#2A2F38", cursor="hand2")
            self._full(f, button)
        self._ai_copy_button = tk.Button(
            f, text=self.tr("settings.copy_ai"),
            command=lambda: self._copy_api(self._ai_instruction(), sensitive=True),
            padx=self._px(16), pady=self._px(6),
            bg=ACCENT, fg="white", relief="flat",
            activebackground="#1B6EC2", activeforeground="white",
            font=("Segoe UI", 10, "bold"), cursor="hand2")
        self._full(f, self._ai_copy_button)

        # -- External ASR (VoiceStudio / OpenAI-compatible) ------------------
        self._head(f, self.tr("settings.g_external_asr"), help_key="connect_external_asr")
        self._note(f, self.tr("settings.note_external_asr"))
        self.v_ext_asr_url = tk.StringVar(
            value=str(c.get("external_asr_url") or ""))
        self.v_ext_asr_token = tk.StringVar(
            value=str(c.get("external_asr_token") or ""))
        self.v_ext_asr_model = tk.StringVar(
            value=str(c.get("external_asr_model") or ""))
        def make_entry(var, width=36, show=""):
            opts = {"textvariable": var, "width": width, "bg": FIELD_BG,
                    "fg": FG, "insertbackground": FG, "relief": "flat"}
            if show:
                opts["show"] = show
            return tk.Entry(f, **opts)

        self._row(f, self.tr("settings.external_asr_url"),
                  make_entry(self.v_ext_asr_url))
        self._row(f, self.tr("settings.external_asr_token"),
                  make_entry(self.v_ext_asr_token, show="*"))
        self._row(f, self.tr("settings.external_asr_model"),
                  make_entry(self.v_ext_asr_model))
        ext_btns = tk.Frame(f, bg=BG)
        tk.Button(
            ext_btns, text=self.tr("settings.use_voicestudio"),
            command=self._use_voicestudio_preset, bg="#22262E", fg=FG,
            relief="flat", activebackground="#2A2F38", cursor="hand2"
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            ext_btns, text=self.tr("settings.check_external_asr"),
            command=self._check_external_asr, bg="#22262E", fg=FG,
            relief="flat", activebackground="#2A2F38", cursor="hand2"
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            ext_btns, text=self.tr("settings.remove_whisper_dup"),
            command=self._remove_local_whisper_duplicate, bg="#22262E", fg=FG,
            relief="flat", activebackground="#2A2F38", cursor="hand2"
        ).pack(side="left")
        self._full(f, ext_btns)
        self.ext_asr_status = tk.Label(
            f, text="", font=("Segoe UI", 9), fg=DIM, bg=BG,
            anchor="w", justify="left", wraplength=self._px(540))
        self._full(f, self.ext_asr_status)

        # -- OpenCode V2 rewrite (Hex-compatible) ----------------------------
        self._head(f, self.tr("settings.g_opencode"), help_key="connect_opencode")
        self._note(f, self.tr("settings.note_opencode"))
        self.v_opencode_enabled = tk.BooleanVar(
            value=bool(c.get("opencode_enabled", False)))
        self._bind(f, self.v_opencode_enabled,
                   self.tr("settings.opencode_enabled"))
        self._oc_setup_card = tk.Frame(f, bg=FIELD_BG)
        tk.Label(
            self._oc_setup_card, text=self.tr("settings.opencode_setup_title"),
            font=("Segoe UI", 10, "bold"), fg=FG, bg=FIELD_BG, anchor="w",
        ).pack(fill="x", padx=self._px(12), pady=(self._px(10), self._px(2)))
        tk.Label(
            self._oc_setup_card, text=self.tr("settings.opencode_setup_body"),
            font=("Segoe UI", 9), fg=DIM, bg=FIELD_BG, anchor="w",
            justify="left", wraplength=self._px(520),
        ).pack(fill="x", padx=self._px(12), pady=(0, self._px(8)))
        tk.Button(
            self._oc_setup_card, text=self.tr("settings.opencode_enable_btn"),
            command=lambda: self.v_opencode_enabled.set(True),
            bg=ACCENT, fg="white", relief="flat", activebackground="#1B6EC2",
            activeforeground="white", font=("Segoe UI", 9, "bold"),
            cursor="hand2", padx=self._px(12), pady=self._px(4),
        ).pack(anchor="w", padx=self._px(12), pady=(0, self._px(10)))
        self._full(f, self._oc_setup_card)

        oc_body = self._oc_body = tk.Frame(f, bg=BG)
        self._full(f, oc_body)
        self._frame_key[oc_body] = "connect"
        self.rows[oc_body] = 0
        oc_body.columnconfigure(0, weight=1)

        def make_oc_entry(var, width=36, show=""):
            opts = {"textvariable": var, "width": width, "bg": FIELD_BG,
                    "fg": FG, "insertbackground": FG, "relief": "flat"}
            if show:
                opts["show"] = show
            return tk.Entry(oc_body, **opts)

        self.v_opencode_model = tk.StringVar(
            value=str(c.get("opencode_model") or ""))
        self.v_opencode_timeout = tk.IntVar(
            value=int(c.get("opencode_timeout_s", 8) or 8))
        self.v_opencode_vocab = tk.BooleanVar(
            value=bool(c.get("opencode_send_vocabulary", True)))
        self.v_opencode_prompt = tk.StringVar(
            value=str(c.get("opencode_prompt") or ""))
        self.v_opencode_mode = tk.StringVar(
            value=str(c.get("opencode_mode") or "cleanup"))
        self.v_opencode_min_words = tk.IntVar(
            value=int(c.get("opencode_min_words", 5) if c.get("opencode_min_words") is not None else 5))
        self.v_opencode_voice_rw = tk.BooleanVar(
            value=bool(c.get("opencode_voice_rewrite", True)))
        self.v_opencode_style_file = tk.StringVar(
            value=str(c.get("opencode_style_file") or ""))
        self._row(oc_body, self.tr("settings.opencode_model"),
                  make_oc_entry(self.v_opencode_model))
        mode_menu = ttk.Combobox(
            oc_body, textvariable=self.v_opencode_mode,
            values=("cleanup", "agent_prompt"), state="readonly", width=18,
        )
        self._row(oc_body, self.tr("settings.opencode_mode"), mode_menu)
        self._row(oc_body, self.tr("settings.opencode_min_words"),
                  tk.Spinbox(oc_body, from_=0, to=50,
                             textvariable=self.v_opencode_min_words,
                             width=6, bg=FIELD_BG, fg=FG,
                             buttonbackground=FIELD_BG, relief="flat",
                             insertbackground=FG))
        self._bind(oc_body, self.v_opencode_voice_rw,
                   self.tr("settings.opencode_voice_rewrite"))
        self._row(oc_body, self.tr("settings.opencode_style_file"),
                  make_oc_entry(self.v_opencode_style_file))
        self._row(oc_body, self.tr("settings.opencode_timeout"),
                  tk.Spinbox(oc_body, from_=1, to=30,
                             textvariable=self.v_opencode_timeout,
                             width=6, bg=FIELD_BG, fg=FG,
                             buttonbackground=FIELD_BG, relief="flat",
                             insertbackground=FG))
        self._bind(oc_body, self.v_opencode_vocab,
                   self.tr("settings.opencode_vocab"))
        self._row(oc_body, self.tr("settings.opencode_prompt"),
                  make_oc_entry(self.v_opencode_prompt))
        oc_check = tk.Button(
            oc_body, text=self.tr("settings.check_opencode"),
            command=self._check_opencode, padx=self._px(14), pady=self._px(4),
            bg="#22262E", fg=FG, relief="flat", activebackground="#2A2F38",
            cursor="hand2")
        self._full(oc_body, oc_check)
        self.opencode_status = tk.Label(
            oc_body, text="", font=("Segoe UI", 9), fg=DIM, bg=BG,
            anchor="w", justify="left", wraplength=self._px(540))
        self._full(oc_body, self.opencode_status)

        def _sync_oc_card(*_args):
            with contextlib.suppress(tk.TclError):
                if self.v_opencode_enabled.get():
                    self._oc_setup_card.grid_remove()
                    self._oc_body.grid()
                else:
                    self._oc_body.grid_remove()
                    self._oc_setup_card.grid()

        self.v_opencode_enabled.trace_add("write", _sync_oc_card)
        _sync_oc_card()

        # -- Output transform live preview -----------------------------------
        self._head(f, self.tr("settings.g_output_preview"), help_key="connect_preview")
        self._note(f, self.tr("settings.note_output_preview"))
        self.v_preview_in = tk.StringVar(value="")
        prev_bar = tk.Frame(f, bg=BG)
        tk.Entry(
            prev_bar, textvariable=self.v_preview_in, width=42, bg=FIELD_BG,
            fg=FG, insertbackground=FG, relief="flat",
        ).pack(side="left", fill="x", expand=True, ipady=self._px(2), padx=(0, self._px(8)))
        tk.Button(
            prev_bar, text=self.tr("settings.output_preview_run"),
            command=self._run_output_preview, bg="#22262E", fg=FG,
            relief="flat", activebackground="#2A2F38", cursor="hand2",
            padx=self._px(10),
        ).pack(side="right")
        self._full(f, prev_bar)
        self.output_preview_lbl = tk.Label(
            f, text="", font=("Segoe UI", 9), fg="#9FE0A8", bg=FIELD_BG,
            anchor="w", justify="left", wraplength=self._px(540),
            padx=self._px(10), pady=self._px(6),
        )
        self._full(f, self.output_preview_lbl)

        # -- Pointer & screenshot annotation dictation -----------------------
        self._head(f, self.tr("settings.g_annotate"), help_key="connect_annotate")
        self._note(f, self.tr("settings.note_annotate"))
        self.v_annotate_hotkey = tk.StringVar(
            value=str(c.get("annotate_hotkey") or ""))
        self.v_annotate_vision = tk.BooleanVar(
            value=bool(c.get("annotate_use_opencode_vision", False)))
        self.v_annotate_dir = tk.StringVar(
            value=str(c.get("annotate_dir") or ""))
        self._annotate_output_map = {
            self.tr("settings.annotate_output_clipboard"): "clipboard",
            self.tr("settings.annotate_output_file"): "file",
        }
        raw_out = str(c.get("annotate_output") or DEFAULTS["annotate_output"]).strip().lower()
        self.v_annotate_output = tk.StringVar(
            value=self._choice_label(
                self._annotate_output_map,
                raw_out if raw_out in ("clipboard", "file") else "clipboard",
                "clipboard"))
        try:
            ann_max_files = int(c.get("annotate_max_files",
                                      DEFAULTS["annotate_max_files"]))
        except (TypeError, ValueError):
            ann_max_files = int(DEFAULTS["annotate_max_files"])
        self.v_annotate_max_files = tk.IntVar(
            value=max(1, min(500, ann_max_files)))
        try:
            ann_max_age = int(c.get("annotate_max_age_days",
                                    DEFAULTS["annotate_max_age_days"]))
        except (TypeError, ValueError):
            ann_max_age = int(DEFAULTS["annotate_max_age_days"])
        self.v_annotate_max_age_days = tk.IntVar(
            value=max(1, min(365, ann_max_age)))
        self._row(f, self.tr("settings.annotate_hotkey"),
                  make_entry(self.v_annotate_hotkey))
        self._bind(f, self.v_annotate_vision,
                   self.tr("settings.annotate_vision"))
        self._row(f, self.tr("settings.annotate_output"),
                  self._opt(f, self.v_annotate_output,
                            list(self._annotate_output_map), width=22))
        self._row(f, self.tr("settings.annotate_max_files"),
                  tk.Spinbox(f, from_=1, to=500,
                             textvariable=self.v_annotate_max_files,
                             width=6, bg=FIELD_BG, fg=FG,
                             buttonbackground=FIELD_BG, relief="flat",
                             insertbackground=FG))
        self._row(f, self.tr("settings.annotate_max_age_days"),
                  tk.Spinbox(f, from_=1, to=365,
                             textvariable=self.v_annotate_max_age_days,
                             width=6, bg=FIELD_BG, fg=FG,
                             buttonbackground=FIELD_BG, relief="flat",
                             insertbackground=FG))
        self._row(f, self.tr("settings.annotate_dir"),
                  make_entry(self.v_annotate_dir))

    def _use_voicestudio_preset(self):
        self.v_ext_asr_url.set(external_asr.DEFAULT_VOICESTUDIO_URL)
        self.ext_asr_status.configure(text="", fg=DIM)

    def _set_ext_asr_status(self, text, color="#9FE0A8"):
        with contextlib.suppress(tk.TclError):
            if self.win.winfo_exists():
                self.ext_asr_status.configure(text=text, fg=color)

    def _set_opencode_status(self, text, color="#9FE0A8"):
        with contextlib.suppress(tk.TclError):
            if self.win.winfo_exists():
                self.opencode_status.configure(text=text, fg=color)

    def _format_ext_asr_status(self, status):
        if not status.ok:
            return (self.tr("settings.external_asr_fail",
                            error=status.error or "error"), "#F2A6A6")
        if status.kind == "voicestudio":
            return (self.tr("settings.external_asr_ok_vs",
                            version=status.version or "?",
                            engine=status.active_engine or "default",
                            model=status.active_model or "whisper-1"),
                    "#9FE0A8")
        return (self.tr("settings.external_asr_ok_openai",
                        model=status.active_model or "whisper-1"),
                "#9FE0A8")

    def _check_external_asr(self):
        url = self.v_ext_asr_url.get().strip()
        if not url:
            self._set_ext_asr_status(
                self.tr("settings.external_asr_empty"), DIM)
            return
        token = self.v_ext_asr_token.get()
        self._set_ext_asr_status(self.tr("settings.checking"), DIM)

        def worker():
            try:
                status = external_asr.probe_server(url, token=token)
                text, color = self._format_ext_asr_status(status)
            except Exception as exc:  # noqa: BLE001 - the status line must always resolve
                text, color = str(exc) or "error", "#F2A6A6"
            with contextlib.suppress(tk.TclError, RuntimeError):
                self.win.after(0, lambda: self._set_ext_asr_status(text, color))

        threading.Thread(target=worker, daemon=True).start()

    def _local_whisper_folders(self):
        """Return (name, path, size_bytes) for local Whisper folders only."""
        found = []
        if not os.path.isdir(MODELS_DIR):
            return found
        known = set(MODELS)
        for name in sorted(os.listdir(MODELS_DIR)):
            if name.lower() in (engine_catalog.GIGAAM, engine_catalog.TINYASR):
                continue
            path = os.path.join(MODELS_DIR, name)
            if not os.path.isdir(path):
                continue
            if name not in known and not os.path.isfile(
                    os.path.join(path, "model.bin")):
                continue
            size = 0
            for root, _, files in os.walk(path):
                for fname in files:
                    with contextlib.suppress(OSError):
                        size += os.path.getsize(os.path.join(root, fname))
            found.append((name, path, size))
        return found

    def _remove_local_whisper_duplicate(self):
        url = self.v_ext_asr_url.get().strip()
        if not url:
            self._set_ext_asr_status(
                self.tr("settings.external_asr_empty"), DIM)
            return
        token = self.v_ext_asr_token.get()
        self._set_ext_asr_status(self.tr("settings.checking"), DIM)

        def finish(status):
            try:
                if not self.win.winfo_exists():
                    return
            except tk.TclError:
                return
            if not status.ok:
                text, color = self._format_ext_asr_status(status)
                self._set_ext_asr_status(text, color)
                return
            folders = self._local_whisper_folders()
            if not folders:
                self._set_ext_asr_status(
                    self.tr("settings.remove_whisper_none"), DIM)
                return
            total_mb = max(1, round(sum(sz for _, _, sz in folders) / (1024 * 1024)))
            names = ", ".join(name for name, _, _ in folders)
            model_label = status.active_model or status.active_engine or "external"
            ok = messagebox.askyesno(
                self.tr("settings.remove_whisper_confirm_title"),
                self.tr("settings.remove_whisper_confirm",
                        model=model_label, folders=names, mb=total_mb),
                parent=self.win,
            )
            if not ok:
                self._set_ext_asr_status("", DIM)
                return
            try:
                for _, path, _ in folders:
                    shutil.rmtree(path)
            except OSError as exc:
                self._set_ext_asr_status(
                    self.tr("settings.remove_whisper_fail", error=str(exc)),
                    "#F2A6A6")
                return
            self._set_ext_asr_status(
                self.tr("settings.remove_whisper_done",
                        mb=total_mb, folders=names), "#9FE0A8")
            with contextlib.suppress(Exception):
                self._refresh_language_models()

        def worker():
            try:
                status = external_asr.probe_server(url, token=token)
            except Exception as exc:  # noqa: BLE001 - the check must always finish
                status = external_asr.ExternalASRStatus(ok=False, error=str(exc))
            with contextlib.suppress(tk.TclError, RuntimeError):
                self.win.after(0, lambda: finish(status))

        threading.Thread(target=worker, daemon=True).start()

    def _check_opencode(self):
        self._set_opencode_status(self.tr("settings.checking"), DIM)
        state_dir = str(self.cfg.get("opencode_state_dir") or "")

        def worker():
            try:
                svc = opencode_client.discover_service(state_dir=state_dir)
                if svc is None:
                    text = self.tr("settings.opencode_not_running")
                    color = "#F2A6A6"
                else:
                    try:
                        default = opencode_client.default_model(svc)
                        model_id = default.id if default is not None else "default"
                    except opencode_client.OpenCodeError:
                        model_id = "?"
                    text = self.tr("settings.opencode_ok",
                                   version=svc.version or "?",
                                   model=model_id)
                    color = "#9FE0A8"
            except Exception:  # noqa: BLE001 - the status line must always resolve
                text = self.tr("settings.opencode_not_running")
                color = "#F2A6A6"
            with contextlib.suppress(tk.TclError, RuntimeError):
                self.win.after(0, lambda: self._set_opencode_status(text, color))

        threading.Thread(target=worker, daemon=True).start()


    def _build_system_tab(self, f):
        c = self.cfg
        self._pane_heading(f, "tabs.system", "settings.sub_system", help_key="system")
        self._build_system_resources_panel(f)
        # -- tab: system -------------------------------------------------------
        self._head(f, self.tr("settings.g_paste"), help_key="system_paste")
        self.v_paste = tk.StringVar(value=c.get("paste_method", "shift_insert"))
        self._row(f, self.tr("settings.paste"),
            self._opt(f, self.v_paste, ("shift_insert", "ctrl_v"), width=16))
        self.v_restore = tk.BooleanVar(value=bool(c.get("restore_clipboard", True)))
        self._bind(f, self.v_restore, self.tr("settings.restore"))
        self.v_confirm = tk.BooleanVar(
            value=bool(c.get("confirm_focus_change", True)))
        self._bind(f, self.v_confirm, self.tr("settings.confirm_focus"))
        self.v_exclude = tk.BooleanVar(
            value=bool(c.get("clipboard_exclude_history", True)))
        self._bind(f, self.v_exclude, self.tr("settings.exclude_history"))
        self._note(f, self.tr("settings.note_exclude_history"))
        self.v_notify_text = tk.BooleanVar(
            value=bool(c.get("notify_text", False)))
        self._bind(f, self.v_notify_text, self.tr("settings.notify_text"))
        self._head(f, self.tr("sys.g_startup"), help_key="system_startup")
        self.v_autostart = tk.BooleanVar(value=bool(c.get("autostart", True)))
        self._bind(f, self.v_autostart, self.tr("settings.autostart_w"))
        btn_setup = tk.Button(f, text=self.tr("settings.onboarding"),
                              command=self.svc.open_onboarding, width=22,
                              bg="#22262E", fg=FG, relief="flat",
                              activebackground="#2A2F38", cursor="hand2")
        self._full(f, btn_setup)
        btn_diag = tk.Button(f, text=self.tr("doctor.button"),
                             command=self._open_doctor, width=22,
                             bg="#22262E", fg=FG, relief="flat",
                             activebackground="#2A2F38", cursor="hand2")
        self._full(f, btn_diag)
        self._head(f, self.tr("settings.g_hook"), help_key="system_hook")
        self.v_hook = tk.StringVar(value=str(c.get("hook_command", "")))
        self._row(f, self.tr("settings.hook_command"),
            tk.Entry(f, textvariable=self.v_hook, width=24,
                     bg=FIELD_BG, fg=FG, insertbackground=FG, relief="flat"))
        self.v_hook_timeout = tk.IntVar(
            value=int(c.get("hook_timeout_s", 5)))
        self._row(f, self.tr("settings.hook_timeout"),
                  self._scale(f, 1, 30, 1, self.v_hook_timeout))
        self._note(f, self.tr("settings.note_hook"))
        self._head(f, self.tr("settings.g_transform"), help_key="system_transform")
        self.v_transform = tk.StringVar(value=str(c.get("transform_command", "")))
        self._row(f, self.tr("settings.transform_command"),
            tk.Entry(f, textvariable=self.v_transform, width=24,
                     bg=FIELD_BG, fg=FG, insertbackground=FG, relief="flat"))
        try:
            transform_timeout = int(c.get("transform_timeout_s", 5))
        except (TypeError, ValueError):
            transform_timeout = int(DEFAULTS["transform_timeout_s"])
        transform_timeout = max(1, min(30, transform_timeout))
        self.v_transform_timeout = tk.IntVar(value=transform_timeout)
        self._row(f, self.tr("settings.transform_timeout"),
                  self._scale(f, 1, 30, 1, self.v_transform_timeout))
        self._note(f, self.tr("settings.note_transform"))
        self._head(f, self.tr("updates.g"), help_key="system_updates")
        self.v_upd = tk.BooleanVar(value=bool(c.get("update_check", True)))
        self._bind(f, self.v_upd, self.tr("updates.auto"))
        self.v_upd_auto = tk.BooleanVar(
            value=c.get("auto_update") == "auto")
        self._bind(f, self.v_upd_auto, self.tr("updates.install_auto"))
        self.v_upd_h = tk.IntVar(value=int(c.get("update_interval_h", 2)))
        self._row(f, self.tr("updates.interval"), self._scale(f, 1, 24, 1, self.v_upd_h))
        self.ram_lbl = tk.Label(f, text="", font=("Segoe UI", 9),
                                fg="#9FE0A8", bg=BG, anchor="w")
        self.ram_lbl.grid(row=self.rows[f], column=0, columnspan=2,
                          sticky="w", padx=self._px(16))
        self.rows[f] += 1
        self._refresh_ram()

    def _build_system_resources_panel(self, f):
        """Compact VoiceStudio-style live telemetry panel with smooth animated bars."""
        self._cpu_sampler = sys_metrics.CpuSampler()
        self._cpu_brand, self._cpu_threads = sys_metrics.read_cpu_info()
        self._sys_poll_after = None
        self._sys_anim_after = None
        self._sys_poll_busy = False
        self._sys_poll_alive = True
        self._sys_pending_snap = None
        self._sys_bar_disp = {"cpu": 0.0, "ram": 0.0, "gpu": 0.0, "vram": 0.0}
        self._sys_bar_target = {"cpu": 0.0, "ram": 0.0, "gpu": 0.0, "vram": 0.0}
        self._sys_history = {"cpu": [], "ram": [], "gpu": []}
        self._head(f, self.tr("settings.g_resources"), help_key="system")
        row = self.rows.get(f, 0)
        panel = ui_theme.make_card(f, bg=INPUT_BG, border=LINE)
        panel._ui_skip_polish = True
        panel.grid(row=row, column=0, columnspan=2, sticky="we",
                   padx=self._px(18), pady=(0, self._px(6)))
        self.rows[f] = row + 1
        self._sys_cards = {}
        short_cpu = (
            self._cpu_brand.replace("Intel(R) Core(TM) ", "")
            .replace("AMD Ryzen ", "Ryzen ")
            .strip()
        )
        if len(short_cpu) > 20:
            short_cpu = short_cpu[:18].rstrip() + "..."
        cpu_spec = f"{short_cpu} \u00b7 {self._cpu_threads}T" if self._cpu_threads else short_cpu
        row_defs = (
            ("cpu", "\u25a3", self.tr("settings.res_cpu"), cpu_spec, True),
            ("ram", "\u25a4", self.tr("settings.res_ram"), "", True),
            ("gpu", "\u25c8", self.tr("settings.res_gpu"), self.tr("settings.res_measuring"), True),
        )
        # Single-row 3-column strip separated by subtle vertical hairlines.
        for col_idx in (0, 2, 4):
            panel.columnconfigure(col_idx, weight=1, uniform="syscol")
        for idx, (key, icon_txt, label_txt, spec_txt, has_spark) in enumerate(row_defs):
            col = idx * 2
            block = tk.Frame(panel, bg=INPUT_BG)
            block.grid(
                row=0, column=col, sticky="nsew",
                padx=self._px(12), pady=self._px(9),
            )
            head = tk.Frame(block, bg=INPUT_BG)
            head.pack(fill="x")
            tk.Label(
                head, text=icon_txt, font=("Segoe UI", 9),
                fg=DIM, bg=INPUT_BG,
            ).pack(side="left", padx=(0, self._px(5)))
            tk.Label(
                head, text=label_txt, font=("Segoe UI", 9, "bold"),
                fg="#E9EEF6", bg=INPUT_BG,
            ).pack(side="left")
            val = tk.Label(
                head, text="\u2014", font=("Consolas", 10, "bold"),
                fg="#FFFFFF", bg=INPUT_BG, anchor="e",
            )
            val.pack(side="right")
            if has_spark:
                spark = tk.Canvas(
                    head, width=self._px(56), height=self._px(14),
                    bg=INPUT_BG, highlightthickness=0, bd=0,
                )
                spark._ui_skip_polish = True
                spark.pack(side="right", padx=(self._px(4), self._px(8)))
            else:
                spark = None
            meta = tk.Frame(block, bg=INPUT_BG)
            meta.pack(fill="x", pady=(self._px(2), self._px(4)))
            sub_left = tk.Label(
                meta, text=spec_txt, font=("Segoe UI", 7),
                fg=DIM, bg=INPUT_BG, anchor="w",
            )
            sub_left.pack(side="left")
            sub_right = tk.Label(
                meta, text="", font=("Consolas", 7),
                fg="#8FA0B8", bg=INPUT_BG, anchor="e",
            )
            sub_right.pack(side="right")
            bar = tk.Canvas(
                block, width=self._px(90), height=self._px(6),
                bg=INPUT_BG, highlightthickness=0, bd=0,
            )
            bar._ui_skip_polish = True
            bar.pack(fill="x")
            vram_bar = None
            if key == "gpu":
                vram_bar = tk.Canvas(
                    block, width=self._px(90), height=self._px(4),
                    bg=INPUT_BG, highlightthickness=0, bd=0,
                )
                vram_bar._ui_skip_polish = True
                vram_bar.pack(fill="x", pady=(self._px(3), 0))
            if idx < 2:
                tk.Frame(panel, bg="#1F2530", width=1).grid(
                    row=0, column=col + 1, sticky="ns", pady=self._px(9)
                )
            self._sys_cards[key] = (val, bar, spark, sub_left, sub_right, vram_bar)

        def _on_destroy(event=None):
            if event is None or event.widget is self.win:
                self._sys_poll_alive = False
                self._stop_sys_metrics_poll()

        self.win.bind("<Destroy>", _on_destroy, add="+")

    def _draw_sys_bar(self, canvas, percent, *, color=None, radius=None):
        """Render a smooth rounded pill progress bar on a Tk Canvas."""
        w = max(self._px(60), int(canvas.winfo_width() or 0))
        h = max(self._px(4), int(canvas.winfo_reqheight() or 6))
        r = (h // 2) if radius is None else radius
        canvas.delete("all")
        # Track pill
        canvas.create_rectangle(r, 0, max(r, w - r), h, fill="#222733", outline="")
        canvas.create_oval(0, 0, h, h, fill="#222733", outline="")
        canvas.create_oval(w - h, 0, w, h, fill="#222733", outline="")
        if percent is not None and percent > 0.5:
            fw = max(h, int(round(w * min(100.0, float(percent)) / 100.0)))
            col = color or sys_metrics.load_bar_color(percent)
            canvas.create_rectangle(r, 0, max(r, fw - r), h, fill=col, outline="")
            canvas.create_oval(0, 0, h, h, fill=col, outline="")
            canvas.create_oval(fw - h, 0, fw, h, fill=col, outline="")

    def _draw_sys_spark(self, canvas, values, color):
        """Render a subtle live sparkline curve of the recent 28 samples."""
        if canvas is None:
            return
        w = max(self._px(40), int(canvas.winfo_width() or self._px(92)))
        h = max(self._px(12), int(canvas.winfo_reqheight() or self._px(16)))
        canvas.delete("all")
        if not values:
            canvas.create_line(0, h - 2, w, h - 2, fill="#262C38", width=1)
            return
        pts = list(values[-28:])
        if len(pts) == 1:
            pts = [pts[0], pts[0]]
        step = w / float(max(1, len(pts) - 1))
        coords = []
        for i, v in enumerate(pts):
            x = i * step
            y = h - 2 - ((max(0.0, min(100.0, float(v))) / 100.0) * (h - 4))
            coords.extend((x, y))
        canvas.create_line(*coords, fill=color, width=2, smooth=True)

    def _animate_sys_bars(self):
        """Ease displayed bar values smoothly toward targets at ~16 fps."""
        self._sys_anim_after = None
        if not getattr(self, "_sys_poll_alive", False) or self._shown != "system":
            return
        cards = getattr(self, "_sys_cards", None)
        if not cards:
            return
        moving = False
        with contextlib.suppress(tk.TclError):
            if not self.win.winfo_exists():
                return
            for key in ("cpu", "ram", "gpu", "vram"):
                cur = self._sys_bar_disp[key]
                tgt = self._sys_bar_target[key]
                diff = tgt - cur
                if abs(diff) > 0.3:
                    cur = cur + diff * 0.38
                    self._sys_bar_disp[key] = cur
                    moving = True
                else:
                    cur = tgt
                    self._sys_bar_disp[key] = cur
            self._draw_sys_bar(cards["cpu"][1], self._sys_bar_disp["cpu"], color="#3B8EEA")
            self._draw_sys_bar(cards["ram"][1], self._sys_bar_disp["ram"])
            gpu_on = bool(getattr(self, "_sys_gpu_available", False))
            self._draw_sys_bar(
                cards["gpu"][1],
                self._sys_bar_disp["gpu"] if gpu_on else None,
                color="#A78BFA" if gpu_on else None,
            )
            if cards["gpu"][5] is not None:
                self._draw_sys_bar(
                    cards["gpu"][5],
                    self._sys_bar_disp["vram"] if gpu_on else None,
                    color="#38BDF8" if gpu_on else None,
                )
        if moving:
            with contextlib.suppress(tk.TclError):
                self._sys_anim_after = self.win.after(55, self._animate_sys_bars)

    def _apply_sys_snapshot(self, snap):
        """Update hardware specs, numeric readouts, sparklines, and animation targets."""
        cards = getattr(self, "_sys_cards", None)
        if not cards or not getattr(self, "_sys_poll_alive", False):
            return
        with contextlib.suppress(tk.TclError):
            if not self.win.winfo_exists():
                return
            # CPU
            val, _bar, spark, _sub_l, sub_r, _vb = cards["cpu"]
            if snap.cpu_percent is None:
                val.configure(text="\u2014", fg=DIM)
            else:
                val.configure(text=f"{snap.cpu_percent:.0f}%", fg="#FFFFFF")
                self._sys_bar_target["cpu"] = snap.cpu_percent
                self._sys_history["cpu"].append(snap.cpu_percent)
                self._sys_history["cpu"] = self._sys_history["cpu"][-28:]
                sub_r.configure(text="")
            self._draw_sys_spark(spark, self._sys_history["cpu"], "#3B8EEA")
            # RAM
            val, _bar, spark, sub_l, sub_r, _vb = cards["ram"]
            if snap.ram is None:
                val.configure(text="\u2014", fg=DIM)
            else:
                used_g = sys_metrics.format_gb(snap.ram.used_mb)
                tot_g = sys_metrics.format_gb(snap.ram.total_mb)
                val.configure(text=f"{snap.ram.percent:.0f}%", fg="#FFFFFF")
                sub_l.configure(text=self.tr("settings.res_app_ram", mb=snap.app_ram_mb))
                sub_r.configure(text=f"{used_g}/{tot_g} GB")
                self._sys_bar_target["ram"] = snap.ram.percent
                self._sys_history["ram"].append(snap.ram.percent)
                self._sys_history["ram"] = self._sys_history["ram"][-28:]
            self._draw_sys_spark(
                spark, self._sys_history["ram"],
                sys_metrics.load_bar_color(snap.ram.percent if snap.ram else None),
            )
            # GPU + VRAM
            val, _bar, spark, sub_l, sub_r, _vb = cards["gpu"]
            if snap.gpu is None:
                self._sys_gpu_available = False
                val.configure(text="\u2014", fg=DIM)
                sub_l.configure(text=self.tr("settings.res_no_gpu"))
                sub_r.configure(text="")
                self._sys_bar_target["gpu"] = 0.0
                self._sys_bar_target["vram"] = 0.0
            else:
                self._sys_gpu_available = True
                short_name = (
                    snap.gpu.name.replace("NVIDIA GeForce ", "")
                    .replace("NVIDIA ", "")
                    .strip()
                )
                v_used = sys_metrics.format_gb(snap.gpu.used_mb)
                v_tot = sys_metrics.format_gb(snap.gpu.total_mb)
                val.configure(text=f"{snap.gpu.util_percent:.0f}%", fg="#FFFFFF")
                gpu_label = short_name.replace(" GPU", "").strip()
                sub_l.configure(text=gpu_label[:18] or "NVIDIA")
                sub_r.configure(text=f"{v_used}/{v_tot} GB")
                self._sys_bar_target["gpu"] = snap.gpu.util_percent
                self._sys_bar_target["vram"] = snap.gpu.mem_percent
                self._sys_history["gpu"].append(snap.gpu.util_percent)
                self._sys_history["gpu"] = self._sys_history["gpu"][-28:]
            self._draw_sys_spark(spark, self._sys_history["gpu"], "#A78BFA")
            self._animate_sys_bars()

    def _poll_sys_metrics(self, first=False):
        self._sys_poll_after = None
        if not getattr(self, "_sys_poll_alive", False) or self._shown != "system":
            return
        pending = getattr(self, "_sys_pending_snap", None)
        if pending is not None:
            self._sys_pending_snap = None
            self._apply_sys_snapshot(pending)
        if not getattr(self, "_sys_poll_busy", False):
            self._sys_poll_busy = True

            def _worker():
                try:
                    ram_mb = process_ram_mb()
                except Exception:  # noqa: BLE001
                    ram_mb = 0
                try:
                    snap = sys_metrics.sample_all(
                        self._cpu_sampler, include_gpu=True, app_ram_mb=ram_mb
                    )
                    self._sys_pending_snap = snap
                finally:
                    self._sys_poll_busy = False

            threading.Thread(target=_worker, daemon=True).start()
        delay_ms = 250 if (first or getattr(self, "_sys_poll_busy", False)) else 1200
        if getattr(self, "_sys_cards", None) and self._sys_cards["cpu"][0].cget("text") == "\u2014":
            delay_ms = 300
        with contextlib.suppress(tk.TclError):
            if getattr(self, "_sys_poll_alive", False) and self._shown == "system":
                self._sys_poll_after = self.win.after(
                    delay_ms, lambda: self._poll_sys_metrics(first=False)
                )

    def _start_sys_metrics_poll(self):
        if not hasattr(self, "_sys_cards"):
            return
        self._stop_sys_metrics_poll()
        self._poll_sys_metrics(first=True)

    def _stop_sys_metrics_poll(self):
        for attr in ("_sys_poll_after", "_sys_anim_after"):
            aid = getattr(self, attr, None)
            if aid is not None:
                with contextlib.suppress(tk.TclError):
                    self.win.after_cancel(aid)
                setattr(self, attr, None)


    def _build_footer(self):
        # Packed before the expanding content: on a short window (150%
        # scaling) the sections shrink and the buttons stay visible.
        foot = self._foot = tk.Frame(self.win, bg=SIDE_BG)
        foot.pack(side="bottom", fill="x", before=self._main)
        tk.Frame(foot, bg=LINE, height=self._px(1)).pack(fill="x")
        btns = tk.Frame(foot, bg=SIDE_BG)
        btns.pack(fill="x", padx=self._px(18),
                  pady=(self._px(9), self._px(10)))
        save_btn = tk.Button(btns, text=self.tr("settings.save"),
                             command=self._save, width=12,
                             font=("Segoe UI", 9, "bold"), cursor="hand2")
        ui_theme.style_button(save_btn, kind="primary", px=self._px)
        save_btn.configure(pady=self._px(5))
        save_btn.pack(side="right")
        cancel_btn = tk.Button(btns, text=self.tr("settings.cancel"),
                               command=self.win.destroy, width=10,
                               font=("Segoe UI", 9), cursor="hand2")
        ui_theme.style_button(cancel_btn, kind="secondary", px=self._px)
        cancel_btn.configure(pady=self._px(5))
        cancel_btn.pack(side="right", padx=(0, self._px(8)))
        reset_btn = tk.Button(btns, text=self.tr("settings.reset"),
                              command=self._reset, width=10,
                              font=("Segoe UI", 9), cursor="hand2")
        ui_theme.style_button(reset_btn, kind="ghost", px=self._px)
        reset_btn.configure(pady=self._px(5))
        reset_btn.pack(side="left")
        tk.Label(btns, text=self.tr("settings.version", ver=VERSION),
                 font=("Consolas", 8), fg=DIM,
                 bg=SIDE_BG).pack(side="left", padx=(self._px(12), 0))
        self.save_status = tk.Label(btns, text="", font=("Segoe UI", 9),
                                    fg=ui_theme.OK_FG, bg=SIDE_BG)
        self.save_status.pack(side="left", padx=(self._px(12), 0))

    def _fit_to_content(self, frames):
        """Size to the tallest section once, centred and clamped to the screen."""
        self.win.update_idletasks()
        values = tuple(frames[key] for key in
                       ("record", "keys", "model", "dictionary", "snippets",
                        "history", "stats", "look", "connect", "system"))
        w = max(self._px(1060),
                self._px(214 + 1) + max(f.winfo_reqwidth() for f in values)
                + self._px(72))
        top = (self._header.winfo_reqheight()
               + self._search_row.winfo_reqheight())
        h = (max(f.winfo_reqheight() for f in values)
             + top + self._foot.winfo_reqheight() + self._px(24))
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        w, h = window_layout.fit_size(w, h, sw, sh, winfx.dpi_factor(self.win))
        x, y = window_layout.place_xy(w, h, sw, sh)
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    def _bind(self, f, var, text):
        """Switch bound to var, placed in frame f; the label is clickable."""
        rows = self.rows
        rows[f] = rows.get(f, 0)
        label = tk.Label(f, text=text, justify="left", font=("Segoe UI", 10),
                         fg=FG, bg=BG, anchor="w", cursor="hand2")
        self._auto_wrap(label, limit=560)
        label.grid(row=rows[f], column=0, sticky="we", padx=self._px(18),
                   pady=self._px(4))
        toggle = _Toggle(f, var, self._px)
        toggle.grid(row=rows[f], column=1, sticky="e", padx=self._px(18),
                    pady=self._px(4))
        label.bind("<Button-1>", toggle.invoke)
        rows[f] += 1
        self._search_index.append(
            (text, self._frame_key[f], label, FG))
        return var

    def select_tab(self, key):
        """Jump to a section by key (record/model/dictionary/history/look/system)."""
        self._show(key)

    # -- search, reset, inline model progress --------------------------------
    def _focus_search(self, global_jump=False):
        """Ctrl+K: always global quick-jump; Ctrl+F: History table or global."""
        if not global_jump and self._shown == "history" and hasattr(self, "his_search"):
            self.his_search.focus_set()
        else:
            self.search_entry.focus_set()
            self.search_entry.select_range(0, "end")

    def _update_search_results(self):
        bar = getattr(self, "_search_results_bar", None)
        if bar is None:
            return
        with contextlib.suppress(tk.TclError):
            for child in bar.winfo_children():
                child.destroy()
            query = self.v_search.get().strip().casefold()
            if not query:
                bar.pack_forget()
                return
            hits = []
            seen = set()
            for text, key, label, fg in self._search_index:
                if query in text.casefold():
                    sig = (key, text)
                    if sig in seen:
                        continue
                    seen.add(sig)
                    hits.append((text, key, label, fg))
                    if len(hits) >= 5:
                        break
            if not hits:
                bar.pack_forget()
                return
            for text, key, label, fg in hits:
                short = text if len(text) <= 44 else text[:43] + "\u2026"
                tk.Button(
                    bar, text=f"{short}",
                    command=lambda k=key, lbl=label, c=fg: self._jump_hit(k, lbl, c),
                    bg=FIELD_BG, fg=FG, relief="flat", activebackground=ACCENT,
                    activeforeground="white", font=("Segoe UI", 8),
                    padx=self._px(8), pady=self._px(2), cursor="hand2",
                ).pack(side="left", padx=(self._px(6), 0), pady=self._px(4))
            bar.pack(fill="x", padx=self._px(18), pady=(0, self._px(4)), before=self._main)

    def _jump_hit(self, key, label, fg):
        self._show(key)
        if label is not None:
            self._flash(label, fg)
        bar = getattr(self, "_search_results_bar", None)
        if bar is not None:
            with contextlib.suppress(tk.TclError):
                bar.pack_forget()

    def _run_output_preview(self):
        raw = self.v_preview_in.get().strip()
        if not raw:
            return
        tmp_cfg = dict(self.cfg)
        if hasattr(self, "v_opencode_enabled"):
            tmp_cfg["opencode_enabled"] = bool(self.v_opencode_enabled.get())
            tmp_cfg["opencode_model"] = self.v_opencode_model.get().strip()
            tmp_cfg["opencode_mode"] = self.v_opencode_mode.get().strip() or "cleanup"
            tmp_cfg["opencode_voice_rewrite"] = bool(self.v_opencode_voice_rw.get())
            tmp_cfg["opencode_style_file"] = self.v_opencode_style_file.get().strip()
            tmp_cfg["opencode_prompt"] = self.v_opencode_prompt.get().strip()
            with contextlib.suppress(tk.TclError, ValueError):
                tmp_cfg["opencode_min_words"] = max(0, min(50, int(self.v_opencode_min_words.get())))
        self.output_preview_lbl.configure(text=self.tr("settings.checking"), fg=DIM)

        def _worker():
            text = raw
            stages = []
            failed = ""
            try:
                text, hits = dictionary.apply(text, self.cfg.get("dictionary") or [])
                if hits:
                    stages.append(f"dictionary({hits})")
                text, hits = textrules.apply(text, self.cfg)
                if hits:
                    stages.append(f"rules({hits})")
                text, hits = snippets.apply(text, self.cfg.get("snippets") or [])
                if hits:
                    stages.append(f"snippets({hits})")
                text, hits = textclean.apply(text, self.cfg)
                if hits:
                    stages.append(f"cleanup({hits})")
                if tmp_cfg.get("opencode_enabled"):
                    text, changed = opencode_client.rewrite_dictation(text, tmp_cfg)
                    if changed:
                        stages.append("opencode")
            except Exception as exc:  # noqa: BLE001 - a bad rule must not freeze the preview
                failed = str(exc) or exc.__class__.__name__
            if failed:
                display = failed
                stages = []
            else:
                stage_line = (
                    self.tr("settings.output_preview_stages", stages=" -> ".join(stages))
                    if stages
                    else self.tr("settings.output_preview_none")
                )
                display = f"{text}\n{stage_line}"

            def _apply():
                with contextlib.suppress(tk.TclError):
                    if self.win.winfo_exists():
                        self.output_preview_lbl.configure(
                            text=display,
                            fg="#F2A6A6" if failed else (
                                "#9FE0A8" if stages else DIM))

            with contextlib.suppress(tk.TclError, RuntimeError):
                self.win.after(0, _apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _search(self):
        """Jump to the first setting whose label contains the query."""
        query = self.v_search.get().strip().casefold()
        if not query:
            return
        for text, key, label, fg in self._search_index:
            if query in text.casefold():
                self._show(key)
                if label is not None:
                    self._flash(label, fg)
                return
        self.save_status.configure(text=self.tr("settings.search_nothing"))

    def _flash(self, label, fg):
        """Highlight a found setting for a moment, then restore its colors."""
        try:
            original_bg = label.cget("bg")
            label.configure(bg=ACCENT, fg="white")

            def _restore():
                if self.win.winfo_exists():
                    label.configure(bg=original_bg, fg=fg)
            self.win.after(1500, _restore)
        except tk.TclError:
            pass

    def _reset(self):
        """Restore option defaults; the model, dictionary and history stay.

        The by-app profile list is an option of this window and is cleared:
        Reset returns it to empty, Save applies that.
        """
        d = DEFAULTS
        self.v_silence.set(d["silence_ms"])
        self.v_source.set(self._source_display(d["audio_source"]))
        self.v_recordings_folder.set(system_recording.default_folder())
        self.v_partial.set(d["partial_every_s"])
        self.v_maxrec.set(d["max_record_s"])
        self.v_hold.set(d["hold_to_talk"])
        self.v_autostop.set(d["auto_stop"])
        self.v_beep_on.set(d["beep_on"])
        self.v_beep_off.set(d["beep_off"])
        self.v_keep.set(d["model_keep_old"])
        self.v_quality.set(self._quality_label(d["quality_preset"]))
        self.v_lang.set(LANG_NAMES.get(d["language"], d["language"]))
        self.v_ui.set("auto")
        self.v_text_rules.set(d["text_rules"])
        self.v_paste.set(d["paste_method"])
        self.v_restore.set(d["restore_clipboard"])
        self.v_confirm.set(d["confirm_focus_change"])
        self.v_exclude.set(d["clipboard_exclude_history"])
        self.v_notify_text.set(d["notify_text"])
        self.v_hud.set(d["hud"])
        self.v_alpha.set(d["hud_alpha"])
        self.v_autogrow.set(d["hud_autogrow"])
        self.v_hotkey.set(d["hotkey"])
        self.v_device.set(self._device_default)
        self.v_autostart.set(d["autostart"])
        self.v_http.set(d["http_api"])
        self.v_ext_asr_url.set(d["external_asr_url"])
        self.v_ext_asr_token.set(d["external_asr_token"])
        self.v_ext_asr_model.set(d["external_asr_model"])
        self.v_opencode_enabled.set(d["opencode_enabled"])
        self.v_opencode_model.set(d["opencode_model"])
        self.v_opencode_timeout.set(d["opencode_timeout_s"])
        self.v_opencode_vocab.set(d["opencode_send_vocabulary"])
        self.v_opencode_prompt.set(d["opencode_prompt"])
        self.v_opencode_mode.set(d["opencode_mode"])
        self.v_opencode_min_words.set(d["opencode_min_words"])
        self.v_opencode_voice_rw.set(d["opencode_voice_rewrite"])
        self.v_opencode_style_file.set(d["opencode_style_file"])
        if hasattr(self, "v_annotate_hotkey"):
            self.v_annotate_hotkey.set(d["annotate_hotkey"])
            self.v_annotate_vision.set(d["annotate_use_opencode_vision"])
            self.v_annotate_dir.set(d["annotate_dir"])
        if hasattr(self, "v_annotate_output"):
            self.v_annotate_output.set(self._choice_label(
                self._annotate_output_map, d["annotate_output"], "clipboard"))
        if hasattr(self, "v_annotate_max_files"):
            self.v_annotate_max_files.set(int(d["annotate_max_files"]))
        if hasattr(self, "v_annotate_max_age_days"):
            self.v_annotate_max_age_days.set(int(d["annotate_max_age_days"]))
        if hasattr(self, "v_archive_enabled"):
            self.v_archive_enabled.set(bool(d["archive_enabled"]))
            self.v_archive_save_raw.set(bool(d["archive_save_raw"]))
            self.v_archive_layout.set(self._choice_label(
                self._archive_layout_map, d["archive_layout"],
                archive_mod.DEFAULT_LAYOUT))
            self.v_archive_retention.set(self._choice_label(
                self._archive_retention_map, d["archive_retention"],
                archive_mod.DEFAULT_RETENTION))
        self.v_upd.set(d["update_check"])
        self.v_upd_auto.set(d["auto_update"] == "auto")
        self.v_upd_h.set(d["update_interval_h"])
        self.v_hook.set(d["hook_command"])
        self.v_hook_timeout.set(d["hook_timeout_s"])
        self.v_transform.set(d["transform_command"])
        self.v_transform_timeout.set(d["transform_timeout_s"])
        self.snippets_tab.reset()
        self._reset_profiles()
        self.save_status.configure(text=self.tr("settings.reset_done"))

    def _poll_model(self, progress):
        """Show the switch progress inside the settings window."""
        try:
            if not self.win.winfo_exists():
                return
            p = dict(progress)
            self.model_status.configure(text=phase_text(self.tr, p))
            if p.get("phase") in ("done", "error"):
                self._sync_model_after_switch()
            if p.get("phase") not in ("done", "error", "busy"):
                self.win.after(400, lambda: self._poll_model(progress))
        except tk.TclError:
            pass

    def _sync_model_after_switch(self):
        """The live value wins after a switch; a failed one names its cause.

        The switch worker puts the previous model back in the shared config
        when loading fails, so mirroring it here keeps the Active model field
        and the current mark truthful; the outcome in ``svc.live`` says which
        model stayed and why the pick did not take.
        """
        live = getattr(self.svc, "live", None) or {}
        switch = dict(live.get("model_switch") or {})
        switch["current"] = str(self.cfg.get("model") or "")
        with contextlib.suppress(tk.TclError):
            if hasattr(self, "v_model"):
                self.v_model.set(switch["current"])
            if switch and not switch.get("ok"):
                self.model_status.configure(
                    text=switch_failed_line(self.tr, switch))
            self._refresh_model_folders()
        self._refresh_language_models()

    # -- dictionary tab ------------------------------------------------------
    def _refresh_dictionary(self):
        self.dic_list.delete(0, "end")
        for entry in self.dictionary:
            line = entry["from"]
            if entry["to"]:
                line += "  ->  " + entry["to"]
            self.dic_list.insert("end", line)

    def _add_entry(self):
        entry = dictionary.normalize([{
            "from": self.v_dic_from.get(),
            "to": self.v_dic_to.get(),
        }])
        if not entry:
            self.dic_status.configure(text=self.tr("dictionary.no_from"))
            return
        self.dictionary = dictionary.normalize(self.dictionary + entry)
        self.v_dic_from.set("")
        self.v_dic_to.set("")
        self._refresh_dictionary()
        self.dic_status.configure(text="")

    def _refresh_suggestions(self):
        """Repeated draft corrections, minus the pairs already in the list."""
        if not hasattr(self, "sug_list"):
            return
        self.sug_list.delete(0, "end")
        self._suggestions = []
        known = {entry["from"].casefold() for entry in self.dictionary}
        for row in dictlearn.suggestions():
            if row["from"].casefold() in known:
                continue
            self._suggestions.append(row)
            self.sug_list.insert("end", self.tr(
                "dictionary.frequent_row", src=row["from"],
                dst=row["to"], n=row["count"]))

    def _add_suggestion(self):
        """Add a frequent correction to the dictionary - by confirmation only."""
        selected = self.sug_list.curselection() if hasattr(
            self, "sug_list") else ()
        if not selected:
            self.dic_status.configure(
                text=self.tr("dictionary.frequent_select"))
            return
        index = int(selected[0])
        if not 0 <= index < len(self._suggestions):
            return
        row = self._suggestions[index]
        # The pair joins the window draft only: the live config stays as it
        # was until Save, and unsaved dictionary edits are the merge base.
        draft = dict(self.cfg)
        draft["dictionary"] = self.dictionary
        if not dictlearn.add_pair(draft, None, row["from"], row["to"]):
            return
        self.dictionary = draft["dictionary"]
        self._refresh_dictionary()
        self._refresh_suggestions()
        self.dic_status.configure(text=self.tr(
            "dictionary.frequent_added", src=row["from"], dst=row["to"]))

    def _remove_entry(self):
        selected = self.dic_list.curselection()
        if not selected:
            return
        index = int(selected[0])
        if 0 <= index < len(self.dictionary):
            del self.dictionary[index]
            self._refresh_dictionary()

    def _import_entries(self):
        path = filedialog.askopenfilename(
            parent=self.win, title=self.tr("dictionary.import"),
            filetypes=[("JSON", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                imported = dictionary.from_json(f.read())
        except (OSError, ValueError) as e:
            self.log.exception("Dictionary import failed: %s", e)
            self.dic_status.configure(text=self.tr("dictionary.bad_file"))
            return
        self.dictionary = dictionary.normalize(self.dictionary + imported)
        self._refresh_dictionary()
        self.dic_status.configure(
            text=self.tr("dictionary.imported", n=len(imported)))

    def _export_entries(self):
        path = filedialog.asksaveasfilename(
            parent=self.win, title=self.tr("dictionary.export"),
            defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(dictionary.to_json(self.dictionary))
        except OSError as e:
            self.log.exception("Dictionary export failed: %s", e)
            self.dic_status.configure(text=self.tr("dictionary.bad_file"))
            return
        self.dic_status.configure(
            text=self.tr("dictionary.exported", path=os.path.basename(path)))

    def _preview(self):
        sample = self.v_dic_sample.get()
        if not sample:
            self.dic_status.configure(text=self.tr("dictionary.preview_none"))
            return
        result, count = dictionary.apply(sample, self.dictionary)
        if count:
            text = self.tr("dictionary.preview_result", text=result,
                           n=count)
        else:
            text = self.tr("dictionary.preview_same", text=result)
        self.dic_status.configure(text=text)

    # -- app profiles --------------------------------------------------------
    def _profile_fields(self):
        """The target and optional transform fields as one raw profile."""
        raw = {
            "name": self.v_profile_name.get(),
            "process": self.v_profile_process.get(),
            "window": self.v_profile_window.get(),
        }
        transform_cmd = self.v_profile_transform_cmd.get().strip()
        if transform_cmd:
            raw["transform_command"] = transform_cmd
        timeout_raw = self.v_profile_transform_timeout.get().strip()
        if timeout_raw:
            with contextlib.suppress(ValueError):
                raw["transform_timeout_s"] = int(timeout_raw)
        return raw

    def _clear_profile_fields(self):
        for var in (self.v_profile_name, self.v_profile_process,
                    self.v_profile_window, self.v_profile_transform_cmd,
                    self.v_profile_transform_timeout, self.v_profile_from,
                    self.v_profile_to, self.v_profile_trigger,
                    self.v_profile_text):
            var.set("")

    def _selected_profile(self):
        """The index under the profile list's cursor, or None with a hint."""
        selected = self.profile_list.curselection()
        if not selected:
            self.profile_status.configure(text=self.tr("profiles.select"))
            return None
        index = int(selected[0])
        if not 0 <= index < len(self.app_profiles):
            return None
        return index

    def _profile_name_taken(self, name, skip=None):
        key = str(name or "").strip().casefold()
        return any(profile["name"].casefold() == key
                   for index, profile in enumerate(self.app_profiles)
                   if index != skip)

    def _refresh_profiles(self, select=None):
        """Redraw the profile list; a selected row shows its own lists."""
        self.profile_list.delete(0, "end")
        for profile in self.app_profiles:
            target = " · ".join(part for part in
                               (profile.get("process"), profile.get("window"))
                               if part)
            self.profile_list.insert("end", profile["name"] + " — " + target)
        if select is not None and 0 <= select < len(self.app_profiles):
            self.profile_list.selection_set(select)
            self.profile_list.see(select)
            self._load_profile()
            return
        self._refresh_profile_lists(None)
        if not self.app_profiles:
            self.profile_status.configure(text=self.tr("profiles.empty"))

    def _load_profile(self, _event=None):
        """The selected profile fills the target fields and the two lists."""
        selected = self.profile_list.curselection()
        index = int(selected[0]) if selected else -1
        if not 0 <= index < len(self.app_profiles):
            self._refresh_profile_lists(None)
            return
        profile = self.app_profiles[index]
        self.v_profile_name.set(profile["name"])
        self.v_profile_process.set(profile["process"])
        self.v_profile_window.set(profile["window"])
        self.v_profile_transform_cmd.set(
            str(profile.get("transform_command") or ""))
        timeout_val = profile.get("transform_timeout_s")
        self.v_profile_transform_timeout.set(
            "" if timeout_val is None else str(timeout_val))
        self._refresh_profile_lists(profile)

    def _refresh_profile_lists(self, profile):
        """The selected profile's own terms and snippets, in their lists."""
        self.profile_term_list.delete(0, "end")
        for entry in (profile or {}).get("dictionary") or []:
            line = entry["from"]
            if entry["to"]:
                line += "  ->  " + entry["to"]
            self.profile_term_list.insert("end", line)
        self.profile_snippet_list.delete(0, "end")
        for entry in (profile or {}).get("snippets") or []:
            text = entry["text"].replace("\n", " ")
            self.profile_snippet_list.insert(
                "end", entry["trigger"] + "  ->  " + text)

    def _add_profile(self):
        candidate = normalize_app_profiles([self._profile_fields()])
        if not candidate:
            self.profile_status.configure(text=self.tr("profiles.no_target"))
            return
        profile = candidate[0]
        if len(self.app_profiles) >= MAX_APP_PROFILES:
            self.profile_status.configure(
                text=self.tr("profiles.limit", n=MAX_APP_PROFILES))
            return
        if self._profile_name_taken(profile["name"]):
            self.profile_status.configure(
                text=self.tr("profiles.dup_name", name=profile["name"]))
            return
        self.app_profiles.append(profile)
        self._clear_profile_fields()
        self._refresh_profiles(select=len(self.app_profiles) - 1)
        self.profile_status.configure(
            text=self.tr("profiles.added", name=profile["name"]))

    def _apply_profile(self):
        """Write the target fields back to the selected profile."""
        index = self._selected_profile()
        if index is None:
            return
        candidate = normalize_app_profiles([self._profile_fields()])
        if not candidate:
            self.profile_status.configure(text=self.tr("profiles.no_target"))
            return
        profile = candidate[0]
        profile["dictionary"] = self.app_profiles[index]["dictionary"]
        profile["snippets"] = self.app_profiles[index]["snippets"]
        if self._profile_name_taken(profile["name"], skip=index):
            self.profile_status.configure(
                text=self.tr("profiles.dup_name", name=profile["name"]))
            return
        self.app_profiles[index] = profile
        self._refresh_profiles(select=index)
        self.profile_status.configure(
            text=self.tr("profiles.updated", name=profile["name"]))

    def _remove_profile(self):
        index = self._selected_profile()
        if index is None:
            return
        removed = self.app_profiles.pop(index)
        self._clear_profile_fields()
        self._refresh_profiles()
        self.profile_status.configure(
            text=self.tr("profiles.removed", name=removed["name"]))

    def _add_profile_term(self):
        index = self._selected_profile()
        if index is None:
            return
        entry = dictionary.normalize([{
            "from": self.v_profile_from.get(),
            "to": self.v_profile_to.get(),
        }])
        if not entry:
            self.profile_term_status.configure(
                text=self.tr("dictionary.no_from"))
            return
        profile = self.app_profiles[index]
        profile["dictionary"] = dictionary.normalize(
            profile["dictionary"] + entry)
        self.v_profile_from.set("")
        self.v_profile_to.set("")
        self._refresh_profile_lists(profile)
        self.profile_term_status.configure(
            text=self.tr("profiles.term_added", term=entry[0]["from"]))

    def _remove_profile_term(self):
        index = self._selected_profile()
        if index is None:
            return
        selected = self.profile_term_list.curselection()
        if not selected:
            self.profile_term_status.configure(
                text=self.tr("profiles.select_entry"))
            return
        profile = self.app_profiles[index]
        term = profile["dictionary"].pop(int(selected[0]))
        self._refresh_profile_lists(profile)
        self.profile_term_status.configure(
            text=self.tr("profiles.term_removed", term=term["from"]))

    def _add_profile_snippet(self):
        index = self._selected_profile()
        if index is None:
            return
        trigger = self.v_profile_trigger.get().strip()
        text = self.v_profile_text.get().strip()
        if not trigger:
            self.profile_snippet_status.configure(
                text=self.tr("snippets.no_trigger"))
            return
        if not text:
            self.profile_snippet_status.configure(
                text=self.tr("snippets.no_text"))
            return
        entry = snippets.normalize([{"trigger": trigger, "text": text}])
        if not entry:
            self.profile_snippet_status.configure(
                text=self.tr("snippets.same"))
            return
        profile = self.app_profiles[index]
        profile["snippets"] = snippets.normalize(
            profile["snippets"] + entry)
        self.v_profile_trigger.set("")
        self.v_profile_text.set("")
        self._refresh_profile_lists(profile)
        self.profile_snippet_status.configure(
            text=self.tr("profiles.snippet_added",
                         trigger=entry[0]["trigger"]))

    def _remove_profile_snippet(self):
        index = self._selected_profile()
        if index is None:
            return
        selected = self.profile_snippet_list.curselection()
        if not selected:
            self.profile_snippet_status.configure(
                text=self.tr("profiles.select_entry"))
            return
        profile = self.app_profiles[index]
        entry = profile["snippets"].pop(int(selected[0]))
        self._refresh_profile_lists(profile)
        self.profile_snippet_status.configure(
            text=self.tr("profiles.snippet_removed",
                         trigger=entry["trigger"]))

    def _reset_profiles(self):
        """The Reset button clears the by-app list."""
        self.app_profiles = []
        self._clear_profile_fields()
        self._refresh_profiles()

    # -- history tab ---------------------------------------------------------
    def _history_filter_value(self, key):
        """The filter's current value: the label maps to it, never a string."""
        combo, values = self._his_filter_maps[key]
        return values.get(combo.get())

    def _sync_history_app_filter(self, items):
        """Keep the application choices in step with the stored entries."""
        combo, _values = self._his_filter_maps["app"]
        all_label = self.tr("history.filter_all")
        names = sorted({str(record.get("app") or "") for record in items
                        if record.get("app")})
        choices = {all_label: ""}
        for name in names:
            choices.setdefault(name, name)
        current = combo.get()
        combo.configure(values=list(choices))
        self._his_filter_maps["app"] = (combo, choices)
        combo.set(current if current in choices else all_label)

    def _refresh_history(self):
        try:
            items = list(self.svc.history_records())
        except Exception as e:  # noqa: BLE001 - a broken file shows as empty
            self.log.warning("History read failed: %s", e)
            items = []
        self._history_items = items
        self._sync_history_app_filter(items)
        rows = self.his_tree.get_children()
        if rows:
            self.his_tree.delete(*rows)
        if not self.v_history.get():
            self.his_status.configure(text=self.tr("history.disabled"))
            self._sync_history_actions()
            return
        query = self.v_history_search.get().strip()
        app = str(self._history_filter_value("app") or "")
        try:
            days = int(self._history_filter_value("date") or 0)
        except (TypeError, ValueError):
            days = 0
        way = str(self._history_filter_value("way") or "")
        matching = history.records_matching(items, query=query, app=app,
                                            days=days, way=way)
        keep = {id(record) for record in matching}
        shown = 0
        for index in range(len(items) - 1, -1, -1):
            record = items[index]
            if id(record) not in keep:
                continue
            stamp, chars, app_name, text = history_row(record)
            self.his_tree.insert(
                "", "end", iid=str(index),
                values=(stamp, chars, app_name or "—", text),
                tags=("odd" if shown % 2 == 0 else "even",))
            shown += 1
        if query or app or days or way:
            key = "history.found" if shown else "history.no_match"
            self.his_status.configure(
                text=self.tr(key, n=shown, total=len(items)))
        elif not items:
            self.his_status.configure(text=self.tr("history.empty"))
        else:
            self.his_status.configure(text=self.tr("history.count",
                                                   n=len(items)))
        self._sync_history_actions()

    def _sync_history_actions(self):
        has_rows = bool(self.his_tree.get_children())
        has_selection = bool(self.his_tree.selection())
        for key in ("copy", "paste", "dict", "delete"):
            self._his_buttons[key].configure(
                state="normal" if has_selection else "disabled")
        self._his_buttons["clear"].configure(
            state="normal" if has_rows and self.v_history.get()
            else "disabled")
        picked = self._selected_indexes()
        record = (self._history_items[picked[0]]
                  if len(picked) == 1 and picked[0] < len(self._history_items)
                  else None)
        path = self._history_retry_path(record)
        # The wider pass reads the record's own WAV: without one the button
        # is unavailable, and the hint says why instead of failing a load.
        self._his_buttons["retry"].configure(
            state="normal" if path and not self._retry_busy else "disabled")
        if not picked:
            hint = "history.retry_select"
        elif len(picked) > 1:
            hint = "history.retry_one"
        elif not path:
            hint = "history.retry_no_audio"
        else:
            hint = "history.retry_hint"
        self._retry_hint.text = self.tr(hint)

    def _selected_history(self):
        selected = self.his_tree.selection()
        if not selected:
            self.his_status.configure(text=self.tr("history.select_first"))
            return None
        with contextlib.suppress(ValueError, TypeError):
            index = int(selected[0])
            if 0 <= index < len(self._history_items):
                return index, self._history_items[index]
        return None

    def _selected_indexes(self):
        indexes = []
        for iid in self.his_tree.selection():
            with contextlib.suppress(ValueError, TypeError):
                index = int(iid)
                if 0 <= index < len(self._history_items):
                    indexes.append(index)
        return indexes

    # -- re-recognition of one entry -----------------------------------------
    def _history_retry_path(self, record):
        """The record's WAV path while the file is really there, else "".

        The stored link alone is not enough: the cap or a hand can remove a
        file under a record that still names it, and the button's state is
        decided by what the click would really read.
        """
        if record is None:
            return ""
        try:
            path = self.svc.history.record_audio_path(record)
        except Exception:  # noqa: BLE001 - a broken entry never breaks the window
            return ""
        return path if path and os.path.isfile(path) else ""

    def _retranscribe_ready(self):
        """False while a take is being recorded, recognized or loaded."""
        state = str(getattr(self.svc, "state", "") or "")
        if state in (STATE_LOADING, STATE_RECORDING, STATE_PROCESSING,
                     STATE_UPDATING):
            self.his_status.configure(text=self.tr("history.retry_wait"))
            return False
        return True

    def _retranscribe_selected(self):
        """Run one wider pass over the selected entry's saved take.

        The pass runs in its own thread with a temporary engine, so neither
        the table nor the live engine waits on it; the window polls for the
        outcome. The entry is addressed by its epoch stamp, not by the row
        index, because a dictation may append while the pass runs.
        """
        if self._retry_busy:
            self.his_status.configure(text=self.tr("history.retry_busy"))
            return
        picked = self._selected_indexes()
        if len(picked) != 1:
            self.his_status.configure(text=self.tr("history.retry_one"))
            return
        record = self._history_items[picked[0]]
        path = self._history_retry_path(record)
        if not path:
            self.his_status.configure(text=self.tr("history.retry_no_audio"))
            self._sync_history_actions()
            return
        if not self._retranscribe_ready():
            return
        self._retry_busy = True
        self._retry_outcome = None
        self._retry_ts = float(record.get("ts") or 0.0)
        self.his_status.configure(text=self.tr("history.retry_running"))
        with contextlib.suppress(tk.TclError):
            self._his_progress.pack(side="right", padx=(self._px(6), 0))
            self._his_progress.start(12)
        self._sync_history_actions()
        try:
            threading.Thread(target=self._retranscribe_worker,
                             args=(self._retry_ts, path),
                             daemon=True).start()
        except Exception as e:  # noqa: BLE001 - a failed spawn is a notice
            self.log.warning("History retranscription did not start: %s", e)
            self._finish_retry({"ts": self._retry_ts,
                                "error": "history.retry_failed"})
            return
        self.win.after(200, self._poll_retranscribe)

    def _retranscribe_worker(self, ts, path):
        """One wide pass over this entry's take, off the Tk thread.

        The engine path is the existing one from the tray's re-recognition:
        a temporary ASR is loaded, asked for the same take and released.
        The pass itself is ``ASR.retranscribe`` (beam 10,
        temperature 0), never a second wide search written here. Only the
        engine's raw text and its confidence reading are kept: the
        dictionary, text rules, snippets and voice actions are not applied,
        the same as the tray and the draft retry.
        """
        outcome = {"ts": ts, "error": ""}
        try:
            if not os.path.isfile(path):
                outcome["error"] = "history.retry_no_audio"
                self._retry_outcome = outcome
                return
            import audio as audio_mod
            samples = audio_mod.load_wav_16k(path)
            if samples is None or len(samples) == 0:
                outcome["error"] = "history.audio_broken"
                self._retry_outcome = outcome
                return
            import asr as asr_mod
            wanted = str(self.cfg.get("model") or "")
            temp = asr_mod.ASR({**self.cfg, "model": wanted}, self.log)
            try:
                temp.load()
                text = str(temp.retranscribe(samples) or "").strip()
                confidence = retranscription_confidence(
                    getattr(temp, "last_segments", None) or [])
            finally:
                # One entry-sized pass only: the temporary weights go now.
                with contextlib.suppress(Exception):
                    temp.model = None
                gc.collect()
            if not text:
                outcome["error"] = "history.retry_no_speech"
            elif not self.svc.history.replace(ts, text, confidence=confidence):
                outcome["error"] = "history.retry_gone"
            else:
                outcome.update(text=text, chars=len(text))
                self.log.info("History entry re-recognized: %d chars",
                              len(text))
        except Exception as e:
            self.log.exception("History retranscription failed: %s", e)
            outcome["error"] = "history.retry_failed"
        self._retry_outcome = outcome

    def _poll_retranscribe(self):
        """Main thread: publish the worker's outcome and put the UI back."""
        if not self._retry_busy:
            return
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        outcome = self._retry_outcome
        if outcome is None:
            self.win.after(200, self._poll_retranscribe)
            return
        self._finish_retry(outcome)

    def _finish_retry(self, outcome):
        """Leave the busy state; on success redraw the row and reselect it."""
        self._retry_outcome = None
        self._retry_busy = False
        with contextlib.suppress(tk.TclError):
            self._his_progress.stop()
            self._his_progress.pack_forget()
        error = str(outcome.get("error") or "")
        if error:
            self.his_status.configure(text=self.tr(error))
            self._sync_history_actions()
            return
        self._refresh_history()
        iid = self._history_iid(outcome.get("ts"))
        if iid is not None:
            self.his_tree.selection_set(iid)
            self.his_tree.see(iid)
        self.his_status.configure(
            text=self.tr("history.retry_done",
                         n=int(outcome.get("chars") or 0)))
        self._sync_history_actions()

    def _history_iid(self, ts):
        """The row id of the entry with this stamp, when it is still shown."""
        shown = set(self.his_tree.get_children())
        try:
            wanted = float(ts or 0.0)
        except (TypeError, ValueError):
            return None
        for index in range(len(self._history_items) - 1, -1, -1):
            iid = str(index)
            if iid not in shown:
                continue
            record = self._history_items[index]
            try:
                stamp = float(record.get("ts") or 0.0)
            except (TypeError, ValueError):
                continue
            if stamp == wanted:
                return iid
        return None

    def _copy_selected(self):
        picked = self._selected_history()
        if not picked:
            return
        self.svc.history_copy(str(picked[1].get("text") or ""))
        self.his_status.configure(text=self.tr("history.copied"))

    def _paste_again_selected(self):
        picked = self._selected_history()
        if not picked:
            return
        self.svc.history_copy(str(picked[1].get("text") or ""),
                              hint="history.paste_again_hint")
        self.win.destroy()

    def _pair_from_selected(self):
        """Offer the selected entry as a dictionary pair; the entry stays."""
        picked = self._selected_history()
        if not picked:
            return
        # The dialog edits the window draft, not the live config: nothing is
        # persisted until Save, and unsaved dictionary edits survive the add.
        draft = dict(self.cfg)
        draft["dictionary"] = self.dictionary
        added = dictlearn.pair_dialog(
            self.win, self.tr, str(picked[1].get("text") or ""), draft,
            save=lambda: None)
        if not added:
            return
        self.dictionary = draft["dictionary"]
        self._refresh_dictionary()
        self._refresh_suggestions()
        self.his_status.configure(text=self.tr("history.dictionary_added"))

    def _delete_selected(self):
        indexes = self._selected_indexes()
        if not indexes:
            self.his_status.configure(text=self.tr("history.select_first"))
            return
        failed = 0
        for index in indexes:
            record = self._history_items[index]
            try:
                stamp = float(record.get("ts") or 0.0)
            except (TypeError, ValueError):
                stamp = None
            if not self.svc.history_delete(stamp):
                failed += 1
        self._refresh_history()
        removed = len(indexes) - failed
        if removed == 0:
            text = self.tr("history.delete_failed")
        elif failed:
            text = self.tr("history.deleted_partial",
                           n=removed, failed=failed)
        elif removed == 1:
            text = self.tr("history.deleted")
        else:
            text = self.tr("history.deleted_many", n=removed)
        self.his_status.configure(text=text)

    def _clear_history(self):
        if not messagebox.askyesno(self.tr("history.clear"),
                                   self.tr("history.clear_question"),
                                   parent=self.win):
            return
        ok = self.svc.history_clear()
        self._refresh_history()
        self.his_status.configure(
            text=self.tr("history.cleared" if ok else "history.clear_failed"))

    def _select_all_history(self, _event=None):
        rows = self.his_tree.get_children()
        if rows:
            self.his_tree.selection_set(rows)
        return "break"

    def _wheel_history(self, event):
        self.his_tree.yview_scroll(int(-event.delta / 120), "units")
        return "break"

    def _undo_last(self):
        self.his_status.configure(text=self.svc.undo_last())

    def _restore_clipboard(self):
        self.his_status.configure(text=self.svc.restore_last_clipboard())

    def _update_model_desc(self):
        with contextlib.suppress(Exception):
            name = self.v_model.get()
            if not str(name).strip():
                # "No Whisper model selected": an empty config is
                # a state to name, not a model whose files could be on disk.
                self.model_desc.configure(text="")
                if hasattr(self, "model_state"):
                    self.model_state.configure(
                        text=self.tr("settings.whisper_not_selected"))
                return
            if name in MODELS:
                text = self.tr(f"models.desc.{name}")
            else:
                # A model folder or a repo id: the catalog has no blurb.
                text = self.tr("model.custom_desc", value=name)
            self.model_desc.configure(text=text)
            if hasattr(self, "model_state"):
                self.model_state.configure(text=self.tr(model_state_key(name)))

    def _open_doctor(self):
        import doctor
        doctor.show_report(self.win, self.tr, self.log)

    def _refresh_ram(self):
        try:
            if not self.win.winfo_exists():
                return
            mb = process_ram_mb()
            self.ram_lbl.configure(text=self.tr("settings.ram", mb=mb))
        except tk.TclError:
            return
        except Exception as e:  # noqa: BLE001 - the window must survive any Tk failure
            with contextlib.suppress(tk.TclError):
                self.ram_lbl.configure(text=f"RAM: {e}")
        with contextlib.suppress(tk.TclError):
            self.win.after(1500, self._refresh_ram)

    def _choice_label(self, mapping, code, fallback):
        for label, value in mapping.items():
            if value == code:
                return label
        for label, value in mapping.items():
            if value == fallback:
                return label
        return fallback

    def _choice_code(self, mapping, var, fallback):
        return mapping.get(var.get(), fallback)

    def _archive_service_dir(self):
        svc_dir = getattr(getattr(self, "svc", None), "data_dir", None)
        return str(svc_dir or DATA_DIR)

    def _set_archive_status(self, text, color="#9FE0A8"):
        lbl = getattr(self, "archive_status", None)
        if lbl is not None:
            with contextlib.suppress(tk.TclError):
                lbl.configure(text=text, fg=color)

    def _open_local_path(self, path, error_key):
        opener = getattr(os, "startfile", None)
        if not callable(opener):
            self._set_archive_status(self.tr(error_key), "#F2A6A6")
            return
        try:
            opener(path)
            self._set_archive_status("", "#9FE0A8")
        except OSError:
            self._set_archive_status(self.tr(error_key), "#F2A6A6")

    def _open_archive_file(self):
        layout = archive_mod.normalize_layout(
            self._choice_code(
                self._archive_layout_map, self.v_archive_layout,
                archive_mod.DEFAULT_LAYOUT))
        path = archive_mod.target_path(
            self._archive_service_dir(), time.time(), layout)
        if not os.path.isfile(path):
            self._set_archive_status(self.tr("archive.empty"), DIM)
            return
        self._open_local_path(path, "archive.open_failed")

    def _open_archive_folder(self):
        layout = archive_mod.normalize_layout(
            self._choice_code(
                self._archive_layout_map, self.v_archive_layout,
                archive_mod.DEFAULT_LAYOUT))
        root_path = archive_mod.archive_root(
            self._archive_service_dir(), layout)
        folder = os.path.dirname(root_path) if layout == "single" else root_path
        if not os.path.isdir(folder):
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError:
                self._set_archive_status(
                    self.tr("archive.open_failed"), "#F2A6A6")
                return
        self._open_local_path(folder, "archive.open_failed")

    def _export_archive(self, fmt):
        ext = f".{fmt}"
        filetypes = {
            "md": [("Markdown", "*.md"), ("All files", "*.*")],
            "txt": [("Text", "*.txt"), ("All files", "*.*")],
            "csv": [("CSV", "*.csv"), ("All files", "*.*")],
        }.get(fmt, [("All files", "*.*")])
        out_path = filedialog.asksaveasfilename(
            parent=self.win,
            title=self.tr(f"archive.export_{fmt}"),
            defaultextension=ext,
            initialfile=f"vibeforma-archive{ext}",
            filetypes=filetypes,
        )
        if not out_path:
            return
        store = archive_mod.PhraseArchive(self._archive_service_dir())
        try:
            records = store.iter_records(layout="all")
            if not records:
                self._set_archive_status(self.tr("archive.empty"), DIM)
                return
            count = store.export_archive(out_path, fmt=fmt, records=records)
        except (OSError, ValueError):
            self._set_archive_status(
                self.tr("archive.export_failed"), "#F2A6A6")
            return
        self._set_archive_status(
            self.tr("archive.export_done", count=count, fmt=fmt.upper()),
            "#9FE0A8")

    def _set_snippets(self, entries):
        """The Snippets tab reports its list; Save writes it to config."""
        self.snippets = entries

    def _set_actions(self, new_actions):
        """The Voice commands tab reports its actions; Save writes them to config."""
        self.actions = hook.normalize_actions(new_actions)

    def _save(self):
        c = dict(self.cfg)
        old_history = bool(self.cfg.get("history", False))
        c["silence_ms"] = int(self.v_silence.get())
        c["partial_every_s"] = float(self.v_partial.get())
        c["max_record_s"] = int(self.v_maxrec.get())
        c["auto_stop"] = bool(self.v_autostop.get())
        c["audio_source"] = self._source_by_name.get(self.v_source.get(),
                                                     "microphone")
        # The writer's own rule runs here, before anything is applied: an
        # unusable folder keeps the window open with the typed values and a
        # localized error, instead of failing on the next take.
        folder = self._recordings_folder_value()
        try:
            system_recording.ensure_folder(
                folder or system_recording.default_folder())
        except system_recording.RecordingsFolderError as exc:
            self.log.warning("Recordings folder unusable: %s", exc)
            self.save_status.configure(text=self.tr(
                "settings.recording_folder_failed", path=exc.path))
            return
        c["system_recordings_dir"] = folder
        c["beep_on"] = bool(self.v_beep_on.get())
        c["beep_off"] = bool(self.v_beep_off.get())
        c["model_keep_old"] = bool(self.v_keep.get())
        c["quality_preset"] = self._quality_code()
        c["language"] = self._lang_by_name.get(
            self.v_lang.get(), self.cfg.get("language", "en"))
        c["locale"] = self._ui_by_name.get(
            self.v_ui.get(), self.cfg.get("locale", "auto"))
        c["paste_method"] = self.v_paste.get()
        c["restore_clipboard"] = bool(self.v_restore.get())
        c["confirm_focus_change"] = bool(self.v_confirm.get())
        c["clipboard_exclude_history"] = bool(self.v_exclude.get())
        c["notify_text"] = bool(self.v_notify_text.get())
        c["dictionary"] = dictionary.normalize(self.dictionary)
        c["app_profiles"] = normalize_app_profiles(self.app_profiles)
        c["model_folders"] = model_folders.normalize(self.model_folders)
        c["snippets"] = snippets.normalize(self.snippets)
        if hasattr(self, "actions"):
            c["actions"] = hook.normalize_actions(self.actions)
        c["text_rules"] = bool(self.v_text_rules.get())
        c["hold_to_talk"] = bool(self.v_hold.get())
        c["history"] = bool(self.v_history.get())
        c["history_app"] = bool(self.v_history_app.get())
        if hasattr(self, "v_archive_enabled"):
            c["archive_enabled"] = bool(self.v_archive_enabled.get())
            c["archive_save_raw"] = bool(self.v_archive_save_raw.get())
            c["archive_layout"] = archive_mod.normalize_layout(
                self._choice_code(
                    self._archive_layout_map, self.v_archive_layout,
                    archive_mod.DEFAULT_LAYOUT))
            c["archive_retention"] = archive_mod.normalize_retention(
                self._choice_code(
                    self._archive_retention_map, self.v_archive_retention,
                    archive_mod.DEFAULT_RETENTION))
        c["hud"] = bool(self.v_hud.get())
        c["hud_alpha"] = float(self.v_alpha.get())
        c["hud_autogrow"] = bool(self.v_autogrow.get())
        hotkey = onboarding.normalize_hotkey(
            self.v_hotkey.get().strip() or c.get("hotkey", "ctrl+alt+space"))
        ok, code, _warning = onboarding.validate_hotkey(hotkey)
        if not ok:
            from tkinter import messagebox
            messagebox.showwarning(self.tr("settings.hotkey"),
                                   self.tr("onboarding.hotkey_" + code),
                                   parent=self.win)
            return
        c["hotkey"] = hotkey
        c["input_device"] = self._device_by_name.get(
            self.v_device.get(), self.v_device.get()).strip()
        c["autostart"] = bool(self.v_autostart.get())
        c["http_api"] = bool(self.v_http.get())
        if hasattr(self, "v_ext_asr_url"):
            c["external_asr_url"] = self.v_ext_asr_url.get().strip()
            c["external_asr_token"] = self.v_ext_asr_token.get()
            c["external_asr_model"] = self.v_ext_asr_model.get().strip()
        if hasattr(self, "v_opencode_enabled"):
            c["opencode_enabled"] = bool(self.v_opencode_enabled.get())
            c["opencode_model"] = self.v_opencode_model.get().strip()
            try:
                oc_timeout = int(self.v_opencode_timeout.get())
            except (tk.TclError, ValueError):
                oc_timeout = int(DEFAULTS["opencode_timeout_s"])
            c["opencode_timeout_s"] = max(1, min(30, oc_timeout))
            c["opencode_send_vocabulary"] = bool(self.v_opencode_vocab.get())
            c["opencode_prompt"] = self.v_opencode_prompt.get().strip()
            if hasattr(self, "v_opencode_mode"):
                mode_val = self.v_opencode_mode.get().strip().lower()
                c["opencode_mode"] = (
                    mode_val if mode_val in ("cleanup", "agent_prompt") else "cleanup"
                )
                try:
                    min_w = int(self.v_opencode_min_words.get())
                except (tk.TclError, ValueError):
                    min_w = int(DEFAULTS["opencode_min_words"])
                c["opencode_min_words"] = max(0, min(50, min_w))
                c["opencode_voice_rewrite"] = bool(self.v_opencode_voice_rw.get())
                c["opencode_style_file"] = self.v_opencode_style_file.get().strip()
        if hasattr(self, "v_annotate_hotkey"):
            ann_combo = self.v_annotate_hotkey.get().strip()
            if ann_combo:
                ann_ok, ann_code, _ann_warn = onboarding.validate_hotkey(ann_combo)
                from tkinter import messagebox
                if not ann_ok:
                    messagebox.showwarning(
                        self.tr("settings.annotate_hotkey"),
                        self.tr("onboarding.hotkey_" + ann_code),
                        parent=self.win)
                    return
                if (onboarding.normalize_hotkey(ann_combo)
                        == onboarding.normalize_hotkey(hotkey)):
                    messagebox.showwarning(
                        self.tr("settings.annotate_hotkey"),
                        self.tr("settings.hotkey_same_as_dictation"),
                        parent=self.win)
                    return
            c["annotate_hotkey"] = ann_combo
            c["annotate_use_opencode_vision"] = bool(self.v_annotate_vision.get())
            c["annotate_dir"] = self.v_annotate_dir.get().strip()
            if hasattr(self, "v_annotate_output"):
                out_val = self._choice_code(
                    self._annotate_output_map, self.v_annotate_output,
                    str(DEFAULTS["annotate_output"]))
                c["annotate_output"] = (
                    out_val if out_val in ("clipboard", "file") else "clipboard")
            if hasattr(self, "v_annotate_max_files"):
                try:
                    max_files = int(self.v_annotate_max_files.get())
                except (tk.TclError, ValueError):
                    max_files = int(DEFAULTS["annotate_max_files"])
                c["annotate_max_files"] = max(1, min(500, max_files))
            if hasattr(self, "v_annotate_max_age_days"):
                try:
                    max_age = int(self.v_annotate_max_age_days.get())
                except (tk.TclError, ValueError):
                    max_age = int(DEFAULTS["annotate_max_age_days"])
                c["annotate_max_age_days"] = max(1, min(365, max_age))
        c["hook_command"] = self.v_hook.get().strip()
        c["hook_timeout_s"] = int(self.v_hook_timeout.get())
        if hasattr(self, "v_transform"):
            c["transform_command"] = self.v_transform.get().strip()
            try:
                tf_timeout = int(self.v_transform_timeout.get())
            except (tk.TclError, ValueError):
                tf_timeout = int(DEFAULTS["transform_timeout_s"])
            c["transform_timeout_s"] = max(1, min(30, tf_timeout))
        c["update_check"] = bool(self.v_upd.get())
        if old_history and not c["history"]:
            # Turning the history off forgets what was stored locally: ask
            # before the data goes, and keep the box ticked on a refusal.
            from tkinter import messagebox
            if not messagebox.askyesno(
                    self.tr("settings.history"),
                    self.tr("settings.history_off_confirm"),
                    parent=self.win):
                self.v_history.set(True)
                return
        c["update_interval_h"] = int(self.v_upd_h.get())
        c["auto_update"] = "auto" if self.v_upd_auto.get() else "notify"
        new_model = self.v_model.get()
        model_changed = new_model != c.get("model")
        if not model_changed:
            c["model"] = self.cfg["model"]   # unchanged — write as is
        else:
            c.pop("model", None)   # the switch flow owns it; revert stays safe
        # when changed: c carries no "model" key — the switch flow owns it
        try:
            self.svc.apply_settings(c)
        except Exception as e:
            self.log.exception("Saving settings failed: %s", e)
            self.save_status.configure(text=self.tr("settings.save_failed"))
            return
        if old_history and not c["history"]:
            # Turning the history off forgets what was stored locally.
            self.svc.history_clear()
        # The window stays open: the confirmation is visible right here.
        self.save_status.configure(text=self.tr("settings.saved"))
        self._refresh_ai_block()
        self._refresh_voicestudio_banner()
        # A saved language decides which engines the rows may offer.
        self._refresh_dictation_rows(force=True)
        if model_changed:
            progress = {"phase": "download", "name": new_model}
            self.model_status.configure(text=phase_text(self.tr, progress))
            self._poll_model(progress)
            self.svc.switch_model(new_model, bool(self.v_keep.get()), progress)
