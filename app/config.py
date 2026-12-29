"""Configuration: config.json load/save, defaults, device lookup, DLL bootstrap."""
import contextlib
import json
import math
import os
import shutil
import threading
from typing import Any

import dictionary
import snippets

VERSION = "0.7.6"

SERVICE_DIR = os.path.dirname(os.path.abspath(__file__))
# The service folder holds run.cmd and main.py both in a source checkout
# (app/) and in an installed copy (app/ copied to the target root). The venv
# sits beside it in a checkout and inside it after an install. A harness
# reads these paths from location.json and never guesses the install folder.
INSTALL_DIR = SERVICE_DIR
LAUNCHER_PATH = os.path.join(INSTALL_DIR, "run.cmd")
ENTRY_PATH = os.path.join(INSTALL_DIR, "main.py")


def _venv_python() -> str:
    for base in (INSTALL_DIR, os.path.dirname(INSTALL_DIR)):
        candidate = os.path.join(base, ".venv", "Scripts", "python.exe")
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(INSTALL_DIR, ".venv", "Scripts", "python.exe")


PYTHON_PATH = _venv_python()
# Where the user's data lives. A source install keeps it beside the code; the
# packed build sets VIBEFORMA_DATA_DIR (LOCALAPPDATA\VibeForma) so config,
# models, logs and history survive an in-place upgrade and a reinstall.
DATA_DIR = os.environ.get("VIBEFORMA_DATA_DIR") or SERVICE_DIR
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LOG_DIR = os.path.join(DATA_DIR, "logs")
LOG_PATH = os.path.join(LOG_DIR, "service.log")


def _test_wav_path() -> str:
    """The self-test WAV beside the service, or at the repository root.

    An installed copy keeps app/test_ru.wav; a fresh git checkout keeps the
    file at the root, so --selftest works there too.
    """
    beside = os.path.join(SERVICE_DIR, "test_ru.wav")
    if os.path.isfile(beside):
        return beside
    parent = os.path.join(os.path.dirname(SERVICE_DIR), "test_ru.wav")
    return parent if os.path.isfile(parent) else beside


TEST_WAV = _test_wav_path()
LOCK_PATH = os.path.join(DATA_DIR, "service.lock")
MODELS_DIR = os.path.join(DATA_DIR, "models")   # models live in the data folder

# Whisper understands ~99 languages; these are offered in the UI.
# The chosen code is used exactly — no per-phrase guessing.
LANGS = (
    "en", "ru", "uk", "de", "fr", "es", "it", "pt", "nl", "pl", "cs",
    "sv", "da", "fi", "no", "el", "tr", "he", "ar", "fa", "hi", "th", "vi",
    "zh", "ja", "ko",
)

# Final dictation pass presets: the default and the accepted
# codes. The engine maps each code to its beam and temperature in
# ``asr.quality_preset``; a missing or unknown value reads as the default, so
# an old config and a hand-edited typo keep the shipped behavior.
QUALITY_PRESET_DEFAULT = "normal"
QUALITY_PRESETS = ("normal", "accurate", "fast")

# Whisper models offered in the UI (menu order) come from the catalog.
# The redundant alias marks the re-export explicit: strict mypy
# (no_implicit_reexport) hides imported names from other modules unless the
# module re-exports them on purpose; at runtime the alias binds the same name.
from model_catalog import DEFAULT_MODEL as DEFAULT_MODEL  # noqa: E402
from model_catalog import MODEL_GB as MODEL_GB  # noqa: E402
from model_catalog import MODELS as MODELS  # noqa: E402

