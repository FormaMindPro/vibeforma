"""Unit and smoke tests for the Voice commands settings tab."""
from __future__ import annotations

import json
import sys
import tkinter as tk
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
LOCALES = APP / "locales"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import commands_ui  # noqa: E402
import i18n  # noqa: E402


def _tr_for(lang: str):
    cfg = {"locale": lang}
    return lambda key, **kw: i18n.t(cfg, key, **kw)


def _load_locale(lang: str) -> dict[str, str]:
    return json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))


def test_docs_url_matches_language():
    assert commands_ui.docs_url("ru") == "https://vibeforma.pro/ru/dictation/#commands"
    assert commands_ui.docs_url("ru-RU") == "https://vibeforma.pro/ru/dictation/#commands"
    assert commands_ui.docs_url("en") == "https://vibeforma.pro/dictation/#commands"
    assert commands_ui.docs_url("") == "https://vibeforma.pro/dictation/#commands"
    assert commands_ui.docs_url(None) == "https://vibeforma.pro/dictation/#commands"


def test_command_rows_filtering():
    cfg = {
        "locale": "en",
        "text_rules": True,
        "opencode_enabled": True,
        "opencode_voice_rewrite": True,
        "opencode_mode": "agent_prompt",
        "actions": [
            {"trigger": "deploy staging", "kind": "command", "command": "deploy.cmd"},
        ],
    }
    tr = _tr_for("en")

    all_rows = commands_ui.command_rows(cfg, tr, scope="all")
    local_rows = commands_ui.command_rows(cfg, tr, scope="local")
    oc_rows = commands_ui.command_rows(cfg, tr, scope="opencode")
    action_rows = commands_ui.command_rows(cfg, tr, scope="actions")
    unknown_rows = commands_ui.command_rows(cfg, tr, scope="bogus")

    assert len(all_rows) == len(local_rows) + len(oc_rows) + len(action_rows)
    assert len(unknown_rows) == len(all_rows)
    assert all(r["scope"] == "local" for r in local_rows)
    assert all(r["scope"] == "opencode" for r in oc_rows)
    assert all(r["scope"] == "actions" for r in action_rows)

    assert len([r for r in local_rows if r["group"] == "backtrack"]) == 5
    assert len([r for r in local_rows if r["group"] == "list"]) == 4
    assert len([r for r in oc_rows if r["group"] == "mode"]) == 2
    assert len([r for r in oc_rows if r["group"] == "preset"]) == 6
    assert len([r for r in oc_rows if r["group"] == "trigger"]) == 4
    assert len([r for r in oc_rows if r["group"] == "prompt_trigger"]) == 6
    assert len(action_rows) == 1


def test_command_rows_status_reflects_live_config():
    tr = _tr_for("en")

    off_cfg = {
        "locale": "en",
        "text_rules": False,
        "opencode_enabled": False,
        "opencode_voice_rewrite": True,
        "opencode_mode": "cleanup",
    }
    assert all(
        r["status"] == "off"
        for r in commands_ui.command_rows(off_cfg, tr, scope="local")
    )
    assert all(
        r["status"] == "off"
        for r in commands_ui.command_rows(off_cfg, tr, scope="opencode")
    )

    on_cfg = {
        "locale": "en",
        "text_rules": True,
        "opencode_enabled": True,
        "opencode_voice_rewrite": False,
        "opencode_mode": "agent_prompt",
    }
    assert all(
        r["status"] == "on"
        for r in commands_ui.command_rows(on_cfg, tr, scope="local")
    )
    oc_rows = commands_ui.command_rows(on_cfg, tr, scope="opencode")
    modes = {r["phrase"]: r["status"] for r in oc_rows if r["group"] == "mode"}
    assert modes["cleanup"] == "on"
    assert modes["agent_prompt"] == "active"
    presets = [r for r in oc_rows if r["group"].startswith("preset_")]
    assert all(r["status"] == "off" for r in presets)


def test_command_rows_actions_formatting():
    cfg = {
        "locale": "en",
        "actions": [
            {"trigger": "run tests", "kind": "command", "command": "pytest -q"},
            {"trigger": "use small", "kind": "model", "model": "small"},
            {"trigger": "send hook", "kind": "command", "command": ""},
        ],
    }
    tr = _tr_for("en")
    rows = commands_ui.command_rows(cfg, tr, scope="actions")
    assert [(r["trigger"], r["kind"], r["target"]) for r in rows] == [
        ("run tests", "command", "pytest -q"),
        ("use small", "model", "small"),
        ("send hook", "command", tr("commands.actions_hook_default")),
    ]


