"""The active dictation engine and model the local HTTP API serves.

One listener publishes three entry points: the common ``/v1`` and the two
pinned ones, ``/whisper/v1`` and ``/gigaam/v1``. On ``/v1`` a request never
selects an engine or a model: the engine is the config's own ``engine``
(empty means Whisper) and the model is that engine's configured checkpoint.
A pinned path pins the engine and still takes the model from the settings:
``model`` for Whisper, ``gigaam_model`` for GigaAM. The API never downloads
weights, because a request must not turn into a 464 MB transfer.

Whisper is offered only on an install that has one (its active model is set in
the config); GigaAM is offered when its package, torch and the configured
checkpoint are all on disk. Either way ``engines[]`` in ``/capabilities`` and
location.json is a reference of what can answer now, never a choice: a request
that names a model or an engine gets a named refusal.
Engines live in the service's slots (``Service.acquire``): one model per
engine in memory, shared with dictation and settings, so a later switch
reuses the same weights instead of loading a second copy.
"""
from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Callable
from typing import Any

import asr_gigaam
import asr_tinyasr
import config
import engine_catalog
import model_catalog
import model_files
import model_store
from config import LANGS

WHISPER = engine_catalog.WHISPER
GIGAAM = engine_catalog.GIGAAM
TINYASR = engine_catalog.TINYASR
WHISPER_FORMATS = ("json", "text", "srt", "vtt", "verbose_json")
GIGAAM_FORMATS = ("json", "text")
TINYASR_FORMATS = ("json", "text", "srt", "vtt", "verbose_json")

# Module-level seams: the tests replace these without importing torch or the
# GigaAM package itself, and without touching a real models folder.
probe = engine_catalog.probe
weights_ready = asr_gigaam.weights_ready
tinyasr_weights_ready = asr_tinyasr.weights_ready
whisper_folder_ready = model_store.whisper_folder_ready


def models_root() -> str:
    """The product's models folder, read at call time so tests can move it."""
    return str(config.MODELS_DIR)


def gigaam_model(cfg: dict[str, Any]) -> str:
    """The GigaAM checkpoint the config keeps active; "" when none is chosen.

    An empty value is an engine that cannot answer: the API never
    substitutes the package's own default checkpoint for the person's choice.
    """
    return str(cfg.get("gigaam_model") or "").strip()


def gigaam_languages(cfg: dict[str, Any]) -> tuple[str, ...]:
    """The languages the configured checkpoint takes."""
    return engine_catalog.gigaam_languages(gigaam_model(cfg))


def gigaam_supports(cfg: dict[str, Any], language: object) -> bool:
    """Whether the configured checkpoint takes this language."""
    return engine_catalog.supports_language(GIGAAM, language,
                                            gigaam_model(cfg))


def tinyasr_model(cfg: dict[str, Any]) -> str:
    """The TinyASR model the config keeps active; "" when none is chosen."""
    return str(cfg.get("tinyasr_model") or "").strip()


def tinyasr_languages(cfg: dict[str, Any]) -> tuple[str, ...]:
    """The languages the configured TinyASR model takes."""
    return engine_catalog.tinyasr_languages(tinyasr_model(cfg))


def tinyasr_supports(cfg: dict[str, Any], language: object) -> bool:
    """Whether the configured TinyASR model takes this language."""
    return engine_catalog.supports_language(TINYASR, language,
                                            tinyasr_model(cfg))


def active_engine(cfg: dict[str, Any]) -> str:
    """The dictation engine a request runs on: ``cfg.engine``, empty is Whisper.

    The active value is the config's own choice, never the registry's language
    fallback and never the request's.
    """
    return str(cfg.get("engine") or WHISPER).strip().lower()


def active_model(engine_id: str, cfg: dict[str, Any]) -> str:
    """The model the config keeps active for one engine; "" when none."""
    wanted = str(engine_id or "").strip().lower()
    if wanted == GIGAAM:
        return gigaam_model(cfg)
    if wanted == TINYASR:
        return tinyasr_model(cfg)
    return str(cfg.get("model") or "").strip()


