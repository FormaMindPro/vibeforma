"""OpenCode V2 HTTP client for optional post-ASR dictation rewriting.

Implements the same loopback discovery and generation contract as Hex
(``docs/opencode-compatibility.md``):

- Never launches an OpenCode executable or restarts the service.
- Reads bounded ``service.json`` (then ``service-*.json``) registrations from
  ``$XDG_STATE_HOME/opencode`` or ``~/.local/state/opencode``.
- Accepts loopback ``http://`` registrations only; verifies ``GET /api/info``
  with HTTP Basic auth (user ``opencode``) and checks ``pid`` (and ``version``
  when registered).
- Reads ``/api/model`` and ``/api/model/default`` using catalog ``id`` values.
- Calls ``/api/experimental/generate/text`` for one-shot rewriting, falling
  back to ``/api/experimental/generate`` and ``/api/generate`` only on an
  untagged HTTP 404 within the same deadline, and retrying once on transient
  ``Model not found`` / ``Model unavailable`` responses.
- Never logs or exposes registration passwords or Authorization headers.
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import re
import stat
import threading
import time
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

MAX_REGISTRATION_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_STYLE_BYTES = 16 * 1024
DEFAULT_MIN_WORDS = 5
OPENCODE_MODES = ("cleanup", "agent_prompt")
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_VISION_TIMEOUT_S = 20.0
DEFAULT_VISION_POLL_S = 0.4
MIN_TIMEOUT_S = 1.0
MAX_TIMEOUT_S = 30.0
DEFAULT_DISCOVER_TIMEOUT_S = 2.0
RETRY_WAIT_S = 0.25

DEFAULT_VISION_PROMPT = (
    "Describe the highlighted region or pointer area in this screenshot briefly "
    "(1-2 sentences, plain text, no markdown headings). "
    "Use the same language as the user dictation."
)

GENERATE_ROUTES = (
    "/api/experimental/generate/text",
    "/api/experimental/generate",
    "/api/generate",
)

DEFAULT_PROMPT = (
    "Clean up the following speech-to-text dictation. "
    "Keep the exact original language and meaning. "
    "Fix punctuation, capitalization, and obvious transcription slips; "
    "remove filler words and false starts. "
    "Do not translate, answer questions, add commentary, or wrap the output in quotes. "
    "Return only the cleaned text."
)

AGENT_PROMPT_INSTRUCTION = (
    "Turn the following speech-to-text dictation into a concise, actionable prompt "
    "for a coding or AI agent. Keep the exact original language. "
    "Structure only the sections that have content from the dictation: "
    "Goal, Constraints, Done criteria, Open questions. "
    "Do not invent requirements, do not answer the prompt, and do not add commentary."
)

VOICE_REWRITE_TRIGGERS_RU: tuple[str, ...] = (
    "\u043f\u0435\u0440\u0435\u043f\u0438\u0448\u0438 \u044d\u0442\u043e",
    "\u043f\u0435\u0440\u0435\u0444\u043e\u0440\u043c\u0443\u043b\u0438\u0440\u0443\u0439 \u044d\u0442\u043e",
    "\u0441\u0434\u0435\u043b\u0430\u0439 \u044d\u0442\u043e",
    "\u043e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e",
)

VOICE_REWRITE_TRIGGERS_EN: tuple[str, ...] = (
    "rewrite this",
    "rephrase this",
    "make this",
    "format this",
)

VOICE_REWRITE_TRIGGERS: tuple[str, ...] = (
    VOICE_REWRITE_TRIGGERS_RU + VOICE_REWRITE_TRIGGERS_EN
)

VOICE_PROMPT_TRIGGERS_RU: tuple[str, ...] = (
    "\u0441\u0434\u0435\u043b\u0430\u0439 \u0438\u0437 \u044d\u0442\u043e\u0433\u043e \u043f\u0440\u043e\u043c\u043f\u0442",
    "\u043f\u0440\u0435\u0432\u0440\u0430\u0442\u0438 \u044d\u0442\u043e \u0432 \u043f\u0440\u043e\u043c\u043f\u0442",
    "\u043f\u0440\u0435\u0432\u0440\u0430\u0442\u0438 \u0432 \u043f\u0440\u043e\u043c\u043f\u0442",
    "\u0432 \u0444\u043e\u0440\u043c\u0430\u0442\u0435 \u043f\u0440\u043e\u043c\u043f\u0442\u0430",
    "\u0432 \u0432\u0438\u0434\u0435 \u043f\u0440\u043e\u043c\u043f\u0442\u0430",
    "\u043a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442",
    "\u043e\u0444\u043e\u0440\u043c\u0438 \u044d\u0442\u043e \u043a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442",
)

VOICE_PROMPT_TRIGGERS_EN: tuple[str, ...] = (
    "turn this into a prompt",
    "convert this into a prompt",
    "make this a prompt",
    "in prompt format",
    "format as a prompt",
    "as a prompt",
    "format this as a prompt",
)

VOICE_PROMPT_TRIGGERS: tuple[str, ...] = (
    VOICE_PROMPT_TRIGGERS_RU + VOICE_PROMPT_TRIGGERS_EN
)


def _trigger_pattern(phrases: tuple[str, ...]) -> str:
    ordered = sorted(phrases, key=len, reverse=True)
    return "|".join(re.escape(p).replace(r"\ ", r"\s+") for p in ordered)


_VOICE_REWRITE_RE = re.compile(
    r"^(?P<body>.+?)"
    r"(?:[\.\!\?\;\:\u2014]+|,\s+)\s*"
    r"(?:"
    rf"(?P<prompt_trigger>{_trigger_pattern(VOICE_PROMPT_TRIGGERS)})|"
    rf"(?P<trigger>{_trigger_pattern(VOICE_REWRITE_TRIGGERS)})"
    r")"
    r"(?:[\s,:\u2014-]+(?P<inst>.+))?[\.\!\?]*$",
    re.IGNORECASE | re.DOTALL,
)

_LOOPBACK_IPV4 = frozenset({"127.0.0.1", "localhost", "0.0.0.0"})  # noqa: S104 - mapped to loopback, never bound
_LOOPBACK_IPV6 = frozenset({"::1", "::"})
_TRANSIENT_MODEL_ERRORS = ("model not found", "model unavailable")


class OpenCodeError(Exception):
    """Error raised when communicating with a local OpenCode V2 service."""

    def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class OpenCodeCancelled(OpenCodeError):
    """Raised when a caller cancels an in-flight OpenCode request."""


class OpenCodeNotRunning(OpenCodeError):
    """Raised when no live loopback OpenCode V2 registration answers."""


@dataclass(frozen=True)
class OpenCodeService:
    """Verified handle to an already running loopback OpenCode V2 service."""

    host: str
    port: int
    pid: int
    version: str = ""
    registration_path: str = ""
    _auth_header: str = field(default="", repr=False)

    @property
    def base_url(self) -> str:
        """Normalized loopback base URL without credentials."""
        if ":" in self.host:
            return f"http://[{self.host}]:{self.port}"
        return f"http://{self.host}:{self.port}"

    def auth_headers(self) -> dict[str, str]:
        """HTTP headers containing Authorization when a password is present."""
        if not self._auth_header:
            return {}
        return {"Authorization": self._auth_header}


@dataclass(frozen=True)
class ModelEntry:
    """Summary of one selectable text-output model from ``/api/model``."""

    id: str
    name: str
    provider_id: str = ""
    model_id: str = ""
    status: str = ""


def _clamp_timeout(value: Any, default: float = DEFAULT_TIMEOUT_S) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN guard
        return default
    return max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, num))


def _check_cancel(cancel_evt: threading.Event | None) -> None:
    if cancel_evt is not None and cancel_evt.is_set():
        raise OpenCodeCancelled("OpenCode request cancelled")


def _remaining(deadline: float, cancel_evt: threading.Event | None) -> float:
    _check_cancel(cancel_evt)
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("OpenCode deadline exceeded")
    return left


def _sleep_cancelable(seconds: float, deadline: float,
                      cancel_evt: threading.Event | None) -> None:
    wait = min(seconds, _remaining(deadline, cancel_evt))
    if wait <= 0:
        return
    if cancel_evt is not None:
        if cancel_evt.wait(wait):
            raise OpenCodeCancelled("OpenCode request cancelled")
    else:
        time.sleep(wait)


def default_state_dir() -> str:
    """Locate OpenCode's state directory (``$XDG_STATE_HOME/opencode`` or fallback)."""
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg:
        return os.path.join(xdg, "opencode")
    return os.path.join(os.path.expanduser("~"), ".local", "state", "opencode")


