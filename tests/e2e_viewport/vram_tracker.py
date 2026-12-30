#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Per-process Windows WDDM GPU VRAM tracker using PDH (primary) and NVML (cross-check)."""

from __future__ import annotations

import ctypes
from pathlib import Path
import re
import subprocess
import sys
import time

if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None


# Windows PDH constants
PDH_FMT_DOUBLE = 0x00000200
PDH_MORE_DATA = 0x800007D2

TH32CS_SNAPPROCESS = 0x00000002


if sys.platform == "win32":
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]


    class PDH_FMT_COUNTERVALUE(ctypes.Structure):
        _fields_ = [
            ("CStatus", wintypes.DWORD),
            ("doubleValue", ctypes.c_double),
        ]
else:
    PROCESSENTRY32W = None
    PDH_FMT_COUNTERVALUE = None


def get_pid_tree(root_pid: int) -> list[int]:
    """Return [root_pid, ...recursive child PIDs] via CreateToolhelp32Snapshot."""
    if root_pid <= 0:
        return []
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (-1, 0, wintypes.HANDLE(-1).value):
        return [root_pid]

    children_map: dict[int, list[int]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                children_map.setdefault(int(entry.th32ParentProcessID), []).append(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)

    visited: set[int] = set()
    stack = [int(root_pid)]
    result: list[int] = []
    while stack:
        pid = stack.pop()
        if pid in visited:
            continue
        visited.add(pid)
        result.append(pid)
        for child in children_map.get(pid, []):
            if child not in visited:
                stack.append(child)
    return result


def _query_pdh_sum_mb(counter_patterns: list[str], pid_filter: set[int] | None = None) -> float:
    pdh = ctypes.WinDLL("pdh", use_last_error=True)
    pdh.PdhExpandWildCardPathW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.DWORD,
    ]
    pdh.PdhExpandWildCardPathW.restype = wintypes.LONG
    pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)]
    pdh.PdhOpenQueryW.restype = wintypes.LONG
    pdh.PdhAddEnglishCounterW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        ctypes.c_size_t,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    pdh.PdhAddEnglishCounterW.restype = wintypes.LONG
    pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
    pdh.PdhCollectQueryData.restype = wintypes.LONG
    pdh.PdhGetFormattedCounterValue.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    pdh.PdhGetFormattedCounterValue.restype = wintypes.LONG
    pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]
    pdh.PdhCloseQuery.restype = wintypes.LONG

    prefixes = [f"(pid_{p}_" for p in pid_filter] if pid_filter else None
    expanded_paths: list[str] = []
    for pattern in counter_patterns:
        buf_size = wintypes.DWORD(0)
        rc = pdh.PdhExpandWildCardPathW(None, pattern, None, ctypes.byref(buf_size), 0)
        if (rc & 0xFFFFFFFF) not in (0, PDH_MORE_DATA) or buf_size.value == 0:
            continue
        buf = ctypes.create_unicode_buffer(buf_size.value + 1)
        rc = pdh.PdhExpandWildCardPathW(None, pattern, buf, ctypes.byref(buf_size), 0)
        if rc != 0:
            continue
        raw = ctypes.wstring_at(buf, buf_size.value)
        for part in raw.split("\0"):
            if not part:
                continue
            if prefixes is not None and not any(pref in part for pref in prefixes):
                continue
            expanded_paths.append(part)

    if not expanded_paths:
        return 0.0

    query = wintypes.HANDLE()
    if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
        return 0.0

    total_bytes = 0.0
    try:
        counters: list[wintypes.HANDLE] = []
        for path in expanded_paths:
            ch = wintypes.HANDLE()
            if pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(ch)) == 0:
                counters.append(ch)
        if not counters:
            return 0.0
        if pdh.PdhCollectQueryData(query) != 0:
            return 0.0
        for ch in counters:
            val = PDH_FMT_COUNTERVALUE()
            if pdh.PdhGetFormattedCounterValue(ch, PDH_FMT_DOUBLE, None, ctypes.byref(val)) == 0:
                if val.CStatus == 0 and val.doubleValue >= 0.0:
                    total_bytes += float(val.doubleValue)
    finally:
        pdh.PdhCloseQuery(query)
    return round(total_bytes / (1024.0 * 1024.0), 2)


