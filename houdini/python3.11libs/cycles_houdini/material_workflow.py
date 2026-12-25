"""First-class native Cycles material creation and assignment workflows."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any, Mapping

from cycles_houdini.artist_messages import ArtistRefusal, artist_action
from cycles_houdini import shader_nodes
from cycles_houdini import solaris_authoring


SUPPORTED_LOCATIONS = ("solaris", "mat")
DEFAULT_MATERIAL_LOCATION = "mat"
SUPPORTED_MATERIAL_TYPES = (
    "surface", "glass", "emission", "volume", "pyro_fire", "pyro_smoke", "cloud"
)
MATERIAL_TYPE_LABELS = (
    "Surface", "Glass", "Emission", "Volume", "Pyro Fire", "Pyro Smoke", "Cloud"
)
def material_library_entries(query: str = "") -> tuple[tuple[str, str, str], ...]:
    """Browse the existing material presets; shader creation stays authoritative."""
    descriptions = (
        "General surface material.", "Transparent refractive surface.",
        "Light-emitting surface.", "Density-based volume.",
        "Pyro flame and smoke controls.", "Pyro smoke density and color controls.",
        "Cloud density, color and scattering controls.",
    )
    search = str(query).strip().casefold()
    return tuple(
        (token, label, description)
        for token, label, description in zip(SUPPORTED_MATERIAL_TYPES, MATERIAL_TYPE_LABELS, descriptions)
        if search in (label + " " + description).casefold()
    )


VOLUME_DENSITY_GRID = "density"
VOLUME_MATERIAL_TYPES = ("volume", "pyro_fire", "pyro_smoke", "cloud")
# Pyro's own field names: smoke in density, heat in temperature, burning fuel in flame.
PYRO_TEMPERATURE_FIELD = "temperature"
PYRO_FLAME_FIELD = "flame"
# The fire colour a flame value of 0..1 picks: deep red at the edges, orange, then
# yellow-white in the hottest core.
FIRE_COLOR_KEYS = (
    (0.0, (0.35, 0.02, 0.0)),
    (0.4, (1.0, 0.27, 0.03)),
    (1.0, (1.0, 0.72, 0.32)),
)


@dataclass(frozen=True)
class PyroControl:
    """One control promoted to the top of a Pyro or Cloud material builder."""

    name: str
    label: str
    default: float | tuple[float, float, float]
    maximum: float = 1.0
    help: str = ""


# The few controls an artist reaches for first, on the Material Builder itself. Each
# drives a parameter inside through a channel reference, so the network stays editable.
PYRO_CONTROLS: dict[str, tuple[PyroControl, ...]] = {
    "pyro_fire": (
        PyroControl("smoke_density", "Smoke Density", 2.0, 10.0,
                    "Multiplies the sim's density field: how much the soot blocks light."),
        PyroControl("smoke_color", "Smoke Color", (0.12, 0.11, 0.1), 1.0,
                    "The colour light takes on as it scatters through the soot."),
        PyroControl("fire_intensity", "Fire Intensity", 6.0, 20.0,
                    "How brightly the flame field glows."),
        PyroControl("temperature", "Temperature", 1300.0, 5000.0,
                    "Kelvin per unit of the temperature field; the blackbody colour of hot soot."),
        PyroControl("blackbody", "Blackbody Intensity", 0.6, 2.0,
                    "How brightly hot soot glows by its temperature."),
    ),
    "pyro_smoke": (
        PyroControl("smoke_density", "Smoke Density", 2.5, 10.0,
                    "Multiplies the sim's density field."),
        PyroControl("smoke_color", "Smoke Color", (0.72, 0.72, 0.74), 1.0,
                    "The colour light takes on as it scatters through the smoke."),
    ),
    "cloud": (
        PyroControl("cloud_density", "Cloud Density", 6.0, 20.0,
                    "Multiplies the cloud's density field."),
        PyroControl("cloud_color", "Cloud Color", (0.97, 0.97, 0.98), 1.0,
                    "Clouds are near white; any tint shows most in the thickest parts."),
        PyroControl("anisotropy", "Anisotropy", 0.55, 0.95,
                    "Forward scattering: the bright rim when the sun is behind the cloud."),
    ),
}
FIRE_COLOR_CALLBACK = (
    "kwargs['node'].node('fire_color').parm('ramp')"
    ".set(kwargs['node'].parm('fire_color').evalAsRamp())"
)
# Which Principled Volume parameter each promoted control drives.
PYRO_CONTROL_TARGETS = {
    "smoke_density": "density",
    "cloud_density": "density",
    "smoke_color": "color",
    "cloud_color": "color",
    "anisotropy": "anisotropy",
    "temperature": "temperature",
    "blackbody": "blackbody_intensity",
}
MATERIAL_LIBRARY_NAME = "cycles_material_library"
DEFAULT_MATERIAL_PATH_ROOT = "/World/Looks"


class MaterialAction(str, Enum):
    CREATE_ASSIGN = "create_assign"
    SHOW_CREATOR = "show_creator"
    IMPORT_TEXTURE_SET = "import_texture_set"
    APPLY_TRIPLANAR = "apply_triplanar"
    TOGGLE_PREVIEW = "toggle_preview"


@dataclass(frozen=True)
class ResolvedMaterialContext:
    """Normalized callback context shared by both Houdini menu adapters."""

    kwargs: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_value(
        cls, value: "ResolvedMaterialContext | Mapping[str, Any] | None"
    ) -> "ResolvedMaterialContext":
        if isinstance(value, cls):
            return value
        return cls(dict(value) if isinstance(value, Mapping) else {})


@dataclass(frozen=True)
class MaterialActionRequest:
    action: MaterialAction
    context: ResolvedMaterialContext | Mapping[str, Any] | None = None
    texture_paths: tuple[str, ...] | None = None
    triplanar_blend: float = 0.2

    def __post_init__(self) -> None:
        object.__setattr__(self, "action", MaterialAction(self.action))
        object.__setattr__(self, "context", ResolvedMaterialContext.from_value(self.context))


@dataclass(frozen=True)
class MaterialActionResult:
    action: MaterialAction
    value: Any
    ok: bool = True


def _node_name(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_]+", "_", value.strip()).strip("_").lower()
    if not name:
        raise ValueError("Cycles material name must contain a letter or number")
    if name[0].isdigit():
        name = f"material_{name}"
    return name


def default_material_path(name: str) -> str:
    """Return the collision-resistant default USD path for a material name."""
    return f"{DEFAULT_MATERIAL_PATH_ROOT}/{_node_name(name)}"


@dataclass(frozen=True)
class MaterialCreateRequest:
    name: str
    location: str = DEFAULT_MATERIAL_LOCATION
    material_type: str = "surface"
    material_path: str = ""
    target_prim_pattern: str = "%type:Boundable"
    assign: bool = True
    take_me_to_material: bool = True
    upstream_node_path: str = ""
    target_node_paths: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("Cycles material name cannot be empty")
        if self.location not in SUPPORTED_LOCATIONS:
            raise ValueError(
                f"Unsupported Cycles material location {self.location!r}; "
                f"choose one of {', '.join(SUPPORTED_LOCATIONS)}"
            )
        if self.material_type not in SUPPORTED_MATERIAL_TYPES:
            raise ValueError(
                f"Unsupported Cycles material type {self.material_type!r}; "
                f"choose one of {', '.join(SUPPORTED_MATERIAL_TYPES)}"
            )
        if self.location == "solaris" and self.assign and not self.target_prim_pattern.strip():
            raise ValueError("A Solaris target prim pattern is required when Assign is enabled")

    @property
    def node_name(self) -> str:
        return _node_name(self.name)

    @property
    def effective_material_path(self) -> str:
        value = self.material_path.strip()
        if not value:
            value = default_material_path(self.name)
        if not value.startswith("/"):
            raise ValueError("Solaris material path must be an absolute USD prim path")
        return value


@dataclass(frozen=True)
class MaterialCreateResult:
    builder_path: str
    material_library_path: str | None
    assign_node_path: str | None
    material_path: str | None
    created_builder: bool
    assign_node_paths: tuple[str, ...] = ()


def _eval_parm(node: Any, name: str, default: Any = None) -> Any:
    parm = node.parm(name) if hasattr(node, "parm") else None
    if parm is None:
        return default
    if hasattr(parm, "eval"):
        value = parm.eval()
        return default if value is None else value
    return default


def _material_library_slot(library: Any, builder_path: str) -> int:
    try:
        count = max(0, int(_eval_parm(library, "materials", 0)))
    except (TypeError, ValueError):
        count = 0
    vacant_slot = None
    for index in range(1, count + 1):
        material_node = str(_eval_parm(library, f"matnode{index}", ""))
        material_path = str(_eval_parm(library, f"matpath{index}", ""))
        if material_node == builder_path:
            return index
        if vacant_slot is None and material_node in {"", "*"} and not material_path:
            vacant_slot = index
    if vacant_slot is not None:
        return vacant_slot
    slot = count + 1
    solaris_authoring.set_parameter(library, "materials", slot, label="materials")
    return slot


def _assert_material_path_available(
    library: Any,
    material_path: str,
    builder_path: str,
) -> None:
    """Reject one USD material prim path being authored by two builders."""
    try:
        count = max(0, int(_eval_parm(library, "materials", 0)))
    except (TypeError, ValueError):
        count = 0
    for index in range(1, count + 1):
        existing_path = str(_eval_parm(library, f"matpath{index}", ""))
        existing_builder = str(_eval_parm(library, f"matnode{index}", ""))
        if existing_path == material_path and existing_builder != builder_path:
            raise RuntimeError(
                f"USD material path {material_path} is already authored by "
                f"{existing_builder or f'material slot {index}'}; choose a unique path"
            )


def _network_editor(hou: Any) -> Any | None:
    pane_type = getattr(getattr(hou, "paneTabType", None), "NetworkEditor", None)
    desktop = hou.ui.curDesktop() if hasattr(hou, "ui") and hasattr(hou.ui, "curDesktop") else None
    if desktop is not None and hasattr(desktop, "paneTabOfType"):
        pane = desktop.paneTabOfType(pane_type)
        if pane is not None and hasattr(pane, "setPwd"):
            return pane
    panes = hou.ui.paneTabs() if hasattr(hou, "ui") and hasattr(hou.ui, "paneTabs") else ()
    return next((pane for pane in panes if hasattr(pane, "setPwd")), None)


def focus_material(hou: Any, builder: Any) -> None:
    """Focus a material through the public contextual-workflow interface."""
    solaris_authoring.focus(hou, builder)


def _material_builder(builder: Any) -> Any:
    if not shader_nodes.is_material_builder(builder):
        raise ArtistRefusal("Select a Cycles Material Builder")
    return builder


def run_material_builder_action(
    builder: Any,
    action: str,
    *,
    hou_module: Any | None = None,
) -> Any:
    """Run one visible action from the native Material Builder surface."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    builder = _material_builder(builder)
    if action == "edit":
        shader = builder.node("cycles_principled_surface")
        if shader is None:
            raise RuntimeError("Cycles Material Builder has no Principled Surface")
        focus_material(hou, builder)
        shader.setSelected(True, clear_all_selected=True)
        shader.setCurrent(True, clear_all_selected=True)
        return shader.path()

    if action == "assign":
        target_parm = builder.parm("cycles_assign_target")
        target_path = str(target_parm.eval()).strip() if target_parm is not None else ""
        if not target_path:
            raise ArtistRefusal("Choose Geometry, then press Assign This Material")
        target = hou.node(target_path) if hasattr(hou, "node") else None
        if target is None:
            raise ArtistRefusal(f"Geometry node does not exist: {target_path}")
        tails = _sop_tails_from_nodes((target,))
        if not tails:
            raise ArtistRefusal("Geometry must reference an OBJ geometry node or a SOP node")
        request = MaterialCreateRequest(
            name=builder.name(),
            location="mat",
            assign=False,
            take_me_to_material=False,
        )
        return _assign_mat_material_to_tails(builder, request, tails)

    if action == "textures":
        from cycles_houdini import quick_material

        return quick_material.import_texture_set_from_context(
            {"node": builder},
            hou_module=hou,
        )

    raise ValueError(f"Unsupported Cycles Material Builder action: {action}")