def _parse_loopback_url(raw_url: str) -> tuple[str, int] | None:
    """Accept only loopback ``http://`` URLs and normalize the dial host."""
    text = raw_url.strip()
    if not text:
        return None
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme.lower() != "http":
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = (parsed.hostname or "").strip().lower()
    if host in _LOOPBACK_IPV4:
        dial_host = "127.0.0.1"
    elif host in _LOOPBACK_IPV6:
        dial_host = "::1"
    else:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None or port <= 0 or port > 65535:
        return None
    return dial_host, port


def _registration_files(state_dir: str) -> list[str]:
    """Return ``service.json`` first, followed by sorted ``service-*.json``."""
    if not state_dir or not os.path.isdir(state_dir):
        return []
    files: list[str] = []
    primary = os.path.join(state_dir, "service.json")
    if os.path.isfile(primary):
        files.append(primary)
    try:
        names = sorted(os.listdir(state_dir))
    except OSError:
        return files
    for name in names:
        if name.startswith("service-") and name.endswith(".json"):
            candidate = os.path.join(state_dir, name)
            if os.path.isfile(candidate):
                files.append(candidate)
    return files


def _read_registration(path: str) -> dict[str, Any] | None:
    """Read and validate one bounded OpenCode registration JSON file."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    if st.st_size <= 0 or st.st_size > MAX_REGISTRATION_BYTES:
        return None
    if os.name != "nt":
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return None
        if st.st_mode & 0o077:
            return None
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read(MAX_REGISTRATION_BYTES + 1)
    except OSError:
        return None
    if len(raw.encode("utf-8")) > MAX_REGISTRATION_BYTES:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _basic_auth_header(password: Any) -> str:
    if password is None:
        return ""
    pwd = str(password)
    if not pwd:
        return ""
    token = base64.b64encode(f"opencode:{pwd}".encode()).decode("ascii")
    return f"Basic {token}"


def _read_bounded(resp: http.client.HTTPResponse, limit: int = MAX_RESPONSE_BYTES) -> bytes:
    """Read an HTTP response body (including chunked) up to ``limit`` bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise OpenCodeError("OpenCode response exceeded size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _http_json(
    service: OpenCodeService,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    deadline: float,
    cancel_evt: threading.Event | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, Any, str]:
    """Perform one bounded loopback HTTP/1.1 request and parse JSON when present."""
    timeout = _remaining(deadline, cancel_evt)
    headers: dict[str, str] = {"Accept": "application/json", "Connection": "close"}
    headers.update(service.auth_headers())
    if extra_headers:
        headers.update(extra_headers)
    body_bytes: bytes | None = None
    if payload is not None:
        body_bytes = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(body_bytes))

    conn = http.client.HTTPConnection(service.host, service.port, timeout=timeout)
    try:
        conn.request(method, path, body=body_bytes, headers=headers)
        _check_cancel(cancel_evt)
        resp = conn.getresponse()
        raw = _read_bounded(resp)
        status = int(resp.status)
    except (OpenCodeCancelled, OpenCodeError):
        raise
    except (OSError, http.client.HTTPException, TimeoutError) as exc:
        raise OpenCodeError(f"OpenCode transport error: {type(exc).__name__}") from exc
    finally:
        with contextlib.suppress(OSError):
            conn.close()

    text = raw.decode("utf-8", errors="replace")
    parsed: Any = None
    if text.strip():
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(text)
    return status, parsed, text


