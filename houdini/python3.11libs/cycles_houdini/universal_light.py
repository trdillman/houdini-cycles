"""Dedicated Cycles Universal Light backed by standard Solaris light prims.

The Object HDA is the artist-facing authority.  Its Solaris representation is
always a standard Houdini light node so viewport IPR and final rendering read
the same USD values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any, Iterable

from . import solaris_authoring


HDA_TYPE_NAME = "cycles::universal_light::1.0"
HDA_LABEL = "Legacy Solaris Cycles Universal Light"
HDA_FILE_NAME = "cycles_universal_light.hda"
HDA_NODE_NAME = "cycles_universal_light"

LIGHT_MODES = ("point", "sphere", "area", "disk", "distant", "dome")


@dataclass(frozen=True)
class LightModeSpec:
    lop_type: str
    usd_type: str


_LIGHT_MODE_SPECS = {
    "point": LightModeSpec("light::2.0", "UsdLuxSphereLight"),
    "sphere": LightModeSpec("light::2.0", "UsdLuxSphereLight"),
    "area": LightModeSpec("light::2.0", "UsdLuxRectLight"),
    "disk": LightModeSpec("light::2.0", "UsdLuxDiskLight"),
    "distant": LightModeSpec("distantlight", "UsdLuxDistantLight"),
    "dome": LightModeSpec("domelight::2.0", "UsdLuxDomeLight"),
}


@dataclass(frozen=True)
class UniversalLightValues:
    mode: str = "area"
    prim_path: str = "/World/Lights/CyclesLight"
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotate: tuple[float, float, float] = (0.0, 0.0, 0.0)
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    intensity: float = 500.0
    exposure: float = 0.0
    normalize: bool = True
    radius: float = 0.5
    width: float = 2.0
    height: float = 2.0
    angle: float = 0.53
    cone_angle: float | None = None
    cone_softness: float = 0.0
    focus: float | None = None
    texture_file: str = ""
    light_group: str = ""
    light_set: int = 0
    visible_to_camera: bool = False

    def validate(self) -> "UniversalLightValues":
        if self.mode not in _LIGHT_MODE_SPECS:
            raise ValueError(
                f"Unsupported Cycles light mode {self.mode!r}; choose one of {LIGHT_MODES}"
            )
        solaris_authoring.validate_single_usd_prim_path(
            self.prim_path, label="Light prim path"
        )
        finite_values = (
            *self.translate,
            *self.rotate,
            *self.color,
            self.intensity,
            self.exposure,
            self.radius,
            self.width,
            self.height,
            self.angle,
            self.cone_softness,
        )
        if self.cone_angle is not None:
            finite_values += (self.cone_angle,)
        if self.focus is not None:
            finite_values += (self.focus,)
        if not all(math.isfinite(float(value)) for value in finite_values):
            raise ValueError("Cycles Universal Light values must be finite")
        if min(self.radius, self.width, self.height) < 0.0:
            raise ValueError("Light radius, width, and height must be non-negative")
        if not 0 <= int(self.light_set) <= 63:
            raise ValueError("Light Set must be between 0 and 63")
        if self.cone_angle is not None and not 0.0 <= self.cone_angle <= 180.0:
            raise ValueError("Shaping cone angle must be between 0 and 180 degrees")
        if not 0.0 <= self.cone_softness <= 1.0:
            raise ValueError("Shaping cone softness must be between 0 and 1")
        if self.focus is not None and not 0.0 <= self.focus <= 1.0:
            raise ValueError("Shaping focus must be between 0 and 1")
        return self


@dataclass
class LightApplyResult:
    node_path: str
    mode: str
    set_controls: list[str] = field(default_factory=list)
    optional_controls_missing: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class UniversalLightSyncResult:
    solaris_node: Any
    created: bool
    replaced: bool
    attached_to_product: bool
    apply_result: LightApplyResult


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def light_mode_spec(mode: str) -> LightModeSpec:
    try:
        return _LIGHT_MODE_SPECS[mode]
    except KeyError as exc:
        raise ValueError(
            f"Unsupported Cycles light mode {mode!r}; choose one of {LIGHT_MODES}"
        ) from exc


def _eval(node: Any, name: str, default: Any) -> Any:
    parm = node.parm(name)
    if parm is None:
        return default
    try:
        return parm.eval()
    except Exception:
        try:
            return parm.evalAsString()
        except Exception:
            return default


def _eval_tuple(
    node: Any, name: str, default: tuple[float, float, float]
) -> tuple[float, float, float]:
    parm = node.parmTuple(name)
    if parm is None:
        return default
    try:
        values = parm.eval()
    except Exception:
        values = getattr(parm, "values", default)
    return tuple(float(value) for value in values)  # type: ignore[return-value]


def read_light_values(node: Any) -> UniversalLightValues:
    """Read the public Object-HDA values without maintaining a second state copy."""
    shaping_enabled = bool(_eval(node, "shaping_enabled", False))
    focus_enabled = bool(_eval(node, "focus_enabled", False))
    return UniversalLightValues(
        mode=str(_eval(node, "light_mode", "area")),
        prim_path=str(_eval(node, "light_prim_path", "/World/Lights/CyclesLight")),
        translate=_eval_tuple(node, "t", (0.0, 0.0, 0.0)),
        rotate=_eval_tuple(node, "r", (0.0, 0.0, 0.0)),
        color=_eval_tuple(node, "light_color", (1.0, 1.0, 1.0)),
        intensity=float(_eval(node, "intensity", 500.0)),
        exposure=float(_eval(node, "exposure", 0.0)),
        normalize=bool(_eval(node, "normalize", True)),
        radius=float(_eval(node, "radius", 0.5)),
        width=float(_eval(node, "width", 2.0)),
        height=float(_eval(node, "height", 2.0)),
        angle=float(_eval(node, "angle", 0.53)),
        cone_angle=(
            float(_eval(node, "cone_angle", 45.0)) if shaping_enabled else None
        ),
        cone_softness=float(_eval(node, "cone_softness", 0.0)),
        focus=float(_eval(node, "focus", 0.0)) if focus_enabled else None,
        texture_file=str(_eval(node, "texture_file", "")),
        light_group=str(_eval(node, "light_group", "")),
        light_set=int(_eval(node, "light_set", 0)),
        visible_to_camera=bool(_eval(node, "visible_to_camera", False)),
    ).validate()


def _parm(node: Any, names: Iterable[str]) -> tuple[str | None, Any | None]:
    for name in names:
        parm = node.parm(name)
        if parm is not None:
            return name, parm
    return None, None


def _set(
    node: Any,
    names: Iterable[str],
    value: Any,
    label: str,
    result: LightApplyResult,
    *,
    required: bool = True,
) -> bool:
    name, parm = _parm(node, names)
    if parm is None:
        if required:
            raise RuntimeError(f"{node.path()} has no required {label} parameter")
        result.optional_controls_missing.append(label)
        return False
    if hasattr(parm, "deleteAllKeyframes"):
        parm.deleteAllKeyframes()
    parm.set(value)
    result.set_controls.append(f"{label}:{name}")
    return True


def _set_tuple(node: Any, name: str, value: tuple[float, float, float]) -> None:
    parm = node.parmTuple(name)
    if parm is None:
        raise RuntimeError(f"{node.path()} has no required {name} tuple")
    parm.set(value)


def _set_authored(
    node: Any,
    control_names: Iterable[str],
    value_names: Iterable[str],
    value: Any,
    label: str,
    result: LightApplyResult,
    *,
    required: bool = True,
) -> None:
    _set(node, control_names, "set", f"{label}_control", result, required=required)
    _set(node, value_names, value, label, result, required=required)


def apply_light_values(node: Any, values: UniversalLightValues) -> LightApplyResult:
    """Apply validated values to one compatible standard Solaris light node."""
    values.validate()
    spec = light_mode_spec(values.mode)
    result = LightApplyResult(node.path(), values.mode)

    _set(node, ("primpath",), values.prim_path, "prim_path", result)
    _set_tuple(node, "t", values.translate)
    _set_tuple(node, "r", values.rotate)
    _set(node, ("lighttype",), spec.usd_type, "light_type", result, required=False)
    _set_authored(
        node,
        ("xn__inputsintensity_control_jeb", "intensity_control"),
        ("xn__inputsintensity_i0a", "intensity"),
        float(values.intensity),
        "intensity",
        result,
    )
    _set_authored(
        node,
        ("xn__inputsexposure_control_wcb", "exposure_control"),
        ("xn__inputsexposure_vya", "exposure"),
        float(values.exposure),
        "exposure",
        result,
    )
    _set(node, ("xn__inputscolor_control_06a", "color_control"), "set", "color_control", result)
    for suffix, component, value in zip("rgb", ("red", "green", "blue"), values.color):
        _set(
            node,
            (f"xn__inputscolor_zta{suffix}", f"color{suffix}"),
            float(value),
            f"color_{component}",
            result,
        )
    _set_authored(
        node,
        ("xn__inputsnormalize_control_jeb", "normalize_control"),
        ("xn__inputsnormalize_i0a", "normalize"),
        int(bool(values.normalize)),
        "normalize",
        result,
        required=False,
    )

    if values.mode in {"point", "sphere", "disk"}:
        radius = 0.0 if values.mode == "point" else float(values.radius)
        _set_authored(
            node,
            ("xn__inputsradius_control_n8a", "radius_control"),
            ("xn__inputsradius_mva", "radius"),
            radius,
            "radius",
            result,
        )
    if values.mode == "area":
        _set_authored(
            node,
            ("xn__inputswidth_control_06a", "width_control"),
            ("xn__inputswidth_zta", "width"),
            float(values.width),
            "width",
            result,
        )
        _set_authored(
            node,
            ("xn__inputsheight_control_n8a", "height_control"),
            ("xn__inputsheight_mva", "height"),
            float(values.height),
            "height",
            result,
        )
    if values.mode == "distant":
        _set_authored(
            node,
            ("xn__inputsangle_control_06a", "angle_control"),
            ("xn__inputsangle_zta", "angle"),
            float(values.angle),
            "angle",
            result,
        )
    if values.mode == "dome" and values.texture_file.strip():
        _set_authored(
            node,
            ("xn__inputstexturefile_control_shbh", "texturefile_control"),
            ("xn__inputstexturefile_r3ah", "texturefile"),
            values.texture_file.strip(),
            "texture_file",
            result,
        )

    shaping_enabled = values.cone_angle is not None
    _set(node, ("spotlightenable",), int(shaping_enabled), "shaping_enable", result, required=False)
    if shaping_enabled:
        _set_authored(
            node,
            ("xn__inputsshapingconeangle_control_xpbhe",),
            ("xn__inputsshapingconeangle_wcbhe",),
            float(values.cone_angle),
            "shaping_cone_angle",
            result,
            required=False,
        )
        _set_authored(
            node,
            ("xn__inputsshapingconesoftness_control_tubhe",),
            ("xn__inputsshapingconesoftness_shbhe",),
            float(values.cone_softness),
            "shaping_cone_softness",
            result,
            required=False,
        )
    focus_enabled = values.focus is not None
    _set(node, ("focusenable",), int(focus_enabled), "focus_enable", result, required=False)
    if focus_enabled:
        _set_authored(
            node,
            ("xn__inputsshapingfocus_control_fjbh",),
            ("xn__inputsshapingfocus_e5ah",),
            float(values.focus),
            "shaping_focus",
            result,
            required=False,
        )

    _set_authored(
        node,
        ("cycles_light_group_control",),
        ("cycles_light_group",),
        values.light_group.strip(),
        "cycles_light_group",
        result,
        required=False,
    )
    _set_authored(
        node,
        ("cycles_light_set_control",),
        ("cycles_light_set",),
        int(values.light_set),
        "cycles_light_set",
        result,
        required=False,
    )
    _set_authored(
        node,
        ("cycles_light_camera_visibility_control",),
        ("cycles_light_camera_visibility",),
        int(bool(values.visible_to_camera)),
        "cycles_light_camera_visibility",
        result,
        required=False,
    )
    return result


def _node_type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _base_type(type_name: str) -> str:
    return type_name.split("::", 1)[0]


def _is_accepted_generated_light_type(node: Any) -> bool:
    return _base_type(_node_type_name(node)) in {
        "light",
        "distantlight",
        "domelight",
    }


def _safe_node_name(value: str) -> str:
    result = "".join(character if character.isalnum() or character == "_" else "_" for character in value)
    result = result.strip("_") or "universal_light"
    return f"cycles_light_{result}"


def _same_node(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is right
    try:
        if left == right:
            return True
    except Exception:
        pass
    try:
        return str(left.path()) == str(right.path())
    except Exception:
        return False


def _upstream_contains(node: Any, candidate: Any) -> bool:
    current = node
    visited: set[tuple[str, object]] = set()
    for _index in range(256):
        if _same_node(current, candidate):
            return True
        try:
            path = str(current.path())
        except Exception:
            identity = ("object", id(current))
        else:
            identity = ("path", path)
        if identity in visited:
            return False
        visited.add(identity)
        try:
            current = current.input(0)
        except Exception:
            return False
        if current is None:
            return False
    return False


def _replace_node(stage: Any, node: Any, desired_type: str, owner: str) -> Any:
    if not solaris_authoring.generated_node_is_owned(node, stage, owner):
        raise RuntimeError(
            f"Refusing to replace unowned Solaris node {node.path()}"
        )
    if not _is_accepted_generated_light_type(node):
        raise RuntimeError(
            f"Refusing to replace {node.path()}: it is not an accepted generated light LOP"
        )
    original_name = node.name()
    replacement_name = solaris_authoring.unique_child_name(
        stage, f"{original_name}_replacement"
    )
    replacement = stage.createNode(desired_type, replacement_name)
    try:
        solaris_authoring.mark_generated_node(replacement, owner)
    except Exception:
        destroy = getattr(replacement, "destroy", None)
        if callable(destroy):
            destroy()
        raise
    try:
        upstream = node.input(0)
    except Exception:
        upstream = None
    if upstream is not None:
        replacement.setInput(0, upstream)
    for output in tuple(node.outputs()):
        for index, value in enumerate(tuple(output.inputs())):
            if _same_node(value, node):
                output.setInput(index, replacement)
    node.destroy()
    replacement.setName(original_name, unique_name=True)
    return replacement


def _ensure_cycles_controls(node: Any, hou: Any) -> None:
    if all(
        node.parm(name) is not None
        for name in (
            "cycles_light_group",
            "cycles_light_set",
            "cycles_light_camera_visibility",
        )
    ):
        return
    from . import light_settings_bridge

    light_settings_bridge.install_cycles_light_controls(node, hou_module=hou)


def _attach_before_product_bridge(stage: Any, light: Any) -> bool:
    bridge = stage.node("cycles_product_bridge")
    if (
        bridge is None
        or _same_node(bridge, light)
        or not _node_type_name(bridge).startswith("cycles::render_setup::")
    ):
        return False
    if _upstream_contains(bridge, light):
        return True
    try:
        upstream = bridge.input(0)
    except Exception:
        upstream = None
    light.setInput(0, upstream)
    bridge.setInput(0, light)
    return True


def sync_to_solaris(
    node: Any, *, hou_module: Any | None = None
) -> UniversalLightSyncResult:
    """Create/update the standard Solaris light consumed by IPR and final render."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    values = read_light_values(node)
    spec = light_mode_spec(values.mode)
    stage = hou.node("/stage")
    if stage is None:
        stage = solaris_authoring.ensure_stage(hou)

    owner = f"universal_light:{node.path()}"
    configured_path = str(_eval(node, "solaris_light_path", "")).strip()
    light = hou.node(configured_path) if configured_path else None
    if not solaris_authoring.generated_node_is_owned(light, stage, owner):
        light = None
    expected_name = _safe_node_name(node.name())
    if light is None:
        expected = stage.node(expected_name)
        if solaris_authoring.generated_node_is_owned(expected, stage, owner):
            light = expected
    created = light is None
    replaced = False
    if light is None:
        light_name = solaris_authoring.unique_child_name(stage, expected_name)
        light = stage.createNode(spec.lop_type, light_name)
        try:
            solaris_authoring.mark_generated_node(light, owner)
        except Exception:
            destroy = getattr(light, "destroy", None)
            if callable(destroy):
                destroy()
            raise
    elif _base_type(_node_type_name(light)) != _base_type(spec.lop_type):
        light = _replace_node(stage, light, spec.lop_type, owner)
        replaced = True

    _ensure_cycles_controls(light, hou)
    apply_result = apply_light_values(light, values)
    enabled = bool(_eval(node, "light_enabled", True))
    bypass = getattr(light, "bypass", None)
    if callable(bypass):
        bypass(not enabled)
    attached = _attach_before_product_bridge(stage, light)
    move = getattr(light, "moveToGoodPosition", None)
    if callable(move):
        move()
    _set(node, ("solaris_light_path",), light.path(), "solaris_light_path", apply_result, required=False)
    status = "Ready" if attached else "Ready — connect before the Cycles Render Setup"
    _set(node, ("sync_status",), status, "sync_status", apply_result, required=False)
    return UniversalLightSyncResult(light, created, replaced, attached, apply_result)