def _query_nvml_pid_mb(pids: set[int]) -> float | None:
    """Secondary cross-check via nvml.dll. Returns None if unavailable on WDDM."""
    try:
        nvml = ctypes.WinDLL("nvml.dll")
    except OSError:
        return None
    if nvml.nvmlInit_v2() != 0:
        return None
    NVML_VALUE_NOT_AVAILABLE = 0xFFFFFFFFFFFFFFFF
    class NvmlProcessInfo(ctypes.Structure):
        _fields_ = [
            ("pid", ctypes.c_uint),
            ("usedGpuMemory", ctypes.c_ulonglong),
            ("gpuInstanceId", ctypes.c_uint),
            ("computeInstanceId", ctypes.c_uint),
        ]
    try:
        dev = ctypes.c_void_p()
        if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev)) != 0:
            return None
        total = 0
        found = False
        for fn_name in ("nvmlDeviceGetComputeRunningProcesses_v3", "nvmlDeviceGetGraphicsRunningProcesses_v3"):
            fn = getattr(nvml, fn_name, None)
            if fn is None:
                continue
            count = ctypes.c_uint(64)
            infos = (NvmlProcessInfo * 64)()
            rc = fn(dev, ctypes.byref(count), infos)
            if rc != 0:
                continue
            for i in range(min(count.value, 64)):
                if int(infos[i].pid) in pids and infos[i].usedGpuMemory != NVML_VALUE_NOT_AVAILABLE:
                    total += int(infos[i].usedGpuMemory)
                    found = True
        return round(total / (1024.0 * 1024.0), 2) if found else None
    except Exception:
        return None
    finally:
        try:
            nvml.nvmlShutdown()
        except Exception:
            pass


def _bytes_to_mb(value: int | float) -> float:
    return round(float(value) / (1024.0 * 1024.0), 2)


_UNIT_MULTIPLIERS = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024 * 1024,
    "mb": 1024 * 1024,
    "mib": 1024 * 1024,
    "g": 1024 * 1024 * 1024,
    "gb": 1024 * 1024 * 1024,
    "gib": 1024 * 1024 * 1024,
}


def parse_proc_fdinfo_drm_memory(text: str) -> dict[str, int]:
    """Parse DRM memory counters from Linux /proc/<pid>/fdinfo/* text.

    Returns a dict with integer byte counts (e.g. 'drm-memory-vram',
    'drm-memory-gtt', 'drm-resident-vram') and optional 'drm-client-id'.
    """
    result: dict[str, int] = {}
    pattern = re.compile(r"^(drm-[a-z0-9-]+):\s+(\d+)\s*([A-Za-z]*)$", re.IGNORECASE)
    for raw in text.splitlines():
        m = pattern.match(raw.strip())
        if not m:
            continue
        key = m.group(1).lower()
        val = int(m.group(2))
        unit = m.group(3).lower()
        if key == "drm-client-id":
            result[key] = val
        elif key.startswith("drm-memory-") or key.startswith("drm-resident-"):
            mult = _UNIT_MULTIPLIERS.get(unit, 1)
            result[key] = val * mult
    return result


def query_linux_drm_fdinfo_mb(
    pids: set[int],
    proc_root: Path = Path("/proc"),
) -> tuple[float, float]:
    """Aggregate Linux DRM/ROCm VRAM & GTT usage (MB) from /proc/<pid>/fdinfo/*.

    Deduplicates entries sharing the same (pid, drm-client-id) so duplicated
    file descriptors are not double-counted.
    """
    seen_clients: set[tuple[int, int]] = set()
    vram_bytes = 0
    gtt_bytes = 0
    for pid in pids:
        fdinfo_dir = proc_root / str(pid) / "fdinfo"
        if not fdinfo_dir.is_dir():
            continue
        try:
            entries = list(fdinfo_dir.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                text = entry.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            parsed = parse_proc_fdinfo_drm_memory(text)
            if not parsed:
                continue
            client_id = parsed.get("drm-client-id")
            if client_id is not None:
                key = (pid, client_id)
                if key in seen_clients:
                    continue
                seen_clients.add(key)
            vram_val = parsed.get("drm-memory-vram", parsed.get("drm-resident-vram", 0))
            gtt_val = parsed.get("drm-memory-gtt", 0)
            vram_bytes += int(vram_val)
            gtt_bytes += int(gtt_val)
    return _bytes_to_mb(vram_bytes), _bytes_to_mb(gtt_bytes)


def query_linux_nvml_pid_mb(pids: set[int]) -> float | None:
    """Query per-process GPU memory (MB) via libnvidia-ml.so.1 on Linux."""
    try:
        nvml = ctypes.CDLL("libnvidia-ml.so.1")
    except OSError:
        return None
    if nvml.nvmlInit_v2() != 0:
        return None
    NVML_VALUE_NOT_AVAILABLE = 0xFFFFFFFFFFFFFFFF

    class NvmlProcessInfo(ctypes.Structure):
        _fields_ = [
            ("pid", ctypes.c_uint),
            ("usedGpuMemory", ctypes.c_ulonglong),
            ("gpuInstanceId", ctypes.c_uint),
            ("computeInstanceId", ctypes.c_uint),
        ]

    try:
        dev = ctypes.c_void_p()
        if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev)) != 0:
            return None
        total = 0
        found = False
        for fn_name in ("nvmlDeviceGetComputeRunningProcesses_v3", "nvmlDeviceGetGraphicsRunningProcesses_v3"):
            fn = getattr(nvml, fn_name, None)
            if fn is None:
                continue
            count = ctypes.c_uint(64)
            infos = (NvmlProcessInfo * 64)()
            rc = fn(dev, ctypes.byref(count), infos)
            if rc != 0:
                continue
            for i in range(min(count.value, 64)):
                if int(infos[i].pid) in pids and infos[i].usedGpuMemory != NVML_VALUE_NOT_AVAILABLE:
                    total += int(infos[i].usedGpuMemory)
                    found = True
        return _bytes_to_mb(total) if found else None
    except Exception:
        return None
    finally:
        try:
            nvml.nvmlShutdown()
        except Exception:
            pass