def _verify_registration(
    reg: dict[str, Any],
    path: str,
    deadline: float,
    cancel_evt: threading.Event | None,
) -> OpenCodeService | None:
    raw_url = str(reg.get("url") or "")
    endpoint = _parse_loopback_url(raw_url)
    if endpoint is None:
        return None
    raw_pid = reg.get("pid")
    if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
        return None
    expected_version = str(reg.get("version") or "").strip()
    auth_header = _basic_auth_header(reg.get("password"))
    candidate = OpenCodeService(
        host=endpoint[0],
        port=endpoint[1],
        pid=raw_pid,
        version=expected_version,
        registration_path=path,
        _auth_header=auth_header,
    )
    try:
        status, parsed, _ = _http_json(
            candidate, "GET", "/api/info", deadline=deadline, cancel_evt=cancel_evt
        )
    except OpenCodeCancelled:
        raise
    except (OpenCodeError, TimeoutError):
        return None
    if status != 200 or not isinstance(parsed, dict):
        return None
    if parsed.get("pid") != raw_pid:
        return None
    live_version = str(parsed.get("version") or "").strip()
    if expected_version and live_version and live_version != expected_version:
        return None
    return OpenCodeService(
        host=endpoint[0],
        port=endpoint[1],
        pid=raw_pid,
        version=live_version or expected_version,
        registration_path=path,
        _auth_header=auth_header,
    )


def discover_service(
    state_dir: str = "",
    timeout_s: float = DEFAULT_DISCOVER_TIMEOUT_S,
    cancel_evt: threading.Event | None = None,
) -> OpenCodeService | None:
    """Find and verify a running loopback OpenCode V2 service, or return ``None``."""
    target_dir = state_dir.strip() if state_dir else default_state_dir()
    files = _registration_files(target_dir)
    if not files:
        return None
    deadline = time.monotonic() + max(0.2, float(timeout_s))
    for path in files:
        _check_cancel(cancel_evt)
        if time.monotonic() >= deadline:
            break
        reg = _read_registration(path)
        if reg is None:
            continue
        verified = _verify_registration(reg, path, deadline, cancel_evt)
        if verified is not None:
            return verified
    return None


