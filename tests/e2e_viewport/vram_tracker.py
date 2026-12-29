#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Per-process Windows WDDM GPU VRAM tracker using PDH (primary) and NVML (cross-check)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time


# Windows PDH constants
PDH_FMT_DOUBLE = 0x00000200
PDH_MORE_DATA = 0x800007D2

TH32CS_SNAPPROCESS = 0x00000002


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


def sample_pid_tree(root_pid: int, checkpoint: str = "sample") -> dict:
    """Sample per-process GPU Dedicated & Shared Usage via Windows PDH."""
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
