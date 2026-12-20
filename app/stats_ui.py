"""Statistics tab: totals, range switcher, export and a guarded reset.

The settings window owns the nav rail and the pane; this module owns the
tab's layout. Counters come from app/stats.py and never leave the machine.
"""
import contextlib
import csv
import io
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import help_links
import i18n
import ui_theme

BG = ui_theme.SURFACE
FG = ui_theme.FG
DIM = ui_theme.DIM
FIELD_BG = ui_theme.CARD_BG
LINE = ui_theme.EDGE
ROW_BG = ui_theme.ROW_BG
BUTTON_BG = ui_theme.SURFACE_3
BUTTON_ACTIVE = ui_theme.SURFACE_HOVER
OK_FG = ui_theme.OK_FG

SHOWN_DAYS = 30
RANGE_OPTIONS = (("30d", 30), ("90d", 90), ("all", 0))

_CSV_HEADER = ("date", "dictations", "words", "chars", "seconds")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _t(tr, key, default, **kw):
    """Translate a key, falling back to an ASCII default when missing."""
    text = default
    if callable(tr):
        try:
            value = tr(key, **kw) if kw else tr(key)
        except TypeError:
            value = tr(key)
        if value and value != key:
            text = value
    if kw:
        with contextlib.suppress(KeyError, IndexError, ValueError):
            text = text.format(**kw)
    return text