def _extract_error_message(parsed: Any, raw_text: str) -> str:
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code")
            if msg:
                return str(msg)
        elif isinstance(err, str) and err:
            return err
        msg = parsed.get("message") or parsed.get("code")
        if msg:
            return str(msg)
    return raw_text.strip()[:240]


def _is_untagged_404(status: int, parsed: Any) -> bool:
    """True only for a bare HTTP 404 (route missing), not a structured API error."""
    if status != 404:
        return False
    return not (
        isinstance(parsed, dict)
        and (parsed.get("error") or parsed.get("code") or parsed.get("name"))
    )


def _is_transient_model_error(status: int, parsed: Any, raw_text: str) -> bool:
    if status not in (400, 404, 409, 503):
        return False
    msg = _extract_error_message(parsed, raw_text).lower()
    return any(needle in msg for needle in _TRANSIENT_MODEL_ERRORS)


def _extract_generated_text(parsed: Any) -> str | None:
    if not isinstance(parsed, dict):
        return None
    data = parsed.get("data")
    if isinstance(data, dict):
        nested = data.get("text")
        if isinstance(nested, str):
            return nested
    top = parsed.get("text")
    if isinstance(top, str):
        return top
    return None


def default_model(
    service: OpenCodeService,
    timeout_s: float = 3.0,
    cancel_evt: threading.Event | None = None,
) -> ModelEntry | None:
    """Read ``GET /api/model/default`` from a verified OpenCode V2 service."""
    deadline = time.monotonic() + _clamp_timeout(timeout_s, 3.0)
    status, parsed, raw_text = _http_json(
        service, "GET", "/api/model/default", deadline=deadline, cancel_evt=cancel_evt
    )
    if status != 200:
        msg = _extract_error_message(parsed, raw_text)
        raise OpenCodeError(f"OpenCode /api/model/default failed ({status}): {msg}",
                            status=status)
    item = parsed.get("data") if isinstance(parsed, dict) else None
    if not isinstance(item, dict):
        item = parsed if isinstance(parsed, dict) else None
    if not isinstance(item, dict):
        return None
    model_id = str(item.get("id") or "").strip()
    if not model_id:
        return None
    return ModelEntry(
        id=model_id,
        name=str(item.get("name") or model_id),
        provider_id=str(item.get("providerID") or ""),
        model_id=str(item.get("modelID") or model_id),
        status=str(item.get("status") or ""),
    )


def list_models(
    service: OpenCodeService,
    timeout_s: float = 5.0,
    cancel_evt: threading.Event | None = None,
) -> list[ModelEntry]:
    """Read selectable text-output models from ``GET /api/model``."""
    deadline = time.monotonic() + _clamp_timeout(timeout_s, 5.0)
    status, parsed, raw_text = _http_json(
        service, "GET", "/api/model", deadline=deadline, cancel_evt=cancel_evt
    )
    if status != 200:
        msg = _extract_error_message(parsed, raw_text)
        raise OpenCodeError(f"OpenCode /api/model failed ({status}): {msg}",
                            status=status)
    raw_items: Any = parsed.get("data") if isinstance(parsed, dict) else parsed
    if isinstance(raw_items, dict):
        raw_items = raw_items.get("models") or raw_items.get("items") or []
    if not isinstance(raw_items, list):
        return []
    entries: list[ModelEntry] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if item.get("enabled") is False:
            continue
        model_type = str(item.get("type") or "").strip().lower()
        if model_type and model_type not in ("chat", "text"):
            continue
        catalog_id = str(item.get("id") or "").strip()
        if not catalog_id:
            continue
        entries.append(
            ModelEntry(
                id=catalog_id,
                name=str(item.get("name") or catalog_id),
                provider_id=str(item.get("providerID") or ""),
                model_id=str(item.get("modelID") or catalog_id),
                status=str(item.get("status") or ""),
            )
        )
    return entries


def _parse_model_ref(raw: str) -> dict[str, str] | None:
    """Parse ``providerID/model_id`` into OpenCode V2 ``Model.Ref``."""
    text = raw.strip()
    if not text:
        return None
    if "/" in text:
        provider, model_id = text.split("/", 1)
        provider = provider.strip()
        model_id = model_id.strip()
        if provider and model_id:
            return {"providerID": provider, "id": model_id}
    return None


