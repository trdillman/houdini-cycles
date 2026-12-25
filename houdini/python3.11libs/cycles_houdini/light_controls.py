"""Conservative Solaris light authoring helpers for Cycles artist tools.

These helpers create or update standard Houdini Solaris light nodes and set
artist-facing parms when they exist. They do not claim lighting correctness,
viewport/IPR support, or renderer parity.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from cycles_houdini import artist_tools, solaris_authoring


DEFAULT_LIGHT_NODE_NAME = "cycles_artist_light"
DEFAULT_LIGHT_PRIM_PATH = "/lights/cycles_artist_light"
DEFAULT_LIGHT_TYPE = "distant"
SUPPORTED_LIGHT_TYPES = ("distant", "sphere")


@dataclass
class LightControlValues:
    node_name: str = DEFAULT_LIGHT_NODE_NAME
    prim_path: str = DEFAULT_LIGHT_PRIM_PATH
    light_type: str = DEFAULT_LIGHT_TYPE
    intensity: float = 50.0
    exposure: float = 0.0
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    angle: float | None = 0.53
    radius: float | None = None


@dataclass
class LightControlResult:
    node_path: str
    requested_light_type: str
    authored_light_type: str
    set_controls: list[str] = field(default_factory=list)
    missing_controls: list[str] = field(default_factory=list)
    skipped_controls: list[str] = field(default_factory=list)
    non_claims: list[str] = field(
        default_factory=lambda: [
            "no_lighting_correctness_proof",
            "no_cycles_viewport_or_ipr_proof",
            "no_renderer_parity_claim",
        ]
    )


def _parm(node: Any, names: Iterable[str]) -> tuple[str, Any] | tuple[None, None]:
    for name in names:
        parm = node.parm(name)
        if parm is not None:
            return name, parm
    return None, None


def _set_first(node: Any, names: Iterable[str], value: Any, label: str, result: LightControlResult) -> bool:
    name, parm = _parm(node, names)
    if parm is None:
        result.missing_controls.append(label)
        return False
    if hasattr(parm, "deleteAllKeyframes"):
        parm.deleteAllKeyframes()
    parm.set(value)
    result.set_controls.append(f"{label}:{name}")
    return True


def _normalized_light_type(light_type: str | None) -> str:
    value = (light_type or "").strip().lower()
    return value if value in SUPPORTED_LIGHT_TYPES else DEFAULT_LIGHT_TYPE


def _node_type_name(node: Any) -> str:
    try:
        node_type = node.type()
    except Exception:
        node_type = None
    if node_type is not None:
        try:
            return str(node_type.name()).lower()
        except Exception:
            pass
    return str(getattr(node, "type_name", "")).lower()


def _authored_light_type(node: Any, fallback: str) -> str:
    type_name = _node_type_name(node)
    if "distant" in type_name:
        return "distant"
    _, lighttype_parm = _parm(node, ("lighttype",))
    if lighttype_parm is not None:
        try:
            value = lighttype_parm.eval()
        except Exception:
            value = getattr(lighttype_parm, "value", None)
        value_text = str(value or "").lower()
        if "sphere" in value_text:
            return "sphere"
        if "distant" in value_text:
            return "distant"
        return "sphere" if fallback == "sphere" else fallback
    return fallback


def _find_or_create_light(stage: Any, node_name: str, light_type: str) -> tuple[Any, str, bool]:
    existing = stage.node(node_name) if hasattr(stage, "node") else None
    if existing is not None:
        authored = _authored_light_type(existing, light_type)
        return existing, authored, authored != light_type

    type_candidates = ("light", "light::2.0") if light_type == "sphere" else ("distantlight",)
    for type_name in type_candidates:
        try:
            light = stage.createNode(type_name, node_name)
            return light, light_type, False
        except Exception:
            continue
    raise RuntimeError(f"Could not create Solaris {light_type} light node")


def create_or_update_light(
    values: LightControlValues | None = None,
    *,
    hou_module: Any | None = None,
) -> LightControlResult:
    """Create/update a basic Solaris light node and set supported parms."""
    values = values or LightControlValues()
    requested_light_type = (values.light_type or "").strip().lower() or DEFAULT_LIGHT_TYPE
    normalized_light_type = _normalized_light_type(values.light_type)

    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    stage = solaris_authoring.ensure_stage(hou)
    light, authored_light_type, existing_type_mismatch = _find_or_create_light(
        stage,
        values.node_name,
        normalized_light_type,
    )
    result = LightControlResult(
        node_path=light.path(),
        requested_light_type=requested_light_type,
        authored_light_type=authored_light_type,
    )
    if requested_light_type != normalized_light_type:
        result.skipped_controls.append(f"unsupported_light_type:{requested_light_type}")
    if existing_type_mismatch:
        result.skipped_controls.append(f"existing_light_type_mismatch:{authored_light_type}->{normalized_light_type}")

    _set_first(light, ("primpath",), values.prim_path, "prim_path", result)

    if authored_light_type == "sphere":
        _set_first(light, ("lighttype",), "UsdLuxSphereLight", "light_type", result)
        if values.radius is None:
            result.skipped_controls.append("radius")
        else:
            _set_first(light, ("xn__inputsradius_control_n8a", "radius_control"), "set", "radius_control", result)
            _set_first(light, ("xn__inputsradius_mva", "radius"), float(values.radius), "radius", result)
    elif values.radius is not None:
        result.skipped_controls.append("radius")

    _set_first(light, ("xn__inputsintensity_control_jeb", "intensity_control"), "set", "intensity_control", result)
    _set_first(light, ("xn__inputsintensity_i0a", "intensity"), float(values.intensity), "intensity", result)
    _set_first(light, ("xn__inputsexposure_control_wcb", "exposure_control"), "set", "exposure_control", result)
    _set_first(light, ("xn__inputsexposure_vya", "exposure"), float(values.exposure), "exposure", result)

    if values.angle is None:
        result.skipped_controls.append("angle")
    else:
        _set_first(light, ("xn__inputsangle_control_06a", "angle_control"), "set", "angle_control", result)
        _set_first(light, ("xn__inputsangle_zta", "angle"), float(values.angle), "angle", result)

    _set_first(light, ("xn__inputscolor_control_06a", "color_control"), "set", "color_control", result)
    for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), values.color):
        _set_first(light, (f"xn__inputscolor_zta{suffix}", f"color{suffix}"), float(value), f"color_{component}", result)

    if hasattr(light, "moveToGoodPosition"):
        light.moveToGoodPosition()
    return result


def prompt_and_create_light() -> LightControlResult | None:
    import hou  # type: ignore

    labels = (
        "Node name",
        "Prim path",
        "Light type (distant/sphere)",
        "Intensity",
        "Exposure",
        "Color R",
        "Color G",
        "Color B",
        "Angle",
        "Radius (sphere only)",
    )
    defaults = (
        DEFAULT_LIGHT_NODE_NAME,
        DEFAULT_LIGHT_PRIM_PATH,
        DEFAULT_LIGHT_TYPE,
        "50",
        "0",
        "1",
        "1",
        "1",
        "0.53",
        "",
    )
    button, entries = hou.ui.readMultiInput(
        "Create Cycles Solaris Light",
        labels,
        initial_contents=defaults,
        buttons=("Create", "Cancel"),
        default_choice=0,
        close_choice=1,
    )
    if button != 0:
        return None

    node_name, prim_path, light_type, intensity, exposure, r, g, b, angle, radius = entries
    values = LightControlValues(
        node_name=node_name.strip() or DEFAULT_LIGHT_NODE_NAME,
        prim_path=prim_path.strip() or DEFAULT_LIGHT_PRIM_PATH,
        light_type=light_type.strip() or DEFAULT_LIGHT_TYPE,
        intensity=float(intensity.strip() or 50.0),
        exposure=float(exposure.strip() or 0.0),
        color=(float(r.strip() or 1.0), float(g.strip() or 1.0), float(b.strip() or 1.0)),
        angle=float(angle.strip()) if angle.strip() else None,
        radius=float(radius.strip()) if radius.strip() else None,
    )
    result = create_or_update_light(values, hou_module=hou)
    missing = ", ".join(result.missing_controls) if result.missing_controls else "none"
    skipped = ", ".join(result.skipped_controls) if result.skipped_controls else "none"
    hou.ui.displayMessage(
        "\n".join(
            [
                f"Cycles Solaris Light: {result.node_path}",
                f"Authored light type: {result.authored_light_type}",
                f"Missing optional controls: {missing}",
                f"Skipped controls: {skipped}",
            ]
        )
    )
    return result