def run_material_builder_action_from_button(kwargs: dict[str, Any], action: str) -> Any:
    """Keep HDA button failures actionable instead of emitting a Python traceback."""
    import hou

    try:
        result = run_material_builder_action(kwargs.get("node"), action, hou_module=hou)
    except Exception as exc:
        hou.ui.displayMessage(str(exc), severity=hou.severityType.Error)
        return None
    hou.ui.setStatusMessage(f"Cycles Material: {action} complete")
    return result


def _find_selected_stage_input(hou: Any, stage: Any) -> Any | None:
    selected_nodes = hou.selectedNodes() if hasattr(hou, "selectedNodes") else ()
    for node in reversed(tuple(selected_nodes)):
        parent = node.parent() if hasattr(node, "parent") else None
        if parent == stage and node.type().name() not in {"materiallibrary", "assignmaterial"}:
            return node
    return None


def _is_owned_assignment(node: Any) -> bool:
    try:
        node_type = node.type().name()
        node_name = node.name()
    except Exception:
        return False
    return node_type == "assignmaterial" and node_name.startswith("cycles_assign_")


def _contains_node(nodes: list[Any], candidate: Any) -> bool:
    return any(node is candidate for node in nodes)


def _owned_assignment_chain(library: Any) -> list[Any]:
    """Collect renderer-owned assignments currently downstream of the library."""
    queue = list(library.outputs()) if hasattr(library, "outputs") else []
    assignments: list[Any] = []
    while queue:
        node = queue.pop(0)
        if not _is_owned_assignment(node) or _contains_node(assignments, node):
            continue
        assignments.append(node)
        if hasattr(node, "outputs"):
            queue.extend(node.outputs())
    return assignments


