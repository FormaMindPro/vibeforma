"""Voice commands reference tab: local rules, OpenCode presets and custom actions.

The settings window owns the nav rail and scroll pane; this module owns the
tab's pure data builder and layout. All Russian phrases live in
``app/locales/ru.json`` so this source stays strictly ASCII.
"""
from __future__ import annotations

import contextlib
import tkinter as tk
import webbrowser
from tkinter import ttk
from typing import Any

import help_links
import hook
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
ACCENT = ui_theme.ACCENT
OK_FG = ui_theme.OK_FG
WARN_FG = ui_theme.WARN_FG
ERR_FG = ui_theme.BAD_FG

_ACTION_ERROR_DEFAULTS: dict[str, tuple[str, str]] = {
    "empty_trigger": ("commands.actions_err_empty_trigger", "Enter a trigger phrase."),
    "invalid_kind": ("commands.actions_err_invalid_kind", "Select command, model or agent."),
    "missing_value": (
        "commands.actions_err_missing_value",
        "Enter a command or model for this action.",
    ),
    "duplicate": (
        "commands.actions_err_duplicate",
        "An action with this trigger already exists.",
    ),
}

DOCS_URL_EN = help_links.help_url("commands", "en")
DOCS_URL_RU = help_links.help_url("commands", "ru")

FILTER_KEYS = ("all", "local", "opencode", "actions")

_PRESET_KEYS = (
    ("commands.preset_1", "commands.preset_1_desc"),
    ("commands.preset_2", "commands.preset_2_desc"),
    ("commands.preset_3", "commands.preset_3_desc"),
    ("commands.preset_4", "commands.preset_4_desc"),
    ("commands.preset_5", "commands.preset_5_desc"),
    ("commands.preset_6", "commands.preset_6_desc"),
)
_LOCAL_BACKTRACK_KEYS = (
    "commands.local_bt_1",
    "commands.local_bt_2",
    "commands.local_bt_3",
    "commands.local_bt_4",
    "commands.local_bt_5",
)
_LOCAL_LIST_KEYS = (
    "commands.local_list_1",
    "commands.local_list_2",
    "commands.local_list_3",
    "commands.local_list_4",
)
_OC_BASE_KEYS = (
    "commands.oc_base_1",
    "commands.oc_base_2",
    "commands.oc_base_3",
    "commands.oc_base_4",
)
_OC_PROMPT_KEYS = (
    "commands.oc_prompt_1",
    "commands.oc_prompt_2",
    "commands.oc_prompt_3",
    "commands.oc_prompt_4",
    "commands.oc_prompt_5",
    "commands.oc_prompt_6",
    "commands.oc_prompt_7",
)


def docs_url(lang: str | None) -> str:
    """Documentation anchor URL matching the active UI language."""
    return help_links.help_url("commands", str(lang or "en"))


def _normalize_scope(scope: str | None) -> str:
    raw = str(scope or "all").strip().lower()
    return raw if raw in FILTER_KEYS else "all"


def _effective_lang(cfg: dict[str, Any] | None) -> str:
    return i18n.resolve(cfg or {})


def _t(tr: Any, key: str, default: str, **kw: Any) -> str:
    """Translate ``key`` via ``tr``, falling back to ASCII ``default`` if absent."""
    val = str(tr(key, **kw))
    if not val or val == key:
        return default.format(**kw) if kw else default
    return val


