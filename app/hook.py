"""External hook and voice actions: the user's commands on the recognized text.

The hook sends the final text to the user's command on stdin. Off while the
command is empty (the JSON default). The command runs without a shell, so
metacharacters in it are plain characters; the text is UTF-8 on stdin. A
failure or a timeout is logged as a status only — never the text — and
never breaks the ordinary insertion.

Voice actions bind a whole phrase to a command, to another model or to an
external agent. The list lives in config.json under "actions" and is
matched after the dictionary and the snippets, so a snippet may stand in
for the trigger. Matching is exact for the whole phrase: an action never
fires from inside an ordinary sentence.
"""
from __future__ import annotations

import contextlib
import math
import os
import subprocess
import sys
import threading
import time
from typing import Any

HOOK_DEFAULT_TIMEOUT_S = 5.0
HOOK_MIN_TIMEOUT_S = 1.0
HOOK_MAX_TIMEOUT_S = 30.0

TRANSFORM_DEFAULT_TIMEOUT_S = 5.0
TRANSFORM_MIN_TIMEOUT_S = 1.0
TRANSFORM_MAX_TIMEOUT_S = 30.0
TRANSFORM_MAX_OUTPUT_BYTES = 262144  # 256 KiB

ACTION_KINDS = ("command", "model", "agent")
MAX_ACTIONS = 200
# Trimmed from both ends of a phrase before an action is compared: the ASR
# may add a period or wrap the phrase in quotes (unicode escapes, ASCII source).
_PHRASE_EDGES = (" \t\r\n\"'`.,!?;:()[]{}<>"
                 "\u2013\u2014\u2026\u00ab\u00bb")