def _connect_assignment_chain(library: Any, assign: Any) -> None:
    """Keep all renderer-owned assignments in one live downstream LOP chain."""
    assignments = _owned_assignment_chain(library)
    external_consumers: list[Any] = []
    for existing in assignments:
        outputs = existing.outputs() if hasattr(existing, "outputs") else ()
        for consumer in outputs:
            if not _contains_node(assignments, consumer) and not _contains_node(
                external_consumers, consumer
            ):
                external_consumers.append(consumer)
    if not _contains_node(assignments, assign):
        assignments.append(assign)

    upstream = library
    for owned in assignments:
        owned.setInput(0, upstream)
        upstream = owned

    tail = upstream
    for consumer in external_consumers:
        inputs = consumer.inputs() if hasattr(consumer, "inputs") else ()
        for index, source in enumerate(inputs):
            if _contains_node(assignments, source):
                consumer.setInput(index, tail)


def set_volume_connector_type(connector: Any) -> None:
    """Match Cycles closure VOP outputs (surface), independently of menu ordinals."""
    parm = connector.parm("parmtype")
    if parm is None:
        raise RuntimeError("Volume connector has no surface type menu")
    items, labels = parm.menuItems(), parm.menuLabels()
    matches = [
        item for item, label in zip(items, labels)
        if item.lower() == "surface" or label.strip().lower() in {"surface", "surface shader"}
    ]
    if len(items) != len(labels) or len(matches) != 1:
        raise RuntimeError("Volume connector requires one unambiguous surface type menu entry")
    token = matches[0]
    parm.set(int(token) if token.isdecimal() else token)


