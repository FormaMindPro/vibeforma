"""MCP server over stdio: the local HTTP API and read-only meeting store.

The server speaks newline-delimited JSON-RPC 2.0, the MCP stdio transport,
and writes protocol messages to stdout only. It finds the running service
through location.json in %LOCALAPPDATA%\\VibeForma and reads the token from
the config file that location.json names. No network listener is opened:
the service stays loopback-only. Meeting tools read directly from the local
meetings directory and work even when the VibeForma service is not running.
"""
from __future__ import annotations

import importlib
import io
import ipaddress
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Any, NamedTuple, TextIO

import config
import meeting_notes
import meetings
from config import VERSION

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
SERVER_NAME = "vibeforma"
TOKEN_HEADER = "X-VibeForma-Token"  # noqa: S105 - a header name
DEFAULT_TIMEOUT_S = 3600
POLL_INTERVAL_S = 1.0
FILE_FORMATS = ("txt", "json", "srt", "vtt")
ENDED_STATES = ("error", "cancelled", "skipped")
ALLOWED_SCHEME = "http"
ALLOWED_HOST = "127.0.0.1"
MEETING_SPEAKERS = ("you", "them", "all")
DEFAULT_MEETINGS_LIMIT = 20
MAX_MEETINGS_LIMIT = 200
DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 100
DEFAULT_TRANSCRIPT_MAX_CHARS = 4000
MAX_SNIPPET_CHARS = 240
_SAFE_MEETING_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_QUOTED_PHRASE_RE = re.compile(r'"([^"]+)"')
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ServiceError(RuntimeError):
    """The local service cannot serve a request."""


class Service(NamedTuple):
    """Where the running service listens and which token it expects."""

    base_url: str
    token: str


TOOLS: list[dict[str, Any]] = [
    {
        "name": "vibeforma_capabilities",
        "description": (
            "Report the local VibeForma transcriber: models, languages, "
            "output formats and limits."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "vibeforma_transcribe_file",
        "description": (
            "Transcribe one local audio or video file through the running "
            "VibeForma service and return the text. Long files are queued "
            "and polled until the job finishes. The job writes no file: a "
            "second run over the same source cannot fail on an existing "
            "output."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute path to a local media file.",
                },
                "language": {
                    "type": "string",
                    "description": "Language code; empty follows the service.",
                },
                "format": {
                    "type": "string",
                    "enum": list(FILE_FORMATS),
                    "description": (
                        "Format the returned text is rendered in; txt by "
                        "default. The job writes no file next to the source."
                    ),
                },
                "prompt": {
                    "type": "string",
                    "maxLength": 1024,
                    "description": (
                        "Recognition hint for this file (names, terms, "
                        "punctuation). Empty follows the service config."
                    ),
                },
                "word_timestamps": {
                    "type": "boolean",
                    "description": (
                        "Return word-level timestamps and probabilities in "
                        "the JSON result."
                    ),
                },
                "clip_timestamps": {
                    "type": "string",
                    "description": (
                        "Only transcribe this time range: start,end in "
                        "seconds, comma-separated pairs. Empty means the "
                        "whole file."
                    ),
                },
                "timeout_s": {
                    "type": "integer",
                    "description": "How long to wait for the job, seconds.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vibeforma_job_status",
        "description": (
            "Read the state of a queued or running transcription job, "
            "including its applied prompt, word_timestamps and "
            "clip_timestamps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "The job id returned by the service.",
                },
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vibeforma_meetings_list",
        "description": (
            "Read-only list of local recorded meetings, newest first. Works "
            "even when the VibeForma service is not running."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_MEETINGS_LIMIT,
                    "description": (
                        "Maximum number of meetings to return (default 20)."
                    ),
                },
                "since": {
                    "type": ["string", "number"],
                    "description": (
                        "Only include meetings started at or after this Unix "
                        "timestamp or ISO 8601 date/datetime."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibeforma_meeting_search",
        "description": (
            "Read-only search across local meeting transcripts and saved "
            "notes. Supports case-insensitive terms and quoted exact phrases."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Search query; wrap exact phrases in double quotes."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_SEARCH_LIMIT,
                    "description": (
                        "Maximum number of matching hits to return (default 20)."
                    ),
                },
                "since": {
                    "type": ["string", "number"],
                    "description": (
                        "Only search meetings started at or after this Unix "
                        "timestamp or ISO 8601 date/datetime."
                    ),
                },
                "until": {
                    "type": ["string", "number"],
                    "description": (
                        "Only search meetings started at or before this Unix "
                        "timestamp or ISO 8601 date/datetime."
                    ),
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vibeforma_meeting_transcript",
        "description": (
            "Read-only paginated access to a meeting transcript. Uses "
            "cursor-based pagination so long transcripts are never silently "
            "truncated."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "meeting_id": {
                    "type": "string",
                    "description": "The meeting identifier.",
                },
                "start_s": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Optional range start time in seconds.",
                },
                "end_s": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Optional range end time in seconds.",
                },
                "speaker": {
                    "type": "string",
                    "enum": list(MEETING_SPEAKERS),
                    "description": (
                        "Filter by speaker stream: you, them, or all (default)."
                    ),
                },
                "max_chars": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Soft character budget per page (default 4000). A "
                        "single segment longer than max_chars is still "
                        "returned in full."
                    ),
                },
                "cursor": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Segment offset to start reading from (default 0). "
                        "Pass next_cursor from the previous response."
                    ),
                },
            },
            "required": ["meeting_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vibeforma_meeting_notes",
        "description": (
            "Read-only fetch of persisted notes.json for a meeting. Never "
            "regenerates or writes notes; returns null when absent."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "meeting_id": {
                    "type": "string",
                    "description": "The meeting identifier.",
                },
            },
            "required": ["meeting_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vibeforma_meeting_chapters",
        "description": (
            "Read-only list of meeting chapters from persisted notes.json, or "
            "computed in memory without writing anything to disk."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "meeting_id": {
                    "type": "string",
                    "description": "The meeting identifier.",
                },
            },
            "required": ["meeting_id"],
            "additionalProperties": False,
        },
    },
]