def test_locale_catalogs_cover_all_command_rows():
    en = _load_locale("en")
    ru = _load_locale("ru")
    en_values = set(en.values())
    ru_values = set(ru.values())

    for phrase in (
        "no, more precisely",
        "I mean, no",
        "well, actually",
        "sorry, I meant",
        "or rather",
        "one, ... two, ... three",
        "first, ... second, ... third",
        "firstly ... secondly ... thirdly",
        "item one ... item two ... item three",
        "rewrite this",
        "rephrase this",
        "make this",
        "format this",
        "turn this into a prompt",
        "convert this into a prompt",
        "make this a prompt",
        "in prompt format",
        "format as a prompt",
        "as a prompt",
        "... . Format this as a prompt for an agent",
        "... . Turn this into a prompt",
        "... . In prompt format",
        "... . Rewrite this shorter",
        "... . Format this as a bullet list",
        "... . Rephrase this politely",
    ):
        assert phrase in en_values, phrase
        assert phrase not in ru_values, f"EN phrase leaked into ru.json: {phrase!r}"

    # Verify Cyrillic phrases in ru.json via ASCII unicode escapes.
    ru_required = (
        "\u043d\u0435\u0442, \u0442\u043e\u0447\u043d\u0435\u0435",
        "\u0442\u043e \u0435\u0441\u0442\u044c \u043d\u0435\u0442",
        "\u0432\u043e\u043e\u0431\u0449\u0435-\u0442\u043e",
        "\u043f\u0440\u043e\u0441\u0442\u0438, \u044f \u0438\u043c\u0435\u043b \u0432 \u0432\u0438\u0434\u0443",
        "\u0432\u0435\u0440\u043d\u0435\u0435",
        "\u043e\u0434\u0438\u043d, ... \u0434\u0432\u0430, ... \u0442\u0440\u0438",
        "\u043f\u0435\u0440\u0432\u043e\u0435, ... \u0432\u0442\u043e\u0440\u043e\u0435, ... \u0442\u0440\u0435\u0442\u044c\u0435",
        "\u0432\u043e-\u043f\u0435\u0440\u0432\u044b\u0445 ... \u0432\u043e-\u0432\u0442\u043e\u0440\u044b\u0445 ... \u0432-\u0442\u0440\u0435\u0442\u044c\u0438\u0445",
        "\u043f\u0443\u043d\u043a\u0442 \u043e\u0434\u0438\u043d ... \u043f\u0443\u043d\u043a\u0442 \u0434\u0432\u0430 ... \u043f\u0443\u043d\u043a\u0442 \u0442\u0440\u0438",
        "\u043f\u0435\u0440\u0435\u043f\u0438\u0448\u0438 \u044d\u0442\u043e",
        "\u043f\u0435\u0440\u0435\u0444\u043e\u0440\u043c\u0443\u043b\u0438\u0440\u0443\u0439 \u044d\u0442\u043e",
        "\u0441\u0434\u0435\u043b\u0430\u0439 \u044d\u0442\u043e",
        "\u043e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e",
        "\u0441\u0434\u0435\u043b\u0430\u0439 \u0438\u0437 \u044d\u0442\u043e\u0433\u043e \u043f\u0440\u043e\u043c\u043f\u0442",
        "\u043f\u0440\u0435\u0432\u0440\u0430\u0442\u0438 \u0432 \u043f\u0440\u043e\u043c\u043f\u0442",
        "\u043f\u0440\u0435\u0432\u0440\u0430\u0442\u0438 \u044d\u0442\u043e \u0432 \u043f\u0440\u043e\u043c\u043f\u0442",
        "\u0432 \u0444\u043e\u0440\u043c\u0430\u0442\u0435 \u043f\u0440\u043e\u043c\u043f\u0442\u0430",
        "\u0432 \u0432\u0438\u0434\u0435 \u043f\u0440\u043e\u043c\u043f\u0442\u0430",
        "\u043a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442",
        "... . \u041e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e \u043a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442 \u0434\u043b\u044f \u0430\u0433\u0435\u043d\u0442\u0430",
        "... . \u0421\u0434\u0435\u043b\u0430\u0439 \u0438\u0437 \u044d\u0442\u043e\u0433\u043e \u043f\u0440\u043e\u043c\u043f\u0442",
        "... . \u0412 \u0444\u043e\u0440\u043c\u0430\u0442\u0435 \u043f\u0440\u043e\u043c\u043f\u0442\u0430",
        "... . \u041f\u0435\u0440\u0435\u043f\u0438\u0448\u0438 \u044d\u0442\u043e \u043f\u043e\u043a\u043e\u0440\u043e\u0447\u0435",
        "... . \u041e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e \u043c\u0430\u0440\u043a\u0438\u0440\u043e\u0432\u0430\u043d\u043d\u044b\u043c \u0441\u043f\u0438\u0441\u043a\u043e\u043c",
        "... . \u041f\u0435\u0440\u0435\u0444\u043e\u0440\u043c\u0443\u043b\u0438\u0440\u0443\u0439 \u044d\u0442\u043e \u0432\u0435\u0436\u043b\u0438\u0432\u043e",
    )
    for phrase in ru_required:
        assert phrase in ru_values, repr(phrase)