def _apply_material_preset(builder: Any, material_type: str) -> None:
    """Configure the default native graph for one bounded Alpha material type."""
    principled = builder.node("cycles_principled_surface")
    output = builder.node("cycles_material_output")
    if material_type == "surface":
        return
    if material_type == "glass":
        if principled is None:
            raise RuntimeError("Cycles Material Builder has no Principled Surface")
        solaris_authoring.set_parameter(
            principled, "transmission_weight", 1.0, label="transmission weight"
        )
        solaris_authoring.set_parameter(principled, "roughness", 0.05, label="roughness")
        return
    if output is None:
        raise RuntimeError("Cycles Material Builder has no Material Output")
    if material_type == "emission":
        emission = builder.node("cycles_emission") or builder.createNode(
            "cycles::emission::1.0", "cycles_emission"
        )
        solaris_authoring.connect(output, "Closure1", emission)
        return
    if material_type in VOLUME_MATERIAL_TYPES:
        volume = builder.node("cycles_principled_volume") or builder.createNode(
            "cycles::principled_volume::1.0", "cycles_principled_volume"
        )
        # The node's Density Attribute defaults to empty, which makes Cycles ignore
        # the VDB and fill its whole bounding box at constant density. Read the
        # standard "density" grid, as Cycles and Blender default to.
        solaris_authoring.set_parameter(
            volume, "density_attribute", VOLUME_DENSITY_GRID, label="Density Attribute"
        )
        _connect_volume_output(builder, volume)
        if material_type != "volume":
            _apply_pyro_preset(builder, volume, material_type)


def _connect_volume_output(builder: Any, volume: Any) -> None:
    suboutput = next(
        (child for child in builder.children() if child.type().name() == "suboutput"),
        None,
    )
    if suboutput is None:
        raise RuntimeError("Cycles Material Builder has no material subnet output")
    for index, input_node in enumerate(suboutput.inputs()):
        if input_node is not None:
            suboutput.setInput(index, None)
    volume_output = builder.node("cycles_volume_output") or builder.createNode(
        "subnetconnector", "cycles_volume_output"
    )
    for parm_name, value in (
        ("parmname", "volume"),
        ("parmlabel", "Volume"),
        ("connectorkind", 1),
        ("useasparmdefiner", 0),
    ):
        solaris_authoring.set_parameter(volume_output, parm_name, value, label=parm_name)
    set_volume_connector_type(volume_output)
    volume_output.setInput(0, volume, 0)


def _apply_pyro_preset(builder: Any, volume: Any, material_type: str) -> None:
    """Wire a Pyro Fire, Pyro Smoke or Cloud network and promote its main controls."""
    import hou

    if material_type == "pyro_fire":
        solaris_authoring.set_parameter(
            volume, "temperature_attribute", PYRO_TEMPERATURE_FIELD, label="Temperature Attribute"
        )
        # Reapplying the preset to an existing builder reuses its nodes, as the volume
        # preset does.
        flame = _preset_node(builder, "cycles::attribute::1.0", "flame_field")
        flame.parm("attribute").set(PYRO_FLAME_FIELD)
        color = _preset_node(builder, "cycles::rgb_ramp::1.0", "fire_color")
        color.setNamedInput("fac", flame, "fac")
        intensity = _preset_node(builder, "cycles::math::1.0", "fire_intensity")
        intensity.parm("math_type").set("multiply")
        intensity.setNamedInput("value1", flame, "fac")
        volume.setNamedInput("emission_color", color, "color")
        volume.setNamedInput("emission_strength", intensity, "value")
    _promote_pyro_controls(hou, builder, volume, material_type)
    if material_type == "pyro_fire":
        fire_ramp = hou.Ramp(
            (hou.rampBasis.Linear,) * len(FIRE_COLOR_KEYS),
            tuple(position for position, _ in FIRE_COLOR_KEYS),
            tuple(rgb for _, rgb in FIRE_COLOR_KEYS),
        )
        builder.parm("fire_color").set(fire_ramp)
        builder.node("fire_color").parm("ramp").set(fire_ramp)
        builder.node("fire_intensity").parm("value2").setExpression('ch("../fire_intensity")')
    builder.layoutChildren()


def _preset_node(builder: Any, type_name: str, name: str) -> Any:
    return builder.node(name) or builder.createNode(type_name, name)


def _promote_pyro_controls(hou: Any, builder: Any, volume: Any, material_type: str) -> None:
    controls = PYRO_CONTROLS[material_type]
    templates = []
    for control in controls:
        if isinstance(control.default, tuple):
            template = hou.FloatParmTemplate(
                control.name, control.label, 3, default_value=control.default,
                look=hou.parmLook.ColorSquare, naming_scheme=hou.parmNamingScheme.RGBA,
                min=0.0, max=1.0, min_is_strict=True, help=control.help,
            )
        else:
            template = hou.FloatParmTemplate(
                control.name, control.label, 1, default_value=(control.default,),
                min=0.0, max=control.maximum, min_is_strict=True, help=control.help,
            )
        templates.append(template)
    if material_type == "pyro_fire":
        # A ramp parameter cannot be channel-referenced as a whole, so the builder's Fire
        # Color pushes each edit to the RGB Ramp inside.
        templates.append(hou.RampParmTemplate(
            "fire_color", "Fire Color", hou.rampParmType.Color,
            help="The colour of the flame field, from its edges (left) to its core (right).",
            script_callback=FIRE_COLOR_CALLBACK,
            script_callback_language=hou.scriptLanguage.Python,
        ))
    group = builder.parmTemplateGroup()
    label = dict(zip(SUPPORTED_MATERIAL_TYPES, MATERIAL_TYPE_LABELS))[material_type]
    folder = hou.FolderParmTemplate(
        "cycles_pyro_controls", label, templates, folder_type=hou.folderType.Simple
    )
    if group.find("cycles_pyro_controls") is not None:
        group.replace("cycles_pyro_controls", folder)
    else:
        group.insertBefore(group.entries()[0], folder)
    builder.setParmTemplateGroup(group)
    for control in controls:
        target = PYRO_CONTROL_TARGETS.get(control.name)
        if target is None:
            continue
        if isinstance(control.default, tuple):
            source = builder.parmTuple(control.name)
            for component, parm in zip(source, volume.parmTuple(target)):
                parm.setExpression(f'ch("../{component.name()}")')
        else:
            volume.parm(target).setExpression(f'ch("../{control.name}")')


