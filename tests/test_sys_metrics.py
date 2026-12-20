"""Unit tests for lightweight system load telemetry helpers."""
from __future__ import annotations

import pytest
import sys_metrics


def test_parse_nvidia_smi_valid_line() -> None:
    sample = "NVIDIA GeForce RTX 4070, 42, 3072, 12288\n"
    gpu = sys_metrics.parse_nvidia_smi(sample)
    assert gpu is not None
    assert gpu.name == "NVIDIA GeForce RTX 4070"
    assert gpu.util_percent == pytest.approx(42.0)
    assert gpu.used_mb == pytest.approx(3072.0)
    assert gpu.total_mb == pytest.approx(12288.0)
    assert gpu.mem_percent == pytest.approx(25.0)


def test_parse_nvidia_smi_handles_empty_and_invalid() -> None:
    assert sys_metrics.parse_nvidia_smi("") is None
    assert sys_metrics.parse_nvidia_smi("N/A, N/A, 0, 0") is None
    assert sys_metrics.parse_nvidia_smi("broken") is None


def test_cpu_sampler_delta_math() -> None:
    sampler = sys_metrics.CpuSampler()
    assert sampler.compute(100, 200, 200) is None
    # Total delta = 100 + 100 = 200, idle delta = 50 -> 75% busy
    pct = sampler.compute(150, 300, 300)
    assert pct == pytest.approx(75.0)
    # Zero delta returns None
    assert sampler.compute(150, 300, 300) is None


def test_load_bar_color_thresholds() -> None:
    assert sys_metrics.load_bar_color(None) == "#394252"
    assert sys_metrics.load_bar_color(20.0) == "#38B87C"
    assert sys_metrics.load_bar_color(64.9) == "#38B87C"
    assert sys_metrics.load_bar_color(65.0) == "#E6A84C"
    assert sys_metrics.load_bar_color(84.9) == "#E6A84C"
    assert sys_metrics.load_bar_color(85.0) == "#E06161"
    assert sys_metrics.load_bar_color(99.5) == "#E06161"


def test_format_gb() -> None:
    assert sys_metrics.format_gb(1024) == "1.0"
    assert sys_metrics.format_gb(12800) == "12.5"
    assert sys_metrics.format_gb(-5) == "0.0"


def test_read_cpu_info_returns_name_and_threads() -> None:
    name, threads = sys_metrics.read_cpu_info()
    assert isinstance(name, str) and name
    assert isinstance(threads, int) and threads >= 0