def parse_macos_metal_memory_mb(text: str) -> float | None:
    """Parse Metal/GPU memory usage (MB) from macOS ioreg or footprint output."""
    if not text:
        return None
    # ioreg -r -d 1 -w 0 -c IOAccelerator
    ioreg_match = re.search(
        r'"(?:In use system memory|Alloc system memory)"\s*=\s*(\d+)',
        text,
        re.IGNORECASE,
    )
    if ioreg_match:
        return _bytes_to_mb(int(ioreg_match.group(1)))
    # footprint / metal summary line, e.g. "phys_footprint: 256.5 MB" or "Metal: 128 MB"
    fp_match = re.search(
        r"(?:phys_footprint|Metal(?:\s+memory)?)\s*[:=]\s*(\d+(?:\.\d+)?)\s*(B|KB|KiB|MB|MiB|GB|GiB)?",
        text,
        re.IGNORECASE,
    )
    if fp_match:
        val = float(fp_match.group(1))
        unit = (fp_match.group(2) or "MB").lower()
        return _bytes_to_mb(val * _UNIT_MULTIPLIERS.get(unit, 1024 * 1024))
    return None


def query_macos_metal_mb(pids: set[int]) -> float | None:
    """Best-effort macOS Metal memory query via ioreg.

    Note: ``ioreg -c IOAccelerator`` reports accelerator-wide memory rather
    than per-PID memory; ``pids`` is retained for API symmetry with Windows/Linux.
    """
    try:
        proc = subprocess.run(
            ["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return parse_macos_metal_memory_mb(proc.stdout)


def sample_linux_pid_tree(root_pid: int, checkpoint: str = "sample") -> dict:
    """Sample per-process GPU VRAM usage on Linux (NVML + ROCm/DRM fdinfo)."""
    pids = [int(root_pid)] if root_pid > 0 else []
    pid_set = set(pids)
    fdinfo_vram_mb, fdinfo_gtt_mb = query_linux_drm_fdinfo_mb(pid_set)
    nvml_pid_mb = query_linux_nvml_pid_mb(pid_set)
    source = "linux_nvml" if nvml_pid_mb is not None else "linux_drm_fdinfo"
    dedicated_mb = nvml_pid_mb if nvml_pid_mb is not None else fdinfo_vram_mb
    return {
        "checkpoint": checkpoint,
        "pids": pids,
        "source": source,
        "dedicated_mb": dedicated_mb,
        "shared_mb": fdinfo_gtt_mb,
        "nvml_pid_mb": nvml_pid_mb,
        "timestamp_ms": int(time.time() * 1000),
    }


def sample_macos_pid_tree(root_pid: int, checkpoint: str = "sample") -> dict:
    """Sample Metal GPU memory usage on macOS."""
    pids = [int(root_pid)] if root_pid > 0 else []
    metal_mb = query_macos_metal_mb(set(pids))
    return {
        "checkpoint": checkpoint,
        "pids": pids,
        "source": "macos_metal",
        "dedicated_mb": metal_mb if metal_mb is not None else 0.0,
        "shared_mb": 0.0,
        "nvml_pid_mb": None,
        "timestamp_ms": int(time.time() * 1000),
    }


def sample_pid_tree(root_pid: int, checkpoint: str = "sample") -> dict:
    """Sample per-process GPU Dedicated & Shared Usage via Windows PDH (primary),
    or Linux NVML/ROCm fdinfo / macOS Metal on non-Windows hosts."""
    if sys.platform.startswith("linux"):
        return sample_linux_pid_tree(root_pid, checkpoint=checkpoint)
    if sys.platform == "darwin":
        return sample_macos_pid_tree(root_pid, checkpoint=checkpoint)
    pids = get_pid_tree(root_pid)
    pid_set = set(pids)
    dedicated_mb = _query_pdh_sum_mb([r"\GPU Process Memory(*)\Dedicated Usage"], pid_filter=pid_set)
    shared_mb = _query_pdh_sum_mb([r"\GPU Process Memory(*)\Shared Usage"], pid_filter=pid_set)
    nvml_pid_mb = _query_nvml_pid_mb(pid_set)
    return {
        "checkpoint": checkpoint,
        "pids": pids,
        "source": "pdh_wddm",
        "dedicated_mb": dedicated_mb,
        "shared_mb": shared_mb,
        "nvml_pid_mb": nvml_pid_mb,
        "timestamp_ms": int(time.time() * 1000),
    }


if __name__ == "__main__":
    import json, os
    print(json.dumps(sample_pid_tree(os.getpid(), "self_test"), indent=2))