def _create_builder(parent: Any, request: MaterialCreateRequest) -> tuple[Any, bool]:
    builder = parent.node(request.node_name)
    created = builder is None
    if builder is None:
        builder = parent.createNode(shader_nodes.MATERIAL_BUILDER_TYPE_NAME, request.node_name)
    elif builder.type().name() != shader_nodes.MATERIAL_BUILDER_TYPE_NAME:
        raise RuntimeError(
            f"{builder.path()} already exists and is not a Cycles Material Builder"
        )
    if (
        hasattr(builder, "matchesCurrentDefinition")
        and builder.matchesCurrentDefinition()
        and hasattr(builder, "allowEditingOfContents")
    ):
        builder.allowEditingOfContents()
    shader_nodes.audit_cycles_material_builder(builder)
    _apply_material_preset(builder, request.material_type)
    return builder, created


def _type_name(node: Any) -> str:
    node_type = node.type() if node is not None and hasattr(node, "type") else None
    name = node_type.name() if node_type is not None and hasattr(node_type, "name") else ""
    return str(name)


def _sop_tails_from_nodes(nodes: tuple[Any, ...]) -> tuple[Any, ...]:
    tails: list[Any] = []
    for node in nodes:
        node_type = node.type() if hasattr(node, "type") else None
        category = node_type.category() if node_type is not None and hasattr(node_type, "category") else None
        category_name = (
            str(category.name()).lower()
            if category is not None and hasattr(category, "name")
            else ""
        )
        parent = node.parent() if hasattr(node, "parent") else None
        grandparent = parent.parent() if parent is not None and hasattr(parent, "parent") else None
        if category_name == "sop" or (
            grandparent is not None
            and hasattr(grandparent, "path")
            and grandparent.path() == "/obj"
        ):
            tail = node
        elif category_name in {"obj", "object"} or (
            parent is not None and hasattr(parent, "path") and parent.path() == "/obj"
        ):
            render_node = getattr(node, "renderNode", None)
            display_node = getattr(node, "displayNode", None)
            tail = render_node() if callable(render_node) else None
            if tail is None and callable(display_node):
                tail = display_node()
        else:
            tail = None
        if tail is not None and all(existing is not tail for existing in tails):
            tails.append(tail)
    return tuple(tails)


def _selected_sop_tails(hou: Any) -> tuple[Any, ...]:
    selected = tuple(hou.selectedNodes()) if hasattr(hou, "selectedNodes") else ()
    return _sop_tails_from_nodes(selected)


def _assign_mat_material_to_tails(
    builder: Any,
    request: MaterialCreateRequest,
    tails: tuple[Any, ...],
) -> tuple[str, ...]:
    assignments: list[str] = []
    base_name = f"cycles_assign_{request.node_name}"
    for tail in tails:
        parent = tail.parent() if hasattr(tail, "parent") else None
        if parent is None:
            continue
        assignment = parent.node(base_name) if hasattr(parent, "node") else None
        if assignment is not None and _type_name(assignment) != "cycles::quick_material::1.0":
            raise RuntimeError(
                f"{assignment.path()} already exists and is not a Cycles Quick Material Assignment"
            )
        if assignment is None:
            assignment = parent.createNode("cycles::quick_material::1.0", base_name)
        if assignment is not tail:
            assignment.setInput(0, tail)
        material_path = assignment.parm("material_path")
        if material_path is None:
            raise RuntimeError(f"{assignment.path()} has no material_path parameter")
        material_path.set(builder.path())
        for parm_name, value in (
            ("material_name", request.name),
            ("material_type", request.material_type),
        ):
            parm = assignment.parm(parm_name)
            if parm is not None:
                parm.set(value)
        if hasattr(assignment, "setDisplayFlag"):
            assignment.setDisplayFlag(True)
        if hasattr(assignment, "setRenderFlag"):
            assignment.setRenderFlag(True)
        if hasattr(parent, "layoutChildren"):
            parent.layoutChildren()
        assignments.append(assignment.path())
    return tuple(assignments)


def assign_mat_material_to_selected_geometry(
    hou: Any,
    builder: Any,
    request: MaterialCreateRequest,
) -> tuple[str, ...]:
    """Insert the package-owned material assignment SOP on selected geometry."""
    return _assign_mat_material_to_tails(builder, request, _selected_sop_tails(hou))


