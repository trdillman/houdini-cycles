"""Versioned local scene-preset library for the Cycles Render Target."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from cycles_houdini import render_settings_bridge


SCHEMA = "cycles_houdini.render_presets.v1"
FILE_NAME = "render_presets.json"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,63}$")
_SPEC_GROUPS = (
    render_settings_bridge.CYCLES_DEVICE_CONTROL_SPECS,
    render_settings_bridge.CYCLES_KERNEL_QUALITY_CONTROL_SPECS,
    render_settings_bridge.CYCLES_RAY_DEPTH_CONTROL_SPECS,
    render_settings_bridge.CYCLES_NOISE_CONTROL_SPECS,
    render_settings_bridge.CYCLES_ADAPTIVE_CONTROL_SPECS,
    render_settings_bridge.CYCLES_FILM_CONTROL_SPECS,
)
SUPPORTED_PARMS = frozenset(
    {
        "camera_prim_path",
        "output_path",
        "resolution",
        "frame_range",
        "aov_preset",
        "enabled_aovs",
        "ipr_display_aov",
        *(spec.parm_name for group in _SPEC_GROUPS for spec in group),
    }
)


def library_path() -> Path:
    root = os.environ.get("HOUDINI_USER_PREF_DIR", "").strip()
    if not root:
        root = str(Path.home() / "houdini20.5")
    return Path(root) / "cycles_houdini" / FILE_NAME


def _validate_name(name: str) -> str:
    clean = str(name).strip()
    if not _NAME.fullmatch(clean):
        raise ValueError("Preset name must be 1-64 local filename-safe characters")
    return clean


def _validate_values(values: Mapping[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(values) - SUPPORTED_PARMS)
    if unknown:
        raise ValueError(f"Preset contains unsupported parameters: {', '.join(unknown)}")
    return dict(values)


def _load_library(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema": SCHEMA, "presets": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read Cycles preset library {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise ValueError(f"Unsupported Cycles preset library schema: {path}")
    if not isinstance(payload.get("presets"), dict):
        raise ValueError(f"Cycles preset library has no presets object: {path}")
    return payload


def save_preset(
    name: str, values: Mapping[str, Any], *, path: Path | None = None
) -> dict[str, Any]:
    clean = _validate_name(name)
    target = library_path() if path is None else Path(path)
    payload = _load_library(target)
    preset = _validate_values(values)
    payload["presets"][clean] = preset
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(temporary, target)
    return preset


def list_presets(*, path: Path | None = None) -> tuple[str, ...]:
    target = library_path() if path is None else Path(path)
    return tuple(sorted(_load_library(target)["presets"], key=str.casefold))


def load_preset(name: str, *, path: Path | None = None) -> dict[str, Any]:
    clean = _validate_name(name)
    target = library_path() if path is None else Path(path)
    presets = _load_library(target)["presets"]
    if clean not in presets:
        raise KeyError(f"Cycles render preset not found: {clean}")
    if not isinstance(presets[clean], dict):
        raise ValueError(f"Cycles render preset must be a JSON object: {clean}")
    return _validate_values(presets[clean])