_PROVIDER_PREFERENCE = ("opencode-go", "openrouter", "opencode")


def _resolve_model_ref(
    service: OpenCodeService,
    model_spec: str,
    deadline: float,
    cancel_evt: threading.Event | None,
) -> dict[str, str] | None:
    """Resolve a user model spec into OpenCode V2 ``{"providerID", "id"}``.

    Accepts ``providerID/id`` directly (including slashes inside ``id``, e.g.
    ``openrouter/meta/muse-ember-1.1``). A bare ``id`` is looked up in
    ``GET /api/model``, preferring ``opencode-go``, ``openrouter``, ``opencode``.
    """
    text = model_spec.strip()
    if not text:
        return None
    parsed = _parse_model_ref(text)
    if parsed is not None:
        return parsed
    remaining = max(1.0, deadline - time.monotonic())
    models = list_models(service, timeout_s=min(5.0, remaining), cancel_evt=cancel_evt)
    matches = [m for m in models if m.id == text and m.provider_id]
    if not matches:
        return None
    matches.sort(
        key=lambda m: (
            _PROVIDER_PREFERENCE.index(m.provider_id)
            if m.provider_id in _PROVIDER_PREFERENCE
            else len(_PROVIDER_PREFERENCE)
        )
    )
    chosen = matches[0]
    return {"providerID": chosen.provider_id, "id": chosen.id}


def generate_text(
    service: OpenCodeService,
    prompt: str,
    *,
    model_id: str = "",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    cancel_evt: threading.Event | None = None,
) -> str:
    """Call OpenCode V2 one-shot text generation within a single deadline."""
    deadline = time.monotonic() + _clamp_timeout(timeout_s)
    payload: dict[str, Any] = {"prompt": prompt}
    selected = model_id.strip()
    if selected:
        model_ref = _resolve_model_ref(service, selected, deadline, cancel_evt)
        if model_ref is None:
            raise OpenCodeError(f"OpenCode model not found: {selected}")
        payload["model"] = model_ref

    last_error = OpenCodeError("OpenCode generation failed")
    for route in GENERATE_ROUTES:
        for attempt in range(2):
            status, parsed, raw_text = _http_json(
                service, "POST", route, payload=payload,
                deadline=deadline, cancel_evt=cancel_evt,
            )
            if status == 200:
                text = _extract_generated_text(parsed)
                if text is None:
                    raise OpenCodeError("OpenCode response missing data.text",
                                        status=status)
                return text
            if _is_untagged_404(status, parsed):
                last_error = OpenCodeError(
                    f"OpenCode route {route} not found", status=404
                )
                break
            if attempt == 0 and _is_transient_model_error(status, parsed, raw_text):
                _sleep_cancelable(RETRY_WAIT_S, deadline, cancel_evt)
                continue
            msg = _extract_error_message(parsed, raw_text)
            raise OpenCodeError(
                f"OpenCode {route} failed ({status}): {msg}", status=status
            )
    raise last_error