def _create_mat_material(request: MaterialCreateRequest, hou: Any) -> MaterialCreateResult:
    mat = hou.node("/mat")
    if mat is None:
        raise RuntimeError("Houdini /mat context is unavailable")
    tails = ()
    if request.assign:
        if request.target_node_paths is None:
            tails = _selected_sop_tails(hou)
        else:
            targets = tuple(hou.node(path) for path in request.target_node_paths)
            if not targets or any(
                target is None or not _sop_tails_from_nodes((target,))
                for target in targets
            ):
                raise ValueError(
                    "The material assignment target is missing or no longer renderable. "
                    "Select geometry and reopen the Material Creator."
                )
            tails = _sop_tails_from_nodes(targets)
    builder, created = _create_builder(mat, request)
    assignments = (
        _assign_mat_material_to_tails(builder, request, tails)
        if request.assign
        else ()
    )
    if request.take_me_to_material:
        solaris_authoring.focus(hou, builder)
    return MaterialCreateResult(
        builder_path=builder.path(),
        material_library_path=None,
        assign_node_path=assignments[0] if assignments else None,
        material_path=None,
        created_builder=created,
        assign_node_paths=assignments,
    )


def _create_solaris_material(request: MaterialCreateRequest, hou: Any) -> MaterialCreateResult:
    stage = hou.node("/stage")
    if stage is None:
        raise RuntimeError("Houdini /stage context is unavailable")
    library = stage.node(MATERIAL_LIBRARY_NAME)
    if library is None:
        library = stage.createNode("materiallibrary", MATERIAL_LIBRARY_NAME)
        scene_input = (
            hou.node(request.upstream_node_path)
            if request.upstream_node_path.strip() and hasattr(hou, "node")
            else _find_selected_stage_input(hou, stage)
        )
        if scene_input is not None and scene_input.parent() != stage:
            raise ValueError("Cycles material upstream node must be in /stage")
        if scene_input is not None:
            library.setInput(0, scene_input)
    material_path = request.effective_material_path
    expected_builder_path = f"{library.path().rstrip('/')}/{request.node_name}"
    _assert_material_path_available(library, material_path, expected_builder_path)
    builder, created = _create_builder(library, request)
    slot = _material_library_slot(library, builder.path())
    solaris_authoring.set_parameter(library, f"matnode{slot}", builder.path(), label="material node")
    solaris_authoring.set_parameter(library, f"matpath{slot}", material_path, label="material path")
    solaris_authoring.set_parameter(library, f"assign{slot}", 0, label="material assignment")

    assign = None
    if request.assign:
        assign_name = f"cycles_assign_{request.node_name}"
        assign = stage.node(assign_name) or stage.createNode("assignmaterial", assign_name)
        for parm_name, value in (
            ("nummaterials", 1),
            ("primpattern1", request.target_prim_pattern.strip()),
            ("matspecmethod1", "path"),
            ("matspecpath1", material_path),
            ("bindstrength1", "strong"),
            ("bindmethod1", "direct"),
        ):
            solaris_authoring.set_parameter(assign, parm_name, value, label=parm_name)
        _connect_assignment_chain(library, assign)
    if hasattr(stage, "layoutChildren"):
        stage.layoutChildren()
    if request.take_me_to_material:
        solaris_authoring.focus(hou, builder)
    return MaterialCreateResult(
        builder_path=builder.path(),
        material_library_path=library.path(),
        assign_node_path=assign.path() if assign is not None else None,
        material_path=material_path,
        created_builder=created,
    )


def create_material(
    request: MaterialCreateRequest,
    *,
    hou_module: Any | None = None,
) -> MaterialCreateResult:
    """Create and optionally assign a native Cycles material."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    if request.location == "mat":
        return _create_mat_material(request, hou)
    return _create_solaris_material(request, hou)


def create_default_solaris_material(*, hou_module: Any | None = None) -> MaterialCreateResult:
    return create_material(
        MaterialCreateRequest(name="Cycles Material", location="solaris"),
        hou_module=hou_module,
    )


def _selected_scene_graph_paths(hou: Any) -> tuple[str, ...]:
    """Return the current Solaris prim selection without depending on one pane layout."""
    panes = hou.ui.paneTabs() if hasattr(hou, "ui") and hasattr(hou.ui, "paneTabs") else ()
    for pane in panes:
        selection_method = getattr(pane, "currentSceneGraphSelection", None)
        if not callable(selection_method):
            continue
        try:
            selection = tuple(str(path) for path in selection_method() if str(path).strip())
        except Exception:
            continue
        if selection:
            return selection
    return ()


def create_and_assign_material_from_context(
    kwargs: dict[str, Any] | None = None,
    *,
    hou_module: Any | None = None,
) -> MaterialCreateResult:
    """Create a native Solaris material and bind it to the current prim selection."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    selection = _selected_scene_graph_paths(hou)
    context = kwargs if isinstance(kwargs, dict) else {}
    context_node = context.get("node")
    upstream_path = ""
    if context_node is not None and hasattr(context_node, "parent"):
        stage = hou.node("/stage")
        if context_node.parent() == stage:
            upstream_path = context_node.path()
    if len(selection) == 1:
        leaf = selection[0].rstrip("/").rsplit("/", 1)[-1]
        material_name = f"{leaf} Material" if leaf else "Cycles Material"
    else:
        material_name = "Cycles Material"
    target = " ".join(selection) if selection else "%type:Boundable"
    result = create_material(
        MaterialCreateRequest(
            name=material_name,
            location="solaris",
            target_prim_pattern=target,
            assign=True,
            take_me_to_material=True,
            upstream_node_path=upstream_path,
        ),
        hou_module=hou,
    )
    if hasattr(hou, "ui") and hasattr(hou.ui, "setStatusMessage"):
        hou.ui.setStatusMessage(
            f"Created {result.material_path} and assigned it to {target}"
        )
    return result