# Native names (endonyms) shown in the UI: every language is written in
# that language itself. The table covers every language the product can
# recognize - Whisper's menu (LANGS) and the GigaAM Multilingual-v2 set;
# the menu itself stays LANGS.
LANG_NAMES = {
    "en": "English", "ru": "\u0420\u0443\u0441\u0441\u043a\u0438\u0439",
    "uk": "\u0423\u043a\u0440\u0430\u0457\u043d\u0441\u044c\u043a\u0430", "de": "Deutsch",
    "fr": "Français", "es": "Español", "it": "Italiano", "pt": "Português",
    "nl": "Nederlands", "pl": "Polski", "cs": "Čeština", "sv": "Svenska",
    "da": "Dansk", "fi": "Suomi", "no": "Norsk", "el": "Ελληνικά",
    "tr": "Türkçe", "he": "עברית", "ar": "العربية", "fa": "فارسی",
    "hi": "हिन्दी", "th": "ไทย", "vi": "Tiếng Việt", "zh": "中文",
    "ja": "日本語", "ko": "한국어",
    # The 12 further languages of GigaAM Multilingual-v2.
    "kk": "\u049a\u0430\u0437\u0430\u049b\u0448\u0430", "ky": "\u041a\u044b\u0440\u0433\u044b\u0437\u0447\u0430",
    "uz": "O\u02bbzbekcha", "be": "\u0411\u0435\u043b\u0430\u0440\u0443\u0441\u043a\u0430\u044f",
    "ba": "\u0411\u0430\u0448\u04a1\u043e\u0440\u0442\u0441\u0430", "ka": "\u10e5\u10d0\u10e0\u10d7\u10e3\u10da\u10d8",
    "hy": "\u0540\u0561\u0575\u0565\u0580\u0565\u0576", "ro": "Rom\u00e2n\u0103",
    "tk": "T\u00fcrkmen\u00e7e", "az": "Az\u0259rbaycanca",
    "tg": "\u0422\u043e\u04b7\u0438\u043a\u04e3", "tt": "\u0422\u0430\u0442\u0430\u0440\u0447\u0430",
}