def test_commands_ui_source_is_ascii():
    src = (APP / "commands_ui.py").read_text(encoding="utf-8")
    assert src.isascii()


def test_settings_window_registers_commands_tab():
    source = (APP / "settings_window.py").read_text(encoding="utf-8")
    assert "import commands_ui" in source
    assert '("commands", "tabs.commands")' in source
    assert 'commands_ui.build_commands_tab(' in source
    assert 'if key == "commands"' in source


def test_upsert_action_add_and_optional_command():
    base: list[dict[str, str]] = []
    out, err = commands_ui.upsert_action(base, "  run   tests ", "command", " pytest -q ")
    assert err is None
    assert base == []
    assert out == [{"trigger": "run tests", "kind": "command", "command": "pytest -q"}]

    out, err = commands_ui.upsert_action(out, "send hook", "command", "   ")
    assert err is None
    assert out == [
        {"trigger": "run tests", "kind": "command", "command": "pytest -q"},
        {"trigger": "send hook", "kind": "command"},
    ]

    out, err = commands_ui.upsert_action(out, "fast mode", "model", " small ")
    assert err is None
    assert out[-1] == {"trigger": "fast mode", "kind": "model", "model": "small"}

    out, err = commands_ui.upsert_action(out, "ask bot", "agent", "bot.exe --run")
    assert err is None
    assert out[-1] == {"trigger": "ask bot", "kind": "agent", "command": "bot.exe --run"}


def test_upsert_action_update_and_duplicate_rules():
    initial = [
        {"trigger": "run tests", "kind": "command", "command": "pytest -q"},
        {"trigger": "use small", "kind": "model", "model": "small"},
    ]

    # Updating the same index with the same trigger (different case) is allowed.
    out, err = commands_ui.upsert_action(
        initial, "RUN TESTS", "command", "pytest -v", edit_index=0
    )
    assert err is None
    assert out[0] == {"trigger": "RUN TESTS", "kind": "command", "command": "pytest -v"}
    assert initial[0]["command"] == "pytest -q"

    # Switching kind during update replaces the target field cleanly.
    out, err = commands_ui.upsert_action(
        initial, "use large", "agent", "agent.cmd", edit_index=1
    )
    assert err is None
    assert out[1] == {"trigger": "use large", "kind": "agent", "command": "agent.cmd"}

    # Updating to collide with another item is rejected.
    out, err = commands_ui.upsert_action(
        initial, "Use Small!", "command", "x.cmd", edit_index=0
    )
    assert err == "duplicate"
    assert out == initial

    # Adding a case-insensitive duplicate is rejected.
    out, err = commands_ui.upsert_action(initial, "  run tests. ", "command", "other.cmd")
    assert err == "duplicate"
    assert out == initial


def test_upsert_action_validation_errors():
    initial = [{"trigger": "run tests", "kind": "command", "command": "pytest -q"}]

    for bad_trigger in ("", "   ", "...!"):
        out, err = commands_ui.upsert_action(initial, bad_trigger, "command", "echo hi")
        assert err == "empty_trigger"
        assert out == initial

    for bad_kind in ("", "   ", "script"):
        out, err = commands_ui.upsert_action(initial, "new trigger", bad_kind, "echo hi")
        assert err == "invalid_kind"
        assert out == initial

    for kind in ("model", "agent"):
        out, err = commands_ui.upsert_action(initial, "new trigger", kind, "   ")
        assert err == "missing_value"
        assert out == initial


def test_delete_action_bounds_and_immutability():
    initial = [
        {"trigger": "one", "kind": "command", "command": "one.cmd"},
        {"trigger": "two", "kind": "model", "model": "medium"},
    ]

    out = commands_ui.delete_action(initial, 0)
    assert out == [{"trigger": "two", "kind": "model", "model": "medium"}]
    assert len(initial) == 2

    for bad_index in (-1, 2, 99, None, True):
        assert commands_ui.delete_action(initial, bad_index) == initial


