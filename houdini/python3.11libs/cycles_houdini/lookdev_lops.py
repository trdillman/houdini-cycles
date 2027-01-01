# SPDX-License-Identifier: Apache-2.0
"""Pure-Python / hou-compatible USD authoring helpers for Cycles Lookdev LOPs.

Provides Cycles Sun & Sky (Nishita/physical sky + optional height scattering) and
Cycles World (background color/strength, HDRI texture path, rotation, and world
volume density) attribute builders and stage authoring helpers.
"""

from __future__ import annotations

import math
from typing import Any

from cycles_houdini.solaris_authoring import validate_single_usd_prim_path


DEFAULT_SUN_SKY_PRIM_PATH = "/lights/cycles_sun_sky"
DEFAULT_WORLD_PRIM_PATH = "/lights/cycles_world"
DEFAULT_CRYPTOMATTE_SCOPE_PATH = "/Render/Vars/CyclesCryptomatte"
MAX_CRYPTOMATTE_DEPTH = 8


def _clamp_float(value: Any, low: float | None = None, high: float | None = None, *, label: str) -> float:
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    if low is not None and num < low:
        num = low
    if high is not None and num > high:
        num = high
    return num


def _normalize_color3(
    color: Any,
    *,
    label: str,
    low: float = 0.0,
    high: float | None = None,
) -> tuple[float, float, float]:
    if not isinstance(color, (tuple, list)) or len(color) != 3:
        raise ValueError(f"{label} must be a 3-element RGB sequence, got {color!r}")
    return (
        _clamp_float(color[0], low, high, label=f"{label}[0]"),
        _clamp_float(color[1], low, high, label=f"{label}[1]"),
        _clamp_float(color[2], low, high, label=f"{label}[2]"),
    )


def _normalize_degrees(value: Any, *, label: str) -> float:
    num = _clamp_float(value, label=label)
    wrapped = num % 360.0
    return 0.0 if wrapped == 360.0 else wrapped


def _resolve_usd_type_name(value: Any) -> Any:
    """Return a pxr.Sdf.ValueTypeNames value when pxr is available, else a string tag."""
    try:
        from pxr import Sdf
    except ImportError:
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, int):
            return "int"
        if isinstance(value, float):
            return "float"
        if isinstance(value, tuple) and len(value) == 3:
            return "color3f"
        return "string"

    if isinstance(value, bool):
        return Sdf.ValueTypeNames.Bool
    if isinstance(value, int):
        return Sdf.ValueTypeNames.Int
    if isinstance(value, float):
        return Sdf.ValueTypeNames.Float
    if isinstance(value, tuple) and len(value) == 3:
        return Sdf.ValueTypeNames.Color3f
    return Sdf.ValueTypeNames.String


def _author_prim_attrs(prim: Any, attrs: dict[str, Any]) -> None:
    """Author attributes onto either a real pxr.Usd.Prim or a lightweight mock prim."""
    for name, value in attrs.items():
        type_name = _resolve_usd_type_name(value)
        attr = prim.CreateAttribute(name, type_name)
        attr.Set(value)


def _author_light_inputs(stage: Any, prim: Any, attrs: dict[str, Any]) -> None:
    """Publish custom light parameters through the Hydra light-input namespace."""
    _author_prim_attrs(prim, {f"inputs:{name}": value for name, value in attrs.items()})
    try:
        from pxr import UsdGeom, UsdLux
    except ImportError:
        up_axis = "Y"
        meters_per_unit = 1.0
    else:
        # A real light API is necessary for USD's imaging adapters, unlike plain
        # custom metadata on a prim which merely happens to be named DomeLight.
        if hasattr(stage, "GetRootLayer"):
            UsdLux.LightAPI.Apply(prim)
            up_axis = str(UsdGeom.GetStageUpAxis(stage))
            meters_per_unit = float(UsdGeom.GetStageMetersPerUnit(stage))
        else:
            up_axis, meters_per_unit = "Y", 1.0
    _author_prim_attrs(prim, {
        "inputs:cycles:lookdev:up_axis": up_axis,
        "inputs:cycles:lookdev:meters_per_unit": meters_per_unit,
        "inputs:visibleInPrimaryRay": True,
    })


def _remove_legacy_fog_box(stage: Any, path: str) -> None:
    """Remove the old helper's unbound opaque cube, including when fog is disabled."""
    prim = stage.GetPrimAtPath(path)
    if not prim:
        return
    if hasattr(prim, "GetTypeName") and str(prim.GetTypeName()) == "Cube":
        marker = prim.GetAttribute("cycles:fog:enabled")
        if marker:
            # Deactivation also masks a helper cube authored in a weaker input
            # layer; RemovePrim alone only erases the current edit target.
            prim.SetActive(False)