DEFAULTS = {
    "hotkey": "ctrl+alt+space",
    "hold_to_talk": False,              # hotkey held while talking, released to stop
    "input_device": "",                 # substring of the device name
    "audio_source": "microphone",       # microphone | system
    # System audio takes are written as WAV with TXT and SRT beside them;
    # empty means Documents\VibeForma\Recordings.
    "system_recordings_dir": "",
    "model": "large-v3-turbo",          # catalog name, HF repo id, or a CT2 model folder
    # Saved local CT2 folders: [{name, path}] with the name and an
    # absolute path only. Validity is computed when the list is drawn; an old
    # config without this key reads as an empty list.
    "model_folders": [],
    # Dictation engine: whisper is shipped; gigaam is optional and
    # present only where its package and torch are installed.
    "engine": "whisper",                # whisper | gigaam | tinyasr
    "gigaam_model": "v4_rnnt",          # checkpoint id, see engine_catalog.GIGAAM_MODELS
    "tinyasr_model": "en-ru-uk",        # model id, see engine_catalog.TINYASR_MODELS
    # Optional external OpenAI-compatible ASR (e.g. VoiceStudio on
    # http://127.0.0.1:3900) used in place of local faster-whisper weights.
    "external_asr_url": "",
    "external_asr_token": "",           # optional Bearer token (never logged)
    "external_asr_model": "",           # empty = "whisper-1" (VoiceStudio active engine)
    "external_asr_timeout_s": 60,       # file transcription deadline, 5-600 s
    "external_asr_dictation_timeout_s": 20,  # dictation deadline, 3-120 s
    "device": "cuda",
    "compute_type": "float16",
    "language": "en",                   # pinned exactly: a LANGS code, never guessed
    "locale": "auto",                   # UI language: auto = follow Windows
    "quality_preset": QUALITY_PRESET_DEFAULT,  # final dictation: normal | accurate | fast
    "hotwords": "",                     # terms appended to the prompt (user-local)
    "dictation_context": False,         # previous phrase + selected text as hotwords (opt-in)
    "dictionary": [],                   # {"from", "to"} pairs, post-ASR replacements
    "snippets": [],                     # {"trigger", "text"} pairs, post-ASR expansion
    "app_profiles": [],                 # per-app dictionary and snippets
    "text_rules": False,                # backtrack and spoken lists (opt-in)
    "text_cleanup": False,              # numbers, fillers, capitals (opt-in)
    # Optional OpenCode V2 rewrite (Hex-compatible local service, opt-in).
    "opencode_enabled": False,
    "opencode_model": "",               # catalog model id; empty = server default
    "opencode_prompt": "",              # empty = built-in cleanup instruction
    "opencode_timeout_s": 8,            # request deadline, kept inside 1-30 s
    "opencode_state_dir": "",           # empty = $XDG_STATE_HOME/opencode
    "opencode_send_vocabulary": True,   # include dictionary/hotwords in prompt
    "opencode_min_words": 5,            # short dictations skip rewrite (0 = always)
    "opencode_voice_rewrite": True,     # split trailing 'rewrite this ...' command
    "opencode_mode": "cleanup",         # cleanup | agent_prompt
    "opencode_style_file": "",          # optional local .md/.txt style guide path
    # Optional pointer + screenshot annotation dictation (uses opencode_model).
    "annotate_hotkey": "",              # optional toggle combo; empty = tray only
    "annotate_output": "clipboard",     # clipboard (no files) | file (save PNG)
    "annotate_dir": "",                 # empty = local shots/ folder (file mode)
    "annotate_use_opencode_vision": False, # optional OpenCode vision summary (off)
    "annotate_max_files": 50,           # keep at most N saved PNG captures
    "annotate_max_age_days": 7,         # auto-prune PNG captures older than N days
    # Optional local Meetings mode (mic + WASAPI loopback, opt-in, no bot).
    "meetings_enabled": False,
    "meetings_dir": "",                 # empty = Documents\VibeForma\Meetings
    "meetings_retention": "7d",         # 24h | 7d | 30d | forever
    "meetings_save_audio": False,       # keep raw you.wav / them.wav (opt-in)
    "meetings_writer": "local",         # local | opencode | off
    "meetings_llm_enabled": False,      # legacy mirror for writer == "opencode"
    "history": False,                   # keep a local dictation history (opt-in)
    "history_app": False,               # remember the target app in the history
    "history_audio": False,             # keep the WAV of each dictation (opt-in)
    "archive_enabled": False,           # append-only local JSONL phrase archive (opt-in)
    "archive_layout": "monthly",        # monthly | single
    "archive_retention": "365d",        # 30d | 90d | 365d | forever
    "archive_save_raw": True,           # store pre-transform/pre-rewrite raw_text when changed
    "auto_stop": True,
    "silence_ms": 2000,                 # phrase-closing pause
    "continuous": True,                 # long dictation: no max_record_s cut; chunks at pauses
    "max_record_s": 120,
    "partial_every_s": 1.5,             # live partial transcribe period (HUD)
    "hud": True,                        # live monitoring panel
    "hud_alpha": 0.94,                  # panel transparency
    "hud_autogrow": True,               # panel grows with the partial text
    "beep_on": True,
    "beep_off": True,
    "restore_clipboard": True,
    "paste_method": "shift_insert",     # shift_insert | ctrl_v
    "confirm_focus_change": True,       # ask where to paste if the window changed
    "clipboard_exclude_history": True,  # keep the text out of history and cloud
    "notify_text": False,               # show the phrase in notifications (opt-in)
    "log_window_titles": False,         # write the target window title to the log
    "hud_privacy": False,               # the panel hides the text from the start
    "autostart": True,
    "http_api": False,                  # optional: POST 127.0.0.1:8787/transcribe
    "http_port": 8787,
    "http_token": "",                   # required when http_api is on
    "hook_command": "",                 # external command: text on stdin (opt-in)
    "hook_timeout_s": 5,                # hook run limit, kept inside 1-30 s
    "transform_command": "",            # external stdin->stdout text transform (opt-in)
    "transform_timeout_s": 5,           # transform run limit, kept inside 1-30 s
    "actions": [],                      # voice actions: whole phrase -> command/model/agent

    # File mode: the same engine takes a path, not a microphone.
    "file_roots": [],                   # empty: every local fixed/removable disk
    "file_max_mb": 4096,                # input file size limit
    "file_max_s": 6 * 3600,             # input duration limit
    "file_max_sync_s": 900,             # synchronous /v1/audio/transcriptions cap
    "job_keep_s": 24 * 3600,            # how long finished jobs stay in memory
    "file_word_timestamps": False,      # word-level timings (off: segments suffice)
    "file_folder_recursive": False,     # tray folder dialog: include subfolders
    "file_batched": True,               # long file jobs use BatchedInferencePipeline
    "file_batch_size": 8,               # windows per batched pass, 1..16

    "update_check": True,               # background check for newer releases
    "update_interval_h": 2,             # hours between checks
    "auto_update": "notify",            # notify (ask) | auto (explicit opt-in)
    # Whisper models from Hugging Face: a background pass compares
    # the repo's commit sha with the sidecar marker of each catalog folder
    # under MODELS_DIR; the update itself is always by consent.
    "model_update_check": True,         # background model revision check
    "model_update_interval_h": 24,      # hours between model revision checks
    "model_keep_old": True,             # keep the previous model on disk (fast switching)
    "onboarding_done": False,           # the first-run wizard has run
}