def _callback_script() -> str:
    return (
        "from cycles_houdini import universal_light; "
        "universal_light.sync_to_solaris(hou.pwd())"
    )


def _with_callback(template: Any, hou: Any) -> Any:
    template.setScriptCallback(_callback_script())
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def _button(hou: Any, name: str, label: str, callback: str) -> Any:
    return hou.ButtonParmTemplate(
        name,
        label,
        script_callback=callback,
        script_callback_language=hou.scriptLanguage.Python,
    )


def _hidden_string(hou: Any, name: str, label: str, default: str = "") -> Any:
    template = hou.StringParmTemplate(name, label, 1, default_value=(default,))
    template.hide(True)
    return template


def _parm_group(hou: Any) -> Any:
    group = hou.ParmTemplateGroup()
    group.append(
        hou.FolderParmTemplate(
            "cycles_transform",
            "Transform",
            (
                _with_callback(
                    hou.FloatParmTemplate(
                        "t", "Translate", 3, default_value=(0.0, 0.0, 0.0)
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "r", "Rotate", 3, default_value=(0.0, 0.0, 0.0)
                    ),
                    hou,
                ),
            ),
        )
    )

    light_mode = hou.StringParmTemplate(
        "light_mode",
        "Light Type",
        1,
        default_value=("area",),
        menu_items=LIGHT_MODES,
        menu_labels=("Point", "Sphere", "Area", "Disk", "Distant", "Dome"),
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_light",
            "Light",
            (
                _with_callback(
                    hou.ToggleParmTemplate("light_enabled", "Enabled", default_value=True),
                    hou,
                ),
                _with_callback(light_mode, hou),
                _with_callback(
                    hou.StringParmTemplate(
                        "light_prim_path",
                        "USD Light Path",
                        1,
                        default_value=("/World/Lights/CyclesLight",),
                    ),
                    hou,
                ),
            ),
        )
    )

    light_color = hou.FloatParmTemplate(
        "light_color",
        "Color",
        3,
        default_value=(1.0, 1.0, 1.0),
        look=hou.parmLook.ColorSquare,
        naming_scheme=hou.parmNamingScheme.RGBA,
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_emission",
            "Emission",
            (
                _with_callback(light_color, hou),
                _with_callback(
                    hou.FloatParmTemplate(
                        "intensity",
                        "Intensity",
                        1,
                        default_value=(500.0,),
                        min=0.0,
                        min_is_strict=True,
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "exposure", "Exposure", 1, default_value=(0.0,)
                    ),
                    hou,
                ),
                _with_callback(
                    hou.ToggleParmTemplate("normalize", "Normalize", default_value=True),
                    hou,
                ),
            ),
        )
    )

    group.append(
        hou.FolderParmTemplate(
            "cycles_shape",
            "Shape",
            (
                _with_callback(
                    hou.FloatParmTemplate(
                        "radius", "Radius", 1, default_value=(0.5,), min=0.0
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "width", "Width", 1, default_value=(2.0,), min=0.0
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "height", "Height", 1, default_value=(2.0,), min=0.0
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "angle", "Distant Angle", 1, default_value=(0.53,), min=0.0
                    ),
                    hou,
                ),
                _with_callback(
                    hou.ToggleParmTemplate(
                        "shaping_enabled", "Enable Cone Shaping", default_value=False
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "cone_angle",
                        "Cone Angle",
                        1,
                        default_value=(45.0,),
                        min=0.0,
                        max=180.0,
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "cone_softness",
                        "Cone Softness",
                        1,
                        default_value=(0.0,),
                        min=0.0,
                        max=1.0,
                    ),
                    hou,
                ),
                _with_callback(
                    hou.ToggleParmTemplate(
                        "focus_enabled", "Enable Focus", default_value=False
                    ),
                    hou,
                ),
                _with_callback(
                    hou.FloatParmTemplate(
                        "focus",
                        "Focus",
                        1,
                        default_value=(0.0,),
                        min=0.0,
                        max=1.0,
                    ),
                    hou,
                ),
                _with_callback(
                    hou.StringParmTemplate(
                        "texture_file",
                        "Dome Texture",
                        1,
                        default_value=("",),
                        string_type=hou.stringParmType.FileReference,
                    ),
                    hou,
                ),
            ),
        )
    )

    group.append(
        hou.FolderParmTemplate(
            "cycles_linking",
            "Linking & Visibility",
            (
                _with_callback(
                    hou.StringParmTemplate(
                        "light_group", "Light Group", 1, default_value=("",)
                    ),
                    hou,
                ),
                _with_callback(
                    hou.IntParmTemplate(
                        "light_set",
                        "Light Set (0 = All)",
                        1,
                        default_value=(0,),
                        min=0,
                        max=63,
                        min_is_strict=True,
                        max_is_strict=True,
                    ),
                    hou,
                ),
                _with_callback(
                    hou.ToggleParmTemplate(
                        "visible_to_camera", "Visible to Camera", default_value=False
                    ),
                    hou,
                ),
            ),
        )
    )

    group.append(
        hou.FolderParmTemplate(
            "cycles_diagnostics",
            "Diagnostics",
            (
                _hidden_string(hou, "solaris_light_path", "Solaris Light"),
                hou.StringParmTemplate(
                    "sync_status", "Status", 1, default_value=("Not synchronized",)
                ),
                _button(hou, "sync_now", "Create / Update Solaris Light", _callback_script()),
                _button(
                    hou,
                    "select_solaris_light",
                    "Open Solaris Light",
                    "from cycles_houdini import universal_light; "
                    "universal_light.select_solaris_light(hou.pwd())",
                ),
            ),
        )
    )
    return group


