"""Pure-stdlib ctypes binding for the native TinyASR library (tinyasr.dll).

Zero Python third-party dependencies: works on Python 3.10 through 3.14 on
Windows x64 and ARM64 whenever ``app/tinyasr/tinyasr.dll`` is present.
All calls take 16 kHz mono float32 PCM in ``[-1.0, 1.0]`` and return parsed
UTF-8 JSON payloads from the C API (see ``app/tinyasr/tinyasr.h``).
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from typing import Any

_ERR_BUF_SIZE = 512
_LIB_LOCK = threading.Lock()
_LIB_CACHE: tuple[str, ctypes.CDLL] | None = None

TINYASR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tinyasr")
DEFAULT_DLL_NAME = "tinyasr.dll"


class TinyASRError(RuntimeError):
    """Native TinyASR load, session, or file-decoder error."""


def dll_path(custom_path: str | None = None) -> str:
    """Resolve the path to ``tinyasr.dll`` (env override -> custom -> bundled)."""
    if custom_path:
        return os.path.abspath(custom_path)
    env = (os.environ.get("VIBEFORMA_TINYASR_DLL") or "").strip()
    if env:
        return os.path.abspath(env)
    return os.path.join(TINYASR_DIR, DEFAULT_DLL_NAME)


def is_available(custom_path: str | None = None) -> bool:
    """Whether the native TinyASR DLL is present on disk."""
    if sys.platform != "win32" and not custom_path:
        return False
    path = dll_path(custom_path)
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _configure_signatures(lib: ctypes.CDLL) -> None:
    c_void_p = ctypes.c_void_p
    c_char_p = ctypes.c_char_p
    c_size_t = ctypes.c_size_t
    c_uint32 = ctypes.c_uint32
    c_int = ctypes.c_int
    c_float = ctypes.c_float
    c_float_p = ctypes.POINTER(ctypes.c_float)

    lib.tinyasr_version.argtypes = []
    lib.tinyasr_version.restype = c_uint32

    lib.tinyasr_load_file.argtypes = [c_char_p, c_char_p, c_char_p, c_size_t]
    lib.tinyasr_load_file.restype = c_void_p

    lib.tinyasr_set_para_file.argtypes = [c_void_p, c_char_p, c_char_p, c_size_t]
    lib.tinyasr_set_para_file.restype = c_int

    lib.tinyasr_free.argtypes = [c_void_p]
    lib.tinyasr_free.restype = None

    lib.tinyasr_chunk_ms.argtypes = [c_void_p]
    lib.tinyasr_chunk_ms.restype = c_uint32

    lib.tinyasr_lang_count.argtypes = [c_void_p]
    lib.tinyasr_lang_count.restype = c_uint32

    lib.tinyasr_lang.argtypes = [c_void_p, c_uint32]
    lib.tinyasr_lang.restype = c_char_p

    lib.tinyasr_set_threads.argtypes = [c_void_p, c_uint32]
    lib.tinyasr_set_threads.restype = None

    lib.tinyasr_session_new.argtypes = [
        c_void_p, c_char_p, c_void_p, c_uint32, c_int, c_char_p, c_size_t,
    ]
    lib.tinyasr_session_new.restype = c_void_p

    lib.tinyasr_session_push.argtypes = [c_void_p, c_float_p, c_size_t]
    lib.tinyasr_session_push.restype = c_char_p

    lib.tinyasr_session_finish.argtypes = [c_void_p]
    lib.tinyasr_session_finish.restype = c_char_p

    lib.tinyasr_session_lang.argtypes = [c_void_p]
    lib.tinyasr_session_lang.restype = c_char_p

    lib.tinyasr_session_set_context.argtypes = [
        c_void_p, c_char_p, c_char_p, c_char_p, c_float,
    ]
    lib.tinyasr_session_set_context.restype = None

    lib.tinyasr_session_free.argtypes = [c_void_p]
    lib.tinyasr_session_free.restype = None

    lib.tinyasr_file_new.argtypes = [
        c_void_p, c_char_p, c_uint32, c_char_p, c_size_t,
    ]
    lib.tinyasr_file_new.restype = c_void_p

    lib.tinyasr_file_set_context.argtypes = [
        c_void_p, c_char_p, c_char_p, c_char_p, c_float,
    ]
    lib.tinyasr_file_set_context.restype = None

    lib.tinyasr_file_push.argtypes = [c_void_p, c_float_p, c_size_t]
    lib.tinyasr_file_push.restype = None

    lib.tinyasr_file_finish.argtypes = [c_void_p]
    lib.tinyasr_file_finish.restype = None

    lib.tinyasr_file_lang.argtypes = [c_void_p]
    lib.tinyasr_file_lang.restype = c_char_p

    lib.tinyasr_file_next.argtypes = [c_void_p]
    lib.tinyasr_file_next.restype = c_char_p

    lib.tinyasr_file_progress.argtypes = [c_void_p]
    lib.tinyasr_file_progress.restype = c_float

    lib.tinyasr_file_position.argtypes = [c_void_p]
    lib.tinyasr_file_position.restype = c_float

    lib.tinyasr_file_free.argtypes = [c_void_p]
    lib.tinyasr_file_free.restype = None


def load_library(custom_path: str | None = None) -> ctypes.CDLL:
    """Load and cache the native TinyASR CDLL."""
    global _LIB_CACHE
    path = dll_path(custom_path)
    with _LIB_LOCK:
        if _LIB_CACHE is not None and _LIB_CACHE[0] == path:
            return _LIB_CACHE[1]
        if not os.path.isfile(path):
            raise TinyASRError(f"tinyasr.dll not found at {path}")
        try:
            lib = ctypes.CDLL(path)
        except OSError as exc:
            raise TinyASRError(f"failed to load {path}: {exc}") from exc
        _configure_signatures(lib)
        _LIB_CACHE = (path, lib)
        return lib


def version(custom_path: str | None = None) -> int:
    """Return the native tinyasr API/format version."""
    return int(load_library(custom_path).tinyasr_version())


def _encode_path(path: str) -> bytes:
    return os.path.abspath(path).encode("utf-8")


def _encode_opt(value: str | None) -> bytes | None:
    if not value:
        return None
    return value.encode("utf-8")


def _err_text(buf: ctypes.Array[ctypes.c_char]) -> str:
    return bytes(buf.value).decode("utf-8", errors="replace").strip()


def _as_float32_ptr(pcm: Any) -> tuple[Any, int]:
    """Return a (POINTER(c_float), length) view over a 1-D float32 array or buffer."""
    if hasattr(pcm, "ctypes") and hasattr(pcm, "dtype"):
        import numpy as np
        arr = np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return (ctypes.c_float * 1)(), 0
        return arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), int(arr.size)
    seq = list(pcm)
    n = len(seq)
    if n == 0:
        return (ctypes.c_float * 1)(), 0
    buf = (ctypes.c_float * n)(*seq)
    return buf, n


def _decode_json(raw: bytes | None) -> Any:
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))


class TinyASRModels:
    """Owned handle to a loaded TinyASR (.tzf) + Silero VAD (.onnx) pair."""

    def __init__(
        self,
        asr_path: str,
        vad_path: str,
        *,
        threads: int = 4,
        para_path: str | None = None,
        custom_dll: str | None = None,
    ) -> None:
        self._lib = load_library(custom_dll)
        self._ptr: int | None = None
        err = ctypes.create_string_buffer(_ERR_BUF_SIZE)
        ptr = self._lib.tinyasr_load_file(
            _encode_path(asr_path),
            _encode_path(vad_path),
            err,
            _ERR_BUF_SIZE,
        )
        if not ptr:
            raise TinyASRError(_err_text(err) or "tinyasr_load_file failed")
        self._ptr = int(ptr)
        if threads > 0:
            self._lib.tinyasr_set_threads(self._ptr, int(threads))
        if para_path and os.path.isfile(para_path):
            para_err = ctypes.create_string_buffer(_ERR_BUF_SIZE)
            ok = self._lib.tinyasr_set_para_file(
                self._ptr, _encode_path(para_path), para_err, _ERR_BUF_SIZE,
            )
            if not ok:
                self.close()
                raise TinyASRError(
                    _err_text(para_err) or "tinyasr_set_para_file failed"
                )

    @property
    def ptr(self) -> int:
        if not self._ptr:
            raise TinyASRError("TinyASRModels is closed")
        return self._ptr

    @property
    def chunk_ms(self) -> int:
        return int(self._lib.tinyasr_chunk_ms(self.ptr))

    @property
    def languages(self) -> tuple[str, ...]:
        count = int(self._lib.tinyasr_lang_count(self.ptr))
        out: list[str] = []
        for idx in range(count):
            raw = self._lib.tinyasr_lang(self.ptr, idx)
            if raw:
                out.append(raw.decode("utf-8"))
        return tuple(out)

    def new_session(
        self,
        lang: str,
        *,
        beam: int = 0,
        low_cpu: bool = False,
    ) -> TinyASRSession:
        return TinyASRSession(self, lang, beam=beam, low_cpu=low_cpu)

    def new_file(self, lang: str, *, beam: int = 0) -> TinyASRFile:
        return TinyASRFile(self, lang, beam=beam)

    def close(self) -> None:
        ptr = self._ptr
        if ptr:
            self._ptr = None
            self._lib.tinyasr_free(ptr)

    def __enter__(self) -> TinyASRModels:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


class TinyASRSession:
    """Live streaming + second-pass dictation session."""

    def __init__(
        self,
        models: TinyASRModels,
        lang: str,
        *,
        beam: int = 0,
        low_cpu: bool = False,
    ) -> None:
        self._models = models
        self._lib = models._lib
        self._ptr: int | None = None
        err = ctypes.create_string_buffer(_ERR_BUF_SIZE)
        ptr = self._lib.tinyasr_session_new(
            models.ptr,
            str(lang or "").strip().encode("utf-8"),
            None,
            int(beam),
            1 if low_cpu else 0,
            err,
            _ERR_BUF_SIZE,
        )
        if not ptr:
            raise TinyASRError(_err_text(err) or "tinyasr_session_new failed")
        self._ptr = int(ptr)

    @property
    def ptr(self) -> int:
        if not self._ptr:
            raise TinyASRError("TinyASRSession is closed")
        return self._ptr

    def set_context(
        self,
        *,
        title: str | None = None,
        description: str | None = None,
        caption: str | None = None,
        score: float = 0.0,
    ) -> None:
        self._lib.tinyasr_session_set_context(
            self.ptr,
            _encode_opt(title),
            _encode_opt(description),
            _encode_opt(caption),
            float(score),
        )

    def push(self, pcm: Any) -> list[dict[str, Any]]:
        buf, n = _as_float32_ptr(pcm)
        if n <= 0:
            return []
        raw = self._lib.tinyasr_session_push(self.ptr, buf, n)
        return _decode_json(raw) or []

    def finish(self) -> list[dict[str, Any]]:
        raw = self._lib.tinyasr_session_finish(self.ptr)
        return _decode_json(raw) or []

    def close(self) -> None:
        ptr = self._ptr
        if ptr:
            self._ptr = None
            self._lib.tinyasr_session_free(ptr)

    def __enter__(self) -> TinyASRSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


class TinyASRFile:
    """Chunked full-context file decoder with bounded RAM."""

    def __init__(
        self,
        models: TinyASRModels,
        lang: str,
        *,
        beam: int = 0,
    ) -> None:
        self._models = models
        self._lib = models._lib
        self._ptr: int | None = None
        err = ctypes.create_string_buffer(_ERR_BUF_SIZE)
        ptr = self._lib.tinyasr_file_new(
            models.ptr,
            str(lang or "").strip().encode("utf-8"),
            int(beam),
            err,
            _ERR_BUF_SIZE,
        )
        if not ptr:
            raise TinyASRError(_err_text(err) or "tinyasr_file_new failed")
        self._ptr = int(ptr)

    @property
    def ptr(self) -> int:
        if not self._ptr:
            raise TinyASRError("TinyASRFile is closed")
        return self._ptr

    def set_context(
        self,
        *,
        title: str | None = None,
        description: str | None = None,
        caption: str | None = None,
        score: float = 0.0,
    ) -> None:
        self._lib.tinyasr_file_set_context(
            self.ptr,
            _encode_opt(title),
            _encode_opt(description),
            _encode_opt(caption),
            float(score),
        )

    def push(self, pcm: Any) -> None:
        buf, n = _as_float32_ptr(pcm)
        if n > 0:
            self._lib.tinyasr_file_push(self.ptr, buf, n)

    def finish(self) -> None:
        self._lib.tinyasr_file_finish(self.ptr)

    def next_words(self) -> list[dict[str, Any]] | None:
        raw = self._lib.tinyasr_file_next(self.ptr)
        if not raw:
            return None
        parsed = _decode_json(raw)
        return list(parsed) if isinstance(parsed, list) else None

    @property
    def progress(self) -> float:
        return float(self._lib.tinyasr_file_progress(self.ptr))

    @property
    def position(self) -> float:
        return float(self._lib.tinyasr_file_position(self.ptr))

    def close(self) -> None:
        ptr = self._ptr
        if ptr:
            self._ptr = None
            self._lib.tinyasr_file_free(ptr)

    def __enter__(self) -> TinyASRFile:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()
