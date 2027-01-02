# SPDX-License-Identifier: Apache-2.0
"""Resolve the selected native Houdini installation for runtime gates."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import sys
from typing import Mapping


def hfs_root(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path | None:
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    root = env.get("HFS") or env.get("HOUDINI_ROOT")
    if root:
        return Path(root).expanduser()
    executable = shutil.which("hython.exe" if platform == "win32" else "hython", path=env.get("PATH", ""))
    if executable:
        return Path(executable).resolve().parent.parent
    if platform == "win32":
        return Path("C:/Program Files/Side Effects Software/Houdini 21.0.440")
    return None


def executable_name(name: str, platform: str | None = None) -> str:
    platform = sys.platform if platform is None else platform
    return name + (".exe" if platform == "win32" else "")


def houdini_executable(name: str, env: Mapping[str, str] | None = None, platform: str | None = None) -> str:
    root = hfs_root(env, platform)
    filename = executable_name(name, platform)
    return str(root / "bin" / filename) if root else filename


def houdini_major_minor() -> str:
    root = hfs_root()
    if root:
        header = root / "toolkit/include/SYS/SYS_Version.h"
        try:
            text = header.read_text(encoding="utf-8")
            major = re.search(r"#define\s+SYS_VERSION_MAJOR_INT\s+(\d+)", text)
            minor = re.search(r"#define\s+SYS_VERSION_MINOR_INT\s+(\d+)", text)
            if major and minor:
                return f"{major[1]}.{minor[1]}"
        except OSError:
            pass
    # Houdini expands __HVER__ in HOUDINI_USER_PREF_DIR. No guessed native
    # version needs to be created when the SDK header is unavailable.
    return "__HVER__"


def ocio_config() -> str:
    if os.environ.get("OCIO"):
        return os.environ["OCIO"]
    root = hfs_root()
    if root:
        directory = root / "packages/ocio"
        preferred = directory / "houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio"
        if preferred.is_file():
            return str(preferred)
        configs = sorted(directory.glob("*.ocio"))
        if len(configs) == 1:
            return str(configs[0])
    return ""


def gpu_backend(env: Mapping[str, str] | None = None, platform: str | None = None) -> str:
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    backend = env.get("HC_TEST_DEVICE", env.get("CYCLES_DEVICE", "METAL" if platform == "darwin" else "OPTIX")).upper()
    if backend not in {"OPTIX", "CUDA", "HIP", "METAL"}:
        raise ValueError(f"Runtime GPU gates require an explicit supported GPU backend, got {backend!r}")
    return backend
