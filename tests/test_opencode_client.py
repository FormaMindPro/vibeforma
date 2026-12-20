"""Tests for the Hex-compatible OpenCode V2 HTTP client."""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import config  # noqa: E402
import opencode_client  # noqa: E402


class _MockOpenCodeState:
    def __init__(self, secret: str = "", pid: int = 4242,
                 version: str = "2.6.4") -> None:
        self.password = secret or secrets.token_hex(12)
        self.pid = pid
        self.version = version
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []
        self.generate_handlers: dict[str, list[tuple[int, Any, bool]]] = {}
        self.session_messages: list[dict[str, Any]] = []
        self.session_get_calls = 0
        self.chunked_generate = False
        self.delay_s = 0.0
        self.models: list[dict[str, Any]] = [
            {
                "id": "deepseek-v4.1-flash",
                "modelID": "deepseek-v4.1-flash",
                "providerID": "opencode-go",
                "name": "DeepSeek V4.1 Flash",
                "type": "chat",
                "enabled": True,
                "status": "active",
            },
            {
                "id": "disabled-model",
                "modelID": "disabled-model",
                "providerID": "test",
                "name": "Disabled",
                "type": "chat",
                "enabled": False,
                "status": "active",
            },
            {
                "id": "embed-model",
                "modelID": "embed-model",
                "providerID": "test",
                "name": "Embed",
                "type": "embedding",
                "enabled": True,
                "status": "active",
            },
        ]
        self.default_model: dict[str, Any] = self.models[0]


def _make_server(state: _MockOpenCodeState) -> tuple[ThreadingHTTPServer, int]:
    expected_auth = "Basic " + base64.b64encode(
        f"opencode:{state.password}".encode()
    ).decode("ascii")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, body: Any, *, chunked: bool = False) -> None:
            raw = json.dumps(body).encode("utf-8") if body is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            try:
                if chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    mid = max(1, len(raw) // 2)
                    for part in (raw[:mid], raw[mid:]):
                        self.wfile.write(f"{len(part):x}\r\n".encode("ascii"))
                        self.wfile.write(part + b"\r\n")
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if raw:
                        self.wfile.write(raw)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                return

        def _authorized(self) -> bool:
            return self.headers.get("Authorization") == expected_auth

        def do_GET(self) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            state.requests.append(("GET", self.path, None))
            if self.path == "/api/info":
                self._send_json(200, {"pid": state.pid, "version": state.version})
            elif self.path == "/api/model/default":
                self._send_json(200, {"data": state.default_model, "location": "test"})
            elif self.path == "/api/model":
                self._send_json(200, {"data": state.models, "location": "test"})
            elif self.path.startswith("/api/session/") and self.path.endswith("/message"):
                state.session_get_calls += 1
                if state.session_get_calls == 1 and not state.session_messages:
                    self._send_json(200, {"data": []})
                else:
                    self._send_json(200, {"data": state.session_messages})
            else:
                self._send_json(404, None)

        def do_DELETE(self) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            state.requests.append(("DELETE", self.path, None))
            if self.path.startswith("/api/session/"):
                self._send_json(204, None)
            else:
                self._send_json(404, None)

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            payload = json.loads(raw.decode("utf-8")) if raw else None
            state.requests.append(("POST", self.path, payload))
            if state.delay_s > 0:
                time.sleep(state.delay_s)
            queue = state.generate_handlers.get(self.path)
            if queue:
                status, body, chunked = queue.pop(0) if len(queue) > 1 else queue[0]
                self._send_json(status, body, chunked=chunked or state.chunked_generate)
                return
            if self.path == "/api/experimental/generate/text":
                self._send_json(
                    200,
                    {"data": {"text": "Cleaned output."}},
                    chunked=state.chunked_generate,
                )
            elif self.path == "/api/session":
                self._send_json(200, {"data": {"id": "ses_test_1"}})
            elif self.path == "/api/session/ses_test_1/prompt":
                state.session_messages = [
                    {
                        "id": "msg_1",
                        "type": "assistant",
                        "time": {"completed": 1700000001000},
                        "content": [{"type": "text", "text": "Red button on left."}],
                    }
                ]
                self._send_json(200, {"data": {"id": "msg_user_1"}})
            else:
                self._send_json(404, None)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _write_reg(directory: Path, name: str, port: int, state: _MockOpenCodeState,
               *, host: str = "http://127.0.0.1", pid: int | None = None,
               version: str | None = None) -> Path:
    path = directory / name
    payload: dict[str, Any] = {
        "id": "svc-1",
        "password": state.password,
        "pid": state.pid if pid is None else pid,
        "url": f"{host}:{port}",
        "version": state.version if version is None else version,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o600)
    return path


def test_config_defaults_opt_in() -> None:
    assert config.DEFAULTS["opencode_enabled"] is False
    assert config.DEFAULTS["opencode_model"] == ""
    assert config.DEFAULTS["opencode_prompt"] == ""
    assert config.DEFAULTS["opencode_timeout_s"] == 8
    assert config.DEFAULTS["opencode_state_dir"] == ""
    assert config.DEFAULTS["opencode_send_vocabulary"] is True
    assert config.DEFAULTS["opencode_min_words"] == 5
    assert config.DEFAULTS["opencode_voice_rewrite"] is True
    assert config.DEFAULTS["opencode_mode"] == "cleanup"
    assert config.DEFAULTS["opencode_style_file"] == ""


def test_discover_and_privacy(tmp_path: Path) -> None:
    token = secrets.token_hex(12)
    state = _MockOpenCodeState(secret=token)
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None
        assert svc.pid == state.pid
        assert svc.version == "2.6.4"
        assert svc.base_url == f"http://127.0.0.1:{port}"
        assert token not in repr(svc)
        assert token not in str(svc)
    finally:
        server.shutdown()
        server.server_close()


def test_discover_rejects_non_loopback_and_falls_back_to_channel(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state, host="http://example.com")
        _write_reg(tmp_path, "service-dev.json", port, state, host="http://localhost")
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None
        assert svc.registration_path.endswith("service-dev.json")
        assert svc.host == "127.0.0.1"
    finally:
        server.shutdown()
        server.server_close()


def test_discover_rejects_stale_pid_and_version_mismatch(tmp_path: Path) -> None:
    state = _MockOpenCodeState(pid=4242, version="2.6.4")
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state, pid=9999)
        assert opencode_client.discover_service(str(tmp_path)) is None
        _write_reg(tmp_path, "service.json", port, state, pid=4242, version="1.0.0")
        assert opencode_client.discover_service(str(tmp_path)) is None
    finally:
        server.shutdown()
        server.server_close()