def build_universal_light_hda(
    output_path: str | Path, *, hou_module: Any | None = None
) -> dict[str, str]:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    obj = hou.node("/obj")
    source = obj.createNode("subnet", "build_cycles_universal_light")
    group = _parm_group(hou)
    source.setParmTemplateGroup(group)
    asset = source.createDigitalAsset(
        name=HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=HDA_LABEL,
        min_num_inputs=0,
        max_num_inputs=1,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = asset.type().definition()
    definition.setParmTemplateGroup(group)
    definition.setIcon("Cycles_Light.svg")
    definition.addSection(
        "OnCreated",
        "from cycles_houdini import universal_light\n"
        "universal_light.initialize_created_node(kwargs['node'])\n",
    )
    definition.setExtraFileOption("OnCreated/IsPython", True)
    definition.setExtraFileOption("subtype", "light")
    return {"hda_path": str(output), "type_name": HDA_TYPE_NAME}


def initialize_created_node(node: Any, *, hou_module: Any | None = None) -> Any:
    prim = node.parm("light_prim_path")
    if prim is not None and prim.evalAsString() == "/World/Lights/CyclesLight":
        prim.set(f"/World/Lights/{node.name()}")
    return sync_to_solaris(node, hou_module=hou_module)


def create_universal_light(
    *,
    hou_module: Any | None = None,
    node_name: str = HDA_NODE_NAME,
    hda_path: str | Path | None = None,
) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    asset_path = Path(hda_path).resolve() if hda_path is not None else package_hda_path()
    hou.hda.installFile(
        str(asset_path),
        change_oplibraries_file=False,
        force_use_assets=True,
    )
    obj = hou.node("/obj")
    node = obj.createNode(HDA_TYPE_NAME, node_name)
    initialize_created_node(node, hou_module=hou)
    move = getattr(node, "moveToGoodPosition", None)
    if callable(move):
        move()
    return node


def select_solaris_light(node: Any, *, hou_module: Any | None = None) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    path = str(_eval(node, "solaris_light_path", "")).strip()
    light = hou.node(path) if path else None
    if light is None:
        light = sync_to_solaris(node, hou_module=hou).solaris_node
    from . import artist_tools

    artist_tools.focus_network_editor(hou, light.parent(), light)
    return light


def attach_all_to_product(*, hou_module: Any | None = None) -> tuple[UniversalLightSyncResult, ...]:
    """Attach every top-level Cycles Universal Light after product creation/repair."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    obj = hou.node("/obj")
    if obj is None:
        return ()
    results = []
    for child in tuple(obj.children()):
        if _node_type_name(child) == HDA_TYPE_NAME:
            results.append(sync_to_solaris(child, hou_module=hou))
    return tuple(results)
