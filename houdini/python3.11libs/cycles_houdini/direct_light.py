"""Renderer-native OBJ light facade for the direct Cycles product path."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any


HDA_TYPE_NAME = "cycles::light::1.0"
HDA_LABEL = "Cycles Light"
HDA_FILE_NAME = "cycles_direct_light.hda"
HDA_NODE_NAME = "cycles_light"
LIGHT_SOURCE_NAME = "cycles_light_source"
ENVIRONMENT_SOURCE_NAME = "cycles_environment_source"
LIGHT_MODES = ("point", "sphere", "area", "distant", "spot", "dome")


def placement_position(point, normal, ray, distance, mode, shadow_target=None):
    """World-space placement: reflected view ray, surface normal, or shadow pivot."""
    def vector(value):
        result = tuple(float(v) for v in value)
        if len(result) != 3 or not all(math.isfinite(v) for v in result):
            raise ValueError("Placement requires finite three-dimensional vectors")
        return result

    def unit(value):
        length = math.hypot(*value)
        if length < 1e-12:
            raise ValueError("Placement direction is undefined; pick distinct surface points")
        return tuple(v / length for v in value)

    point, normal, ray = vector(point), unit(vector(normal)), unit(vector(ray))
    distance = float(distance)
    if not math.isfinite(distance) or distance <= 0:
        raise ValueError("Light distance must be finite and greater than zero")
    if mode == "diffuse":
        direction = normal
    elif mode == "specular":
        dot = sum(a * b for a, b in zip(ray, normal))
        direction = tuple(a - 2 * dot * b for a, b in zip(ray, normal))
    elif mode == "shadow":
        if shadow_target is None:
            raise ValueError("Shift-click a shadow target before placing the light")
        direction = unit(tuple(a - b for a, b in zip(point, vector(shadow_target))))
    else:
        raise ValueError("Choose Specular, Diffuse, or Shadow placement")
    return tuple(a + distance * b for a, b in zip(point, direction))


def pick_visible_surface(origin, direction, *, hou_module):
    """Pick current OBJ display geometry without depending on viewport GL buffers."""
    hou = hou_module
    origin, direction = hou.Vector3(origin), hou.Vector3(direction).normalized()
    root = hou.node('/obj')
    nearest = None
    # ponytail: walk geometry only on clicks; add a cook-aware cache if large scenes need it.
    for obj in root.allSubChildren() if root is not None else ():
        if obj.type().category() != hou.objNodeTypeCategory() or not hasattr(obj, 'displayNode'):
            continue
        ancestor = obj
        while ancestor != root and ancestor is not None:
            if hasattr(ancestor, 'isDisplayFlagSet') and not ancestor.isDisplayFlagSet():
                break
            ancestor = ancestor.parent()
        if ancestor != root:
            continue
        sop = obj.displayNode()
        if sop is None:
            continue
        transform = obj.worldTransform()
        inverse = transform.inverted()
        local_origin = origin * inverse
        local_direction = direction * hou.Matrix3(inverse)
        point, normal, uvw = hou.Vector3(), hou.Vector3(), hou.Vector3()
        if sop.geometry().intersect(local_origin, local_direction, point, normal, uvw) < 0:
            continue
        world_point = point * transform
        distance = (world_point - origin).dot(direction)
        if distance >= 0 and (nearest is None or distance < nearest[0]):
            world_normal = (normal * hou.Matrix3(inverse).transposed()).normalized()
            nearest = (distance, tuple(world_point), tuple(world_normal))
    if nearest is None:
        raise ValueError('Click visible geometry, not empty space')
    return nearest[1], nearest[2]


@dataclass(frozen=True)
class DirectLightReference:
    facade_path: str
    source_path: str
    role: str
    mode: str


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _node_type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _mode(node: Any) -> str:
    parm = node.parm("light_mode")
    value = str(parm.evalAsString() if parm is not None else "").strip().lower()
    if value not in LIGHT_MODES:
        raise ValueError(
            f"Cycles Light {node.path()} has invalid Light Type {value!r}; "
            f"choose one of {', '.join(LIGHT_MODES)}"
        )
    return value


def resolve_reference(node: Any) -> DirectLightReference:
    """Resolve one facade to the exact standard OBJ light consumed by the renderer."""
    if _node_type_name(node) != HDA_TYPE_NAME:
        raise ValueError(f"Expected {HDA_TYPE_NAME}, got {_node_type_name(node) or 'unknown'}")
    mode = _mode(node)
    role = "environment" if mode == "dome" else "light"
    child_name = ENVIRONMENT_SOURCE_NAME if role == "environment" else LIGHT_SOURCE_NAME
    child = node.node(child_name)
    if child is None:
        raise RuntimeError(f"Cycles Light {node.path()} is missing internal {child_name}")
    return DirectLightReference(str(node.path()), str(child.path()), role, mode)


def resolve_path(path: str, *, hou_module: Any) -> DirectLightReference:
    node = hou_module.node(str(path))
    if node is None:
        raise ValueError(f"Cycles Light path is missing: {path}")
    if _node_type_name(node) == HDA_TYPE_NAME:
        return resolve_reference(node)
    base = _node_type_name(node).split("::", 1)[0]
    if base == "envlight":
        return DirectLightReference(str(node.path()), str(node.path()), "environment", "dome")
    if base in {"hlight", "light"}:
        return DirectLightReference(str(node.path()), str(node.path()), "light", "standard")
    raise ValueError(
        f"Direct Cycles light reference must be a Cycles Light, hlight, or envlight: {path}"
    )


def _with_callback(template: Any, hou: Any) -> Any:
    template.setScriptCallback(
        "from cycles_houdini import direct_light; direct_light.validate_node(hou.pwd())"
    )
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def validate_node(node: Any) -> DirectLightReference:
    """Reject invalid artist values immediately and return the renderer source."""
    mode = _mode(node)
    numeric = ("intensity", "exposure", "radius", "width", "height", "angle", "cone_angle", "cone_softness")
    values = []
    for name in numeric:
        parm = node.parm(name)
        if parm is not None:
            values.append(float(parm.eval()))
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Cycles Light values must be finite")
    for name in ("intensity", "radius", "width", "height", "angle"):
        parm = node.parm(name)
        if parm is not None and float(parm.eval()) < 0.0:
            raise ValueError(f"Cycles Light {name} cannot be negative")
    cone = node.parm("cone_angle")
    softness = node.parm("cone_softness")
    if mode == "spot" and cone is not None and not 0.0 < float(cone.eval()) < 180.0:
        raise ValueError("Cycles Light cone angle must be between 0 and 180 degrees")
    if softness is not None and not 0.0 <= float(softness.eval()) <= 1.0:
        raise ValueError("Cycles Light cone softness must be between 0 and 1")
    for name, label, maximum in (
        ("cycles_light_set", "Light Link Set", 63),
        ("cycles_light_object_id", "Object Pass ID", 32767),
    ):
        parm = node.parm(name)
        value = int(parm.eval()) if parm is not None else 0
        if not 0 <= value <= maximum:
            raise ValueError(f"Cycles Light {label} must be between 0 and {maximum}")
    return resolve_reference(node)


def _expression(parm: Any, expression: str, hou: Any) -> None:
    if parm is None:
        raise RuntimeError(f"Required internal light parameter is unavailable for {expression}")
    parm.setExpression(expression, language=hou.exprLanguage.Hscript)


def _python_expression(parm: Any, expression: str, hou: Any) -> None:
    if parm is None:
        raise RuntimeError(f"Required internal light parameter is unavailable for {expression}")
    parm.setExpression(expression, language=hou.exprLanguage.Python)


def _install_internal_metadata_parms(node: Any, hou: Any) -> None:
    """Put renderer metadata on the exact standard OBJ node the DSO extracts."""
    group = node.parmTemplateGroup()
    folder = hou.FolderParmTemplate("cycles_direct_metadata", "Cycles Direct Metadata")
    light_group = hou.StringParmTemplate(
        "cycles_light_group", "Light Group", 1, default_value=("",)
    )
    light_group.hide(True)
    folder.addParmTemplate(light_group)
    for name, label, maximum in (
        ("cycles_light_set", "Light Link Set", 63),
        ("cycles_light_object_id", "Object Pass ID", 32767),
    ):
        template = hou.IntParmTemplate(
            name,
            label,
            1,
            default_value=(0,),
            min=0,
            max=maximum,
            min_is_strict=True,
            max_is_strict=True,
        )
        template.hide(True)
        folder.addParmTemplate(template)
    group.append(folder)
    node.setParmTemplateGroup(group)


def _build_internal_lights(source: Any, hou: Any) -> None:
    light = source.createNode("hlight", LIGHT_SOURCE_NAME)
    environment = source.createNode("envlight", ENVIRONMENT_SOURCE_NAME)
    _install_internal_metadata_parms(light, hou)

    _expression(light.parm("light_enable"), 'ch("../light_enabled") && ch("../light_mode") != 5', hou)
    _python_expression(
        light.parm("light_type"),
        "hou.pwd().parm('light_type').menuItems().index("
        "('point', 'sphere', 'grid', 'distant', 'point', 'point')"
        "[hou.pwd().parent().parm('light_mode').eval()])",
        hou,
    )
    _expression(light.parm("coneenable"), 'ch("../light_mode") == 4', hou)
    _expression(light.parm("light_conefov"), 'ch("../cone_angle")', hou)
    _expression(light.parm("coneangle"), 'ch("../cone_angle")', hou)
    _expression(light.parm("conedelta"), 'ch("../cone_angle") * ch("../cone_softness")', hou)
    _expression(light.parm("light_intensity"), 'ch("../intensity")', hou)
    _expression(light.parm("light_exposure"), 'ch("../exposure")', hou)
    for suffix in "rgb":
        _expression(light.parm(f"light_color{suffix}"), f'ch("../color{suffix}")', hou)
    _expression(light.parm("areasize1"), 'if(ch("../light_mode") == 2, ch("../width"), ch("../radius"))', hou)
    _expression(light.parm("areasize2"), 'if(ch("../light_mode") == 2, ch("../height"), ch("../radius"))', hou)
    _expression(light.parm("vm_envangle"), 'ch("../angle")', hou)
    _expression(light.parm("normalizearea"), 'ch("../normalize")', hou)
    _expression(light.parm("cycles_light_group"), 'chs("../cycles_light_group")', hou)
    _expression(light.parm("cycles_light_set"), 'ch("../cycles_light_set")', hou)
    _expression(
        light.parm("cycles_light_object_id"),
        'ch("../cycles_light_object_id")',
        hou,
    )

    _expression(environment.parm("light_enable"), 'ch("../light_enabled") && ch("../light_mode") == 5', hou)
    _expression(environment.parm("light_intensity"), 'ch("../intensity")', hou)
    _expression(environment.parm("light_exposure"), 'ch("../exposure")', hou)
    _expression(environment.parm("env_map"), 'chs("../texture_file")', hou)
    for suffix in "rgb":
        _expression(environment.parm(f"light_color{suffix}"), f'ch("../color{suffix}")', hou)

    light.moveToGoodPosition()
    environment.moveToGoodPosition()


def _shown_for(hou: Any, template: Any, *modes: str) -> Any:
    """Hide ``template`` unless Light Type is one of ``modes``."""
    unknown = [mode for mode in modes if mode not in LIGHT_MODES]
    if unknown:
        raise ValueError(f"Unknown Cycles light types: {unknown}")
    hidden = [mode for mode in LIGHT_MODES if mode not in modes]
    template.setConditional(
        hou.parmCondType.HideWhen, " ".join(f"{{ light_mode == {mode} }}" for mode in hidden)
    )
    return template


def _parm_group(hou: Any) -> Any:
    callback = lambda template: _with_callback(template, hou)
    shown_for = lambda template, *modes: _shown_for(hou, template, *modes)
    color = hou.FloatParmTemplate(
        "color",
        "Color",
        3,
        default_value=(1.0, 1.0, 1.0),
        look=hou.parmLook.ColorSquare,
        naming_scheme=hou.parmNamingScheme.RGBA,
    )
    mode = hou.MenuParmTemplate(
        "light_mode",
        "Light Type",
        LIGHT_MODES,
        menu_labels=("Point", "Sphere", "Area", "Distant", "Spot", "Dome"),
        default_value=2,
    )
    return hou.ParmTemplateGroup(
        (
            hou.FolderParmTemplate(
                "cycles_light",
                "Light",
                (
                    callback(hou.ToggleParmTemplate("light_enabled", "Enabled", default_value=True)),
                    callback(mode),
                    callback(color),
                    callback(hou.FloatParmTemplate("intensity", "Intensity", 1, default_value=(500.0,), min=0.0)),
                    callback(hou.FloatParmTemplate("exposure", "Exposure", 1, default_value=(0.0,))),
                    callback(hou.ToggleParmTemplate("normalize", "Normalize", default_value=True)),
                ),
            ),
            hou.FolderParmTemplate(
                "cycles_shape",
                "Shape",
                (
                    # A control shows only for the light types that read it.
                    shown_for(callback(hou.FloatParmTemplate("radius", "Radius", 1, default_value=(0.5,), min=0.0)), "point", "sphere", "spot"),
                    shown_for(callback(hou.FloatParmTemplate("width", "Width", 1, default_value=(2.0,), min=0.0)), "area"),
                    shown_for(callback(hou.FloatParmTemplate("height", "Height", 1, default_value=(2.0,), min=0.0)), "area"),
                    shown_for(callback(hou.FloatParmTemplate("angle", "Distant Angle", 1, default_value=(0.53,), min=0.0)), "distant"),
                    shown_for(callback(hou.FloatParmTemplate("cone_angle", "Cone Angle", 1, default_value=(45.0,), min=0.0, max=180.0)), "spot"),
                    shown_for(callback(hou.FloatParmTemplate("cone_softness", "Cone Softness", 1, default_value=(0.0,), min=0.0, max=1.0)), "spot"),
                    shown_for(callback(hou.StringParmTemplate("texture_file", "Dome Texture", 1, default_value=("",), string_type=hou.stringParmType.FileReference)), "dome"),
                ),
            ),
            hou.FolderParmTemplate(
                "cycles_linking",
                "Linking & Passes",
                (
                    callback(
                        hou.StringParmTemplate(
                            "cycles_light_group",
                            "Light Group",
                            1,
                            default_value=("",),
                            help="Names the light-group AOV this light contributes to.",
                        )
                    ),
                    callback(
                        hou.IntParmTemplate(
                            "cycles_light_set",
                            "Light Link Set (0 = All)",
                            1,
                            default_value=(0,),
                            min=0,
                            max=63,
                            min_is_strict=True,
                            max_is_strict=True,
                            help="A nonzero set lights only objects whose Receiver set matches. "
                            "0 lights everything. Dome lights are always global.",
                        )
                    ),
                    callback(
                        hou.IntParmTemplate(
                            "cycles_light_object_id",
                            "Object Pass ID (0 = Automatic)",
                            1,
                            default_value=(0,),
                            min=0,
                            max=32767,
                            min_is_strict=True,
                            max_is_strict=True,
                            help="The ID this light writes into the Object ID pass. 0 assigns one automatically.",
                        )
                    ),
                ),
            ),
        )
    )


def build_direct_light_hda(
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
    source = obj.createNode("subnet", "build_cycles_direct_light")
    _build_internal_lights(source, hou)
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
    # The inherited Subnet tab (input labels, visible children, output transform)
    # has nothing to do with a light; hide it as the Render Setup does. The
    # Transform tab stays: it places the light.
    definition_group = definition.parmTemplateGroup()
    for entry in definition_group.entries():
        if entry.type() == hou.parmTemplateType.Folder and entry.label() == "Subnet":
            entry.hide(True)
            definition_group.replace(entry.name(), entry)
    definition.setParmTemplateGroup(definition_group)
    definition.setIcon("Cycles_Light.svg")
    return {"hda_path": str(output), "type_name": HDA_TYPE_NAME}


def create_direct_light(
    *, hou_module: Any | None = None, node_name: str = HDA_NODE_NAME
) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    path = package_hda_path()
    from .hda_registry import ensure_node_type_available

    ensure_node_type_available(hou, HDA_TYPE_NAME, path)
    node = hou.node("/obj").createNode(HDA_TYPE_NAME, node_name)
    node.moveToGoodPosition()
    return node