def active_pair(cfg: dict[str, Any]) -> tuple[str, str]:
    """The engine and model every request works with."""
    engine = active_engine(cfg)
    return engine, active_model(engine, cfg)


def pair_for(cfg: dict[str, Any], engine_id: str = "") -> tuple[str, str]:
    """The engine and model one request works with.

    A pinned address names its engine and keeps the model the settings hold
    for that engine; the common ``/v1`` follows ``cfg.engine``.
    """
    wanted = str(engine_id or "").strip().lower()
    if not wanted:
        return active_pair(cfg)
    return wanted, active_model(wanted, cfg)


PINNED_PATHS = {
    WHISPER: "/whisper/v1",
    GIGAAM: "/gigaam/v1",
    TINYASR: "/tinyasr/v1",
}


def entry_path(engine_id: str) -> str:
    """The pinned address one engine answers on; "" for an unknown engine."""
    return PINNED_PATHS.get(str(engine_id or "").strip().lower(), "")


def engine_base_url(port: int, engine_id: str) -> str:
    """The absolute pinned address of one engine on this listener."""
    return f"http://127.0.0.1:{int(port)}{entry_path(engine_id)}"


def _weights_on_disk(model: str) -> bool:
    """Whether this checkpoint is already on disk.

    A broken or unreadable folder is a missing checkpoint here, not a 500:
    the API answers a named refusal instead.
    """
    try:
        return bool(weights_ready(model))
    except Exception:  # noqa: BLE001 - an unreadable folder is unavailable
        return False


def _tinyasr_weights_on_disk(model: str) -> bool:
    """Whether this TinyASR model and Silero VAD are already on disk."""
    try:
        return bool(tinyasr_weights_ready(model))
    except Exception:  # noqa: BLE001 - an unreadable folder is unavailable
        return False


def build_gigaam(cfg: dict[str, Any], log: Any) -> Any:
    """Build the GigaAM engine; a seam for the tests, one call per load."""
    return asr_gigaam.GigaAMEngine(cfg, log)


def build_tinyasr(cfg: dict[str, Any], log: Any) -> Any:
    """Build the TinyASR engine; a seam for the tests, one call per load."""
    return asr_tinyasr.TinyASREngine(cfg, log)


def gigaam_available(cfg: dict[str, Any]) -> bool:
    """Whether the optional engine can answer now without a download."""
    ok, _reason = probe(GIGAAM)
    if not ok:
        return False
    model = gigaam_model(cfg)
    return bool(model) and _weights_on_disk(model)


def tinyasr_available(cfg: dict[str, Any]) -> bool:
    """Whether TinyASR can answer now without a download."""
    ok, _reason = probe(TINYASR)
    if not ok:
        return False
    model = tinyasr_model(cfg)
    return bool(model) and _tinyasr_weights_on_disk(model)


def whisper_installed(cfg: dict[str, Any]) -> bool:
    """Whether this install has a Whisper engine at all.

    The config's active model is the single source of truth: an empty value
    is a GigaAM-only install, not a Whisper whose weights merely went
    missing. ``engine_entry`` for Whisper must never be reached when this is
    false, so the API never promises a channel that cannot load.
    """
    return bool(str(cfg.get("model") or "").strip()
                or str(cfg.get("external_asr_url") or "").strip())


def available(cfg: dict[str, Any]) -> list[str]:
    """The engines that can answer now, as a reference, never a choice.

    Whisper appears only on an install that has one; a GigaAM-only config
    lists GigaAM alone. The order is the registry's own, and the
    request's language has no say: the active engine is ``cfg.engine``.
    """
    out: list[str] = []
    if whisper_installed(cfg):
        out.append(WHISPER)
    if gigaam_available(cfg):
        out.append(GIGAAM)
    if tinyasr_available(cfg):
        out.append(TINYASR)
    return out