def _coerce_value(default: Any, value: Any) -> Any:
    """Keep `value` when it has the type of its default, else repair it.

    Only plain numbers and booleans are checked: they are what the settings
    window and the recorder feed to `int()`/`float()`. A numeric string is
    converted; anything unusable falls back to the default.
    """
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        return default
    if isinstance(default, (int, float)):
        if isinstance(value, bool):
            return default
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                return default
            return value
        if isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                return default
            if not math.isfinite(number):
                return default
            return int(number) if isinstance(default, int) else number
        return default
    return value


def _backup_unreadable_config() -> None:
    """Keep a copy of a config.json that does not parse, before a save can
    replace it with defaults (the HTTP token, dictionary and snippets live
    there). A newer unreadable file refreshes the copy; an old copy is kept
    while the file is unchanged."""
    backup = CONFIG_PATH + ".corrupt"
    with contextlib.suppress(OSError):
        if (not os.path.exists(backup)
                or os.path.getmtime(backup) < os.path.getmtime(CONFIG_PATH)):
            shutil.copy2(CONFIG_PATH, backup)


def load() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        # A hand-edited or half-written file can hold a non-object (null, a
        # number, a list, a string). json.load accepts those, but update()
        # would raise TypeError, so a non-dict reads as a missing file.
        if isinstance(data, dict):
            cfg.update(data)
            for key, default in DEFAULTS.items():
                if key in data:
                    cfg[key] = _coerce_value(default, data[key])
        else:
            _backup_unreadable_config()
    except ValueError:
        _backup_unreadable_config()
    except OSError:
        pass
    return cfg


# Saves come from the HUD thread, the tray's main thread and the model
# workers. One save at a time, and every writer its own temporary file: a
# shared fixed name let one thread replace the other's half-written file
# (F27), the same reason model_updates._atomic_json picks a unique name.
_save_lock = threading.Lock()


def save(cfg: dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = f"{CONFIG_PATH}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _save_lock:
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, CONFIG_PATH)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(tmp)
            raise


# -- by-app profiles --------------------------------------------------------
# One profile binds a window to its own dictionary and snippets: the
# process name ("Code.exe" or "code"), a window-title fragment, or both. A
# take is matched by the address captured at recording start, so the
# profile follows the window the person spoke into, not the one active later.
MAX_APP_PROFILES = 50
MAX_PROFILE_NAME = 80
MAX_PROFILE_PROCESS = 120
MAX_PROFILE_WINDOW = 200
MAX_PROFILE_OPENCODE_MODEL = 200
MAX_PROFILE_OPENCODE_PROMPT = 4000
MAX_PROFILE_OPENCODE_STYLE = 500
MAX_PROFILE_TRANSFORM_COMMAND = 500
TRANSFORM_MIN_TIMEOUT_S = 1
TRANSFORM_MAX_TIMEOUT_S = 30
_OPENCODE_MODES = ("cleanup", "agent_prompt")


def _profile_text(value: object) -> str:
    """A profile string field, stripped; anything else is empty."""
    return value.strip() if isinstance(value, str) else ""