def build_sun_sky_usd_attrs(
    *,
    elevation: float = 35.0,
    azimuth: float = 45.0,
    intensity: float = 1.0,
    sun_size: float = 0.545,
    air: float = 1.0,
    dust: float = 1.0,
    ozone: float = 1.0,
    fog_enabled: bool = False,
    fog_density: float = 0.01,
    fog_height: float = 20.0,
    fog_falloff: float = 0.1,
    fog_color: tuple[float, float, float] = (0.75, 0.82, 0.9),
) -> dict[str, Any]:
    """Build clamped USD attribute dictionary for Cycles Nishita Sun & Sky.

    Optional height fog attributes are always included so downstream USD consumers
    can toggle ``cycles:fog:enabled`` deterministically without missing schema keys.
    """
    return {
        "cycles:sky:model": "nishita",
        "cycles:sky:elevation": _clamp_float(elevation, -90.0, 90.0, label="elevation"),
        "cycles:sky:azimuth": _normalize_degrees(azimuth, label="azimuth"),
        "cycles:sky:intensity": _clamp_float(intensity, 0.0, None, label="intensity"),
        "cycles:sky:sun_size": _clamp_float(sun_size, 0.0, None, label="sun_size"),
        "cycles:sky:air": _clamp_float(air, 0.0, 10.0, label="air"),
        "cycles:sky:dust": _clamp_float(dust, 0.0, 10.0, label="dust"),
        "cycles:sky:ozone": _clamp_float(ozone, 0.0, 10.0, label="ozone"),
        "cycles:fog:enabled": bool(fog_enabled),
        "cycles:fog:density": _clamp_float(fog_density, 0.0, None, label="fog_density"),
        "cycles:fog:height": _clamp_float(fog_height, 0.0, None, label="fog_height"),
        "cycles:fog:falloff": _clamp_float(fog_falloff, 0.0, None, label="fog_falloff"),
        "cycles:fog:color": _normalize_color3(fog_color, label="fog_color", low=0.0, high=1.0),
    }