def _nonneg_int(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _nonneg_float(value):
    try:
        return max(0.0, float(value or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _csv_cell(value):
    """Neutralize spreadsheet formula prefixes on exported text cells."""
    text = str(value if value is not None else "")
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _slice_days(data, limit):
    """Return recorded days, capped to the newest `limit` when limit > 0."""
    days = list((data or {}).get("days") or [])
    if limit is None or limit <= 0:
        return days
    return days[-limit:]


def _atomic_write_text(path, content):
    target = os.fspath(path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{target}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
        os.replace(tmp, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def format_number(value):
    """A counter with space-grouped thousands: 1234567 -> '1 234 567'."""
    return f"{_nonneg_int(value):,}".replace(",", " ")


def format_duration(seconds):
    """Recording time as m:ss, or h:mm:ss from one hour up."""
    total = int(round(_nonneg_float(seconds)))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def table_rows(data, limit=SHOWN_DAYS):
    """Newest first, at most `limit` recorded days (0/None = all), as strings."""
    rows = []
    for row in reversed(_slice_days(data, limit)):
        rows.append((
            str(row.get("date") or ""),
            format_number(row.get("dictations")),
            format_number(row.get("words")),
            format_number(row.get("chars")),
            format_duration(row.get("seconds")),
        ))
    return rows


def export_stats_csv(data, out_path, *, limit=0) -> int:
    """Atomically export daily stats rows to a UTF-8 CSV file."""
    days = list(reversed(_slice_days(data, limit)))
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(_CSV_HEADER)
    for row in days:
        writer.writerow((
            _csv_cell(row.get("date", "")),
            _nonneg_int(row.get("dictations")),
            _nonneg_int(row.get("words")),
            _nonneg_int(row.get("chars")),
            round(_nonneg_float(row.get("seconds")), 3),
        ))
    _atomic_write_text(out_path, buf.getvalue())
    return len(days)


def build_stats_tab(parent, tr, px, store, cfg=None, open_file=None,
                    export_csv=None):
    """Build the Statistics page inside `parent`; return its refresh function."""
    state = {"limit": SHOWN_DAYS, "data": {"total": {}, "days": []}}
    header = tk.Frame(parent, bg=BG)
    header.pack(fill="x", padx=px(18), pady=(px(18), px(2)))
    tk.Label(header, text=tr("tabs.stats"), font=("Segoe UI", 15, "bold"),
             fg=FG, bg=BG).pack(side="left")
    help_links.make_help_button(
        header, "stats", lambda: i18n.resolve(cfg or {}), px,
        bg=BG, fg=DIM,
    ).pack(side="right")
    tk.Label(parent, text=tr("stats.sub"), font=("Segoe UI", 9), fg=DIM,
             bg=BG).pack(anchor="w", padx=px(18), pady=(0, px(8)))

    summary = tk.Frame(parent, bg=BG)
    summary.pack(fill="x", padx=px(18), pady=(0, px(6)))
    values = {}
    for column, (key, caption_key) in enumerate((
            ("dictations", "stats.total_dictations"),
            ("words", "stats.total_words"),
            ("chars", "stats.total_chars"),
            ("seconds", "stats.total_seconds"))):
        cell = ui_theme.make_card(summary, bg=ui_theme.INPUT_BG, border=LINE)
        cell.pack(side="left", fill="x", expand=True,
                  padx=(0, px(10)) if column < 3 else 0)
        value = tk.Label(cell, text="0", font=("Segoe UI", 18, "bold"),
                         fg="#FFFFFF", bg=ui_theme.INPUT_BG, anchor="w")
        value.pack(fill="x", padx=px(12), pady=(px(9), 0))
        tk.Label(cell, text=tr(caption_key), font=("Segoe UI", 9), fg=DIM,
                 bg=ui_theme.INPUT_BG, anchor="w").pack(
                     fill="x", padx=px(12), pady=(px(1), px(9)))
        values[key] = value

    note = tk.Label(parent, text=tr("stats.note"), font=("Segoe UI", 8),
                    fg=DIM, bg=BG, anchor="w", justify="left")
    note.pack(fill="x", padx=px(18), pady=(0, px(6)))

    # -- range switcher ------------------------------------------------------
    range_bar = tk.Frame(parent, bg=BG)
    range_bar.pack(fill="x", padx=px(18), pady=(0, px(2)))
    range_buttons = {}
    range_labels = {
        "30d": _t(tr, "stats.range_30d", "30d"),
        "90d": _t(tr, "stats.range_90d", "90d"),
        "all": _t(tr, "stats.range_all", "All"),
    }

    def _sync_range_buttons():
        for code, limit in RANGE_OPTIONS:
            active = state["limit"] == limit
            range_buttons[code].configure(
                bg=ui_theme.ACCENT_SOFT if active else ui_theme.INPUT_BG,
                fg="#FFFFFF" if active else ui_theme.FG_SOFT,
                highlightbackground=ui_theme.ACCENT if active else LINE,
            )

    def _set_range(limit):
        state["limit"] = limit
        _sync_range_buttons()
        refresh()

    for code, limit in RANGE_OPTIONS:
        btn = tk.Button(
            range_bar,
            text=range_labels[code],
            command=lambda value=limit: _set_range(value),
            bg=ui_theme.INPUT_BG,
            fg=ui_theme.FG_SOFT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=ui_theme.ACCENT,
            activebackground=ui_theme.ACCENT_SOFT,
            activeforeground="#FFFFFF",
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
            padx=px(12),
            pady=px(3),
        )
        btn.pack(side="left", padx=(0, px(6)))
        range_buttons[code] = btn
    _sync_range_buttons()

    # -- action strip, pinned to the bottom like the history settings --------
    strip = ui_theme.make_card(parent, bg=ui_theme.CARD_BG, border=LINE)
    strip.pack(side="bottom", fill="x", padx=px(18), pady=(px(8), px(12)))
    row = tk.Frame(strip, bg=ui_theme.CARD_BG)
    row.pack(fill="x", padx=px(12), pady=px(8))
    reset = tk.Button(row, text=tr("stats.reset"), command=lambda: _reset(),
                      font=("Segoe UI", 9), cursor="hand2")
    ui_theme.style_button(reset, kind="danger", px=px)
    reset.pack(side="left")
    open_btn = tk.Button(
        row,
        text=_t(tr, "stats.open_file", "Open stats.json"),
        command=lambda: _open_file(),
        font=("Segoe UI", 9),
        cursor="hand2",
    )
    ui_theme.style_button(open_btn, kind="secondary", px=px)
    open_btn.pack(side="left", padx=(px(8), 0))
    export_btn = tk.Button(
        row,
        text=_t(tr, "stats.export_csv", "Export CSV"),
        command=lambda: _export_csv(),
        font=("Segoe UI", 9),
        cursor="hand2",
    )
    ui_theme.style_button(export_btn, kind="accent_soft", px=px)
    export_btn.pack(side="left", padx=(px(8), 0))
    if store is None:
        reset.configure(state="disabled")
        open_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
    elif not getattr(store, "path", ""):
        open_btn.configure(state="disabled")

    status = tk.Label(parent, text="", font=("Segoe UI", 9), fg=OK_FG,
                      bg=BG, anchor="w", justify="left")
    status.pack(side="bottom", fill="x", padx=px(18), pady=(0, px(2)))

    # -- table ---------------------------------------------------------------
    table_host = tk.Frame(parent, bg=BG)
    table_host.pack(fill="both", expand=True, padx=px(18), pady=(px(4), 0))
    columns = ("date", "dictations", "words", "chars", "seconds")
    tree = ttk.Treeview(table_host, columns=columns, show="headings",
                        height=14, style="Vibe.Treeview")
    for column, key, width, anchor in (
            ("date", "stats.col_date", 110, "w"),
            ("dictations", "stats.col_dictations", 110, "e"),
            ("words", "stats.col_words", 110, "e"),
            ("chars", "stats.col_chars", 110, "e"),
            ("seconds", "stats.col_seconds", 150, "e")):
        tree.heading(column, text=tr(key), anchor=anchor)
        tree.column(column, width=px(width), minwidth=px(60),
                    stretch=(column == "seconds"), anchor=anchor)
    tree.tag_configure("odd", background=ui_theme.INPUT_BG, foreground=FG)
    tree.tag_configure("even", background=ROW_BG, foreground=FG)
    bar = ttk.Scrollbar(table_host, orient="vertical",
                        style="Vibe.Vertical.TScrollbar", command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    tree.pack(side="left", fill="both", expand=True)
    bar.pack(side="right", fill="y")

    def _load_data():
        if store is None:
            return {"total": {}, "days": []}
        try:
            return store.load()
        except Exception:  # noqa: BLE001 - a broken file shows as empty
            return {"total": {}, "days": []}

    def refresh():
        data = _load_data()
        state["data"] = data
        total = data.get("total") or {}
        values["dictations"].configure(
            text=format_number(total.get("dictations")))
        values["words"].configure(text=format_number(total.get("words")))
        values["chars"].configure(text=format_number(total.get("chars")))
        values["seconds"].configure(
            text=format_duration(total.get("seconds")))
        rows = tree.get_children()
        if rows:
            tree.delete(*rows)
        table = table_rows(data, limit=state["limit"])
        for index, row_values in enumerate(table):
            tree.insert("", "end", values=row_values,
                        tags=("odd" if index % 2 == 0 else "even",))
        status.configure(text="" if table else tr("stats.empty"))

    def _reset():
        if store is None:
            return
        if not messagebox.askyesno(
                tr("stats.reset"), tr("stats.reset_question"),
                parent=parent.winfo_toplevel()):
            return
        store.reset()
        refresh()
        status.configure(text=tr("stats.reset_done"))

    def _open_file():
        path = getattr(store, "path", "") if store is not None else ""
        if not path:
            return
        opener = open_file if callable(open_file) else getattr(
            os, "startfile", None)
        if not callable(opener):
            status.configure(
                text=_t(tr, "stats.open_failed", "Could not open stats.json."))
            return
        try:
            opener(path)
        except OSError:
            status.configure(
                text=_t(tr, "stats.open_failed", "Could not open stats.json."))

    def _export_csv():
        if store is None:
            return
        out_path = filedialog.asksaveasfilename(
            parent=parent.winfo_toplevel(),
            title=_t(tr, "stats.export_csv", "Export CSV"),
            defaultextension=".csv",
            initialfile="stats.csv",
            filetypes=[("CSV", "*.csv"), ("All files", "*.*")],
        )
        if not out_path:
            return
        data = _load_data()
        writer = export_csv if callable(export_csv) else export_stats_csv
        try:
            count = writer(data, out_path, limit=state["limit"])
        except OSError:
            status.configure(
                text=_t(tr, "stats.export_failed", "Could not export CSV."))
            return
        status.configure(
            text=_t(
                tr,
                "stats.export_done",
                "Exported {count} days to CSV.",
                count=count,
            ))

    refresh()
    return refresh