def _model_installed(engine_id: str, model_id: str) -> bool:
    """Whether the product's own folder holds this model's weights.

    The shared HF cache is not the product's copy:
    only ``on_disk`` answers yes. Nothing here downloads.
    """
    if engine_id == GIGAAM:
        return _weights_on_disk(model_id)
    if engine_id == TINYASR:
        return _tinyasr_weights_on_disk(model_id)
    try:
        return bool(whisper_folder_ready(models_root(), model_id))
    except Exception:  # noqa: BLE001 - an unreadable folder is not installed
        return False


def _disk_size(engine_id: str, model_id: str) -> int | None:
    """Bytes the product's folder really holds for this model, None if no."""
    root = models_root()
    total = 0
    if engine_id == GIGAAM:
        folder = model_files.gigaam_root(root)
        try:
            for name in model_files.weight_files(model_id):
                total += os.path.getsize(os.path.join(folder, name))
        except OSError:
            return None
    elif engine_id == TINYASR:
        folder = model_files.tinyasr_root(root)
        try:
            for name in model_files.tinyasr_weight_files(model_id):
                total += os.path.getsize(os.path.join(folder, name))
        except OSError:
            return None
    else:
        folder = model_files.whisper_dir(root, model_id)
        if not os.path.isdir(folder):
            return None
        for dirpath, _names, filenames in os.walk(folder):
            for name in filenames:
                with contextlib.suppress(OSError):
                    total += os.path.getsize(os.path.join(dirpath, name))
    return total or None


def _folder_bytes(value: str) -> int | None:
    """Bytes under a configured model folder, when the path names one."""
    folder = os.path.expandvars(os.path.expanduser(str(value or "").strip()))
    if not folder or not os.path.isdir(folder):
        return None
    total = 0
    for dirpath, _names, filenames in os.walk(folder):
        for name in filenames:
            with contextlib.suppress(OSError):
                total += os.path.getsize(os.path.join(dirpath, name))
    return total or None


def _model_formats(engine_id: str) -> list[str]:
    if engine_id == GIGAAM:
        return list(GIGAAM_FORMATS)
    if engine_id == TINYASR:
        return list(TINYASR_FORMATS)
    return list(WHISPER_FORMATS)


def _active_entry(engine_id: str, model_id: str) -> dict[str, Any]:
    """The record of an active model the catalog does not list.

    A hand-configured folder, repo id or ``whisper-1`` is installed by the
    service's own use of it; without a record it would fall out of its
    engine's own ``default_model`` list.
    """
    if engine_id == GIGAAM:
        installed = _weights_on_disk(model_files.canonical(model_id))
        size_bytes = _disk_size(engine_id, model_id) if installed else None
        languages = list(engine_catalog.gigaam_languages(
            model_files.canonical(model_id)))
    elif engine_id == TINYASR:
        installed = _tinyasr_weights_on_disk(model_id)
        size_bytes = _disk_size(engine_id, model_id) if installed else None
        languages = list(engine_catalog.tinyasr_languages(model_id))
    else:
        installed = True
        size_bytes = _folder_bytes(model_id)
        languages = list(LANGS)
    return {
        "id": model_id,
        "label": os.path.basename(os.path.normpath(model_id)) or model_id,
        "state": "installed" if installed else "absent",
        "size_bytes": size_bytes,
        "size_gb": round(size_bytes / 1e9, 2) if size_bytes else 0.0,
        "languages": languages,
        "formats": _model_formats(engine_id),
    }