def default_location_path() -> str:
    """The one path a local agent reads without scanning the machine."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or ""
    if not base:
        return ""
    return os.path.join(base, "VibeForma", "location.json")


def load_location(path: str | None = None) -> dict[str, Any]:
    """Read location.json; a missing or broken file is a named refusal."""
    target = path or default_location_path()
    if not target:
        raise ServiceError("LOCALAPPDATA is not set; cannot find VibeForma")
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as error:
        raise ServiceError(f"VibeForma location file is missing: {target}") from error
    except ValueError as error:
        raise ServiceError(f"VibeForma location file is broken: {target}") from error
    if not isinstance(data, dict):
        raise ServiceError("VibeForma location file has an unexpected shape")
    return dict(data)


def load_service(path: str | None = None) -> Service:
    """Read the endpoint and the token of the running service."""
    location = load_location(path)
    api = str(location.get("api") or "")
    if api != "on":
        raise ServiceError("the local API is off; enable it in Settings")
    try:
        port = int(location.get("port") or 0)
    except (TypeError, ValueError) as error:
        raise ServiceError("location.json carries no port") from error
    if port <= 0:
        raise ServiceError("location.json carries no port")
    config_path = str(location.get("config") or "")
    if not config_path:
        raise ServiceError("location.json names no config file")
    try:
        with open(config_path, encoding="utf-8") as handle:
            config = json.load(handle)
    except OSError as error:
        raise ServiceError(f"VibeForma config is unreadable: {config_path}") from error
    except ValueError as error:
        raise ServiceError(f"VibeForma config is broken: {config_path}") from error
    token = str(config.get("http_token") or "") if isinstance(config, dict) else ""
    if not token:
        raise ServiceError("the API token is empty; restart VibeForma with the API on")
    return Service(f"http://127.0.0.1:{port}", token)


def validated_url(service: Service, path: str) -> str:
    """Pin the request to this machine's loopback endpoint, nothing else.

    location.json is a local file, but the server still refuses anything that
    is not plain http on the literal loopback address: a tampered file can
    change the port, never the destination class.
    """
    parsed = urllib.parse.urlsplit(service.base_url)
    if parsed.scheme != ALLOWED_SCHEME:
        raise ServiceError("only http is allowed")
    if parsed.username or parsed.password:
        raise ServiceError("credentials in the URL are not allowed")
    host = parsed.hostname or ""
    try:
        address = ipaddress.ip_address(host)
    except ValueError as error:
        raise ServiceError("the endpoint host must be a literal IP") from error
    if not address.is_loopback or str(address) != ALLOWED_HOST:
        raise ServiceError("only the loopback endpoint is allowed")
    try:
        port = parsed.port
    except ValueError as error:
        raise ServiceError("the endpoint port is invalid") from error
    if port is None or not 1 <= port <= 65535:
        raise ServiceError("the endpoint port is invalid")
    if not path.startswith("/") or path.startswith("//"):
        raise ServiceError("the request path must be a single absolute path")
    return f"{ALLOWED_SCHEME}://{ALLOWED_HOST}:{port}{path}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: the service never sends one, a tampered one is not
    followed to another host."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> Any:
        raise ServiceError("redirects are not allowed")


def api_request(service: Service, method: str, path: str,
                payload: dict[str, Any] | None = None,
                timeout: float = 30.0) -> tuple[int, bytes]:
    """One request to the validated loopback endpoint; status is returned."""
    data = None
    headers = {TOKEN_HEADER: service.token}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(  # noqa: S310 - the URL passed validated_url
        validated_url(service, path), data=data,
        headers=headers, method=method)
    # An empty ProxyHandler keeps the loopback call out of any proxy the
    # environment or the registry names: the token must never leave the host.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         _NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return int(error.code), error.read()
    except (urllib.error.URLError, OSError) as error:
        raise ServiceError(f"VibeForma does not answer: {error}") from error


def api_json(service: Service, method: str, path: str,
             payload: dict[str, Any] | None = None,
             timeout: float = 30.0) -> dict[str, Any]:
    """A request whose body must be a JSON object with a 2xx status."""
    status, body = api_request(service, method, path, payload, timeout)
    if not 200 <= status < 300:
        detail = body[:200].decode("utf-8", "replace")
        raise ServiceError(f"VibeForma answered {status}: {detail}")
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError as error:
        raise ServiceError("VibeForma returned invalid JSON") from error
    if not isinstance(data, dict):
        return {"value": data}
    return data


def tool_capabilities(service: Service) -> dict[str, Any]:
    """GET /capabilities: what the service can do right now."""
    return api_json(service, "GET", "/capabilities")


def _json_bool(value: Any) -> bool | None:
    """A JSON flag: a bool stays as it is, a string is read like a form one.

    Mirrors the HTTP API's coercion: true/1/yes/on are true, "false"/"0"/"no"
    are false, an absent value stays None so the configured default applies;
    bool("false") used to turn the flag on against the argument.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def tool_transcribe(service: Service, path: str, language: str = "",
                    fmt: str = "txt",
                    timeout_s: float = DEFAULT_TIMEOUT_S,
                    poll_s: float = POLL_INTERVAL_S,
                    prompt: str = "",
                    word_timestamps: bool | None = False,
                    clip_timestamps: str = "") -> dict[str, Any]:
    """Queue a file, wait for the job and return its rendered text.

    No output format is requested: a sidecar would land next to the source
    and collide with an existing file only after the whole transcription
    (the local API never reads force or out), while /jobs/<id>/result renders
    the text from the job segments without writing anything.
    """
    if fmt not in FILE_FORMATS:
        raise ServiceError("format must be txt, json, srt or vtt")
    request: dict[str, Any] = {"path": path, "language": language,
                               "formats": []}
    if prompt:
        request["prompt"] = prompt
    if word_timestamps is not None:
        request["word_timestamps"] = bool(word_timestamps)
    if clip_timestamps:
        request["clip_timestamps"] = clip_timestamps
    created = api_json(service, "POST", "/jobs", request)
    job_id = str(created.get("job_id") or "")
    if not job_id:
        raise ServiceError("VibeForma did not return a job id")
    quoted = urllib.parse.quote(job_id, safe="")
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    status = created
    while time.monotonic() < deadline:
        status = api_json(service, "GET", "/jobs/" + quoted)
        state = str(status.get("state") or "")
        if state == "done":
            break
        if state in ENDED_STATES:
            raise ServiceError(
                f"job {job_id} ended as {state}: {status.get('error') or ''}")
        time.sleep(poll_s)
    else:
        raise ServiceError(f"job {job_id} did not finish in {int(timeout_s)} s")
    query = urllib.parse.urlencode({"format": fmt})
    result_status, result_body = api_request(
        service, "GET", f"/jobs/{quoted}/result?{query}", timeout=30.0)
    if result_status != 200:
        raise ServiceError(f"VibeForma answered {result_status} for the job result")
    return {
        "job_id": job_id,
        "state": "done",
        "format": fmt,
        "text": result_body.decode("utf-8", "replace"),
    }