def _normalize_vocabulary(vocabulary: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    terms: list[str] = []
    for raw in vocabulary:
        term = str(raw).strip()
        if not term:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= 64:
            break
    return terms


def word_count(text: str) -> int:
    """Count whitespace-separated tokens in ``text``."""
    return len(text.split())


def split_voice_rewrite(text: str) -> tuple[str, str] | None:
    """Split a trailing spoken rewrite command from dictated text.

    Recognizes explicit imperative triggers after punctuation (for example
    ``... . Rewrite this as a bullet list`` or RU ``... . \u041f\u0435\u0440\u0435\u043f\u0438\u0448\u0438 \u044d\u0442\u043e \u043f\u043e\u043a\u043e\u0440\u043e\u0447\u0435``),
    as well as direct prompt-format triggers (for example
    ``... . Turn this into a prompt`` or RU ``... . \u041a\u0430\u043a \u043f\u0440\u043e\u043c\u043f\u0442``).
    Returns ``(body, instruction)`` or ``None`` when no command is present.
    """
    raw = text.strip()
    if not raw:
        return None
    match = _VOICE_REWRITE_RE.match(raw)
    if match is None:
        return None
    body = match.group("body").strip()
    extra = (match.group("inst") or "").strip().rstrip(".!?").strip()
    if not body:
        return None
    if match.group("prompt_trigger"):
        if extra:
            return body, f"{AGENT_PROMPT_INSTRUCTION}\nAdditional user direction: {extra}"
        return body, AGENT_PROMPT_INSTRUCTION
    return body, extra or "Improve clarity and structure."


def load_style_guide(path: str, *, max_bytes: int = MAX_STYLE_BYTES) -> str:
    """Read an optional bounded local style-guide file (fail-open to empty)."""
    target = str(path or "").strip()
    if not target:
        return ""
    expanded = os.path.expanduser(target)
    try:
        st = os.stat(expanded)
    except OSError:
        return ""
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        return ""
    try:
        with open(expanded, "rb") as fh:
            data = fh.read(max(1, int(max_bytes)))
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace").strip()


def _resolve_mode_instruction(mode: str, custom_instruction: str) -> str:
    custom = custom_instruction.strip()
    if custom:
        return custom
    if mode.strip().lower() == "agent_prompt":
        return AGENT_PROMPT_INSTRUCTION
    return DEFAULT_PROMPT


def build_rewrite_prompt(
    text: str,
    *,
    instruction: str = "",
    mode: str = "cleanup",
    style_guide: str = "",
    voice_instruction: str = "",
    app_name: str = "",
    vocabulary: Iterable[str] = (),
) -> str:
    """Build the one-shot prompt sent to OpenCode for dictation cleanup/rewrite."""
    base = _resolve_mode_instruction(mode, instruction)
    parts = [base]
    style_clean = style_guide.strip()
    if style_clean:
        parts.append("Writing style instructions:\n" + style_clean)
    app_clean = app_name.strip()
    if app_clean:
        parts.append(f"Target application: {app_clean}.")
    terms = _normalize_vocabulary(vocabulary)
    if terms:
        parts.append("Preferred spellings: " + ", ".join(terms) + ".")
    voice_clean = voice_instruction.strip()
    if voice_clean:
        parts.append(
            "One-shot rewrite instruction from the user:\n"
            + voice_clean
            + "\nReturn only the rewritten text, no commentary."
        )
    parts.append("Dictation:\n" + text)
    return "\n\n".join(parts)


def _strip_outer_quotes(text: str) -> str:
    cleaned = text.strip()
    if len(cleaned) >= 2 and (
        (cleaned[0] == '"' and cleaned[-1] == '"')
        or (cleaned[0] == "\u00ab" and cleaned[-1] == "\u00bb")
    ):
        return cleaned[1:-1].strip()
    return cleaned


def _profile_flag(profile: dict[str, Any] | None, key: str, default: bool) -> bool:
    if isinstance(profile, dict) and isinstance(profile.get(key), bool):
        return bool(profile[key])
    return default


def rewrite_dictation(
    text: str,
    cfg: dict[str, Any],
    *,
    profile: dict[str, Any] | None = None,
    vocabulary: Iterable[str] = (),
    cancel_evt: threading.Event | None = None,
    log: Any = None,
) -> tuple[str, bool]:
    """Optionally rewrite finished dictation text through a running OpenCode V2 service.

    Returns ``(text, changed)``. Always fails open to ``(original_text, False)``
    when disabled, cancelled, timed out, or when OpenCode is not running.
    """
    if not text or not text.strip():
        return text, False
    enabled = _profile_flag(
        profile, "opencode_enabled", bool(cfg.get("opencode_enabled", False))
    )
    if not enabled:
        return text, False
    if cancel_evt is not None and cancel_evt.is_set():
        return text, False

    timeout_s = _clamp_timeout(cfg.get("opencode_timeout_s", DEFAULT_TIMEOUT_S))
    state_dir = str(cfg.get("opencode_state_dir") or "").strip()
    model_id = str(
        (profile.get("opencode_model") if isinstance(profile, dict) else "")
        or cfg.get("opencode_model")
        or ""
    ).strip()
    mode = str(
        (profile.get("opencode_mode") if isinstance(profile, dict) else "")
        or cfg.get("opencode_mode")
        or "cleanup"
    ).strip().lower()
    if mode not in OPENCODE_MODES:
        mode = "cleanup"
    instruction = str(
        (profile.get("opencode_prompt") if isinstance(profile, dict) else "")
        or cfg.get("opencode_prompt")
        or ""
    ).strip()
    app_name = str(profile.get("name") or "") if isinstance(profile, dict) else ""
    vocab: Iterable[str] = vocabulary if cfg.get("opencode_send_vocabulary", True) else ()

    # Voice-triggered one-shot rewrite ("... . Rewrite this shorter").
    body_text = text
    voice_inst = ""
    if bool(cfg.get("opencode_voice_rewrite", True)):
        split = split_voice_rewrite(text)
        if split is not None:
            body_text, voice_inst = split
            if log is not None:
                log.info("OpenCode voice rewrite command detected")

    # Short dictations skip OpenCode for instant paste unless an
    # explicit voice rewrite command was spoken.
    try:
        min_words = max(0, int(cfg.get("opencode_min_words", DEFAULT_MIN_WORDS)))
    except (TypeError, ValueError):
        min_words = DEFAULT_MIN_WORDS
    if not voice_inst and min_words > 0 and word_count(text) < min_words:
        if log is not None:
            log.info(
                "OpenCode rewrite skipped: short dictation (%d < %d words)",
                word_count(text),
                min_words,
            )
        return text, False

    # Optional bounded local writing-style guide file.
    style_path = str(
        (profile.get("opencode_style_file") if isinstance(profile, dict) else "")
        or cfg.get("opencode_style_file")
        or ""
    ).strip()
    style_guide = load_style_guide(style_path)

    try:
        discover_budget = min(DEFAULT_DISCOVER_TIMEOUT_S, timeout_s)
        service = discover_service(
            state_dir=state_dir, timeout_s=discover_budget, cancel_evt=cancel_evt
        )
        if service is None:
            if log is not None:
                log.info("OpenCode rewrite skipped: service is not running")
            return text, False
        prompt = build_rewrite_prompt(
            body_text,
            instruction=instruction,
            mode=mode,
            style_guide=style_guide,
            voice_instruction=voice_inst,
            app_name=app_name,
            vocabulary=vocab,
        )
        rewritten = generate_text(
            service, prompt, model_id=model_id,
            timeout_s=timeout_s, cancel_evt=cancel_evt,
        )
    except OpenCodeCancelled:
        if log is not None:
            log.info("OpenCode rewrite cancelled")
        return text, False
    except (OpenCodeError, TimeoutError) as exc:
        if log is not None:
            log.warning("OpenCode rewrite failed: %s", exc)
        return text, False

    cleaned = _strip_outer_quotes(rewritten)
    if not cleaned:
        if log is not None:
            log.warning("OpenCode rewrite returned empty text; keeping original")
        return text, False
    return cleaned, cleaned != text


def _extract_assistant_text(parsed: Any) -> str | None:
    """Return text from the latest completed assistant message in a session.

    Returns ``None`` while the latest assistant message has not completed yet,
    and ``""`` when it completed with no text content so polling stops at once.
    """
    items: Any = parsed.get("data") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        return None
    for msg in reversed(items):
        if not isinstance(msg, dict) or msg.get("type") != "assistant":
            continue
        timing = msg.get("time")
        if not isinstance(timing, dict) or not timing.get("completed"):
            return None
        content = msg.get("content")
        if not isinstance(content, list):
            return ""
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                val = block.get("text")
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
        return "\n".join(parts) if parts else ""
    return None


def _delete_session_quiet(service: OpenCodeService, session_id: str) -> None:
    if not session_id:
        return
    with contextlib.suppress(OpenCodeError, TimeoutError, OSError):
        _http_json(
            service,
            "DELETE",
            f"/api/session/{urllib.parse.quote(session_id, safe='')}",
            deadline=time.monotonic() + 3.0,
        )


def analyze_image(
    service: OpenCodeService,
    image_bytes: bytes,
    prompt: str,
    *,
    mime: str = "image/png",
    filename: str = "capture.png",
    model_id: str = "",
    timeout_s: float = DEFAULT_VISION_TIMEOUT_S,
    poll_s: float = DEFAULT_VISION_POLL_S,
    cancel_evt: threading.Event | None = None,
) -> str:
    """Analyze an image through OpenCode V2's session API and delete the session.

    Uses ``POST /api/session`` (pinning ``model`` as ``Model.Ref`` when set),
    ``POST /api/session/{id}/prompt`` with ``files[0].uri`` data URL, and polls
    ``GET /api/session/{id}/message`` until the assistant completes.
    """
    if not image_bytes:
        raise OpenCodeError("OpenCode vision image is empty")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise OpenCodeError(
            f"OpenCode vision image exceeds {MAX_IMAGE_BYTES} bytes"
        )
    deadline = time.monotonic() + _clamp_timeout(timeout_s, DEFAULT_VISION_TIMEOUT_S)
    session_payload: dict[str, Any] = {"title": "VibeForma Annotate"}
    selected = model_id.strip()
    if selected:
        model_ref = _resolve_model_ref(service, selected, deadline, cancel_evt)
        if model_ref is None:
            raise OpenCodeError(f"OpenCode model not found: {selected}")
        session_payload["model"] = model_ref

    status, parsed, raw_text = _http_json(
        service,
        "POST",
        "/api/session",
        payload=session_payload,
        deadline=deadline,
        cancel_evt=cancel_evt,
    )
    if status not in (200, 201):
        msg = _extract_error_message(parsed, raw_text)
        raise OpenCodeError(f"OpenCode /api/session failed ({status}): {msg}", status=status)
    data_obj = parsed.get("data") if isinstance(parsed, dict) else None
    if not isinstance(data_obj, dict):
        data_obj = parsed if isinstance(parsed, dict) else None
    raw_sid = data_obj.get("id") if isinstance(data_obj, dict) else None
    session_id = raw_sid.strip() if isinstance(raw_sid, str) else ""
    if not session_id:
        raise OpenCodeError("OpenCode /api/session response missing id", status=status)

    quoted_sid = urllib.parse.quote(session_id, safe="")
    try:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{mime};base64,{b64}"
        prompt_payload: dict[str, Any] = {
            "text": prompt,
            "files": [{"uri": data_url, "mime": mime, "name": filename}],
        }
        status, parsed, raw_text = _http_json(
            service,
            "POST",
            f"/api/session/{quoted_sid}/prompt",
            payload=prompt_payload,
            deadline=deadline,
            cancel_evt=cancel_evt,
        )
        if status not in (200, 201, 202):
            msg = _extract_error_message(parsed, raw_text)
            raise OpenCodeError(
                f"OpenCode session prompt failed ({status}): {msg}", status=status
            )

        wait_step = max(0.05, min(float(poll_s), 2.0))
        while True:
            _sleep_cancelable(wait_step, deadline, cancel_evt)
            status, parsed, raw_text = _http_json(
                service,
                "GET",
                f"/api/session/{quoted_sid}/message",
                deadline=deadline,
                cancel_evt=cancel_evt,
            )
            if status != 200:
                msg = _extract_error_message(parsed, raw_text)
                raise OpenCodeError(
                    f"OpenCode session messages failed ({status}): {msg}", status=status
                )
            text = _extract_assistant_text(parsed)
            if text is not None:
                return text
    finally:
        _delete_session_quiet(service, session_id)


def build_vision_prompt(
    dictation_text: str = "",
    *,
    instruction: str = "",
    window_title: str = "",
    box: tuple[int, int, int, int] | None = None,
) -> str:
    """Build the prompt sent alongside an annotated screenshot."""
    parts = [instruction.strip() or DEFAULT_VISION_PROMPT]
    win = window_title.strip()
    if win:
        parts.append(f'Active window: "{win}".')
    if box is not None:
        left, top, right, bottom = box
        parts.append(
            f"Highlighted region pixels: ({left},{top})-({right},{bottom})."
        )
    text = dictation_text.strip()
    if text:
        parts.append("User dictation:\n" + text)
    return "\n\n".join(parts)


def describe_annotated_dictation(
    image_bytes: bytes,
    dictation_text: str,
    cfg: dict[str, Any],
    *,
    window_title: str = "",
    box: tuple[int, int, int, int] | None = None,
    instruction: str = "",
    cancel_evt: threading.Event | None = None,
    log: Any = None,
) -> tuple[str, bool]:
    """Briefly describe an annotated screenshot via OpenCode V2 (fail-open).

    Returns ``(summary, ok)``. Always returns ``("", False)`` when disabled,
    OpenCode is not running, cancelled, timed out, or on API error.
    """
    if not image_bytes:
        return "", False
    if not cfg.get("annotate_use_opencode_vision", False):
        return "", False
    if cancel_evt is not None and cancel_evt.is_set():
        return "", False
    timeout_s = _clamp_timeout(cfg.get("opencode_vision_timeout_s", DEFAULT_VISION_TIMEOUT_S),
                               DEFAULT_VISION_TIMEOUT_S)
    state_dir = str(cfg.get("opencode_state_dir") or "").strip()
    model_id = str(cfg.get("opencode_model") or "").strip()
    try:
        service = discover_service(
            state_dir=state_dir,
            timeout_s=min(DEFAULT_DISCOVER_TIMEOUT_S, timeout_s),
            cancel_evt=cancel_evt,
        )
        if service is None:
            if log is not None:
                log.info("OpenCode vision skipped: service is not running")
            return "", False
        prompt = build_vision_prompt(
            dictation_text,
            instruction=instruction,
            window_title=window_title,
            box=box,
        )
        summary = analyze_image(
            service,
            image_bytes,
            prompt,
            model_id=model_id,
            timeout_s=timeout_s,
            cancel_evt=cancel_evt,
        )
    except OpenCodeCancelled:
        if log is not None:
            log.info("OpenCode vision cancelled")
        return "", False
    except (OpenCodeError, TimeoutError) as exc:
        if log is not None:
            log.warning("OpenCode vision failed: %s", exc)
        return "", False
    cleaned = summary.strip()
    return (cleaned, True) if cleaned else ("", False)