def model_entries(cfg: dict[str, Any], engine_id: str) -> list[dict[str, Any]]:
    """Per-model facts for one engine, in catalog order.

    ``/capabilities`` and location.json publish these: every
    model of the engine with its id, label, on-disk state, size, languages
    and formats. An active model outside the catalog joins the list last so
    ``default_model`` is always one of them.
    """
    entries: list[dict[str, Any]] = []
    for entry in model_catalog.for_engine(engine_id):
        installed = _model_installed(engine_id, entry.id)
        size_bytes = _disk_size(engine_id, entry.id) if installed \
            else entry.bytes
        entries.append({
            "id": entry.id,
            "label": model_catalog.description(entry.id) or entry.id,
            "state": "installed" if installed else "absent",
            "size_bytes": size_bytes,
            "size_gb": entry.gb,
            "languages": list(entry.languages or LANGS),
            "formats": _model_formats(engine_id),
        })
    active = active_model(engine_id, cfg)
    if active:
        known = model_files.canonical(active) if engine_id == GIGAAM else active
        if known not in [str(item["id"]) for item in entries]:
            entries.append(_active_entry(engine_id, active))
    return entries


def engine_entry(cfg: dict[str, Any], engine_id: str,
                 port: int | None = None) -> dict[str, Any]:
    """The facts a harness reads about one engine, a reference not a choice.

    ``models`` lists every model of the engine as a state;
    ``default_model`` names the active one; ``path`` is the pinned address the
    engine answers on and ``base_url`` its absolute form once the listener's
    ``port`` is known. The top-level ``model`` and ``languages`` describe the
    engine's active model.
    """
    wanted = str(engine_id or "").strip().lower()
    if wanted == GIGAAM:
        active = gigaam_model(cfg)
        model = f"gigaam/{active}" if active else "gigaam"
        languages = list(gigaam_languages(cfg))
        if len(languages) == 2:
            label = "GigaAM (RU/EN)"
        elif languages:
            label = f"GigaAM ({len(languages)} languages)"
        else:
            label = "GigaAM"
        gigaam = True
    elif wanted == TINYASR:
        active = tinyasr_model(cfg)
        model = f"tinyasr/{active}" if active else "tinyasr"
        languages = list(tinyasr_languages(cfg))
        label = (f"TinyASR ({'/'.join(lang.upper() for lang in languages)})"
                 if languages else "TinyASR")
        gigaam = False
    elif wanted == WHISPER:
        active = str(cfg.get("model") or "")
        model = active
        languages = list(LANGS)
        label = "Whisper"
        gigaam = False
    else:
        raise EngineRefusal(400, "engine_unknown", wanted, "unknown",
                            "engine must be whisper, gigaam or tinyasr")
    entry: dict[str, Any] = {
        "id": wanted,
        "label": label,
        "model": model,
        "models": model_entries(cfg, wanted),
        "default_model": active,
        "languages": languages,
        "formats": _model_formats(wanted),
        "word_timestamps": not gigaam,
        "prompt": not gigaam,
        "temperature": wanted == WHISPER,
        "clip_timestamps": not gigaam,
        # Both engines take /jobs now: the queue names the engine
        # per job; the channel options above stay Whisper's own.
        "jobs": True,
        # The engine's own pinned entry point: a harness that speaks only
        # Whisper or only GigaAM calls this one instead of the common /v1.
        "path": entry_path(wanted),
    }
    if port is not None:
        entry["base_url"] = engine_base_url(int(port), wanted)
    return entry


def api_base_url(port: int) -> str:
    """The one loopback entry point every client calls."""
    return f"http://127.0.0.1:{int(port)}/v1"


def model_not_selectable(cfg: dict[str, Any]) -> EngineRefusal:
    """A request tried to choose a model: the choice lives in Settings."""
    engine, model = active_pair(cfg)
    return EngineRefusal(
        400, "model_not_selectable",
        message=("the model is a setting, not a request field: the active "
                 f"engine is {engine} and the active model is "
                 f"{model or 'none'}"),
        active_engine=engine, active_model=model)


def engine_not_selectable(cfg: dict[str, Any]) -> EngineRefusal:
    """A request tried to choose an engine: the choice lives in Settings."""
    engine, model = active_pair(cfg)
    return EngineRefusal(
        400, "engine_not_selectable",
        message=("the engine is a setting, not a request field: the active "
                 f"engine is {engine} and the active model is "
                 f"{model or 'none'}"),
        active_engine=engine, active_model=model)