_CREATOR_DIALOG = None


def _creator_surface_policy(location: str | None) -> dict[str, Any]:
    """Return one explicit material owner for the requested artist surface."""

    if location is None:
        return {
            "title": "Cycles Material Creator",
            "locations": ("MAT", "Solaris"),
            "show_location": True,
            "show_usd_fields": True,
            "assign_label": "Assign material",
        }
    normalized = str(location).strip().lower()
    if normalized not in SUPPORTED_LOCATIONS:
        raise ValueError(f"Unsupported Cycles material location: {location!r}")
    if normalized == "solaris":
        return {
            "title": "Legacy Solaris Cycles Material Creator",
            "locations": ("Solaris",),
            "show_location": False,
            "show_usd_fields": True,
            "assign_label": "Create visible Assign Material node",
        }
    return {
        "title": "Cycles Material Creator",
        "locations": ("MAT",),
        "show_location": False,
        "show_usd_fields": False,
        "assign_label": "Assign to selected geometry",
    }


@artist_action
def show_material_creator(
    *, location: str | None = DEFAULT_MATERIAL_LOCATION, hou_module: Any | None = None
) -> Any:
    """Show the modeless, renderer-owned Cycles Material Creator."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        from PySide2 import QtCore, QtWidgets  # type: ignore[no-redef]

    surface_policy = _creator_surface_policy(location)
    target_paths = tuple(
        node.path() for node in hou.selectedNodes()
        if _sop_tails_from_nodes((node,))
    )

    class MaterialCreatorDialog(QtWidgets.QDialog):
        def __init__(self) -> None:
            super().__init__(hou.qt.mainWindow() if hasattr(hou, "qt") else None)
            self.setWindowTitle(surface_policy["title"])
            self.setObjectName("cycles_material_creator")
            # Read-only provenance for qualification/readback.  The captured
            # targets remain the closure-owned tuple used by _create().
            self.setProperty("cycles_target_node_paths", list(target_paths))
            self.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
            self.setMinimumWidth(480)
            form = QtWidgets.QFormLayout()
            self.name = QtWidgets.QLineEdit("Cycles Material")
            self.location = QtWidgets.QComboBox()
            self.location.addItems(list(surface_policy["locations"]))
            self.kind = QtWidgets.QComboBox()
            self.kind.addItems(list(MATERIAL_TYPE_LABELS))
            self._material_path_overridden = False
            self.material_path = QtWidgets.QLineEdit(default_material_path(self.name.text()))
            self.target = QtWidgets.QLineEdit("%type:Boundable")
            self.assign = QtWidgets.QCheckBox(surface_policy["assign_label"])
            self.assign.setChecked(bool(target_paths) or location == "solaris")
            self.assign.setToolTip(
                "Assignment targets captured when this window opened: "
                + (", ".join(target_paths) or "none; select geometry and reopen")
            )
            self.take_me = QtWidgets.QCheckBox("Take Me to Material")
            self.take_me.setChecked(True)
            form.addRow("Name", self.name)
            if surface_policy["show_location"]:
                form.addRow("Location", self.location)
            self.kind.hide()  # Keep the existing creation request mapping.
            self.library_filter = QtWidgets.QLineEdit()
            self.library_filter.setPlaceholderText("Search material presets")
            self.library_filter.setObjectName("cycles_material_library_filter")
            self.library = QtWidgets.QListWidget()
            self.library.setObjectName("cycles_material_library")
            self.library.setMinimumHeight(180)
            form.addRow("Preset Library", self.library_filter)
            form.addRow("", self.library)
            self.library_filter.textChanged.connect(self._filter_library)
            self.library.currentItemChanged.connect(self._choose_library_preset)
            if surface_policy["show_usd_fields"]:
                form.addRow("USD Material Path", self.material_path)
                form.addRow("Target Prims", self.target)
            form.addRow("", self.assign)
            form.addRow("", self.take_me)
            buttons = QtWidgets.QDialogButtonBox()
            create_button = buttons.addButton("Create Material", QtWidgets.QDialogButtonBox.AcceptRole)
            cancel_button = buttons.addButton(QtWidgets.QDialogButtonBox.Cancel)
            self._create_button = create_button
            create_button.clicked.connect(self._create)
            cancel_button.clicked.connect(self.close)
            layout = QtWidgets.QVBoxLayout(self)
            layout.addLayout(form)
            layout.addWidget(buttons)
            self.name.textChanged.connect(self._sync_default_material_path)
            self.material_path.textEdited.connect(self._mark_material_path_overridden)
            self.location.currentTextChanged.connect(self._sync_location)
            self._sync_location()
            self._filter_library("")

        def _filter_library(self, query: str) -> None:
            selected = SUPPORTED_MATERIAL_TYPES[self.kind.currentIndex()]
            self.library.clear()
            chosen = None
            for token, label, description in material_library_entries(query):
                item = QtWidgets.QListWidgetItem(label + " — " + description)
                item.setData(QtCore.Qt.UserRole, token)
                item.setToolTip(description)
                self.library.addItem(item)
                if token == selected:
                    chosen = item
            if self.library.count():
                self.library.setCurrentItem(chosen or self.library.item(0))
            self._create_button.setEnabled(self.library.currentItem() is not None)

        def _choose_library_preset(self, item: Any, _previous: Any = None) -> None:
            self._create_button.setEnabled(item is not None)
            if item is not None:
                self.kind.setCurrentIndex(SUPPORTED_MATERIAL_TYPES.index(item.data(QtCore.Qt.UserRole)))

        def _mark_material_path_overridden(self, *_args: Any) -> None:
            self._material_path_overridden = True

        def _sync_default_material_path(self, name: str) -> None:
            if self._material_path_overridden:
                return
            try:
                value = default_material_path(name)
            except ValueError:
                return
            self.material_path.setText(value)

        def _sync_location(self, *_args: Any) -> None:
            enabled = self.location.currentText().lower() == "solaris"
            self.material_path.setEnabled(enabled)
            self.target.setEnabled(enabled)
            self.assign.setText(
                "Create visible Assign Material node"
                if enabled
                else "Assign to " + (
                    target_paths[0] if len(target_paths) == 1
                    else f"{len(target_paths)} captured geometry targets"
                )
            )

        def _create(self) -> None:
            try:
                request = MaterialCreateRequest(
                    name=self.name.text(),
                    location=self.location.currentText().lower(),
                    material_type=SUPPORTED_MATERIAL_TYPES[self.kind.currentIndex()],
                    material_path=self.material_path.text(),
                    target_prim_pattern=self.target.text(),
                    assign=self.assign.isChecked(),
                    take_me_to_material=self.take_me.isChecked(),
                    target_node_paths=target_paths,
                )
                result = create_material(request, hou_module=hou)
            except Exception as exc:
                hou.ui.displayMessage(str(exc), severity=hou.severityType.Error)
                return
            hou.ui.setStatusMessage(f"Created {result.builder_path}")
            self.close()

    global _CREATOR_DIALOG
    if _CREATOR_DIALOG is not None:
        try:
            _CREATOR_DIALOG.close()
        except Exception:
            pass
    _CREATOR_DIALOG = MaterialCreatorDialog()
    _CREATOR_DIALOG.show()
    _CREATOR_DIALOG.raise_()
    _CREATOR_DIALOG.activateWindow()
    return _CREATOR_DIALOG


def creator_dialog_target_paths(dialog: Any) -> tuple[str, ...]:
    """Return the dialog's immutable captured OBJ/SOP target paths for readback."""

    reader = getattr(dialog, "property", None)
    value = reader("cycles_target_node_paths") if callable(reader) else None
    if not isinstance(value, (list, tuple)) or not all(isinstance(path, str) and path for path in value):
        return ()
    return tuple(value)


