"""Persistent machine preferences for Cycles interactive rendering.

These values configure the local runtime only. Scene-authored renderer and
device settings remain on the Render Settings prim and are never duplicated in
this file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping


SCHEMA = "cycles_houdini.render_preferences.v1"
FILE_NAME = "render_preferences.json"
SUPPORTED_DEVICES = ("CPU", "CUDA", "OPTIX")
DEFAULTS = {
    "schema": SCHEMA,
    "device": "CPU",
    "device_id": "",
    "ipr_samples_per_update": 4,
    "diagnostic_logging": False,
    "cache_path": "",
}


def preferences_path(*, environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    root = env.get("HOUDINI_USER_PREF_DIR", "").strip()
    if not root:
        root = str(Path.home() / "houdini20.5")
    return Path(root) / "cycles_houdini" / FILE_NAME


def validate_preferences(values: Mapping[str, Any]) -> dict[str, Any]:
    device = str(values.get("device", DEFAULTS["device"])).strip().upper()
    if device not in SUPPORTED_DEVICES:
        raise ValueError(
            f"Unsupported global Cycles device {device!r}; expected CPU, CUDA, or OPTIX"
        )
    device_id = str(values.get("device_id", "")).strip()
    if device == "CPU":
        device_id = ""
    samples = values.get(
        "ipr_samples_per_update", DEFAULTS["ipr_samples_per_update"]
    )
    if isinstance(samples, bool) or not isinstance(samples, int) or not 1 <= samples <= 64:
        raise ValueError("IPR samples per update must be an integer from 1 to 64")
    diagnostic_logging = values.get(
        "diagnostic_logging", DEFAULTS["diagnostic_logging"]
    )
    if not isinstance(diagnostic_logging, bool):
        raise ValueError("Diagnostic logging must be a boolean")
    cache_path = str(values.get("cache_path", "")).strip()
    return {
        "schema": SCHEMA,
        "device": device,
        "device_id": device_id,
        "ipr_samples_per_update": samples,
        "diagnostic_logging": diagnostic_logging,
        "cache_path": cache_path,
    }


def load_preferences(*, path: Path | None = None) -> dict[str, Any]:
    target = preferences_path() if path is None else Path(path)
    if not target.is_file():
        return dict(DEFAULTS)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read Cycles preferences {target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"Cycles preferences must contain one JSON object: {target}")
    if raw.get("schema") != SCHEMA:
        raise ValueError(
            f"Unsupported Cycles preferences schema {raw.get('schema')!r}: {target}"
        )
    return validate_preferences(raw)


def save_preferences(
    values: Mapping[str, Any], *, path: Path | None = None
) -> dict[str, Any]:
    target = preferences_path() if path is None else Path(path)
    payload = validate_preferences(values)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(temporary, target)
    return payload


def apply_runtime_environment(
    values: Mapping[str, Any],
    *,
    putenv: Callable[[str, str], None] | None = None,
) -> dict[str, str]:
    """Apply process-level runtime policy without overriding scene device settings."""
    payload = validate_preferences(values)
    setter = os.environ.__setitem__ if putenv is None else putenv
    environment = {
        "HDCYCLES_IPR_MAX_SAMPLES_PER_UPDATE": str(
            payload["ipr_samples_per_update"]
        ),
        "HDCYCLES_GPU_DIAGNOSTICS": "1" if payload["diagnostic_logging"] else "0",
        "CYCLES_USER_PATH": payload["cache_path"],
    }
    for key, value in environment.items():
        setter(key, value)
    return environment