def upsert_action(
    actions: Any,
    trigger: str | None,
    kind: str | None,
    value: str | None,
    *,
    edit_index: int | None = None,
) -> tuple[list[dict[str, str]], str | None]:
    """Validate and insert or replace a voice action using ``hook`` rules.

    Pure helper with no Tk dependency. Returns ``(new_list, error_code)``
    where ``error_code`` is ``None`` on success or one of ``empty_trigger``,
    ``invalid_kind``, ``missing_value``, ``duplicate``.
    """
    current = hook.normalize_actions(actions)
    clean_trigger = " ".join(str(trigger or "").split())
    trigger_key = hook._phrase_key(clean_trigger)
    if not trigger_key:
        return (list(current), "empty_trigger")

    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in hook.ACTION_KINDS:
        return (list(current), "invalid_kind")

    clean_value = str(value or "").strip()
    if clean_kind in ("model", "agent") and not clean_value:
        return (list(current), "missing_value")

    target_idx = (
        edit_index
        if isinstance(edit_index, int)
        and not isinstance(edit_index, bool)
        and 0 <= edit_index < len(current)
        else None
    )
    for idx, existing in enumerate(current):
        if target_idx is not None and idx == target_idx:
            continue
        if hook._phrase_key(existing.get("trigger")) == trigger_key:
            return (list(current), "duplicate")

    entry: dict[str, str] = {"trigger": clean_trigger, "kind": clean_kind}
    if clean_kind == "model":
        entry["model"] = clean_value
    elif clean_value:
        entry["command"] = clean_value

    candidate = list(current)
    if target_idx is not None:
        candidate[target_idx] = entry
    else:
        candidate.append(entry)
    return (hook.normalize_actions(candidate), None)


def delete_action(actions: Any, index: Any) -> list[dict[str, str]]:
    """Remove the normalized action at ``index`` if in range.

    Pure helper with no Tk dependency. Never mutates ``actions``.
    """
    current = hook.normalize_actions(actions)
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(current):
        del current[index]
    return current


def _action_target(action: dict[str, str], tr: Any) -> str:
    kind = str(action.get("kind") or "command").strip().lower()
    if kind == "model":
        return str(action.get("model") or "").strip()
    cmd = str(action.get("command") or "").strip()
    if cmd:
        return cmd
    return str(tr("commands.actions_hook_default"))


def command_rows(
    cfg: dict[str, Any] | None,
    tr: Any,
    scope: str = "all",
) -> list[dict[str, str]]:
    """Build structured reference rows for the requested filter scope.

    Pure helper with no Tk dependency. Returned dicts share ``scope``,
    ``group``, ``phrase``, ``detail``, ``status`` and ``copy_text`` keys.
    Action rows additionally expose ``trigger``, ``kind`` and ``target``.
    """
    data = cfg or {}
    wanted = _normalize_scope(scope)
    text_rules_on = bool(data.get("text_rules", False))
    oc_enabled = bool(data.get("opencode_enabled", False))
    oc_rewrite_on = oc_enabled and bool(data.get("opencode_voice_rewrite", True))
    oc_mode = str(data.get("opencode_mode") or "cleanup").strip().lower()
    if oc_mode not in ("cleanup", "agent_prompt"):
        oc_mode = "cleanup"

    rows: list[dict[str, str]] = []

    if wanted in ("all", "opencode"):
        for mode_id, title_key, desc_key in (
            ("cleanup", "commands.mode_cleanup_title", "commands.mode_cleanup_desc"),
            ("agent_prompt", "commands.mode_agent_title", "commands.mode_agent_desc"),
        ):
            active = oc_enabled and oc_mode == mode_id
            rows.append({
                "scope": "opencode",
                "group": "mode",
                "phrase": str(tr(title_key)),
                "detail": str(tr(desc_key)),
                "status": "active" if active else ("on" if oc_enabled else "off"),
                "copy_text": "",
            })

        for phrase_key, desc_key in _PRESET_KEYS:
            phrase = str(tr(phrase_key))
            rows.append({
                "scope": "opencode",
                "group": "preset",
                "phrase": phrase,
                "detail": str(tr(desc_key)),
                "status": "on" if oc_rewrite_on else "off",
                "copy_text": phrase,
            })

        base_desc = str(tr("commands.oc_base_desc"))
        for key in _OC_BASE_KEYS:
            phrase = str(tr(key))
            rows.append({
                "scope": "opencode",
                "group": "trigger",
                "phrase": phrase,
                "detail": base_desc,
                "status": "on" if oc_rewrite_on else "off",
                "copy_text": phrase,
            })

        prompt_desc = str(tr("commands.oc_prompt_desc"))
        for key in _OC_PROMPT_KEYS:
            phrase = str(tr(key))
            rows.append({
                "scope": "opencode",
                "group": "prompt_trigger",
                "phrase": phrase,
                "detail": prompt_desc,
                "status": "on" if oc_rewrite_on else "off",
                "copy_text": phrase,
            })

    if wanted in ("all", "local"):
        bt_desc = str(tr("commands.local_bt_desc"))
        for key in _LOCAL_BACKTRACK_KEYS:
            phrase = str(tr(key))
            rows.append({
                "scope": "local",
                "group": "backtrack",
                "phrase": phrase,
                "detail": bt_desc,
                "status": "on" if text_rules_on else "off",
                "copy_text": "",
            })

        list_desc = str(tr("commands.local_list_desc"))
        for key in _LOCAL_LIST_KEYS:
            phrase = str(tr(key))
            rows.append({
                "scope": "local",
                "group": "list",
                "phrase": phrase,
                "detail": list_desc,
                "status": "on" if text_rules_on else "off",
                "copy_text": "",
            })

    if wanted in ("all", "actions"):
        for action in hook.normalize_actions(data.get("actions")):
            trigger = str(action.get("trigger") or "").strip()
            kind = str(action.get("kind") or "command").strip().lower()
            target = _action_target(action, tr)
            rows.append({
                "scope": "actions",
                "group": "custom",
                "phrase": trigger,
                "detail": f"{kind}: {target}" if target else kind,
                "status": "on",
                "copy_text": trigger,
                "trigger": trigger,
                "kind": kind,
                "target": target,
            })

    return rows


