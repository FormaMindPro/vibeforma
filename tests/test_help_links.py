"""Unit, anchor-verification and Tk smoke tests for inline Settings help links."""
from __future__ import annotations

import re
import sys
import tkinter as tk
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import help_links  # noqa: E402

DOCS_ROOT = ROOT.parent / "production" / "vibeforma.pro" / "src" / "content" / "docs"
ANCHOR_RE = re.compile(r'<a\s+id="([^"]+)"\s*>\s*</a>')


def test_help_links_source_is_ascii():
    src = (APP / "help_links.py").read_text(encoding="utf-8")
    assert src.isascii()


def test_help_url_covers_all_routes_in_en_and_ru():
    assert help_links.HELP_ROUTES
    for key, route in help_links.HELP_ROUTES.items():
        en = help_links.help_url(key, "en")
        ru = help_links.help_url(key, "ru")
        ru_full = help_links.help_url(key, "ru-RU")
        assert en == f"{help_links.BASE_URL}/{route}", key
        assert ru == f"{help_links.BASE_URL}/ru/{route}", key
        assert ru_full == ru, key
        assert help_links.help_url(key, "") == en
        assert help_links.help_url(key, None) == en  # type: ignore[arg-type]


def test_help_url_fallback_for_unknown_key():
    assert help_links.help_url("no_such_section", "en") == (
        f"{help_links.BASE_URL}/{help_links.DEFAULT_ROUTE}"
    )
    assert help_links.help_url("no_such_section", "ru") == (
        f"{help_links.BASE_URL}/ru/{help_links.DEFAULT_ROUTE}"
    )
    assert help_links.help_url("", "en") == (
        f"{help_links.BASE_URL}/{help_links.DEFAULT_ROUTE}"
    )


def test_all_routes_exist_in_docs_repo():
    if not DOCS_ROOT.is_dir():
        pytest.skip(f"Sibling docs directory not present: {DOCS_ROOT}")

    missing: list[str] = []
    for key, route in sorted(help_links.HELP_ROUTES.items()):
        slug_part, sep, anchor = route.partition("#")
        slug = slug_part.strip("/")
        for lang_label, base in (("en", DOCS_ROOT), ("ru", DOCS_ROOT / "ru")):
            md_path = base / f"{slug}.md"
            if not md_path.is_file():
                missing.append(f"{key} [{lang_label}]: missing file {md_path.name}")
                continue
            if sep and anchor:
                content = md_path.read_text(encoding="utf-8")
                anchors = set(ANCHOR_RE.findall(content))
                if anchor not in anchors:
                    missing.append(
                        f"{key} [{lang_label}]: missing <a id=\"{anchor}\"></a> in {md_path.name}"
                    )
    assert not missing, "\n".join(missing)


def test_settings_window_help_keys_are_valid():
    src = (APP / "settings_window.py").read_text(encoding="utf-8")
    used_keys = re.findall(r'help_key="([^"]+)"', src)
    assert len(used_keys) >= 40
    invalid = [k for k in used_keys if k not in help_links.HELP_ROUTES]
    assert not invalid, f"Unknown help_key(s): {invalid}"

    # Every _head(...) call site either passes help_key= or is the preserved
    # profiles.g call handled inside _head().
    head_calls = re.findall(r"self\._head\([^\n]+\)", src)
    assert len(head_calls) == 37
    untagged = [call for call in head_calls if "help_key=" not in call]
    assert untagged == ['self._head(f, self.tr("profiles.g"))']


def test_make_help_button_click_and_dynamic_language():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    root.withdraw()
    try:
        opened: list[str] = []
        state = {"lang": "en"}
        btn = help_links.make_help_button(
            root,
            "connect_opencode",
            lambda: state["lang"],
            lambda n: int(round(n)),
            open_url=opened.append,
        )
        btn.pack()
        root.update_idletasks()

        assert btn.cget("text") == "?"
        btn.invoke()
        state["lang"] = "ru"
        btn.invoke()

        assert opened == [
            help_links.help_url("connect_opencode", "en"),
            help_links.help_url("connect_opencode", "ru"),
        ]
        # Tooltip resolves dynamically and cleans up safely on destroy.
        assert btn._help_tooltip._text_getter() == help_links.help_url("connect_opencode", "ru")
    finally:
        root.destroy()