class EngineRefusal(Exception):
    """A named refusal: the caller gets a status, a code and a reason."""

    def __init__(self, status: int, code: str, engine: str = "",
                 reason: str = "", message: str = "",
                 model: str = "", active_engine: str | None = None,
                 active_model: str | None = None,
                 address: str | None = None) -> None:
        self.status = int(status)
        self.code = str(code)
        self.engine = str(engine)
        self.reason = str(reason)
        self.model = str(model)
        self.active_engine = active_engine
        self.active_model = active_model
        self.address = address
        self.message = str(message or code)
        super().__init__(self.message)

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error": self.message,
            "code": self.code,
        }
        if self.engine:
            out["engine"] = self.engine
        if self.model:
            out["model"] = self.model
        if self.reason:
            out["reason"] = self.reason
        # The active pair is always published, even when the active model is
        # still unknown: an empty name is the truth, not an omission.
        if self.active_engine is not None:
            out["active_engine"] = self.active_engine
        if self.active_model is not None:
            out["active_model"] = self.active_model
        if self.address is not None:
            out["address"] = self.address
        return out


def _probe_message(reason: str) -> str:
    if reason == "engine.reason.torch_missing":
        return "torch is not installed"
    if reason == "engine.reason.gigaam_missing":
        return "the gigaam package is not installed"
    return "GigaAM is not available"


def _probe_refusal(reason: str) -> EngineRefusal:
    return EngineRefusal(409, "engine_unavailable", GIGAAM,
                         "gigaam_not_installed", _probe_message(reason))


def _tinyasr_probe_refusal(reason: str) -> EngineRefusal:
    msg = ("tinyasr.dll is not available"
           if reason == "engine.reason.tinyasr_dll_missing"
           else "TinyASR is not available")
    return EngineRefusal(409, "engine_unavailable", TINYASR,
                         "tinyasr_not_installed", msg)


def whisper_not_installed_refusal() -> EngineRefusal:
    """The one named answer for Whisper on an install without one.

    ``ApiEngines.check`` and the file-mode endpoints share it: the
    reason is ``whisper_not_installed``, matching the service's own file-mode
    refusal, and it comes before any loader call.
    """
    return EngineRefusal(503, "engine_not_installed", WHISPER,
                         "whisper_not_installed",
                         "Whisper is not installed on this machine")


def engine_loading(engine_id: str, model: str = "") -> EngineRefusal:
    """A pinned path's engine is not in memory yet: the name and a retry.

    The load runs in the background, so the answer comes at once and never
    holds the engine slot a dictation piece waits for.
    """
    return EngineRefusal(
        503, "engine_loading", engine_id, "loading",
        f"{engine_id} is loading: retry the request",
        model=model, address=entry_path(engine_id))


