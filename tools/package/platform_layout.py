# SPDX-License-Identifier: Apache-2.0
"""Native package layout, selected from recorded build metadata."""

from __future__ import annotations

import re

STAGE = "cycles/runtime_stage"


def normalize_platform(name: str) -> str:
    aliases = {"windows": "windows", "win32": "windows", "linux": "linux",
               "darwin": "macos", "macos": "macos", "Darwin": "macos",
               "Linux": "linux", "Windows": "windows"}
    try:
        return aliases[name]
    except KeyError as exc:
        raise ValueError(f"Unsupported package platform: {name!r}") from exc


def plugin_paths(platform: str = "windows") -> dict[str, str]:
    suffix = {"windows": ".dll", "linux": ".so", "macos": ".dylib"}[normalize_platform(platform)]
    return {
        "hdCycles": f"{STAGE}/hdCycles/hdCycles{suffix}",
        "hdCyclesDiscovery": f"{STAGE}/hdCycles/hdCyclesDiscovery{suffix}",
        "sdrCycles": f"{STAGE}/sdrCycles/sdrCycles{suffix}",
        "cycles_houdini_rop": f"{STAGE}/houdini/dso/cycles_houdini_rop{suffix}",
    }


def python_layout(version: str) -> str:
    if not re.fullmatch(r"3\.\d+", version):
        raise ValueError(f"Expected embedded Python major.minor, got {version!r}")
    return f"python{version}libs"