def _walk_widgets(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk_widgets(child)


def test_build_commands_tab_smoke():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    root.withdraw()
    try:
        opened: list[str] = []
        copied: list[str] = []
        changed: list[list[dict[str, str]]] = []
        cfg = {
            "locale": "ru",
            "text_rules": True,
            "opencode_enabled": True,
            "opencode_mode": "agent_prompt",
            "opencode_voice_rewrite": True,
            "actions": [
                {"trigger": "run checks", "kind": "command", "command": "check.cmd"},
            ],
        }
        frame = tk.Frame(root)
        frame.pack(fill="both", expand=True)
        tr = _tr_for("ru")
        ui = commands_ui.build_commands_tab(
            frame,
            tr,
            lambda n: n,
            cfg,
            open_url=opened.append,
            copy_text=copied.append,
            on_actions_change=changed.append,
        )
        root.update_idletasks()

        assert ui["state"]["scope"] == "all"
        assert ui["open_help"]() == commands_ui.DOCS_URL_RU
        assert opened == [commands_ui.DOCS_URL_RU]

        assert ui["copy"]("... . Turn this into a prompt") is True
        assert copied == ["... . Turn this into a prompt"]
        assert ui["copy"]("") is False

        ui["set_filter"]("local")
        assert ui["state"]["scope"] == "local"
        assert all(r["scope"] == "local" for r in ui["state"]["rows"])

        ui["set_filter"]("actions")
        assert len(ui["state"]["rows"]) == 1

        # Add a new action via the inline editor widgets.
        entries = [w for w in _walk_widgets(frame) if isinstance(w, tk.Entry)]
        buttons = {
            w.cget("text"): w for w in _walk_widgets(frame) if isinstance(w, tk.Button)
        }
        assert len(entries) == 2
        entries[0].delete(0, tk.END)
        entries[0].insert(0, "deploy prod")
        entries[1].delete(0, tk.END)
        entries[1].insert(0, "deploy.cmd")
        buttons[tr("commands.actions_btn_add")].invoke()
        root.update_idletasks()

        assert len(cfg["actions"]) == 2
        assert cfg["actions"][1] == {
            "trigger": "deploy prod",
            "kind": "command",
            "command": "deploy.cmd",
        }
        assert len(changed) == 1
        assert len(changed[0]) == 2
        ok_labels = [
            w
            for w in _walk_widgets(frame)
            if isinstance(w, tk.Label)
            and w.cget("text") == tr("commands.actions_saved_add")
            and w.cget("fg") == commands_ui.OK_FG
        ]
        assert len(ok_labels) == 1

        # Duplicate add shows inline error without calling on_actions_change.
        entries = [w for w in _walk_widgets(frame) if isinstance(w, tk.Entry)]
        buttons = {
            w.cget("text"): w for w in _walk_widgets(frame) if isinstance(w, tk.Button)
        }
        entries[0].delete(0, tk.END)
        entries[0].insert(0, "RUN CHECKS")
        buttons[tr("commands.actions_btn_add")].invoke()
        root.update_idletasks()

        assert len(changed) == 1
        err_labels = [
            w
            for w in _walk_widgets(frame)
            if isinstance(w, tk.Label) and w.cget("fg") == commands_ui.ERR_FG
        ]
        assert len(err_labels) == 1
        assert err_labels[0].cget("text") == tr("commands.actions_err_duplicate")

        # Select row 0, update it, then delete it.
        trees = [w for w in _walk_widgets(frame) if isinstance(w, tk.ttk.Treeview)]
        assert len(trees) == 1
        trees[0].selection_set("0")
        trees[0].event_generate("<<TreeviewSelect>>")
        root.update_idletasks()

        entries = [w for w in _walk_widgets(frame) if isinstance(w, tk.Entry)]
        buttons = {
            w.cget("text"): w for w in _walk_widgets(frame) if isinstance(w, tk.Button)
        }
        assert entries[0].get() == "run checks"
        assert entries[1].get() == "check.cmd"

        entries[1].delete(0, tk.END)
        entries[1].insert(0, "check_all.cmd")
        buttons[tr("commands.actions_btn_update")].invoke()
        root.update_idletasks()
        assert cfg["actions"][0]["command"] == "check_all.cmd"
        assert len(changed) == 2

        buttons = {
            w.cget("text"): w for w in _walk_widgets(frame) if isinstance(w, tk.Button)
        }
        buttons[tr("commands.actions_btn_delete")].invoke()
        root.update_idletasks()
        assert len(cfg["actions"]) == 1
        assert cfg["actions"][0]["trigger"] == "deploy prod"
        assert len(changed) == 3

        cfg["actions"] = []
        ui["refresh"]()
        assert ui["state"]["rows"] == []
    finally:
        root.destroy()