def _status_badge(parent: tk.Widget, text: str, fg: str, px: Any) -> tk.Label:
    return tk.Label(
        parent,
        text=text,
        font=("Segoe UI", 8, "bold"),
        fg=fg,
        bg=FIELD_BG,
        padx=px(7),
        pady=px(2),
    )


def _badge_style(status: str, tr: Any) -> tuple[str, str]:
    if status == "active":
        return str(tr("commands.status_active")), OK_FG
    if status == "on":
        return str(tr("commands.status_on")), OK_FG
    return str(tr("commands.status_off")), WARN_FG


def build_commands_tab(
    parent: Any,
    tr: Any,
    px: Any,
    cfg: dict[str, Any] | None,
    open_url: Any = None,
    copy_text: Any = None,
    on_actions_change: Any = None,
) -> dict[str, Any]:
    """Build the Voice commands reference page inside ``parent``.

    Returns a dict with ``refresh``, ``set_filter``, ``copy``, ``open_help``
    and ``state`` handles so the settings window and tests can drive it.
    """
    state: dict[str, Any] = {
        "scope": "all",
        "rows": [],
    }
    opener = open_url if callable(open_url) else webbrowser.open
    action_editor: dict[str, Any] = {
        "trigger_var": tk.StringVar(master=parent, value=""),
        "kind_var": tk.StringVar(master=parent, value=hook.ACTION_KINDS[0]),
        "value_var": tk.StringVar(master=parent, value=""),
        "selected_index": None,
        "status_text": "",
        "status_fg": OK_FG,
        "status_label": None,
        "suppress_select": False,
    }

    with contextlib.suppress(tk.TclError):
        parent.columnconfigure(0, weight=1)

    holder = tk.Frame(parent, bg=BG)
    holder.grid(row=0, column=0, sticky="nsew")

    # -- Header --------------------------------------------------------------
    header = tk.Frame(holder, bg=BG)
    header.pack(fill="x", padx=px(18), pady=(px(18), px(2)))
    tk.Label(
        header,
        text=tr("tabs.commands"),
        font=("Segoe UI", 15, "bold"),
        fg=FG,
        bg=BG,
        anchor="w",
    ).pack(side="left")

    def _open_help() -> str:
        url = docs_url(_effective_lang(cfg))
        with contextlib.suppress(Exception):
            opener(url)
        return url

    help_links.make_help_button(
        header,
        "commands",
        lambda: _effective_lang(cfg),
        px,
        bg=BG,
        fg=DIM,
        open_url=opener,
    ).pack(side="right", padx=(px(8), 0))

    tk.Button(
        header,
        text=tr("commands.help_btn"),
        command=_open_help,
        bg=BUTTON_BG,
        fg=FG,
        relief="flat",
        activebackground=BUTTON_ACTIVE,
        activeforeground=FG,
        font=("Segoe UI", 9),
        padx=px(10),
        pady=px(3),
        cursor="hand2",
    ).pack(side="right")

    tk.Label(
        holder,
        text=tr("settings.sub_commands"),
        font=("Segoe UI", 9),
        fg=DIM,
        bg=BG,
        anchor="w",
        justify="left",
        wraplength=px(520),
    ).pack(fill="x", padx=px(18), pady=(0, px(10)))

    # -- Filter bar ----------------------------------------------------------
    bar = tk.Frame(holder, bg=BG)
    bar.pack(fill="x", padx=px(18), pady=(0, px(6)))

    filter_buttons: dict[str, tk.Button] = {}
    filter_labels = (
        ("all", "commands.filter_all"),
        ("local", "commands.filter_local"),
        ("opencode", "commands.filter_opencode"),
        ("actions", "commands.filter_actions"),
    )

    def _paint_filters() -> None:
        current = state["scope"]
        for key, btn in filter_buttons.items():
            active = key == current
            btn.configure(
                bg=ACCENT if active else BUTTON_BG,
                fg="#FFFFFF" if active else FG,
                activebackground="#1B6EC2" if active else BUTTON_ACTIVE,
                activeforeground="#FFFFFF" if active else FG,
            )

    def set_filter(scope: str) -> None:
        state["scope"] = _normalize_scope(scope)
        _paint_filters()
        refresh()

    for key, label_key in filter_labels:
        btn = tk.Button(
            bar,
            text=tr(label_key),
            command=lambda k=key: set_filter(k),
            bg=BUTTON_BG,
            fg=FG,
            relief="flat",
            font=("Segoe UI", 9),
            padx=px(10),
            pady=px(4),
            cursor="hand2",
        )
        btn.pack(side="left", padx=(0, px(6)))
        filter_buttons[key] = btn

    feedback = tk.Label(
        holder,
        text="",
        font=("Segoe UI", 8),
        fg=OK_FG,
        bg=BG,
        anchor="w",
        justify="left",
    )
    feedback.pack(fill="x", padx=px(18), pady=(0, px(4)))

    def _copy(text: str) -> bool:
        value = str(text or "")
        if not value:
            return False
        if callable(copy_text):
            copy_text(value)
        else:
            with contextlib.suppress(tk.TclError):
                parent.clipboard_clear()
                parent.clipboard_append(value)
                parent.update_idletasks()
        with contextlib.suppress(tk.TclError):
            feedback.configure(text=tr("commands.copied", text=value))
        return True

    # -- Dynamic body --------------------------------------------------------
    body = tk.Frame(holder, bg=BG)
    body.pack(fill="both", expand=True, padx=px(18), pady=(0, px(14)))

    def _clear_body() -> None:
        for child in body.winfo_children():
            child.destroy()

    def _section_head(title_key: str, sub_key: str, badge_status: str | None = None) -> None:
        tk.Frame(body, bg=LINE, height=px(1)).pack(fill="x", pady=(px(10), px(8)))
        top = tk.Frame(body, bg=BG)
        top.pack(fill="x")
        tk.Label(
            top,
            text=tr(title_key),
            font=("Segoe UI", 10, "bold"),
            fg=FG,
            bg=BG,
            anchor="w",
        ).pack(side="left")
        if badge_status is not None:
            label, color = _badge_style(badge_status, tr)
            _status_badge(top, label, color, px).pack(side="right")
        tk.Label(
            body,
            text=tr(sub_key),
            font=("Segoe UI", 8),
            fg=DIM,
            bg=BG,
            anchor="w",
            justify="left",
            wraplength=px(520),
        ).pack(fill="x", pady=(px(2), px(6)))

    def _sub_heading(label_key: str) -> None:
        tk.Label(
            body,
            text=tr(label_key),
            font=("Segoe UI", 9, "bold"),
            fg=DIM,
            bg=BG,
            anchor="w",
        ).pack(fill="x", pady=(px(6), px(3)))

    def _render_modes(mode_rows: list[dict[str, str]]) -> None:
        if not mode_rows:
            return
        _section_head("commands.modes_title", "commands.modes_sub")
        grid = tk.Frame(body, bg=BG)
        grid.pack(fill="x", pady=(0, px(4)))
        for idx, row in enumerate(mode_rows):
            card = tk.Frame(
                grid,
                bg=FIELD_BG,
                highlightthickness=1,
                highlightbackground=ACCENT if row["status"] == "active" else LINE,
            )
            card.pack(
                side="left",
                fill="both",
                expand=True,
                padx=(0, px(8)) if idx == 0 else 0,
            )
            top = tk.Frame(card, bg=FIELD_BG)
            top.pack(fill="x", padx=px(10), pady=(px(8), px(2)))
            tk.Label(
                top,
                text=row["phrase"],
                font=("Consolas", 10, "bold"),
                fg=FG,
                bg=FIELD_BG,
                anchor="w",
            ).pack(side="left")
            label, color = _badge_style(row["status"], tr)
            tk.Label(
                top,
                text=label,
                font=("Segoe UI", 8, "bold"),
                fg=color,
                bg=FIELD_BG,
            ).pack(side="right")
            tk.Label(
                card,
                text=row["detail"],
                font=("Segoe UI", 8),
                fg=DIM,
                bg=FIELD_BG,
                anchor="w",
                justify="left",
                wraplength=px(230),
            ).pack(fill="x", padx=px(10), pady=(0, px(8)))

    def _render_presets(preset_rows: list[dict[str, str]]) -> None:
        if not preset_rows:
            return
        data = cfg or {}
        oc_on = bool(data.get("opencode_enabled", False)) and bool(
            data.get("opencode_voice_rewrite", True)
        )
        _section_head(
            "commands.presets_title",
            "commands.presets_sub",
            badge_status="on" if oc_on else "off",
        )
        for group_rows in (preset_rows,):
            for idx, row in enumerate(group_rows):
                bg = ROW_BG if idx % 2 == 0 else BG
                item = tk.Frame(body, bg=bg)
                item.pack(fill="x", pady=px(1))
                left = tk.Frame(item, bg=bg)
                left.pack(side="left", fill="x", expand=True, padx=px(8), pady=px(5))
                tk.Label(
                    left,
                    text=row["phrase"],
                    font=("Consolas", 9),
                    fg=FG,
                    bg=bg,
                    anchor="w",
                    justify="left",
                    wraplength=px(400),
                ).pack(fill="x")
                tk.Label(
                    left,
                    text=row["detail"],
                    font=("Segoe UI", 8),
                    fg=DIM,
                    bg=bg,
                    anchor="w",
                    justify="left",
                    wraplength=px(400),
                ).pack(fill="x")
                tk.Button(
                    item,
                    text=tr("commands.copy_btn"),
                    command=lambda val=row["copy_text"]: _copy(val),
                    bg=BUTTON_BG,
                    fg=FG,
                    relief="flat",
                    activebackground=BUTTON_ACTIVE,
                    activeforeground=FG,
                    font=("Segoe UI", 8),
                    padx=px(8),
                    pady=px(2),
                    cursor="hand2",
                ).pack(side="right", padx=px(8))

    def _render_chips(label_key: str, items: list[dict[str, str]]) -> None:
        if not items:
            return
        _sub_heading(label_key)
        for idx, row in enumerate(items):
            bg = ROW_BG if idx % 2 == 0 else BG
            line = tk.Frame(body, bg=bg)
            line.pack(fill="x", pady=px(1))
            tk.Label(
                line,
                text=row["phrase"],
                font=("Consolas", 9),
                fg=FG,
                bg=bg,
                anchor="w",
                padx=px(8),
                pady=px(4),
            ).pack(side="left", fill="x", expand=True)

    def _render_local(bt_rows: list[dict[str, str]], list_rows: list[dict[str, str]]) -> None:
        if not bt_rows and not list_rows:
            return
        local_on = bool((cfg or {}).get("text_rules", False))
        _section_head(
            "commands.local_title",
            "commands.local_sub",
            badge_status="on" if local_on else "off",
        )
        if bt_rows:
            _render_chips("commands.local_backtrack_group", bt_rows)
            tk.Label(
                body,
                text=tr("commands.local_bt_desc"),
                font=("Segoe UI", 8),
                fg=DIM,
                bg=BG,
                anchor="w",
                justify="left",
                wraplength=px(520),
            ).pack(fill="x", pady=(px(2), px(4)))
        if list_rows:
            _render_chips("commands.local_lists_group", list_rows)
            tk.Label(
                body,
                text=tr("commands.local_list_desc"),
                font=("Segoe UI", 8),
                fg=DIM,
                bg=BG,
                anchor="w",
                justify="left",
                wraplength=px(520),
            ).pack(fill="x", pady=(px(2), px(4)))

    def _render_opencode_triggers(
        base_rows: list[dict[str, str]],
        prompt_rows: list[dict[str, str]],
    ) -> None:
        if not base_rows and not prompt_rows:
            return
        data = cfg or {}
        oc_on = bool(data.get("opencode_enabled", False)) and bool(
            data.get("opencode_voice_rewrite", True)
        )
        _section_head(
            "commands.oc_title",
            "commands.oc_sub",
            badge_status="on" if oc_on else "off",
        )
        if base_rows:
            _render_chips("commands.oc_base_group", base_rows)
            tk.Label(
                body,
                text=tr("commands.oc_base_desc"),
                font=("Segoe UI", 8),
                fg=DIM,
                bg=BG,
                anchor="w",
                justify="left",
                wraplength=px(520),
            ).pack(fill="x", pady=(px(2), px(4)))
        if prompt_rows:
            _render_chips("commands.oc_prompt_group", prompt_rows)
            tk.Label(
                body,
                text=tr("commands.oc_prompt_desc"),
                font=("Segoe UI", 8),
                fg=DIM,
                bg=BG,
                anchor="w",
                justify="left",
                wraplength=px(520),
            ).pack(fill="x", pady=(px(2), px(4)))

    def _set_action_status(text: str, fg: str) -> None:
        action_editor["status_text"] = text
        action_editor["status_fg"] = fg
        lbl = action_editor["status_label"]
        if lbl is not None:
            with contextlib.suppress(tk.TclError):
                lbl.configure(text=text, fg=fg)

    def _clear_action_inputs() -> None:
        action_editor["selected_index"] = None
        action_editor["trigger_var"].set("")
        action_editor["kind_var"].set(hook.ACTION_KINDS[0])
        action_editor["value_var"].set("")

    def _commit_actions(new_actions: list[dict[str, str]], status_msg: str) -> None:
        if isinstance(cfg, dict):
            cfg["actions"] = new_actions
        if callable(on_actions_change):
            on_actions_change(new_actions)
        _set_action_status(status_msg, OK_FG)
        refresh()

    def _show_action_error(err: str) -> None:
        key, default = _ACTION_ERROR_DEFAULTS.get(
            err, ("commands.actions_err_invalid_kind", "Select command, model or agent.")
        )
        _set_action_status(_t(tr, key, default), ERR_FG)

    def _on_add_action() -> None:
        current = (cfg or {}).get("actions")
        updated, err = upsert_action(
            current,
            action_editor["trigger_var"].get(),
            action_editor["kind_var"].get(),
            action_editor["value_var"].get(),
        )
        if err is not None:
            _show_action_error(err)
            return
        _clear_action_inputs()
        _commit_actions(updated, _t(tr, "commands.actions_saved_add", "Action added."))

    def _on_update_action() -> None:
        idx = action_editor["selected_index"]
        current = hook.normalize_actions((cfg or {}).get("actions"))
        if not isinstance(idx, int) or not (0 <= idx < len(current)):
            _set_action_status(
                _t(tr, "commands.actions_err_no_selection", "Select an action first."),
                ERR_FG,
            )
            return
        updated, err = upsert_action(
            current,
            action_editor["trigger_var"].get(),
            action_editor["kind_var"].get(),
            action_editor["value_var"].get(),
            edit_index=idx,
        )
        if err is not None:
            _show_action_error(err)
            return
        _commit_actions(updated, _t(tr, "commands.actions_saved_update", "Action updated."))

    def _on_delete_action() -> None:
        idx = action_editor["selected_index"]
        current = hook.normalize_actions((cfg or {}).get("actions"))
        if not isinstance(idx, int) or not (0 <= idx < len(current)):
            _set_action_status(
                _t(tr, "commands.actions_err_no_selection", "Select an action first."),
                ERR_FG,
            )
            return
        updated = delete_action(current, idx)
        _clear_action_inputs()
        _commit_actions(updated, _t(tr, "commands.actions_saved_delete", "Action deleted."))

    def _render_actions(action_rows: list[dict[str, str]]) -> None:
        _section_head("commands.actions_title", "commands.actions_sub")
        raw_actions = hook.normalize_actions((cfg or {}).get("actions"))
        selected_idx = action_editor["selected_index"]
        if not isinstance(selected_idx, int) or not (0 <= selected_idx < len(raw_actions)):
            selected_idx = None
            action_editor["selected_index"] = None

        if not action_rows:
            card = tk.Frame(body, bg=FIELD_BG)
            card.pack(fill="x", pady=px(2))
            tk.Label(
                card,
                text=tr("commands.actions_empty"),
                font=("Segoe UI", 9),
                fg=DIM,
                bg=FIELD_BG,
                anchor="w",
                justify="left",
                wraplength=px(500),
            ).pack(fill="x", padx=px(10), pady=px(10))
        else:
            columns = ("trigger", "kind", "target")
            tree = ttk.Treeview(
                body,
                columns=columns,
                show="headings",
                height=min(max(len(action_rows), 2), 8),
                style="Vibe.Treeview",
                selectmode="browse",
            )
            for col, key, width, stretch in (
                ("trigger", "commands.actions_col_trigger", 170, False),
                ("kind", "commands.actions_col_kind", 90, False),
                ("target", "commands.actions_col_target", 240, True),
            ):
                tree.heading(col, text=tr(key), anchor="w")
                tree.column(col, width=px(width), minwidth=px(70), stretch=stretch, anchor="w")
            tree.tag_configure("odd", background=BG, foreground=FG)
            tree.tag_configure("even", background=ROW_BG, foreground=FG)
            for idx, row in enumerate(action_rows):
                tree.insert(
                    "",
                    "end",
                    iid=str(idx),
                    values=(row["trigger"], row["kind"], row["target"]),
                    tags=("odd" if idx % 2 == 0 else "even",),
                )

            def _on_select(_event: Any = None) -> None:
                if action_editor["suppress_select"]:
                    return
                sel = tree.selection()
                if not sel:
                    return
                try:
                    idx = int(sel[0])
                except (TypeError, ValueError):
                    return
                if not (0 <= idx < len(raw_actions)):
                    return
                prev_idx = action_editor["selected_index"]
                item = raw_actions[idx]
                action_editor["selected_index"] = idx
                kind = str(item.get("kind") or "command").strip().lower()
                if kind not in hook.ACTION_KINDS:
                    kind = hook.ACTION_KINDS[0]
                target = (
                    str(item.get("model") or "")
                    if kind == "model"
                    else str(item.get("command") or "")
                )
                action_editor["trigger_var"].set(str(item.get("trigger") or ""))
                action_editor["kind_var"].set(kind)
                action_editor["value_var"].set(target)
                if idx != prev_idx:
                    _set_action_status("", OK_FG)

            tree.bind("<<TreeviewSelect>>", _on_select)
            if selected_idx is not None and selected_idx < len(action_rows):
                action_editor["suppress_select"] = True
                try:
                    with contextlib.suppress(tk.TclError):
                        tree.selection_set(str(selected_idx))
                        tree.focus(str(selected_idx))
                finally:
                    action_editor["suppress_select"] = False
            tree.pack(fill="x", pady=(px(2), px(4)))

        # -- Inline editor bar -----------------------------------------------
        editor = tk.Frame(
            body,
            bg=FIELD_BG,
            highlightthickness=1,
            highlightbackground=LINE,
        )
        editor.pack(fill="x", pady=(px(4), px(2)))

        row_top = tk.Frame(editor, bg=FIELD_BG)
        row_top.pack(fill="x", padx=px(8), pady=(px(8), px(4)))
        row_top.columnconfigure(1, weight=1)

        tk.Label(
            row_top,
            text=_t(tr, "commands.actions_label_trigger", "Trigger"),
            font=("Segoe UI", 8, "bold"),
            fg=DIM,
            bg=FIELD_BG,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(0, px(6)))

        tk.Entry(
            row_top,
            textvariable=action_editor["trigger_var"],
            bg=ROW_BG,
            fg=FG,
            insertbackground=FG,
            relief="flat",
            font=("Segoe UI", 9),
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=ACCENT,
        ).grid(row=0, column=1, sticky="ew", padx=(0, px(10)))

        tk.Label(
            row_top,
            text=_t(tr, "commands.actions_label_kind", "Kind"),
            font=("Segoe UI", 8, "bold"),
            fg=DIM,
            bg=FIELD_BG,
            anchor="w",
        ).grid(row=0, column=2, sticky="w", padx=(0, px(6)))

        kind_menu = tk.OptionMenu(row_top, action_editor["kind_var"], *hook.ACTION_KINDS)
        kind_menu.configure(
            bg=ROW_BG,
            fg=FG,
            activebackground=BUTTON_ACTIVE,
            activeforeground=FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=LINE,
            font=("Segoe UI", 9),
            width=9,
            anchor="w",
        )
        kind_menu["menu"].configure(
            bg=FIELD_BG,
            fg=FG,
            activebackground=ACCENT,
            activeforeground="#FFFFFF",
            font=("Segoe UI", 9),
        )
        kind_menu.grid(row=0, column=3, sticky="e")

        row_mid = tk.Frame(editor, bg=FIELD_BG)
        row_mid.pack(fill="x", padx=px(8), pady=(0, px(6)))
        row_mid.columnconfigure(1, weight=1)

        tk.Label(
            row_mid,
            text=_t(tr, "commands.actions_label_target", "Command / Model"),
            font=("Segoe UI", 8, "bold"),
            fg=DIM,
            bg=FIELD_BG,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(0, px(6)))

        tk.Entry(
            row_mid,
            textvariable=action_editor["value_var"],
            bg=ROW_BG,
            fg=FG,
            insertbackground=FG,
            relief="flat",
            font=("Segoe UI", 9),
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=ACCENT,
        ).grid(row=0, column=1, sticky="ew")

        row_btns = tk.Frame(editor, bg=FIELD_BG)
        row_btns.pack(fill="x", padx=px(8), pady=(0, px(6)))

        for label_key, default_label, cmd, bg_color, active_bg, fg_color in (
            (
                "commands.actions_btn_add",
                "Add",
                _on_add_action,
                ACCENT,
                "#1B6EC2",
                "#FFFFFF",
            ),
            (
                "commands.actions_btn_update",
                "Update",
                _on_update_action,
                BUTTON_BG,
                BUTTON_ACTIVE,
                FG,
            ),
            (
                "commands.actions_btn_delete",
                "Delete",
                _on_delete_action,
                BUTTON_BG,
                BUTTON_ACTIVE,
                FG,
            ),
        ):
            tk.Button(
                row_btns,
                text=_t(tr, label_key, default_label),
                command=cmd,
                bg=bg_color,
                fg=fg_color,
                relief="flat",
                activebackground=active_bg,
                activeforeground=fg_color,
                font=("Segoe UI", 8, "bold"),
                padx=px(10),
                pady=px(3),
                cursor="hand2",
            ).pack(side="left", padx=(0, px(6)))

        status_lbl = tk.Label(
            editor,
            text=action_editor["status_text"],
            font=("Segoe UI", 8),
            fg=action_editor["status_fg"],
            bg=FIELD_BG,
            anchor="w",
            justify="left",
            wraplength=px(500),
        )
        status_lbl.pack(fill="x", padx=px(8), pady=(0, px(6)))
        action_editor["status_label"] = status_lbl

    def refresh() -> None:
        rows = command_rows(cfg, tr, scope=state["scope"])
        state["rows"] = rows
        _clear_body()
        _paint_filters()

        by_group: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            by_group.setdefault(row["group"], []).append(row)

        if state["scope"] in ("all", "opencode"):
            _render_modes(by_group.get("mode", []))
            _render_presets(by_group.get("preset", []))
            _render_opencode_triggers(
                by_group.get("trigger", []),
                by_group.get("prompt_trigger", []),
            )
        if state["scope"] in ("all", "local"):
            _render_local(by_group.get("backtrack", []), by_group.get("list", []))
        if state["scope"] in ("all", "actions"):
            _render_actions(by_group.get("custom", []))

    refresh()
    return {
        "refresh": refresh,
        "set_filter": set_filter,
        "copy": _copy,
        "open_help": _open_help,
        "state": state,
    }