def _profile_timeout(value: object) -> int | None:
    """An optional profile timeout in seconds, clamped to 1-30."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return max(TRANSFORM_MIN_TIMEOUT_S, min(TRANSFORM_MAX_TIMEOUT_S, int(value)))


def _clean_app_profile(entry: object) -> dict[str, Any] | None:
    """One profile as a dict, or None when it names no target.

    The dictionary and the snippets use the same normalization as the global
    lists, so a profile can never carry a malformed pair. A missing name
    falls back to the target; the settings tab shows that name.
    """
    if not isinstance(entry, dict):
        return None
    process = _profile_text(entry.get("process"))
    window = _profile_text(entry.get("window"))
    if not process and not window:
        return None
    name = _profile_text(entry.get("name")) or process or window
    result: dict[str, Any] = {
        "name": name[:MAX_PROFILE_NAME],
        "process": process[:MAX_PROFILE_PROCESS],
        "window": window[:MAX_PROFILE_WINDOW],
        "dictionary": dictionary.normalize(entry.get("dictionary")),
        "snippets": snippets.normalize(entry.get("snippets")),
    }
    oc_enabled = entry.get("opencode_enabled")
    if isinstance(oc_enabled, bool):
        result["opencode_enabled"] = oc_enabled
    oc_model = _profile_text(entry.get("opencode_model"))
    if oc_model:
        result["opencode_model"] = oc_model[:MAX_PROFILE_OPENCODE_MODEL]
    oc_mode = _profile_text(entry.get("opencode_mode")).lower()
    if oc_mode in _OPENCODE_MODES:
        result["opencode_mode"] = oc_mode
    oc_prompt = _profile_text(entry.get("opencode_prompt"))
    if oc_prompt:
        result["opencode_prompt"] = oc_prompt[:MAX_PROFILE_OPENCODE_PROMPT]
    oc_style = _profile_text(entry.get("opencode_style_file"))
    if oc_style:
        result["opencode_style_file"] = oc_style[:MAX_PROFILE_OPENCODE_STYLE]
    transform_cmd = _profile_text(entry.get("transform_command"))
    if transform_cmd:
        result["transform_command"] = transform_cmd[:MAX_PROFILE_TRANSFORM_COMMAND]
    transform_timeout = _profile_timeout(entry.get("transform_timeout_s"))
    if transform_timeout is not None:
        result["transform_timeout_s"] = transform_timeout
    return result


def normalize_app_profiles(
        profiles: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Clean the by-app profile list: targets kept, names deduped, capped."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in profiles or []:
        profile = _clean_app_profile(item)
        if profile is None:
            continue
        key = profile["name"].casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(profile)
        if len(out) >= MAX_APP_PROFILES:
            break
    return out


def validate_app_profiles(
        profiles: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Format problems in the raw profile list: [{level, code, profile}].

    Codes: "format" (not an object, or neither a process nor a window
    target) and "duplicate" (the name repeats an earlier profile). The
    broken entries are dropped by normalization; the report exists for the
    settings tab, so a typo never disappears silently.
    """
    issues: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in profiles or []:
        profile = _clean_app_profile(item)
        if profile is None:
            name = _profile_text(item.get("name")) if isinstance(item, dict) else ""
            issues.append({"level": "error", "code": "format", "profile": name})
            continue
        key = profile["name"].casefold()
        duplicate = key in seen
        seen.add(key)
        if duplicate:
            issues.append({"level": "error", "code": "duplicate",
                           "profile": profile["name"]})
    return issues


def _exe_stem(value: object) -> str:
    """A process name without a folder or the ".exe" suffix, casefolded."""
    base = str(value or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    base = base.casefold()
    return base[:-4] if base.endswith(".exe") else base


def app_profile_matches(profile: dict[str, Any], process: str = "",
                        title: str = "") -> bool:
    """True when every target the profile names matches this window.

    A profile with only a process ignores the title; one with only a window
    fragment ignores the process; both set must both match. An empty window
    or process never satisfies a rule that needs it.
    """
    wanted_process = _exe_stem(profile.get("process"))
    wanted_window = str(profile.get("window") or "").casefold()
    if not wanted_process and not wanted_window:
        return False
    if wanted_process and _exe_stem(process) != wanted_process:
        return False
    return not (wanted_window and wanted_window not in str(title or "").casefold())


def match_app_profile(profiles: list[dict[str, Any]] | None,
                      process: str = "", title: str = "") -> dict[str, Any] | None:
    """The first profile this window matches, or None (global rules apply)."""
    for profile in normalize_app_profiles(profiles):
        if app_profile_matches(profile, process, title):
            return profile
    return None


def bootstrap_cuda_dlls() -> None:
    """Make pip cuDNN/cuBLAS wheels visible to ctranslate2 on Windows."""
    import glob
    import sys

    if sys.platform != "win32":
        return
    site = os.path.join(sys.prefix, "Lib", "site-packages")
    dirs = glob.glob(os.path.join(site, "nvidia", "*", "bin"))
    for d in dirs:
        with contextlib.suppress(OSError):
            os.add_dll_directory(d)
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs) + os.pathsep + os.environ.get("PATH", "")


def find_input_device(substring: str | None) -> int | None:
    """Device index by name substring, else the system default input."""
    import sounddevice as sd

    default_in: int | None = None
    try:
        default_in = sd.default.device[0]
    except Exception:  # noqa: BLE001 - sounddevice has no stable base exception for the default device
        default_in = None
    needle = (substring or "").strip().lower()
    if not needle:
        return default_in
    for i, d in enumerate(sd.query_devices()):
        if d.get("max_input_channels", 0) > 0 and needle in str(d["name"]).lower():
            return i
    return default_in


def input_device_names() -> list[str]:
    """All capture-capable device names, in sounddevice order."""
    import sounddevice as sd

    out: list[str] = []
    for d in sd.query_devices():
        if d.get("max_input_channels", 0) > 0:
            out.append(str(d["name"]))
    return out