def tool_job_status(service: Service, job_id: str) -> dict[str, Any]:
    """GET /jobs/<id>: the live state of one job."""
    quoted = urllib.parse.quote(job_id, safe="")
    return api_json(service, "GET", "/jobs/" + quoted)


def load_meetings_dir(location_path: str | None = None) -> str:
    """Resolve the local meetings folder without requiring the service."""
    cfg: dict[str, Any] | None = None
    target = location_path or default_location_path()
    if target and os.path.isfile(target):
        try:
            with open(target, encoding="utf-8") as handle:
                location = json.load(handle)
        except (OSError, ValueError):
            location = None
        if isinstance(location, dict):
            config_path = str(location.get("config") or "")
            if config_path and os.path.isfile(config_path):
                try:
                    with open(config_path, encoding="utf-8") as handle:
                        loaded = json.load(handle)
                except (OSError, ValueError):
                    loaded = None
                if isinstance(loaded, dict):
                    cfg = loaded
    if cfg is None:
        cfg = config.load()
    return str(meetings.meetings_dir(cfg))


def _parse_int(
    value: Any,
    default: int,
    *,
    name: str,
    minimum: int,
    maximum: int | None = None,
) -> int:
    """Parse an integer argument strictly and enforce bounds."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ServiceError(f"{name} must be an integer")
    if isinstance(value, float) and not value.is_integer():
        raise ServiceError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as error:
        raise ServiceError(f"{name} must be an integer") from error
    if parsed < minimum:
        raise ServiceError(f"{name} must be >= {minimum}")
    if maximum is not None and parsed > maximum:
        return maximum
    return parsed


def _parse_float_opt(value: Any, *, name: str) -> float | None:
    """Parse an optional non-negative float argument."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ServiceError(f"{name} must be a number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as error:
        raise ServiceError(f"{name} must be a number") from error
    if not math.isfinite(parsed):
        raise ServiceError(f"{name} must be a finite number")
    if parsed < 0:
        raise ServiceError(f"{name} must be >= 0")
    return parsed