class ApiEngines:
    """The lazy registry one HTTP server uses.

    Engines come from the service's slots (``Service.acquire``): one model
    per engine in memory, shared with dictation and settings. A host without
    slots (an embedder's bare object) still gets one build per model here.
    """

    def __init__(self, cfg: dict[str, Any], svc: Any, log: Any,
                 on_built: Callable[[str], None] | None = None) -> None:
        self.cfg = cfg
        self.svc = svc
        self.log = log
        self._lock = threading.Lock()
        self._built: dict[str, Any] = {}
        self._built_model: dict[str, str] = {}
        # A pinned path loads its engine off the request thread: one pending
        # load per engine and model, and the failure the retry answers with.
        self._loading: set[tuple[str, str]] = set()
        self._pinned_errors: dict[tuple[str, str], EngineRefusal] = {}
        # Called after a successful lazy build, so the published engine
        # reference stops lagging behind an engine that just became real.
        self._on_built = on_built

    def check(self, engine_id: str = "") -> str:
        """Validate that one engine can answer; returns its id.

        This is the cheap check every request runs before it reads a body,
        decodes audio or claims the idle slot: it reads package and checkpoint
        presence but does not load GigaAM. The engine is the pinned path's own
        or, with no argument, ``cfg.engine``; the model is that engine's
        configured checkpoint. A request has no say.
        """
        pinned = str(engine_id or "").strip().lower()
        wanted = pinned or active_engine(self.cfg)
        if wanted == WHISPER:
            # An install with no Whisper at all refuses by name before any
            # loader call; an installed Whisper that is still coming keeps the
            # loading answer. An unavailable GigaAM is never a reason to swap in.
            if not whisper_installed(self.cfg):
                raise whisper_not_installed_refusal()
            if getattr(self.svc, "asr", None) is None:
                if pinned:
                    raise engine_loading(WHISPER, active_model(WHISPER,
                                                               self.cfg))
                raise EngineRefusal(503, "engine_not_ready", WHISPER,
                                    "loading", "the model is loading")
            return WHISPER
        if wanted == TINYASR:
            ok, reason = probe(TINYASR)
            if not ok:
                raise _tinyasr_probe_refusal(reason)
            model = active_model(TINYASR, self.cfg)
            if not model:
                raise EngineRefusal(
                    409, "engine_unavailable", TINYASR, "checkpoint_missing",
                    "no TinyASR model is chosen: pick one in Settings")
            if not _tinyasr_weights_on_disk(model):
                raise EngineRefusal(
                    409, "engine_unavailable", TINYASR, "weights_missing",
                    "TinyASR weights are not on disk: download a TinyASR "
                    "model in Settings first")
            return TINYASR
        if wanted != GIGAAM:
            raise EngineRefusal(400, "engine_unknown", wanted, "unknown",
                                "engine must be whisper, gigaam or tinyasr")
        ok, reason = probe(GIGAAM)
        if not ok:
            raise _probe_refusal(reason)
        model = active_model(GIGAAM, self.cfg)
        if not model:
            raise EngineRefusal(
                409, "engine_unavailable", GIGAAM, "checkpoint_missing",
                "no GigaAM checkpoint is chosen: pick one in Settings")
        if not _weights_on_disk(model):
            raise EngineRefusal(
                409, "engine_unavailable", GIGAAM, "weights_missing",
                "GigaAM weights are not on disk: load GigaAM in Settings "
                "once to download them")
        return GIGAAM

    def get(self, engine_id: str = "") -> Any:
        """The loaded engine for one engine and its model, through the slot."""
        wanted = self.check(engine_id)
        model = active_model(wanted, self.cfg)
        slot_model = getattr(self.svc, "slot_model", None)
        before = str(slot_model(wanted) if callable(slot_model) else "")
        engine = self._acquire(wanted, model)
        if before != model and self._on_built is not None:
            self._on_built(wanted)
        return engine

    def get_pinned(self, engine_id: str) -> Any:
        """The engine a pinned path serves, never loaded on the request thread.

        A loaded engine answers at once. An engine that is not in memory yet
        is loaded in the background and the request answers ``503
        engine_loading`` with its name: the first pinned call never holds the
        engine slot while a dictation piece waits for it, and the retry finds
        the engine loaded. A load that failed keeps its named refusal.
        """
        wanted = self.check(engine_id)
        model = active_model(wanted, self.cfg)
        held = self._held(wanted, model)
        if held is not None:
            return held
        failure = self._pinned_errors.get((wanted, model))
        if failure is not None:
            raise failure
        self._start_load(wanted, model)
        raise engine_loading(wanted, model)

    def _held(self, engine_id: str, model_id: str) -> Any:
        """The engine already serving this engine and model, read without a lock."""
        slot = getattr(self.svc, "engine_slot", None)
        held = slot.get(engine_id) if isinstance(slot, dict) else None
        if held is not None and _slot_matches(engine_id, model_id, held):
            return held
        getter = getattr(self.svc, "dictation_engine", None)
        engine = getter() if callable(getter) else getattr(self.svc, "asr", None)
        if engine is None:
            return None
        if engine_id == WHISPER:
            return engine if _slot_matches(WHISPER, model_id, engine) else None
        if _engine_model(engine) == f"{engine_id}/{model_id}":
            return engine
        return None

    def _start_load(self, engine_id: str, model_id: str) -> None:
        """Load one engine in the background, once per engine and model."""
        key = (engine_id, model_id)
        with self._lock:
            if key in self._loading:
                return
            self._loading.add(key)
        threading.Thread(target=self._load_pinned, args=(engine_id, model_id),
                         name=f"api-{engine_id}-load", daemon=True).start()

    def _load_pinned(self, engine_id: str, model_id: str) -> None:
        """The background loader: the slot builds it, the retry serves it."""
        key = (engine_id, model_id)
        try:
            self._acquire(engine_id, model_id)
        except Exception as e:  # the retry answers with the named refusal
            self._pinned_errors[key] = (
                e if isinstance(e, EngineRefusal) else EngineRefusal(
                    409, "engine_unavailable", engine_id, "load_failed",
                    f"{engine_id} failed to load: {e}"))
            self.log.exception("Pinned %s channel failed to load: %s",
                               engine_id, e)
        else:
            self._pinned_errors.pop(key, None)
            if self._on_built is not None:
                self._on_built(engine_id)
        finally:
            with self._lock:
                self._loading.discard(key)

    def _acquire(self, engine_id: str, model_id: str) -> Any:
        acquire = getattr(self.svc, "acquire", None)
        if callable(acquire):
            return acquire(engine_id, model_id)
        return self._build_local(engine_id, model_id)

    def _build_local(self, engine_id: str, model_id: str) -> Any:
        """The fallback for a host without slots: build once, keep here."""
        if engine_id == WHISPER:
            return getattr(self.svc, "asr", None)
        held = self._built.get(engine_id)
        if held is not None and self._built_model.get(engine_id) == model_id:
            return held
        with self._lock:
            active = getattr(self.svc, "dictation_asr", None)
            if (_engine_model(active) == f"{engine_id}/{model_id}"
                    and self._built_model.get(engine_id) != model_id):
                self._built[engine_id] = active
                self._built_model[engine_id] = model_id
                return active
            try:
                if engine_id == TINYASR:
                    engine = build_tinyasr(
                        {**self.cfg, "tinyasr_model": model_id}, self.log)
                else:
                    engine = build_gigaam(
                        {**self.cfg, "gigaam_model": model_id}, self.log)
                engine.load()
            except Exception as e:
                self.log.exception("%s API channel failed to load: %s",
                                   engine_id, e)
                raise EngineRefusal(
                    409, "engine_unavailable", engine_id, "load_failed",
                    f"{engine_id} failed to load: {e}") from e
            self._built[engine_id] = engine
            self._built_model[engine_id] = model_id
            return engine

    def transcribe(self, audio: Any, language: str | None = None) -> str:
        """Recognize one buffer on the active engine and its model."""
        wanted = self.check()
        engine = self.get()
        if wanted in (GIGAAM, TINYASR):
            return str(engine.transcribe(audio, verbose=False,
                                         language=language))
        return str(engine.transcribe(audio))


def _engine_model(engine: Any) -> str:
    """The model a loaded engine reports, empty for None."""
    return str(getattr(engine, "model_name", "") or "")


def _slot_matches(engine_id: str, model_id: str, engine: Any) -> bool:
    """Whether one held engine speaks this engine and model.

    An engine without a reported name (a test double, an embedder) is taken
    as matching: the slot keeps one model per engine, so its presence is the
    answer, and a name that is present must still equal the pinned model.
    """
    name = _engine_model(engine)
    if not name:
        return True
    if engine_id in (GIGAAM, TINYASR):
        return name == f"{engine_id}/{model_id}"
    return name == model_id
