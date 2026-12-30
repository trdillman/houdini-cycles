#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pure-Python unit tests for tests/e2e_viewport/vram_tracker.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys


_MOD_PATH = Path(__file__).resolve().parents[2] / "tests" / "e2e_viewport" / "vram_tracker.py"
_SPEC = importlib.util.spec_from_file_location("vram_tracker", _MOD_PATH)
assert _SPEC is not None and _SPEC.loader is not None
vt = importlib.util.module_from_spec(_SPEC)
sys.modules["vram_tracker"] = vt
_SPEC.loader.exec_module(vt)


def test_parse_proc_fdinfo_drm_memory_units():
    sample = """
pos:\t0
flags:\t02100002
drm-driver:\tamdgpu
drm-client-id:\t42
drm-memory-vram:\t262144 KiB
drm-memory-gtt:\t64 MiB
drm-resident-vram:\t1 GiB
"""
    parsed = vt.parse_proc_fdinfo_drm_memory(sample)
    assert parsed["drm-client-id"] == 42
    assert parsed["drm-memory-vram"] == 262144 * 1024
    assert parsed["drm-memory-gtt"] == 64 * 1024 * 1024
    assert parsed["drm-resident-vram"] == 1024 * 1024 * 1024


def test_query_linux_drm_fdinfo_mb_deduplicates_client_id(tmp_path):
    fdinfo = tmp_path / "1234" / "fdinfo"
    fdinfo.mkdir(parents=True)
    entry_a = """
drm-client-id:\t7
drm-memory-vram:\t512 MiB
drm-memory-gtt:\t128 MiB
"""
    entry_b = """
drm-client-id:\t7
drm-memory-vram:\t512 MiB
drm-memory-gtt:\t128 MiB
"""
    entry_c = """
drm-client-id:\t8
drm-memory-vram:\t256 MiB
drm-memory-gtt:\t64 MiB
"""
    (fdinfo / "10").write_text(entry_a, encoding="utf-8")
    (fdinfo / "11").write_text(entry_b, encoding="utf-8")
    (fdinfo / "12").write_text(entry_c, encoding="utf-8")
    (fdinfo / "13").write_text("pos:\t0\nflags:\t0\n", encoding="utf-8")

    vram_mb, gtt_mb = vt.query_linux_drm_fdinfo_mb({1234}, proc_root=tmp_path)
    assert vram_mb == 768.0
    assert gtt_mb == 192.0


def test_parse_macos_metal_memory_mb_formats():
    ioreg = '  "PerformanceStatistics" = {"In use system memory"=1073741824,"Device Utilization %"=42}'
    assert vt.parse_macos_metal_memory_mb(ioreg) == 1024.0

    fp = "phys_footprint: 384.5 MB\n"
    assert vt.parse_macos_metal_memory_mb(fp) == 384.5

    metal_gb = "Metal memory: 2 GB\n"
    assert vt.parse_macos_metal_memory_mb(metal_gb) == 2048.0

    assert vt.parse_macos_metal_memory_mb("unrelated output") is None
    assert vt.parse_macos_metal_memory_mb("") is None


def test_sample_pid_tree_dispatch_linux(monkeypatch):
    monkeypatch.setattr(vt.sys, "platform", "linux")
    monkeypatch.setattr(vt, "query_linux_drm_fdinfo_mb", lambda _pids: (512.0, 64.0))
    monkeypatch.setattr(vt, "query_linux_nvml_pid_mb", lambda _pids: None)

    sample = vt.sample_pid_tree(4242, checkpoint="after_render")
    assert sample["source"] == "linux_drm_fdinfo"
    assert sample["checkpoint"] == "after_render"
    assert sample["pids"] == [4242]
    assert sample["dedicated_mb"] == 512.0
    assert sample["shared_mb"] == 64.0
    assert sample["nvml_pid_mb"] is None
    assert isinstance(sample["timestamp_ms"], int)


def test_sample_pid_tree_dispatch_macos(monkeypatch):
    monkeypatch.setattr(vt.sys, "platform", "darwin")
    monkeypatch.setattr(vt, "query_macos_metal_mb", lambda _pids: 320.25)

    sample = vt.sample_pid_tree(5151, checkpoint="metal_check")
    assert sample["source"] == "macos_metal"
    assert sample["checkpoint"] == "metal_check"
    assert sample["pids"] == [5151]
    assert sample["dedicated_mb"] == 320.25
    assert sample["shared_mb"] == 0.0
    assert sample["nvml_pid_mb"] is None


def test_sample_pid_tree_dispatch_windows_pdh(monkeypatch):
    monkeypatch.setattr(vt.sys, "platform", "win32")
    monkeypatch.setattr(vt, "get_pid_tree", lambda pid: [pid, pid + 1])
    calls = []

    def fake_pdh(patterns, pid_filter=None):
        calls.append((patterns, pid_filter))
        return 1024.0 if "Dedicated" in patterns[0] else 128.0

    monkeypatch.setattr(vt, "_query_pdh_sum_mb", fake_pdh)
    monkeypatch.setattr(vt, "_query_nvml_pid_mb", lambda _pids: 1000.0)

    sample = vt.sample_pid_tree(100, checkpoint="wddm_check")
    assert sample["source"] == "pdh_wddm"
    assert sample["pids"] == [100, 101]
    assert sample["dedicated_mb"] == 1024.0
    assert sample["shared_mb"] == 128.0
    assert sample["nvml_pid_mb"] == 1000.0
    assert len(calls) == 2
