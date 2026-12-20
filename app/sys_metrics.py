"""Lightweight system load telemetry (CPU, RAM, NVIDIA GPU/VRAM).

Uses pure Win32 kernel32 calls for CPU and RAM (zero third-party packages)
and an optional non-blocking ``nvidia-smi`` query with ``CREATE_NO_WINDOW``
for NVIDIA GPU utilization and VRAM. Strictly ASCII and safe on headless/CI
hosts where hardware probes are absent.
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_CPU_INFO_CACHE: tuple[str, int] | None = None


def read_cpu_info() -> tuple[str, int]:
    """Return ``(brand_name, logical_threads)`` cached for the process lifetime."""
    global _CPU_INFO_CACHE
    if _CPU_INFO_CACHE is not None:
        return _CPU_INFO_CACHE
    threads = int(os.cpu_count() or 0)
    name = ""
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            import winreg

            key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                name = " ".join(str(val or "").split())
    if len(name) > 38:
        name = name[:35].rstrip() + "..."
    _CPU_INFO_CACHE = (name or "CPU", threads)
    return _CPU_INFO_CACHE


@dataclass(frozen=True)
class RamMetrics:
    used_mb: float
    total_mb: float
    percent: float


@dataclass(frozen=True)
class GpuMetrics:
    name: str
    util_percent: float
    used_mb: float
    total_mb: float

    @property
    def mem_percent(self) -> float:
        if self.total_mb <= 0:
            return 0.0
        return max(0.0, min(100.0, (self.used_mb / self.total_mb) * 100.0))


@dataclass(frozen=True)
class SystemSnapshot:
    cpu_percent: float | None
    ram: RamMetrics | None
    gpu: GpuMetrics | None
    app_ram_mb: int = 0


def load_bar_color(percent: float | None) -> str:
    """Return a subtle traffic-light accent matching the Settings dark theme."""
    if percent is None:
        return "#394252"
    if percent >= 85.0:
        return "#E06161"
    if percent >= 65.0:
        return "#E6A84C"
    return "#38B87C"


def format_gb(mb: float) -> str:
    """Format megabytes as compact gigabytes (e.g. '12.4')."""
    return f"{max(0.0, float(mb)) / 1024.0:.1f}"


def parse_nvidia_smi(output: str) -> GpuMetrics | None:
    """Parse one CSV line from ``nvidia-smi`` into ``GpuMetrics``."""
    if not output:
        return None
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            name = parts[0]
            util = float(parts[1])
            used_mb = float(parts[2])
            total_mb = float(parts[3])
        except ValueError:
            continue
        if total_mb <= 0:
            continue
        return GpuMetrics(
            name=name,
            util_percent=max(0.0, min(100.0, util)),
            used_mb=max(0.0, used_mb),
            total_mb=total_mb,
        )
    return None


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _ft_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


class CpuSampler:
    """Computes total system CPU % between calls via Win32 ``GetSystemTimes``."""

    def __init__(self) -> None:
        self._prev: tuple[int, int, int] | None = None

    def compute(self, idle: int, kernel: int, user: int) -> float | None:
        """Pure delta helper (testable without Windows APIs)."""
        cur = (int(idle), int(kernel), int(user))
        prev = self._prev
        self._prev = cur
        if prev is None:
            return None
        d_idle = cur[0] - prev[0]
        d_kernel = cur[1] - prev[1]
        d_user = cur[2] - prev[2]
        total = d_kernel + d_user
        if total <= 0 or d_idle < 0:
            return None
        busy = max(0, total - d_idle)
        return max(0.0, min(100.0, (busy / total) * 100.0))

    def sample(self) -> float | None:
        if sys.platform != "win32":
            return None
        try:
            idle = _FILETIME()
            kernel = _FILETIME()
            user = _FILETIME()
            ok = ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            )
            if not ok:
                return None
            return self.compute(_ft_int(idle), _ft_int(kernel), _ft_int(user))
        except Exception:  # noqa: BLE001 - best-effort telemetry
            return None


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def read_ram() -> RamMetrics | None:
    """Return physical RAM usage on Windows, or None elsewhere."""
    if sys.platform != "win32":
        return None
    try:
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        if not ok or stat.ullTotalPhys <= 0:
            return None
        total_mb = stat.ullTotalPhys / (1024.0 * 1024.0)
        avail_mb = stat.ullAvailPhys / (1024.0 * 1024.0)
        used_mb = max(0.0, total_mb - avail_mb)
        pct = max(0.0, min(100.0, (used_mb / total_mb) * 100.0))
        return RamMetrics(used_mb=used_mb, total_mb=total_mb, percent=pct)
    except Exception:  # noqa: BLE001 - best-effort telemetry
        return None


def read_gpu(timeout_s: float = 1.5) -> GpuMetrics | None:
    """Query NVIDIA GPU load and VRAM via ``nvidia-smi`` without a console."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    kwargs: dict[str, object] = {
        "capture_output": True,
        "text": True,
        "timeout": max(0.3, float(timeout_s)),
        "shell": False,
    }
    if _CREATE_NO_WINDOW:
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        proc = subprocess.run(  # noqa: S603 - fixed nvidia-smi binary path
            [
                exe,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            **kwargs,  # type: ignore[arg-type]
        )
        if proc.returncode == 0:
            return parse_nvidia_smi(proc.stdout or "")
    return None


def sample_all(
    cpu_sampler: CpuSampler,
    *,
    include_gpu: bool = True,
    app_ram_mb: int = 0,
) -> SystemSnapshot:
    """Collect one non-throwing snapshot of CPU, RAM, and optional GPU load."""
    return SystemSnapshot(
        cpu_percent=cpu_sampler.sample(),
        ram=read_ram(),
        gpu=read_gpu() if include_gpu else None,
        app_ram_mb=max(0, int(app_ram_mb or 0)),
    )
