"""Meetings tab UI: setup card, live dual-stream controls, list & exports.

Kept separate from ``settings_window.py`` so the tab layout, live polling, and
export actions stay compact and testable without starting the whole service.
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
import ui_theme

BG = ui_theme.SURFACE
FG = ui_theme.FG
DIM = ui_theme.DIM
FIELD_BG = ui_theme.CARD_BG
LINE = ui_theme.EDGE
ACCENT = ui_theme.ACCENT
BUTTON_BG = ui_theme.SURFACE_3
BUTTON_ACTIVE = ui_theme.SURFACE_HOVER
OK_FG = ui_theme.OK_FG
WARN_FG = ui_theme.WARN_FG
ERR_FG = ui_theme.BAD_FG

RETENTION_CHOICES = ("24h", "7d", "30d", "forever")
WRITER_CHOICES = ("local", "opencode", "off")


def format_meeting_row(record: meetings.MeetingRecord) -> str:
    """Short single-line label for the meetings list."""
    stamp = (
        time.strftime("%Y-%m-%d %H:%M", time.localtime(record.started_at))
        if record.started_at > 0
        else ""
    )
    title = record.title.strip() or f"Meeting {record.meeting_id}"
    return f"{stamp}  {title}".strip()


def format_segment_line(seg: meetings.MeetingSegment, tr: Any) -> str:
    """Format one ``[MM:SS] Speaker: text`` line for live/saved display."""
    key = "meetings.speaker_you" if seg.speaker == "you" else "meetings.speaker_them"
    who = tr(key)
    return f"[{meetings.format_clock(seg.start_s)}] {who}: {seg.text.strip()}"


def writer_value_from_cfg(cfg: dict[str, Any]) -> str:
    raw = str(cfg.get("meetings_writer") or "").strip().lower()
    if raw in WRITER_CHOICES:
        return raw
    return "opencode" if cfg.get("meetings_llm_enabled", False) else "local"


def build_meetings_tab(parent: Any, svc: Any, cfg: dict[str, Any], tr: Any, px: Any) -> dict[str, Any]:
    """Build the Meetings page inside ``parent`` and return control handles."""
    state: dict[str, Any] = {
        "selected_id": "",
        "meeting_ids": [],
        "live_seen": 0,
        "polling": False,
        "busy": False,
        "detail_sig": ("", -1, -1, -1, -1),
        "folder_cache": {},
        "after_id": None,
        "alive": True,
    }

    v_enabled = tk.BooleanVar(value=bool(cfg.get("meetings_enabled", False)))
    v_retention = tk.StringVar(
        value=meetings.normalize_retention(cfg.get("meetings_retention"))
    )
    v_writer = tk.StringVar(value=writer_value_from_cfg(cfg))
    v_save_audio = tk.BooleanVar(value=bool(cfg.get("meetings_save_audio", False)))
    v_title = tk.StringVar(value="")

    # -- Header --------------------------------------------------------------
    header = tk.Frame(parent, bg=BG)
    header.pack(fill="x", padx=px(18), pady=(px(18), px(6)))
    tk.Label(
        header, text=tr("tabs.meetings"), font=("Segoe UI", 15, "bold"),
        fg=FG, bg=BG, anchor="w",
    ).pack(side="left")
    status_pill = tk.Label(
        header, text=tr("meetings.status_idle"), font=("Segoe UI", 9),
        fg=DIM, bg=FIELD_BG, padx=px(8), pady=px(2),
    )
    help_links.make_help_button(
        header, "meetings", lambda: i18n.resolve(cfg), px,
        bg=BG, fg=DIM,
    ).pack(side="right", padx=(px(8), 0))
    status_pill.pack(side="right")

    tk.Label(
        parent, text=tr("meetings.subtitle"), font=("Segoe UI", 9),
        fg=DIM, bg=BG, anchor="w", justify="left", wraplength=px(560),
    ).pack(fill="x", padx=px(18), pady=(0, px(10)))

    # -- Collapsed setup card (shown while disabled) -------------------------
    setup_card = tk.Frame(parent, bg=FIELD_BG, highlightthickness=1, highlightbackground=LINE)
    tk.Label(
        setup_card, text=tr("meetings.setup_title"),
        font=("Segoe UI", 11, "bold"), fg=FG, bg=FIELD_BG, anchor="w",
    ).pack(fill="x", padx=px(16), pady=(px(14), px(4)))
    tk.Label(
        setup_card, text=tr("meetings.setup_body"),
        font=("Segoe UI", 9), fg=DIM, bg=FIELD_BG, anchor="w",
        justify="left", wraplength=px(520),
    ).pack(fill="x", padx=px(16), pady=(0, px(10)))

    def _apply_meeting_cfg() -> None:
        cfg["meetings_enabled"] = bool(v_enabled.get())
        cfg["meetings_retention"] = meetings.normalize_retention(v_retention.get())
        writer = v_writer.get().strip().lower()
        if writer not in WRITER_CHOICES:
            writer = "local"
        cfg["meetings_writer"] = writer
        cfg["meetings_llm_enabled"] = writer == "opencode"
        cfg["meetings_save_audio"] = bool(v_save_audio.get())
        setter = getattr(svc, "apply_settings", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(dict(cfg))

    def _sync_mode() -> None:
        if v_enabled.get():
            setup_card.pack_forget()
            body.pack(fill="both", expand=True)
            _refresh_list()
            _refresh_live()
        else:
            body.pack_forget()
            setup_card.pack(fill="x", padx=px(18), pady=(px(6), px(12)))
            status_pill.configure(text=tr("meetings.status_off"), fg=DIM)

    def _enable_meetings() -> None:
        v_enabled.set(True)
        _apply_meeting_cfg()
        _sync_mode()

    tk.Button(
        setup_card, text=tr("meetings.enable_btn"), command=_enable_meetings,
        bg=ACCENT, fg="white", relief="flat", activebackground="#1B6EC2",
        activeforeground="white", font=("Segoe UI", 9, "bold"),
        padx=px(14), pady=px(5), cursor="hand2",
    ).pack(anchor="w", padx=px(16), pady=(0, px(14)))

    # -- Active Meetings Workspace ------------------------------------------
    body = tk.Frame(parent, bg=BG)

    controls = tk.Frame(body, bg=BG)
    controls.pack(fill="x", padx=px(18), pady=(0, px(6)))
    tk.Label(
        controls, text=tr("meetings.title_label"), font=("Segoe UI", 9),
        fg=DIM, bg=BG,
    ).pack(side="left", padx=(0, px(6)))
    title_entry = tk.Entry(
        controls, textvariable=v_title, width=26, bg=FIELD_BG, fg=FG,
        insertbackground=FG, relief="flat",
    )
    title_entry.pack(side="left", padx=(0, px(8)), ipady=px(2))

    info_lbl = tk.Label(
        body, text="", font=("Segoe UI", 9), fg=DIM, bg=BG,
        anchor="w", justify="left", wraplength=px(560),
    )
    info_lbl.pack(fill="x", padx=px(18), pady=(0, px(6)))

    def _set_info(msg: str, color: str = DIM) -> None:
        with contextlib.suppress(tk.TclError):
            info_lbl.configure(text=msg, fg=color)

    def _store() -> meetings.MeetingStore:
        return meetings.MeetingStore(meetings.meetings_dir(cfg))

    def _detail_sig(meeting_id: str) -> tuple[str, int, int, int, int]:
        if not meeting_id:
            return ("", -1, -1, -1, -1)
        cache: dict[str, str] = state["folder_cache"]
        folder = cache.get(meeting_id)
        if not folder or not os.path.isdir(folder):
            resolved = _store()._folder_for_id(meeting_id)
            if not resolved:
                return (meeting_id, -1, -1, -1, -1)
            cache[meeting_id] = resolved
            folder = resolved
        try:
            tr_st = os.stat(os.path.join(folder, "transcript.jsonl"))
            tr_sig = (int(tr_st.st_mtime_ns), int(tr_st.st_size))
        except OSError:
            tr_sig = (0, 0)
        try:
            nt_st = os.stat(os.path.join(folder, "notes.json"))
            nt_sig = (int(nt_st.st_mtime_ns), int(nt_st.st_size))
        except OSError:
            nt_sig = (0, 0)
        return (meeting_id, tr_sig[0], tr_sig[1], nt_sig[0], nt_sig[1])

    def _post_ui(fn: Any) -> None:
        with contextlib.suppress(tk.TclError, RuntimeError):
            parent.after(0, fn)

    def _render_detail(meeting_id: str) -> None:
        state["detail_sig"] = _detail_sig(meeting_id)
        detail_txt.configure(state="normal")
        detail_txt.delete("1.0", "end")
        if not meeting_id:
            detail_txt.insert("end", tr("meetings.empty_hint"))
            detail_txt.configure(state="disabled")
            return
        rec = _store().load_meeting(meeting_id)
        if rec is None:
            detail_txt.insert("end", tr("meetings.not_found"))
            detail_txt.configure(state="disabled")
            return
        heading = rec.title.strip() or f"Meeting {rec.meeting_id}"
        detail_txt.insert("end", f"{heading}\n")
        notes = meeting_notes.load_notes(rec.folder)
        if notes is not None:
            if notes.summary:
                detail_txt.insert("end", f"\n{notes.summary}\n")
            if notes.chapters:
                detail_txt.insert("end", f"\n{tr('meetings.chapters_head')}:\n")
                for ch in notes.chapters:
                    span = f"{meetings.format_clock(ch.start_s)}-{meetings.format_clock(ch.end_s)}"
                    detail_txt.insert("end", f"  [{span}] {ch.title}\n")
            detail_txt.insert("end", "\n")
        detail_txt.insert("end", f"--- {tr('meetings.transcript_head')} ---\n")
        if not rec.segments:
            detail_txt.insert("end", tr("meetings.no_segments"))
        else:
            for seg in rec.segments:
                detail_txt.insert("end", format_segment_line(seg, tr) + "\n")
        detail_txt.configure(state="disabled")

    def _refresh_list() -> None:
        items = _store().list_meetings()
        state["meeting_ids"] = [r.meeting_id for r in items]
        listbox.delete(0, "end")
        for rec in items:
            listbox.insert("end", format_meeting_row(rec))
        if items:
            cur = state["selected_id"]
            if cur in state["meeting_ids"]:
                idx = state["meeting_ids"].index(cur)
            else:
                idx = 0
                state["selected_id"] = items[0].meeting_id
            listbox.selection_clear(0, "end")
            listbox.selection_set(idx)
            _render_detail(state["selected_id"])
        else:
            state["selected_id"] = ""
            _render_detail("")

    def _on_select(_evt: Any = None) -> None:
        sel = tuple(listbox.curselection())  # type: ignore[no-untyped-call]
        if not sel:
            return
        idx = int(sel[0])
        ids = state["meeting_ids"]
        if 0 <= idx < len(ids):
            state["selected_id"] = ids[idx]
            _render_detail(ids[idx])

    def _toggle_meeting() -> None:
        if state["busy"]:
            return
        getter = getattr(svc, "meeting_status", None)
        st = getter() if callable(getter) else {"active": False}
        if st.get("active"):
            stopper = getattr(svc, "stop_meeting", None)
            if not callable(stopper):
                _set_info(tr("meetings.unavailable"), WARN_FG)
                return
            state["busy"] = True
            _set_info(tr("meetings.stopping"), DIM)
            toggle_btn.configure(state="disabled")

            def _stop_worker() -> None:
                res: dict[str, Any] = {}
                err_exc = ""
                try:
                    out = stopper()
                    if isinstance(out, dict):
                        res = out
                except Exception as exc:  # noqa: BLE001
                    err_exc = str(exc)

                def _done() -> None:
                    state["busy"] = False
                    if not state["alive"]:
                        return
                    toggle_btn.configure(state="normal")
                    err = err_exc or str(res.get("error") or "")
                    if err:
                        _set_info(err, WARN_FG)
                    else:
                        mid = str(res.get("meeting_id") or "")
                        if mid:
                            state["selected_id"] = mid
                        _set_info(tr("meetings.stopped_ok"), OK_FG)
                    _refresh_list()
                    _refresh_live()

                _post_ui(_done)

            threading.Thread(target=_stop_worker, daemon=True).start()
            return

        starter = getattr(svc, "start_meeting", None)
        if not callable(starter):
            _set_info(tr("meetings.unavailable"), WARN_FG)
            return
        _apply_meeting_cfg()
        title = v_title.get().strip()
        state["busy"] = True
        toggle_btn.configure(state="disabled")

        def _start_worker() -> None:
            res: dict[str, Any] = {"ok": False}
            err_exc = ""
            try:
                out = starter(title=title)
                if isinstance(out, dict):
                    res = out
            except Exception as exc:  # noqa: BLE001
                err_exc = str(exc)

            def _done() -> None:
                state["busy"] = False
                if not state["alive"]:
                    return
                toggle_btn.configure(state="normal")
                if err_exc or not res.get("ok"):
                    _set_info(
                        err_exc or str(res.get("error") or tr("meetings.start_failed")),
                        ERR_FG,
                    )
                    return
                warn = str(res.get("them_error") or "")
                if warn:
                    _set_info(tr("meetings.mic_only_warn", error=warn), WARN_FG)
                else:
                    _set_info(tr("meetings.started_ok"), OK_FG)
                state["selected_id"] = str(res.get("meeting_id") or "")
                _refresh_list()
                _refresh_live()

            _post_ui(_done)

        threading.Thread(target=_start_worker, daemon=True).start()

    toggle_btn = tk.Button(
        controls, text=tr("meetings.start_btn"), command=_toggle_meeting,
        bg=ACCENT, fg="white", relief="flat", activebackground="#1B6EC2",
        activeforeground="white", font=("Segoe UI", 9, "bold"),
        padx=px(12), pady=px(3), cursor="hand2",
    )
    toggle_btn.pack(side="left", padx=(0, px(6)))

    tk.Button(
        controls, text=tr("meetings.refresh_btn"), command=_refresh_list,
        bg=BUTTON_BG, fg=FG, relief="flat", activebackground=BUTTON_ACTIVE,
        padx=px(10), pady=px(3), cursor="hand2",
    ).pack(side="left")

    # -- Split list + detail pane --------------------------------------------
    split = tk.Frame(body, bg=BG)
    split.pack(fill="both", expand=True, padx=px(18), pady=(0, px(6)))

    left = tk.Frame(split, bg=BG, width=px(210))
    left.pack(side="left", fill="y", padx=(0, px(8)))
    left.pack_propagate(False)
    listbox = tk.Listbox(
        left, bg=FIELD_BG, fg=FG, relief="flat", highlightthickness=0,
        selectbackground=ACCENT, exportselection=False, font=("Segoe UI", 9),
    )
    listbox.pack(fill="both", expand=True)
    listbox.bind("<<ListboxSelect>>", _on_select)

    right = tk.Frame(split, bg=BG)
    right.pack(side="left", fill="both", expand=True)
    detail_txt = tk.Text(
        right, bg=FIELD_BG, fg=FG, relief="flat", wrap="word",
        font=("Consolas", 9), padx=px(8), pady=px(6), state="disabled",
        height=12,
    )
    detail_scroll = ttk.Scrollbar(
        right, orient="vertical", command=detail_txt.yview,
        style="Vibe.Vertical.TScrollbar",
    )
    detail_txt.configure(yscrollcommand=detail_scroll.set)
    detail_scroll.pack(side="right", fill="y")
    detail_txt.pack(side="left", fill="both", expand=True)

    # -- Action buttons row --------------------------------------------------
    actions = tk.Frame(body, bg=BG)
    actions.pack(fill="x", padx=px(18), pady=(0, px(8)))

    def _export(fmt: str) -> None:
        mid = state["selected_id"]
        if not mid:
            return
        rec = _store().load_meeting(mid)
        if rec is None:
            return
        ext = f".{fmt}"
        path = filedialog.asksaveasfilename(
            parent=parent.winfo_toplevel(),
            defaultextension=ext,
            initialfile=f"meeting_{mid}{ext}",
            filetypes=[(fmt.upper(), f"*{ext}"), ("All files", "*.*")],
        )
        if not path:
            return
        if fmt == "md":
            content = meetings.export_markdown(rec)
        elif fmt == "srt":
            content = meetings.export_srt(rec)
        else:
            content = meetings.export_vtt(rec)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
            _set_info(tr("meetings.exported_ok", path=os.path.basename(path)), OK_FG)
        except OSError as exc:
            messagebox.showerror(tr("tabs.meetings"), str(exc), parent=parent.winfo_toplevel())

    def _open_folder() -> None:
        mid = state["selected_id"]
        target = meetings.meetings_dir(cfg)
        if mid:
            rec = _store().load_meeting(mid)
            if rec is not None and os.path.isdir(rec.folder):
                target = rec.folder
        os.makedirs(target, exist_ok=True)
        opener = getattr(os, "startfile", None)
        if callable(opener):
            with contextlib.suppress(OSError):
                opener(target)

    def _make_notes() -> None:
        mid = state["selected_id"]
        if not mid:
            return
        rec = _store().load_meeting(mid)
        if rec is None:
            return
        _apply_meeting_cfg()
        writer = v_writer.get().strip().lower()
        if writer == "off":
            _set_info(tr("meetings.notes_off"), DIM)
            return
        _set_info(tr("meetings.notes_working"), DIM)

        def _worker() -> None:
            err_msg = ""
            notes = None
            try:
                local = meeting_notes.build_local_notes(rec)
                notes = (
                    meeting_notes.summarize_with_opencode(rec, cfg, local_fallback=local)
                    if writer == "opencode"
                    else local
                )
                meeting_notes.save_notes(rec.folder, notes)
            except Exception as exc:  # noqa: BLE001 - the working line must always resolve
                err_msg = str(exc) or exc.__class__.__name__

            def _done() -> None:
                if not state["alive"]:
                    return
                if err_msg or notes is None:
                    _set_info(err_msg or tr("meetings.unavailable"), ERR_FG)
                    return
                _render_detail(mid)
                _set_info(tr("meetings.notes_done", writer=notes.writer), OK_FG)

            _post_ui(_done)

        threading.Thread(target=_worker, daemon=True).start()

    actions_row1 = tk.Frame(actions, bg=BG)
    actions_row1.pack(fill="x", pady=(0, px(4)))
    actions_row2 = tk.Frame(actions, bg=BG)
    actions_row2.pack(fill="x")
    for label_key, cmd in (
        ("meetings.export_md", lambda: _export("md")),
        ("meetings.export_srt", lambda: _export("srt")),
        ("meetings.export_vtt", lambda: _export("vtt")),
    ):
        tk.Button(
            actions_row1, text=tr(label_key), command=cmd,
            bg=BUTTON_BG, fg=FG, relief="flat", activebackground=BUTTON_ACTIVE,
            padx=px(9), pady=px(3), cursor="hand2",
        ).pack(side="left", padx=(0, px(6)))
    for label_key, cmd in (
        ("meetings.notes_btn", _make_notes),
        ("meetings.open_folder", _open_folder),
    ):
        tk.Button(
            actions_row2, text=tr(label_key), command=cmd,
            bg=BUTTON_BG, fg=FG, relief="flat", activebackground=BUTTON_ACTIVE,
            padx=px(9), pady=px(3), cursor="hand2",
        ).pack(side="left", padx=(0, px(6)))

    # -- Bottom compact settings strip ---------------------------------------
    strip = tk.Frame(body, bg=FIELD_BG)
    strip.pack(fill="x", padx=px(18), pady=(0, px(12)))
    tk.Frame(strip, bg=LINE, height=px(1)).pack(fill="x")
    row = tk.Frame(strip, bg=FIELD_BG)
    row.pack(fill="x", padx=px(10), pady=(px(8), px(4)))

    tk.Label(row, text=tr("meetings.retention"), font=("Segoe UI", 9), fg=DIM, bg=FIELD_BG).pack(side="left")
    ret_box = ttk.Combobox(
        row, textvariable=v_retention, values=RETENTION_CHOICES, state="readonly", width=8,
    )
    ret_box.pack(side="left", padx=(px(6), px(14)))
    ret_box.bind("<<ComboboxSelected>>", lambda _e: _apply_meeting_cfg())

    tk.Label(row, text=tr("meetings.writer"), font=("Segoe UI", 9), fg=DIM, bg=FIELD_BG).pack(side="left")
    writer_box = ttk.Combobox(
        row, textvariable=v_writer, values=WRITER_CHOICES, state="readonly", width=10,
    )
    writer_box.pack(side="left", padx=(px(6), px(14)))
    writer_box.bind("<<ComboboxSelected>>", lambda _e: _apply_meeting_cfg())

    row2 = tk.Frame(strip, bg=FIELD_BG)
    row2.pack(fill="x", padx=px(10), pady=(0, px(8)))

    tk.Checkbutton(
        row2, text=tr("meetings.save_audio"), variable=v_save_audio,
        command=_apply_meeting_cfg, bg=FIELD_BG, fg=FG,
        selectcolor=BG, activebackground=FIELD_BG, activeforeground=FG,
        highlightthickness=0, bd=0,
    ).pack(side="left", padx=(0, px(10)))

    def _disable_meetings() -> None:
        getter = getattr(svc, "meeting_status", None)
        st = getter() if callable(getter) else {"active": False}
        stopper = getattr(svc, "stop_meeting", None)
        if st.get("active") and callable(stopper):
            if state["busy"]:
                return
            state["busy"] = True
            _set_info(tr("meetings.stopping"), DIM)
            toggle_btn.configure(state="disabled")

            def _stop_and_disable() -> None:
                with contextlib.suppress(Exception):
                    stopper()

                def _done() -> None:
                    state["busy"] = False
                    if not state["alive"]:
                        return
                    toggle_btn.configure(state="normal")
                    v_enabled.set(False)
                    _apply_meeting_cfg()
                    _sync_mode()

                _post_ui(_done)

            threading.Thread(target=_stop_and_disable, daemon=True).start()
            return
        v_enabled.set(False)
        _apply_meeting_cfg()
        _sync_mode()

    tk.Button(
        row2, text=tr("meetings.disable_btn"), command=_disable_meetings,
        bg=BUTTON_BG, fg=DIM, relief="flat", activebackground=BUTTON_ACTIVE,
        padx=px(8), pady=px(2), cursor="hand2",
    ).pack(side="right")

    def _refresh_live() -> None:
        if not state["alive"]:
            return
        getter = getattr(svc, "meeting_status", None)
        st = getter() if callable(getter) else {"active": False}
        active = bool(st.get("active"))
        paused = bool(st.get("paused"))
        if active:
            if paused:
                status_pill.configure(text=tr("mhud.pause_btn"), fg=WARN_FG)
            else:
                status_pill.configure(text=tr("meetings.status_recording"), fg=OK_FG)
            toggle_btn.configure(text=tr("meetings.stop_btn"), bg="#B83B3B")
            mid = str(st.get("meeting_id") or "")
            if mid and state["selected_id"] == mid and _detail_sig(mid) != state["detail_sig"]:
                _render_detail(mid)
            if not state["polling"]:
                state["polling"] = True
                state["after_id"] = parent.after(900, _poll)
        else:
            status_pill.configure(
                text=tr("meetings.status_idle") if v_enabled.get() else tr("meetings.status_off"),
                fg=DIM,
            )
            toggle_btn.configure(text=tr("meetings.start_btn"), bg=ACCENT)
            state["polling"] = False

    def _poll() -> None:
        state["polling"] = False
        if not state["alive"]:
            return
        with contextlib.suppress(tk.TclError):
            if parent.winfo_exists():
                _refresh_live()

    def _on_destroy(_evt: Any = None) -> None:
        state["alive"] = False
        aid = state.get("after_id")
        if aid is not None:
            with contextlib.suppress(tk.TclError):
                parent.after_cancel(aid)

    def _refresh_all() -> None:
        enabled = bool(cfg.get("meetings_enabled", False))
        if enabled != bool(v_enabled.get()):
            v_enabled.set(enabled)
            _sync_mode()
            return
        if not enabled:
            _sync_mode()
            return
        _refresh_list()
        _refresh_live()

    parent.bind("<Destroy>", _on_destroy, add="+")
    _sync_mode()
    return {
        "refresh": _refresh_all,
        "v_enabled": v_enabled,
        "v_retention": v_retention,
        "v_writer": v_writer,
        "v_save_audio": v_save_audio,
    }