def clamp_timeout(value: Any) -> float:
    """The hook timeout kept inside 1-30 s; a non-number falls back to 5."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = HOOK_DEFAULT_TIMEOUT_S
    return min(HOOK_MAX_TIMEOUT_S, max(HOOK_MIN_TIMEOUT_S, seconds))


def split_command(command: str) -> list[str]:
    """Split the user's command line without a shell.

    Keeps Windows backslashes intact while keeping quoted segments together,
    including values inside ``--flag="a b"``. Unbalanced quotes raise
    ValueError, matching shlex.split.
    """
    text = command or ""
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    in_token = False
    for ch in text:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
            in_token = True
        elif ch.isspace():
            if in_token:
                tokens.append("".join(buf))
                buf.clear()
                in_token = False
        else:
            buf.append(ch)
            in_token = True
    if quote is not None:
        raise ValueError("No closing quotation")
    if in_token:
        tokens.append("".join(buf))
    return tokens


def _no_window_flag() -> int:
    """Keep a console from flashing when the service has no console."""
    return 0x08000000 if sys.platform == "win32" else 0


def run_hook(command: str, text: str, timeout_s: float, log: Any) -> bool:
    """Run the hook; True when the command exited with code 0.

    The command receives the text on stdin and prints wherever it wants;
    its output is discarded. Nothing from ``text`` may reach the log.
    """
    timeout = clamp_timeout(timeout_s)
    try:
        # An unbalanced quote in the user's own command makes shlex raise: the
        # parse belongs inside the try, so it is a logged status, never a
        # traceback from the hook thread or a lost phrase on the action path.
        argv = split_command(command)
        if not argv:
            return False
        # The command is the user's own setting, never the dictated text.
        proc = subprocess.run(  # noqa: S603 - shell=False, argv from shlex
            argv,
            input=str(text or "").encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            creationflags=_no_window_flag())
    except subprocess.TimeoutExpired:
        log.warning("Hook timed out after %.0f s", timeout)
        return False
    except (OSError, ValueError) as e:
        log.warning("Hook could not start: %s", e)
        return False
    if proc.returncode != 0:
        log.warning("Hook exit code: %s", proc.returncode)
        return False
    log.info("Hook exit code: 0")
    return True


# -- custom text transform -------------------------------------------------
def clamp_transform_timeout(value: Any) -> float:
    """Keep the transform timeout inside 1-30 s; invalid values fall back to 5."""
    if isinstance(value, bool):
        return TRANSFORM_DEFAULT_TIMEOUT_S
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = TRANSFORM_DEFAULT_TIMEOUT_S
    if not math.isfinite(seconds):
        seconds = TRANSFORM_DEFAULT_TIMEOUT_S
    return min(TRANSFORM_MAX_TIMEOUT_S, max(TRANSFORM_MIN_TIMEOUT_S, seconds))


def _is_valid_timeout(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def resolve_transform(
    cfg: dict[str, Any], profile: dict[str, Any] | None
) -> tuple[str, float]:
    """Return the effective (command, timeout_s) for a dictation target."""
    command = str(cfg.get("transform_command") or "").strip()
    timeout_raw: Any = cfg.get("transform_timeout_s", TRANSFORM_DEFAULT_TIMEOUT_S)
    if isinstance(profile, dict):
        prof_cmd = profile.get("transform_command")
        if isinstance(prof_cmd, str) and prof_cmd.strip():
            command = prof_cmd.strip()
        prof_timeout = profile.get("transform_timeout_s")
        if _is_valid_timeout(prof_timeout):
            timeout_raw = prof_timeout
    return command, clamp_transform_timeout(timeout_raw)


def _strip_single_trailing_newline(original: str, result: str) -> str:
    """Drop one newline added by CLI filters when the input did not end with one."""
    if original.endswith(("\n", "\r")):
        return result
    if result.endswith("\r\n"):
        return result[:-2]
    if result.endswith("\n"):
        return result[:-1]
    return result


def run_transform(
    command: str,
    text: str,
    timeout_s: float,
    log: Any,
    *,
    process: str = "",
    window: str = "",
    lang: str = "",
    engine: str = "",
) -> str:
    """Run an external stdin->stdout transform, falling back to ``text`` on error.

    The command runs without a shell with UTF-8 stdin and bounded UTF-8 stdout.
    Context is passed via ``VF_PROCESS``, ``VF_WINDOW``, ``VF_LANG`` and
    ``VF_ENGINE``. Nothing from ``text`` or stdout is ever logged.
    """
    if not (command or "").strip() or not text:
        return text
    timeout = clamp_transform_timeout(timeout_s)
    try:
        argv = split_command(command)
    except ValueError as e:
        log.warning("Transform could not start: %s", e)
        return text
    if not argv:
        return text

    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["VF_PROCESS"] = str(process or "")
    env["VF_WINDOW"] = str(window or "")
    env["VF_LANG"] = str(lang or "")
    env["VF_ENGINE"] = str(engine or "")

    payload = text.encode("utf-8")
    started = time.monotonic()
    deadline = started + timeout
    try:
        proc = subprocess.Popen(  # noqa: S603 - shell=False, argv from shlex
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=_no_window_flag(),
        )
    except (OSError, ValueError) as e:
        log.warning("Transform could not start: %s", e)
        return text

    def _kill() -> None:
        with contextlib.suppress(OSError):
            proc.kill()

    timed_out = threading.Event()

    def _on_timeout() -> None:
        timed_out.set()
        _kill()

    timer = threading.Timer(timeout, _on_timeout)
    timer.daemon = True
    timer.start()

    def _write_stdin() -> None:
        pipe = proc.stdin
        if pipe is None:
            return
        try:
            pipe.write(payload)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                pipe.close()

    writer = threading.Thread(target=_write_stdin, daemon=True)
    writer.start()

    chunks: list[bytes] = []
    total = 0
    overflowed = False
    limit = TRANSFORM_MAX_OUTPUT_BYTES
    stdout = proc.stdout
    try:
        if stdout is not None:
            while True:
                remaining = limit - total + 1
                chunk = stdout.read(min(16384, remaining))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    overflowed = True
                    _kill()
                    break
                chunks.append(chunk)
        if overflowed:
            timer.cancel()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=2.0)
        else:
            wait_left = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=wait_left)
            except subprocess.TimeoutExpired:
                timed_out.set()
                _kill()
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)
    finally:
        timer.cancel()
        if stdout is not None:
            with contextlib.suppress(OSError):
                stdout.close()
        if proc.poll() is None:
            _kill()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=2.0)
        writer.join(timeout=1.0)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if overflowed:
        log.warning("Transform output exceeded %d bytes (elapsed %d ms)", limit, elapsed_ms)
        return text
    if timed_out.is_set():
        log.warning("Transform timed out after %.0f s (elapsed %d ms)", timeout, elapsed_ms)
        return text
    if proc.returncode != 0:
        log.warning("Transform exit code: %s (elapsed %d ms)", proc.returncode, elapsed_ms)
        return text

    try:
        result = b"".join(chunks).decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        log.warning("Transform output was not valid UTF-8 (elapsed %d ms)", elapsed_ms)
        return text

    result = _strip_single_trailing_newline(text, result)
    if not result.strip():
        log.warning("Transform returned empty output (elapsed %d ms)", elapsed_ms)
        return text

    log.info("Transform exit code: 0 (elapsed %d ms)", elapsed_ms)
    return result


# -- voice actions ---------------------------------------------------------
def _phrase_key(text: Any) -> str:
    """The phrase as compared for an action: case, spacing and outer edges."""
    folded = " ".join(str(text or "").split()).casefold()
    return folded.strip(_PHRASE_EDGES)


def _action(entry: Any) -> dict[str, str] | None:
    """One raw entry as {"trigger", "kind", ...} or None when unusable.

    "command" runs the configured hook_command unless the entry names its
    own; "agent" runs the entry's own command (an external agent); "model"
    names the model to switch to once the dictation ends.
    """
    if not isinstance(entry, dict):
        return None
    trigger = " ".join(str(entry.get("trigger") or "").split())
    if not _phrase_key(trigger):
        return None
    kind = str(entry.get("kind") or "command").strip().lower()
    if kind not in ACTION_KINDS:
        return None
    action = {"trigger": trigger, "kind": kind}
    if kind == "model":
        model = str(entry.get("model") or "").strip()
        if not model:
            return None
        action["model"] = model
        return action
    command = str(entry.get("command") or "").strip()
    if kind == "agent" and not command:
        return None
    if command:
        action["command"] = command
    return action


def normalize_actions(entries: Any) -> list[dict[str, str]]:
    """Clean, de-duplicate (case-insensitive trigger) and cap the action list."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in entries or []:
        action = _action(item)
        if action is None:
            continue
        key = _phrase_key(action["trigger"])
        if key in seen:
            continue
        seen.add(key)
        out.append(action)
        if len(out) >= MAX_ACTIONS:
            break
    return out


def match_action(text: str, entries: Any) -> dict[str, str] | None:
    """The action the whole phrase stands for, or None.

    The phrase is compared exactly after casefolding, whitespace collapsing
    and trimming the outer punctuation, so an action never fires from inside
    an ordinary sentence. The service calls this after the dictionary and the
    snippets, so a snippet may expand into a trigger.
    """
    wanted = _phrase_key(text)
    if not wanted:
        return None
    for action in normalize_actions(entries):
        if _phrase_key(action["trigger"]) == wanted:
            return action
    return None

