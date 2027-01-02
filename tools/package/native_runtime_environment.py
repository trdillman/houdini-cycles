# SPDX-License-Identifier: Apache-2.0
"""Use selected native SDK/provider directories rather than an ambient PATH."""
from __future__ import annotations
import json
from pathlib import Path
import sys


def configure_native_runtime(env: dict[str, str], build_directory: Path, configuration: str,
                             *, package_directory: Path | None = None, platform: str | None = None) -> list[str]:
    manifest = build_directory / "generated/qualification" / configuration / "native_runtime_paths.json"
    data = json.loads(manifest.read_bytes())
    directories = data.get("directories", [])
    sdk_count = data.get("sdk_directory_count")
    if data.get("schema") != 1 or not directories or len(directories) != len(set(directories)):
        raise ValueError("native SDK/provider path manifest is missing, empty or duplicated")
    if any(not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_dir() for value in directories):
        raise ValueError("configured native SDK/provider directory is missing")
    if type(sdk_count) is not int or not 0 < sdk_count <= len(directories):
        raise ValueError("configured native SDK path priority is missing")
    selected = list(directories)
    native_platform = platform or sys.platform
    if package_directory is not None:
        folders = ("bin",) if native_platform == "win32" else ("lib", "lib64", "bin")
        candidates = [package_directory / "cycles/runtime_stage" / folder for folder in folders]
        candidates = [str(path.resolve()) for path in candidates if path.is_dir()]
        if not candidates:
            raise ValueError("staged candidate runtime directory is missing")
        selected[sdk_count:sdk_count] = candidates
    if package_directory is not None:
        # CTest must select the same candidate at discovery/execution time;
        # otherwise generated test properties can reintroduce bootstrap DLLs.
        env["HOUDINI_CYCLES_TEST_PACKAGE_DIR"] = str(package_directory.resolve())
    selected = list(dict.fromkeys(selected))
    separator = ";" if native_platform == "win32" else ":"
    variables = ["PATH"]
    if native_platform == "darwin":
        variables.append("DYLD_FALLBACK_LIBRARY_PATH")
    elif native_platform != "win32":
        variables.append("LD_LIBRARY_PATH")
    for name in variables:
        env[name] = separator.join(selected + ([env[name]] if env.get(name) else []))
    return selected