def test_models_list_and_default(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None
        default = opencode_client.default_model(svc)
        assert default is not None
        assert default.id == "deepseek-v4.1-flash"
        assert default.provider_id == "opencode-go"
        models = opencode_client.list_models(svc)
        assert [m.id for m in models] == ["deepseek-v4.1-flash"]
    finally:
        server.shutdown()
        server.server_close()


def test_generate_text_chunked_and_fallback_chain(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    state.chunked_generate = True
    state.generate_handlers = {
        "/api/experimental/generate/text": [(404, None, False)],
        "/api/experimental/generate": [(404, None, False)],
        "/api/generate": [(200, {"data": {"text": "From legacy route."}}, True)],
    }
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None
        out = opencode_client.generate_text(
            svc, "clean this", model_id="deepseek-v4.1-flash"
        )
        assert out == "From legacy route."
        posts = [r[1] for r in state.requests if r[0] == "POST"]
        assert posts == [
            "/api/experimental/generate/text",
            "/api/experimental/generate",
            "/api/generate",
        ]
        sent_payload = next(r[2] for r in state.requests if r[0] == "POST")
        assert sent_payload == {
            "prompt": "clean this",
            "model": {"providerID": "opencode-go", "id": "deepseek-v4.1-flash"},
        }
    finally:
        server.shutdown()
        server.server_close()


def test_parse_model_ref_with_nested_slash() -> None:
    assert opencode_client._parse_model_ref("openrouter/meta/muse-ember-1.1") == {
        "providerID": "openrouter",
        "id": "meta/muse-ember-1.1",
    }
    assert opencode_client._parse_model_ref("opencode-go/muse-ember-1.1") == {
        "providerID": "opencode-go",
        "id": "muse-ember-1.1",
    }
    assert opencode_client._parse_model_ref("bare-id") is None


def test_tagged_404_does_not_fallback(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    state.generate_handlers = {
        "/api/experimental/generate/text": [
            (404, {"error": {"code": "workspace_missing", "message": "No workspace"}}, False)
        ],
    }
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None
        with pytest.raises(opencode_client.OpenCodeError, match="No workspace"):
            opencode_client.generate_text(svc, "hello")
        posts = [r[1] for r in state.requests if r[0] == "POST"]
        assert posts == ["/api/experimental/generate/text"]
    finally:
        server.shutdown()
        server.server_close()


def test_transient_model_unavailable_retries_once(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    state.generate_handlers = {
        "/api/experimental/generate/text": [
            (503, {"error": {"message": "Model unavailable while booting"}}, False),
            (200, {"data": {"text": "Recovered."}}, False),
        ],
    }
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None
        assert opencode_client.generate_text(svc, "hello", timeout_s=4.0) == "Recovered."
        posts = [r[1] for r in state.requests if r[0] == "POST"]
        assert len(posts) == 2
    finally:
        server.shutdown()
        server.server_close()


def test_generate_text_cancel_and_timeout(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    state.delay_s = 1.5
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None

        evt = threading.Event()
        evt.set()
        with pytest.raises(opencode_client.OpenCodeCancelled):
            opencode_client.generate_text(svc, "hello", cancel_evt=evt)

        with pytest.raises(opencode_client.OpenCodeError, match="TimeoutError"):
            opencode_client.generate_text(svc, "hello", timeout_s=1.0)
    finally:
        server.shutdown()
        server.server_close()


def test_rewrite_dictation_opt_in_profiles_and_fail_open(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Disabled by default: returns original without touching disk or network.
    out, changed = opencode_client.rewrite_dictation(
        "raw phrase", {"opencode_enabled": False, "opencode_state_dir": str(tmp_path)}
    )
    assert (out, changed) == ("raw phrase", False)

    # Enabled but service not running: fails open cleanly.
    caplog.set_level(logging.INFO)
    logger = logging.getLogger("test_opencode")
    out, changed = opencode_client.rewrite_dictation(
        "raw phrase",
        {"opencode_enabled": True, "opencode_state_dir": str(tmp_path)},
        log=logger,
    )
    assert (out, changed) == ("raw phrase", False)

    token = secrets.token_hex(12)
    state = _MockOpenCodeState(secret=token)
    state.generate_handlers = {
        "/api/experimental/generate/text": [
            (200, {"data": {"text": "\u00ab\u041f\u0440\u0438\u0432\u0435\u0442, \u043c\u0438\u0440!\u00bb"}}, False)
        ]
    }
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        cfg = {
            "opencode_enabled": True,
            "opencode_state_dir": str(tmp_path),
            "opencode_send_vocabulary": True,
            "opencode_min_words": 0,
        }
        # Per-app profile can disable rewriting even when globally enabled.
        out, changed = opencode_client.rewrite_dictation(
            "raw", cfg, profile={"name": "Terminal", "opencode_enabled": False}
        )
        assert (out, changed) == ("raw", False)

        # Enabled: sends vocabulary + app name, strips outer quotes.
        out, changed = opencode_client.rewrite_dictation(
            "\u043f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440",
            cfg,
            profile={"name": "Editor", "opencode_prompt": "Custom rule"},
            vocabulary=["VibeForma", "GigaAM", "vibeforma"],
            log=logger,
        )
        assert out == "\u041f\u0440\u0438\u0432\u0435\u0442, \u043c\u0438\u0440!"
        assert changed is True
        sent_prompt = next(r[2]["prompt"] for r in state.requests if r[0] == "POST")
        assert "Custom rule" in sent_prompt
        assert "Target application: Editor." in sent_prompt
        assert "Preferred spellings: VibeForma, GigaAM." in sent_prompt
        assert token not in caplog.text
    finally:
        server.shutdown()
        server.server_close()


def test_parse_loopback_url_rejects_invalid() -> None:
    assert opencode_client._parse_loopback_url("http://127.0.0.1:4096") == ("127.0.0.1", 4096)
    assert opencode_client._parse_loopback_url("http://localhost:4096") == ("127.0.0.1", 4096)
    assert opencode_client._parse_loopback_url("http://0.0.0.0:4096") == ("127.0.0.1", 4096)
    assert opencode_client._parse_loopback_url("http://[::1]:4096") == ("::1", 4096)
    assert opencode_client._parse_loopback_url("http://[::]:4096") == ("::1", 4096)
    assert opencode_client._parse_loopback_url("https://127.0.0.1:4096") is None
    assert opencode_client._parse_loopback_url("http://example.com:4096") is None
    assert opencode_client._parse_loopback_url("http://user:pw@127.0.0.1:4096") is None
    assert opencode_client._parse_loopback_url("http://127.0.0.1") is None


def test_provider_preference_puts_opencode_go_first(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    state.models = [
        {
            "id": "muse-ember-1.1",
            "modelID": "muse-ember-1.1",
            "providerID": "openrouter",
            "name": "Muse Ember 1.1",
            "type": "chat",
            "enabled": True,
            "status": "active",
        },
        {
            "id": "muse-ember-1.1",
            "modelID": "muse-ember-1.1",
            "providerID": "opencode-go",
            "name": "Muse Ember 1.1",
            "type": "chat",
            "enabled": True,
            "status": "active",
        },
    ]
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        svc = opencode_client.discover_service(str(tmp_path))
        assert svc is not None
        out = opencode_client.generate_text(svc, "hello", model_id="muse-ember-1.1")
        assert out == "Cleaned output."
        sent = next(r[2] for r in state.requests if r[0] == "POST")
        assert sent is not None
        assert sent["model"] == {"providerID": "opencode-go", "id": "muse-ember-1.1"}
    finally:
        server.shutdown()
        server.server_close()


def test_analyze_image_session_lifecycle_and_cleanup(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        cfg = {
            "opencode_state_dir": str(tmp_path),
            "opencode_model": "opencode-go/muse-ember-1.1",
            "annotate_use_opencode_vision": True,
        }
        summary, ok = opencode_client.describe_annotated_dictation(
            b"\x89PNG\r\n\x1a\nfake",
            "make this wider",
            cfg,
            window_title="Settings",
            box=(10, 20, 80, 50),
        )
        assert ok is True
        assert summary == "Red button on left."

        methods_paths = [(m, p) for m, p, _ in state.requests]
        assert ("POST", "/api/session") in methods_paths
        assert ("POST", "/api/session/ses_test_1/prompt") in methods_paths
        assert ("GET", "/api/session/ses_test_1/message") in methods_paths
        assert ("DELETE", "/api/session/ses_test_1") in methods_paths

        create_payload = next(
            pl for m, p, pl in state.requests if m == "POST" and p == "/api/session"
        )
        assert create_payload is not None
        assert create_payload["model"] == {
            "providerID": "opencode-go",
            "id": "muse-ember-1.1",
        }
        prompt_payload = next(
            pl
            for m, p, pl in state.requests
            if m == "POST" and p == "/api/session/ses_test_1/prompt"
        )
        assert prompt_payload is not None
        assert prompt_payload["files"][0]["uri"].startswith("data:image/png;base64,")

        # Fail open when vision disabled.
        assert opencode_client.describe_annotated_dictation(
            b"\x89PNG\r\n\x1a\nfake",
            "ignored",
            {**cfg, "annotate_use_opencode_vision": False},
        ) == ("", False)
    finally:
        server.shutdown()
        server.server_close()


def test_short_dictations_fast_voice_rewrite_mode_and_style(tmp_path: Path) -> None:
    # Voice rewrite splitter handles RU and EN triggers, ignores normal prose.
    assert opencode_client.split_voice_rewrite(
        "\u041f\u0440\u0438\u0432\u0435\u0442. \u041f\u0435\u0440\u0435\u043f\u0438\u0448\u0438 \u044d\u0442\u043e \u043a\u043e\u0440\u043e\u0447\u0435"
    ) == ("\u041f\u0440\u0438\u0432\u0435\u0442", "\u043a\u043e\u0440\u043e\u0447\u0435")
    assert opencode_client.split_voice_rewrite(
        "Ship it today, rewrite this as a bullet list."
    ) == ("Ship it today", "as a bullet list")
    assert opencode_client.split_voice_rewrite(
        "\u042f \u043f\u0435\u0440\u0435\u043f\u0438\u0448\u0443 \u044d\u0442\u043e \u0437\u0430\u0432\u0442\u0440\u0430"
    ) is None

    style_file = tmp_path / "style.md"
    style_file.write_text("Prefer short sentences. Avoid hype.", encoding="utf-8")

    state = _MockOpenCodeState()
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        cfg: dict[str, Any] = {
            "opencode_enabled": True,
            "opencode_state_dir": str(tmp_path),
            "opencode_min_words": 5,
            "opencode_voice_rewrite": True,
            "opencode_mode": "agent_prompt",
            "opencode_style_file": str(style_file),
        }
        # Short dictation skips OpenCode completely (0 HTTP POSTs).
        out, changed = opencode_client.rewrite_dictation("ok thanks", cfg)
        assert (out, changed) == ("ok thanks", False)
        assert [r for r in state.requests if r[0] == "POST"] == []

        # Voice rewrite bypasses min_words and injects style + agent_prompt mode.
        out, changed = opencode_client.rewrite_dictation(
            "fix button. rewrite this shorter",
            cfg,
        )
        assert out == "Cleaned output."
        assert changed is True
        sent = next(r[2] for r in state.requests if r[0] == "POST")
        assert sent is not None
        prompt = sent["prompt"]
        assert "Goal, Constraints, Done criteria, Open questions" in prompt
        assert "Prefer short sentences. Avoid hype." in prompt
        assert "One-shot rewrite instruction from the user:\nshorter" in prompt
        assert prompt.endswith("Dictation:\nfix button")
    finally:
        server.shutdown()
        server.server_close()


def test_extract_assistant_text_stops_on_empty_completed_message() -> None:
    parsed = {
        "data": [
            {
                "id": "msg_empty",
                "type": "assistant",
                "time": {"completed": 1700000002000},
                "content": [],
            }
        ]
    }
    assert opencode_client._extract_assistant_text(parsed) == ""
    pending = {
        "data": [
            {
                "id": "msg_old",
                "type": "assistant",
                "time": {"completed": 1700000001000},
                "content": [{"type": "text", "text": "old"}],
            },
            {
                "id": "msg_new",
                "type": "assistant",
                "time": {},
                "content": [],
            },
        ]
    }
    assert opencode_client._extract_assistant_text(pending) is None


def test_voice_trigger_language_parity() -> None:
    assert len(opencode_client.VOICE_REWRITE_TRIGGERS_RU) == 4
    assert len(opencode_client.VOICE_REWRITE_TRIGGERS_EN) == 4
    assert opencode_client.VOICE_REWRITE_TRIGGERS == (
        opencode_client.VOICE_REWRITE_TRIGGERS_RU
        + opencode_client.VOICE_REWRITE_TRIGGERS_EN
    )
    assert len(opencode_client.VOICE_PROMPT_TRIGGERS_RU) == 7
    assert len(opencode_client.VOICE_PROMPT_TRIGGERS_EN) == 7
    assert opencode_client.VOICE_PROMPT_TRIGGERS == (
        opencode_client.VOICE_PROMPT_TRIGGERS_RU
        + opencode_client.VOICE_PROMPT_TRIGGERS_EN
    )


def test_locale_presets_and_triggers_match_runtime() -> None:
    locales_dir = Path(APP_DIR) / "locales"
    en = json.loads((locales_dir / "en.json").read_text(encoding="utf-8"))
    ru = json.loads((locales_dir / "ru.json").read_text(encoding="utf-8"))
    assert tuple(en[f"commands.oc_base_{i}"] for i in range(1, 5)) == (
        opencode_client.VOICE_REWRITE_TRIGGERS_EN
    )
    assert tuple(ru[f"commands.oc_base_{i}"] for i in range(1, 5)) == (
        opencode_client.VOICE_REWRITE_TRIGGERS_RU
    )
    assert tuple(en[f"commands.oc_prompt_{i}"] for i in range(1, 8)) == (
        opencode_client.VOICE_PROMPT_TRIGGERS_EN
    )
    assert tuple(ru[f"commands.oc_prompt_{i}"] for i in range(1, 8)) == (
        opencode_client.VOICE_PROMPT_TRIGGERS_RU
    )
    for i in range(1, 7):
        assert opencode_client.split_voice_rewrite(en[f"commands.preset_{i}"]) is not None
        assert opencode_client.split_voice_rewrite(ru[f"commands.preset_{i}"]) is not None


@pytest.mark.parametrize(
    ("trigger", "sep"),
    [
        ("\u043f\u0435\u0440\u0435\u043f\u0438\u0448\u0438 \u044d\u0442\u043e", ". "),
        (
            "\u043f\u0435\u0440\u0435\u0444\u043e\u0440\u043c\u0443\u043b\u0438\u0440\u0443\u0439 \u044d\u0442\u043e",
            ", ",
        ),
        ("\u0441\u0434\u0435\u043b\u0430\u0439 \u044d\u0442\u043e", "; "),
        ("\u043e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e", ": "),
        ("rewrite this", "! "),
        ("rephrase this", " \u2014 "),
        ("make this", ". "),
        ("format this", ", "),
    ],
)
def test_split_voice_rewrite_existing_generic_triggers(trigger: str, sep: str) -> None:
    text = f"Fix the bug{sep}{trigger}."
    assert opencode_client.split_voice_rewrite(text) == (
        "Fix the bug",
        "Improve clarity and structure.",
    )
    text_with_inst = f"Fix the bug{sep}{trigger} shorter."
    assert opencode_client.split_voice_rewrite(text_with_inst) == (
        "Fix the bug",
        "shorter",
    )


@pytest.mark.parametrize(
    ("body", "sep", "trigger", "qualifier"),
    [
        (
            "\u0418\u0441\u043f\u0440\u0430\u0432\u044c \u043a\u043d\u043e\u043f\u043a\u0443",
            ". ",
            "\u0441\u0434\u0435\u043b\u0430\u0439 \u0438\u0437 \u044d\u0442\u043e\u0433\u043e \u043f\u0440\u043e\u043c\u043f\u0442",
            "",
        ),
        (
            "\u0418\u0441\u043f\u0440\u0430\u0432\u044c \u043a\u043d\u043e\u043f\u043a\u0443",
            ", ",
            "\u043f\u0440\u0435\u0432\u0440\u0430\u0442\u0438 \u044d\u0442\u043e \u0432 \u043f\u0440\u043e\u043c\u043f\u0442",
            "\u0434\u043b\u044f \u0430\u0433\u0435\u043d\u0442\u0430",
        ),
        (
            "\u0418\u0441\u043f\u0440\u0430\u0432\u044c \u043a\u043d\u043e\u043f\u043a\u0443",
            ". ",
            "\u043f\u0440\u0435\u0432\u0440\u0430\u0442\u0438 \u0432 \u043f\u0440\u043e\u043c\u043f\u0442",
            "",
        ),
        (
            "\u0418\u0441\u043f\u0440\u0430\u0432\u044c \u043a\u043d\u043e\u043f\u043a\u0443",
            ": ",
            "\u0432 \u0444\u043e\u0440\u043c\u0430\u0442\u0435 \u043f\u0440\u043e\u043c\u043f\u0442\u0430",
            "\u0434\u043b\u044f \u0430\u0433\u0435\u043d\u0442\u0430",
        ),
        (
            "\u0418\u0441\u043f\u0440\u0430\u0432\u044c \u043a\u043d\u043e\u043f\u043a\u0443",
            "; ",
            "\u0432 \u0432\u0438\u0434\u0435 \u043f\u0440\u043e\u043c\u043f\u0442\u0430",
            "",
        ),
        (
            "\u0418\u0441\u043f\u0440\u0430\u0432\u044c \u043a\u043d\u043e\u043f\u043a\u0443",
            " \u2014 ",
            "\u043a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442",
            "\u0434\u043b\u044f \u0430\u0433\u0435\u043d\u0442\u0430",
        ),
        ("Fix button", ". ", "turn this into a prompt", ""),
        ("Fix button", ". ", "turn this into a prompt", "for a coding agent"),
        ("Fix button", ", ", "convert this into a prompt", "for an agent"),
        ("Fix button", ", ", "make this a prompt", "for Claude"),
        ("Fix button", ": ", "in prompt format", ""),
        ("Fix button", "! ", "format as a prompt", ""),
        ("Fix button", ": ", "as a prompt", "for a coding agent"),
        ("Fix button", ", ", "as a prompt", ""),
    ],
)
def test_split_voice_rewrite_direct_prompt_triggers(
    body: str, sep: str, trigger: str, qualifier: str
) -> None:
    suffix = f" {qualifier}" if qualifier else ""
    text = f"{body}{sep}{trigger.capitalize()}{suffix}."
    result = opencode_client.split_voice_rewrite(text)
    assert result is not None
    got_body, got_inst = result
    assert got_body == body
    assert "Goal, Constraints, Done criteria, Open questions" in got_inst
    assert "exact original language" in got_inst
    assert "Do not invent requirements" in got_inst
    assert "do not answer the prompt" in got_inst
    if qualifier:
        assert qualifier in got_inst
    else:
        assert got_inst == opencode_client.AGENT_PROMPT_INSTRUCTION


@pytest.mark.parametrize(
    "text",
    [
        "\u041d\u0443\u0436\u043d\u043e \u043d\u0430\u043f\u0438\u0441\u0430\u0442\u044c \u043f\u0440\u043e\u043c\u043f\u0442 \u0434\u043b\u044f \u0430\u0433\u0435\u043d\u0442\u0430 \u0438 \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u0442\u044c \u0435\u0433\u043e.",
        "\u041f\u0440\u043e\u0432\u0435\u0440\u044c \u043f\u0440\u043e\u043c\u043f\u0442.",
        "\u041e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e \u043a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442 \u0431\u0435\u0437 \u0437\u043d\u0430\u043a\u0430 \u043f\u0440\u0435\u043f\u0438\u043d\u0430\u043d\u0438\u044f.",
        "Fix button, as a prompter.",
        "We should format as a prompt later without punctuation",
        "Check the prompt. Does it work?",
        "This draft works as a prompt for testing.",
    ],
)
def test_split_voice_rewrite_negative_prompt_cases(text: str) -> None:
    assert opencode_client.split_voice_rewrite(text) is None


def test_rewrite_dictation_short_phrase_with_direct_prompt_trigger(tmp_path: Path) -> None:
    state = _MockOpenCodeState()
    server, port = _make_server(state)
    try:
        _write_reg(tmp_path, "service.json", port, state)
        cfg: dict[str, Any] = {
            "opencode_enabled": True,
            "opencode_state_dir": str(tmp_path),
            "opencode_min_words": 20,
            "opencode_voice_rewrite": True,
            "opencode_mode": "cleanup",
        }
        out, changed = opencode_client.rewrite_dictation(
            "fix button. as a prompt for Claude",
            cfg,
        )
        assert out == "Cleaned output."
        assert changed is True
        sent = next(r[2] for r in state.requests if r[0] == "POST")
        assert sent is not None
        prompt = sent["prompt"]
        assert "Goal, Constraints, Done criteria, Open questions" in prompt
        assert "for Claude" in prompt
        assert prompt.endswith("Dictation:\nfix button")
    finally:
        server.shutdown()
        server.server_close()


def test_first_preset_uses_the_prompt_template() -> None:
    """The documented prompt preset reaches the prompt template (F-38)."""
    for text in ("Hello team. Format this as a prompt for an agent",
                 "Hello team. " + "\u041e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e \u043a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442 \u0434\u043b\u044f \u0430\u0433\u0435\u043d\u0442\u0430"):
        result = opencode_client.split_voice_rewrite(text)
        assert result is not None
        assert result[1].startswith(opencode_client.AGENT_PROMPT_INSTRUCTION)