@artist_action
def show_material_creator_from_tool(
    kwargs: dict[str, Any],
    *,
    hou_module: Any | None = None,
) -> Any:
    """Open the primary Creator in the direct /mat workflow."""
    return show_material_creator(location=DEFAULT_MATERIAL_LOCATION, hou_module=hou_module)


@artist_action
def show_material_creator_for_object(
    kwargs: dict[str, Any] | None = None,
    *,
    hou_module: Any | None = None,
) -> Any:
    """Open the direct creator with one renderable OBJ selected for assignment."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    node = (kwargs or {}).get("node")
    if node is None or not _sop_tails_from_nodes((node,)):
        raise ArtistRefusal("Choose one renderable OBJ geometry node before creating a material.")
    node.setSelected(True, clear_all_selected=True)
    return show_material_creator(location=DEFAULT_MATERIAL_LOCATION, hou_module=hou)


@artist_action
def execute_material_action(
    request: MaterialActionRequest,
    *,
    hou_module: Any | None = None,
) -> MaterialActionResult:
    """Execute one normalized contextual material command for every UI adapter."""
    context = request.context.kwargs
    if request.action is MaterialAction.CREATE_ASSIGN:
        value = create_and_assign_material_from_context(context, hou_module=hou_module)
    elif request.action is MaterialAction.SHOW_CREATOR:
        value = show_material_creator_from_tool(context, hou_module=hou_module)
    else:
        # Quick Material retains only the graph/HDA mechanics. Contextual
        # command ownership and dispatch stay in this module.
        from cycles_houdini import quick_material

        if request.action is MaterialAction.IMPORT_TEXTURE_SET:
            value = quick_material.import_texture_set_from_context(
                context,
                texture_paths=request.texture_paths,
                hou_module=hou_module,
            )
        elif request.action is MaterialAction.APPLY_TRIPLANAR:
            value = quick_material.apply_triplanar_from_context(
                context,
                blend=request.triplanar_blend,
                hou_module=hou_module,
            )
        elif request.action is MaterialAction.TOGGLE_PREVIEW:
            value = quick_material.toggle_preview_from_context(
                context,
                hou_module=hou_module,
            )
        else:  # pragma: no cover - Enum construction rejects this path.
            raise ValueError(f"Unsupported material action: {request.action}")
    return MaterialActionResult(action=request.action, value=value)