def _parse_timestamp(value: Any, *, end_of_day: bool = False) -> float | None:
    """Parse a Unix timestamp or ISO 8601 date/datetime into epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ServiceError("invalid timestamp")
    if isinstance(value, (int, float)):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ServiceError("invalid timestamp")
        return parsed
    raw = str(value).strip()
    if not raw:
        return None
    try:
        parsed = float(raw)
    except ValueError:
        pass
    else:
        if not math.isfinite(parsed):
            raise ServiceError(f"invalid timestamp: {raw}")
        return parsed
    if _ISO_DATE_RE.match(raw):
        try:
            dt = datetime.strptime(raw, "%Y-%m-%d")
        except ValueError as error:
            raise ServiceError(f"invalid timestamp: {raw}") from error
        if end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return dt.timestamp()
    iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as error:
        raise ServiceError(f"invalid timestamp: {raw}") from error
    return dt.timestamp()


def _resolve_meeting_folder(store: meetings.MeetingStore, meeting_id: str) -> str:
    """Validate meeting_id against path traversal and resolve its folder."""
    raw = meeting_id.strip()
    if not raw or not _SAFE_MEETING_ID_RE.match(raw):
        raise ServiceError(f"invalid meeting_id: {meeting_id}")
    folder = store._folder_for_id(raw)
    if folder is None:
        raise ServiceError(f"unknown meeting: {raw}")
    real_root = os.path.realpath(store.root_dir)
    real_folder = os.path.realpath(folder)
    if (
        os.path.commonpath([real_root, real_folder]) != real_root
        or real_folder == real_root
    ):
        raise ServiceError(f"invalid meeting_id: {meeting_id}")
    if not os.path.isfile(os.path.join(folder, "meta.json")):
        raise ServiceError(f"unknown meeting: {raw}")
    return str(folder)


def _count_segments(folder: str) -> int:
    """Count valid transcript segments in a meeting folder without writing."""
    tr_path = os.path.join(folder, "transcript.jsonl")
    if not os.path.isfile(tr_path):
        return 0
    count = 0
    try:
        with open(tr_path, encoding="utf-8") as handle:
            for line in handle:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and str(item.get("text") or "").strip():
                    count += 1
    except OSError:
        return 0
    return count


def _parse_search_terms(query: str) -> list[str]:
    """Split query into casefolded quoted exact phrases and plain terms."""
    terms: list[str] = []
    seen: set[str] = set()
    for phrase in _QUOTED_PHRASE_RE.findall(query):
        cleaned = phrase.strip().casefold()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            terms.append(cleaned)
    remainder = _QUOTED_PHRASE_RE.sub(" ", query).replace('"', " ")
    for token in remainder.split():
        cleaned = token.strip().casefold()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            terms.append(cleaned)
    return terms


def _make_snippet(text: str, terms: list[str], max_chars: int = MAX_SNIPPET_CHARS) -> str:
    """Return a concise excerpt centered around the first matching term."""
    clean = " ".join(text.split())
    if len(clean) <= max_chars:
        return clean
    low = clean.casefold()
    pos = -1
    for term in terms:
        idx = low.find(term)
        if idx != -1 and (pos == -1 or idx < pos):
            pos = idx
    if pos < 0:
        return clean[: max_chars - 1].rstrip() + "..."
    half = max_chars // 2
    start = max(0, pos - half)
    end = min(len(clean), start + max_chars)
    start = max(0, end - max_chars)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    return f"{prefix}{clean[start:end].strip()}{suffix}"


def _try_external_meeting_search(
    root_dir: str,
    query: str,
    *,
    limit: int,
    since_ts: float | None,
    until_ts: float | None,
) -> dict[str, Any] | None:
    """Delegate to optional meeting_search module when available at runtime."""
    try:
        module = importlib.import_module("meeting_search")
    except ImportError:
        return None
    fn = getattr(module, "search_meetings", None)
    if not callable(fn):
        return None
    raw = fn(root_dir, query, limit=limit, since=since_ts, until=until_ts)
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        serialized: list[Any] = []
        for item in raw:
            if is_dataclass(item) and not isinstance(item, type):
                serialized.append(asdict(item))
            else:
                serialized.append(item)
        return {
            "query": query,
            "results": serialized,
            "total_matches": len(serialized),
        }
    return None


def tool_meetings_list(
    root_dir: str,
    *,
    limit: int = DEFAULT_MEETINGS_LIMIT,
    since: Any = None,
) -> dict[str, Any]:
    """List local recorded meetings newest first without modifying disk."""
    safe_limit = _parse_int(
        limit,
        DEFAULT_MEETINGS_LIMIT,
        name="limit",
        minimum=1,
        maximum=MAX_MEETINGS_LIMIT,
    )
    since_ts = _parse_timestamp(since, end_of_day=False)
    store = meetings.MeetingStore(root_dir)
    records = store.list_meetings()
    if since_ts is not None:
        records = [rec for rec in records if rec.started_at >= since_ts]
    total = len(records)
    summaries: list[dict[str, Any]] = []
    for rec in records[:safe_limit]:
        summaries.append({
            "meeting_id": rec.meeting_id,
            "title": rec.title,
            "started_at": rec.started_at,
            "ended_at": rec.ended_at,
            "segment_count": _count_segments(rec.folder),
            "has_notes": os.path.isfile(os.path.join(rec.folder, "notes.json")),
        })
    return {"meetings": summaries, "total": total}


def tool_meeting_search(
    root_dir: str,
    query: str,
    *,
    limit: int = DEFAULT_SEARCH_LIMIT,
    since: Any = None,
    until: Any = None,
) -> dict[str, Any]:
    """Search transcripts and saved notes across local meetings."""
    cleaned_query = query.strip()
    if not cleaned_query:
        raise ServiceError("query is required")
    safe_limit = _parse_int(
        limit,
        DEFAULT_SEARCH_LIMIT,
        name="limit",
        minimum=1,
        maximum=MAX_SEARCH_LIMIT,
    )
    since_ts = _parse_timestamp(since, end_of_day=False)
    until_ts = _parse_timestamp(until, end_of_day=True)
    if since_ts is not None and until_ts is not None and until_ts < since_ts:
        raise ServiceError("until must be >= since")

    delegated = _try_external_meeting_search(
        root_dir,
        cleaned_query,
        limit=safe_limit,
        since_ts=since_ts,
        until_ts=until_ts,
    )
    if delegated is not None:
        return delegated

    terms = _parse_search_terms(cleaned_query)
    if not terms:
        raise ServiceError("query is required")

    store = meetings.MeetingStore(root_dir)
    results: list[dict[str, Any]] = []
    total_matches = 0
    for rec in store.list_meetings():
        if since_ts is not None and rec.started_at < since_ts:
            continue
        if until_ts is not None and rec.started_at > until_ts:
            continue
        notes = meeting_notes.load_notes(rec.folder)
        if notes is not None:
            notes_blob = f"{notes.title} {notes.summary}".strip()
            if notes_blob and all(term in notes_blob.casefold() for term in terms):
                total_matches += 1
                if len(results) < safe_limit:
                    results.append({
                        "meeting_id": rec.meeting_id,
                        "title": rec.title or notes.title,
                        "started_at": rec.started_at,
                        "source": "notes",
                        "snippet": _make_snippet(notes_blob, terms),
                    })
            for chapter in notes.chapters:
                ch_blob = f"{chapter.title}: {chapter.summary}".strip(": ")
                if ch_blob and all(term in ch_blob.casefold() for term in terms):
                    total_matches += 1
                    if len(results) < safe_limit:
                        results.append({
                            "meeting_id": rec.meeting_id,
                            "title": rec.title or notes.title,
                            "started_at": rec.started_at,
                            "source": "notes",
                            "start_s": round(chapter.start_s, 3),
                            "end_s": round(chapter.end_s, 3),
                            "snippet": _make_snippet(ch_blob, terms),
                        })
        full = store.load_meeting(rec.meeting_id)
        if full is None:
            continue
        for seg in full.segments:
            low = seg.text.casefold()
            if all(term in low for term in terms):
                total_matches += 1
                if len(results) < safe_limit:
                    results.append({
                        "meeting_id": rec.meeting_id,
                        "title": full.title,
                        "started_at": full.started_at,
                        "source": "transcript",
                        "speaker": seg.speaker,
                        "start_s": round(seg.start_s, 3),
                        "end_s": round(seg.end_s, 3),
                        "snippet": _make_snippet(seg.text, terms),
                    })
    return {
        "query": cleaned_query,
        "results": results,
        "total_matches": total_matches,
        "has_more": total_matches > len(results),
    }


def tool_meeting_transcript(
    root_dir: str,
    meeting_id: str,
    *,
    start_s: Any = None,
    end_s: Any = None,
    speaker: str = "all",
    max_chars: Any = DEFAULT_TRANSCRIPT_MAX_CHARS,
    cursor: Any = 0,
) -> dict[str, Any]:
    """Read a meeting transcript page using cursor-based pagination."""
    store = meetings.MeetingStore(root_dir)
    _resolve_meeting_folder(store, meeting_id)
    role = (speaker or "all").strip().lower()
    if role not in MEETING_SPEAKERS:
        raise ServiceError("speaker must be you, them, or all")
    start_val = _parse_float_opt(start_s, name="start_s")
    end_val = _parse_float_opt(end_s, name="end_s")
    if start_val is not None and end_val is not None and end_val < start_val:
        raise ServiceError("end_s must be >= start_s")
    char_budget = _parse_int(
        max_chars,
        DEFAULT_TRANSCRIPT_MAX_CHARS,
        name="max_chars",
        minimum=1,
    )
    offset = _parse_int(cursor, 0, name="cursor", minimum=0)

    record = store.load_meeting(meeting_id.strip())
    if record is None:
        raise ServiceError(f"unknown meeting: {meeting_id.strip()}")

    filtered: list[meetings.MeetingSegment] = []
    for seg in record.segments:
        if role != "all" and seg.speaker != role:
            continue
        if start_val is not None and seg.end_s < start_val:
            continue
        if end_val is not None and seg.start_s > end_val:
            continue
        filtered.append(seg)

    total_segments = len(filtered)
    page_segments: list[dict[str, Any]] = []
    lines: list[str] = []
    used_chars = 0
    idx = offset
    while idx < total_segments:
        seg = filtered[idx]
        line = f"[{meetings.format_clock(seg.start_s)}] {seg.speaker}: {seg.text}"
        added_chars = len(line) + (1 if lines else 0)
        if lines and used_chars + added_chars > char_budget:
            break
        lines.append(line)
        used_chars += added_chars
        page_segments.append({
            "speaker": seg.speaker,
            "start_s": round(seg.start_s, 3),
            "end_s": round(seg.end_s, 3),
            "text": seg.text,
        })
        idx += 1

    has_more = idx < total_segments
    return {
        "meeting_id": record.meeting_id,
        "title": record.title,
        "segments": page_segments,
        "text": "\n".join(lines),
        "cursor": offset,
        "next_cursor": idx if has_more else None,
        "total_segments": total_segments,
        "has_more": has_more,
    }


def tool_meeting_notes(root_dir: str, meeting_id: str) -> dict[str, Any] | None:
    """Return persisted notes.json for a meeting, or None if absent."""
    store = meetings.MeetingStore(root_dir)
    folder = _resolve_meeting_folder(store, meeting_id)
    notes = meeting_notes.load_notes(folder)
    if notes is None:
        return None
    return {
        "title": notes.title,
        "summary": notes.summary,
        "writer": notes.writer,
        "chapters": [
            {
                "title": ch.title,
                "summary": ch.summary,
                "start_s": round(ch.start_s, 3),
                "end_s": round(ch.end_s, 3),
            }
            for ch in notes.chapters
        ],
    }


def tool_meeting_chapters(root_dir: str, meeting_id: str) -> dict[str, Any]:
    """Return chapters from notes.json or compute them in memory only."""
    store = meetings.MeetingStore(root_dir)
    folder = _resolve_meeting_folder(store, meeting_id)
    notes = meeting_notes.load_notes(folder)
    if notes is not None:
        source = "persisted"
        chapters = notes.chapters
    else:
        record = store.load_meeting(meeting_id.strip())
        if record is None:
            raise ServiceError(f"unknown meeting: {meeting_id.strip()}")
        source = "computed"
        chapters = meeting_notes.build_local_notes(record).chapters
    return {
        "meeting_id": meeting_id.strip(),
        "source": source,
        "chapters": [
            {
                "title": ch.title,
                "summary": ch.summary,
                "start_s": round(ch.start_s, 3),
                "end_s": round(ch.end_s, 3),
            }
            for ch in chapters
        ],
    }


def _result(message_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _error(message_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": message_id,
        "error": {"code": code, "message": message},
    }


class McpServer:
    """MCP methods over the local service; transport-agnostic for tests."""

    def __init__(
        self,
        loader: Callable[[], Service] = load_service,
        meetings_dir_loader: Callable[[], str] = load_meetings_dir,
    ) -> None:
        self._loader = loader
        self._meetings_dir_loader = meetings_dir_loader

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """One JSON-RPC message in, one response out; notifications - None."""
        method = str(message.get("method") or "")
        message_id = message.get("id")
        notification = "id" not in message
        try:
            if method == "initialize":
                params = message.get("params")
                asked = (params.get("protocolVersion")
                         if isinstance(params, dict) else None)
                return _result(message_id, {
                    "protocolVersion": (asked if asked in SUPPORTED_PROTOCOL_VERSIONS
                                        else PROTOCOL_VERSION),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": VERSION},
                })
            if method == "ping":
                return _result(message_id, {})
            if method == "tools/list":
                return _result(message_id, {"tools": TOOLS})
            if method == "tools/call":
                return _result(message_id, self._call_tool(message.get("params")))
            if notification or method.startswith("notifications/"):
                return None
            return _error(message_id, -32601, f"unknown method: {method}")
        except ServiceError as error:
            if notification:
                return None
            return _error(message_id, -32000, str(error))
        except Exception as error:  # noqa: BLE001 - a server answers, never dies
            if notification:
                return None
            return _error(message_id, -32603, f"internal error: {error}")

    def _call_tool(self, params: Any) -> dict[str, Any]:
        params = params if isinstance(params, dict) else {}
        name = str(params.get("name") or "")
        arguments = params.get("arguments")
        args = arguments if isinstance(arguments, dict) else {}
        result: dict[str, Any] | None
        try:
            if name == "vibeforma_capabilities":
                result = tool_capabilities(self._loader())
            elif name == "vibeforma_transcribe_file":
                path = str(args.get("path") or "").strip()
                if not path:
                    raise ServiceError("path is required")
                raw_timeout = args.get("timeout_s")
                timeout_s = _parse_float_opt(raw_timeout, name="timeout_s")
                if timeout_s is None or timeout_s == 0.0:
                    timeout_s = float(DEFAULT_TIMEOUT_S)
                result = tool_transcribe(
                    self._loader(),
                    path,
                    language=str(args.get("language") or ""),
                    fmt=str(args.get("format") or "txt"),
                    timeout_s=timeout_s,
                    prompt=str(args.get("prompt") or ""),
                    word_timestamps=_json_bool(args.get("word_timestamps")),
                    clip_timestamps=str(args.get("clip_timestamps") or ""),
                )
            elif name == "vibeforma_job_status":
                job_id = str(args.get("job_id") or "").strip()
                if not job_id:
                    raise ServiceError("job_id is required")
                result = tool_job_status(self._loader(), job_id)
            elif name == "vibeforma_meetings_list":
                result = tool_meetings_list(
                    self._meetings_dir_loader(),
                    limit=_parse_int(
                        args.get("limit"),
                        DEFAULT_MEETINGS_LIMIT,
                        name="limit",
                        minimum=1,
                        maximum=MAX_MEETINGS_LIMIT,
                    ),
                    since=args.get("since"),
                )
            elif name == "vibeforma_meeting_search":
                query = str(args.get("query") or "").strip()
                if not query:
                    raise ServiceError("query is required")
                result = tool_meeting_search(
                    self._meetings_dir_loader(),
                    query,
                    limit=_parse_int(
                        args.get("limit"),
                        DEFAULT_SEARCH_LIMIT,
                        name="limit",
                        minimum=1,
                        maximum=MAX_SEARCH_LIMIT,
                    ),
                    since=args.get("since"),
                    until=args.get("until"),
                )
            elif name == "vibeforma_meeting_transcript":
                meeting_id = str(args.get("meeting_id") or "").strip()
                if not meeting_id:
                    raise ServiceError("meeting_id is required")
                result = tool_meeting_transcript(
                    self._meetings_dir_loader(),
                    meeting_id,
                    start_s=args.get("start_s"),
                    end_s=args.get("end_s"),
                    speaker=str(args.get("speaker") or "all"),
                    max_chars=args.get("max_chars", DEFAULT_TRANSCRIPT_MAX_CHARS),
                    cursor=args.get("cursor", 0),
                )
            elif name == "vibeforma_meeting_notes":
                meeting_id = str(args.get("meeting_id") or "").strip()
                if not meeting_id:
                    raise ServiceError("meeting_id is required")
                result = tool_meeting_notes(self._meetings_dir_loader(), meeting_id)
            elif name == "vibeforma_meeting_chapters":
                meeting_id = str(args.get("meeting_id") or "").strip()
                if not meeting_id:
                    raise ServiceError("meeting_id is required")
                result = tool_meeting_chapters(self._meetings_dir_loader(), meeting_id)
            else:
                raise ServiceError(f"unknown tool: {name}")
        except (ServiceError, TypeError, ValueError) as error:
            return {
                "content": [{"type": "text", "text": str(error)}],
                "isError": True,
            }
        text = json.dumps(result, ensure_ascii=False)
        return {"content": [{"type": "text", "text": text}], "isError": False}


def serve(stdin: TextIO, stdout: TextIO, server: McpServer) -> None:
    """The MCP stdio loop: one JSON message per line."""
    for line in stdin:
        text = line.strip()
        if not text:
            continue
        try:
            message = json.loads(text)
        except ValueError:
            response: dict[str, Any] | None = _error(None, -32700, "parse error")
        else:
            if isinstance(message, dict):
                response = server.handle(message)
            else:
                response = _error(None, -32600, "invalid request")
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()


def main() -> int:
    """Run until stdin closes; stdout carries protocol messages only."""
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", newline="\n")
    stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                              newline="\n", write_through=True)
    serve(stdin, stdout, McpServer())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