def apply_cycles_sun_sky(
    stage: Any,
    prim_path: str = DEFAULT_SUN_SKY_PRIM_PATH,
    *,
    fog_prim_path: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Author a native Nishita environment with optional world height scattering.

    Fog lives in the environment shader's Volume output; it creates no visible
    geometry. ``fog_prim_path`` identifies an old helper cube to remove on recook.
    """
    target_path = validate_single_usd_prim_path(prim_path, label="Sun & Sky prim path")
    attrs = build_sun_sky_usd_attrs(**kwargs)

    prim = stage.DefinePrim(target_path, "DomeLight")
    _author_prim_attrs(prim, attrs)
    _author_light_inputs(stage, prim, attrs)
    _author_prim_attrs(prim, {"inputs:color": (1.0, 1.0, 1.0),
                              "inputs:intensity": attrs["cycles:sky:intensity"]})
    resolved_fog_path = validate_single_usd_prim_path(
        fog_prim_path or f"{target_path}_fog", label="Height fog prim path")
    _remove_legacy_fog_box(stage, resolved_fog_path)

    result: dict[str, Any] = {
        "prim_path": target_path,
        "attrs": attrs,
        "fog_prim_path": None,
        "fog_source_prim_path": target_path if attrs["cycles:fog:enabled"] else None,
    }

    return result


def build_world_usd_attrs(
    *,
    background_color: tuple[float, float, float] = (0.05, 0.05, 0.05),
    strength: float = 1.0,
    texture_path: str = "",
    rotation: float = 0.0,
    volume_density: float = 0.0,
) -> dict[str, Any]:
    """Build clamped USD attribute dictionary for Cycles World environment settings."""
    return {
        "cycles:world:background_color": _normalize_color3(
            background_color,
            label="background_color",
            low=0.0,
            high=None,
        ),
        "cycles:world:strength": _clamp_float(strength, 0.0, None, label="strength"),
        "cycles:world:texture_path": str(texture_path).strip(),
        "cycles:world:rotation": _normalize_degrees(rotation, label="rotation"),
        "cycles:world:volume_density": _clamp_float(
            volume_density,
            0.0,
            None,
            label="volume_density",
        ),
    }


def apply_cycles_world(
    stage: Any,
    prim_path: str = DEFAULT_WORLD_PRIM_PATH,
    **kwargs: Any,
) -> dict[str, Any]:
    """Author a Cycles World DomeLight prim on ``stage``."""
    target_path = validate_single_usd_prim_path(prim_path, label="World prim path")
    attrs = build_world_usd_attrs(**kwargs)

    prim = stage.DefinePrim(target_path, "DomeLight")
    _author_prim_attrs(prim, attrs)
    _author_light_inputs(stage, prim, attrs)
    _author_prim_attrs(prim, {"inputs:color": attrs["cycles:world:background_color"],
                              "inputs:intensity": attrs["cycles:world:strength"]})
    try:
        from pxr import Sdf
    except ImportError:
        prim.CreateAttribute("inputs:texture:file", "asset").Set(attrs["cycles:world:texture_path"])
    else:
        prim.CreateAttribute("inputs:texture:file", Sdf.ValueTypeNames.Asset).Set(
            Sdf.AssetPath(attrs["cycles:world:texture_path"]))

    return {
        "prim_path": target_path,
        "attrs": attrs,
    }


def build_cryptomatte_render_vars(
    *,
    object_aov: bool = True,
    material_aov: bool = True,
    asset_aov: bool = True,
    depth: int = 2,
) -> list[dict[str, str]]:
    """Build Cycles Cryptomatte RenderVar specifications.

    Layer 0 uses the bare token (e.g. ``cryptomatte_object``); subsequent layers
    use a two-digit suffix (e.g. ``cryptomatte_object01``), matching ``direct_hdas.py``.
    """
    layer_count = max(1, min(int(depth), MAX_CRYPTOMATTE_DEPTH))
    prefixes: list[str] = []
    if object_aov:
        prefixes.append("cryptomatte_object")
    if material_aov:
        prefixes.append("cryptomatte_material")
    if asset_aov:
        prefixes.append("cryptomatte_asset")

    specs: list[dict[str, str]] = []
    for prefix in prefixes:
        for layer in range(layer_count):
            name = prefix if layer == 0 else f"{prefix}{layer:02d}"
            specs.append(
                {
                    "name": name,
                    "source_name": name,
                    "data_type": "color4f",
                }
            )
    return specs


def apply_cycles_cryptomatte(
    stage: Any,
    scope_path: str = DEFAULT_CRYPTOMATTE_SCOPE_PATH,
    *,
    product_prim_path: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Author Cycles Cryptomatte RenderVar prims under ``scope_path`` on ``stage``.

    When ``product_prim_path`` is provided, appends the authored RenderVar paths
    to the RenderProduct's ``orderedVars`` relationship.
    """
    target_scope = validate_single_usd_prim_path(scope_path, label="Cryptomatte scope path")
    specs = build_cryptomatte_render_vars(**kwargs)

    created_paths: list[str] = []
    for spec in specs:
        var_path = f"{target_scope.rstrip('/')}/{spec['name']}"
        var_prim = stage.DefinePrim(var_path, "RenderVar")
        _author_prim_attrs(
            var_prim,
            {
                "sourceName": spec["source_name"],
                "dataType": spec["data_type"],
                "sourceType": "raw",
            },
        )
        created_paths.append(var_path)

    product_path: str | None = None
    if product_prim_path is not None:
        product_path = validate_single_usd_prim_path(
            product_prim_path,
            label="RenderProduct prim path",
        )
        product_prim = stage.GetPrimAtPath(product_path)
        if product_prim is None:
            product_prim = stage.DefinePrim(product_path, "RenderProduct")
        if hasattr(product_prim, "CreateRelationship"):
            rel = product_prim.CreateRelationship("orderedVars", False)
            if created_paths:
                existing = list(rel.GetTargets()) if hasattr(rel, "GetTargets") else []
                merged = list(existing)
                existing_str = {str(item) for item in existing}
                for path in created_paths:
                    if path not in existing_str:
                        merged.append(path)
                if hasattr(rel, "SetTargets"):
                    rel.SetTargets(merged)
                elif hasattr(rel, "AddTarget"):
                    for path in created_paths:
                        if path not in existing_str:
                            rel.AddTarget(path)

    return {
        "scope_path": target_scope,
        "render_var_paths": created_paths,
        "product_prim_path": product_path,
        "vars": specs,
    }


def cook_lookdev_lop(node: Any, stage: Any, kind: str) -> dict[str, Any]:
    """Cook the package's real parameter-driven Python LOP digital assets."""
    if kind == "sunsky":
        values = {name: node.evalParm(name) for name in (
            "elevation", "azimuth", "intensity", "sun_size", "air", "dust", "ozone",
            "fog_enabled", "fog_density", "fog_height", "fog_falloff")}
        values["fog_color"] = tuple(node.parmTuple("fog_color").eval())
        return apply_cycles_sun_sky(stage, node.evalParm("primpath"), **values)
    if kind == "world":
        values = {name: node.evalParm(name) for name in (
            "strength", "texture_path", "rotation", "volume_density")}
        values["background_color"] = tuple(node.parmTuple("background_color").eval())
        return apply_cycles_world(stage, node.evalParm("primpath"), **values)
    if kind == "cryptomatte":
        values = {name: node.evalParm(name) for name in ("object_aov", "material_aov", "asset_aov", "depth")}
        return apply_cycles_cryptomatte(stage, node.evalParm("primpath"),
                                        product_prim_path=node.evalParm("productpath").strip() or None, **values)
    raise ValueError(f"Unknown Cycles lookdev LOP: {kind}")
