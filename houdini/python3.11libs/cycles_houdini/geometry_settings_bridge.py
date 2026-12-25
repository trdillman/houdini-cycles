"""Package-owned Cycles controls for a standard Render Geometry Settings LOP."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cycles_houdini.artist_messages import ArtistRefusal, artist_action


CYCLES_GEOMETRY_CONTROLS_VERSION = "3"
CYCLES_GEOMETRY_CONTROLS_MARKER = "cycles_geometry_controls_version"
CYCLES_GEOMETRY_CONTROLS_FOLDER = "cycles_geometry_controls"
CYCLES_OBJECT_CONTROLS_VERSION = "5"
CYCLES_OBJECT_CONTROLS_MARKER = "cycles_object_controls_version"
CYCLES_OBJECT_CONTROLS_FOLDER = "cycles_object_properties"
_OBJECT_MESH_HELP = (
    "Maximum Level caps object-space subdivision; small faces may use fewer levels. "
    "None preserves the source mesh. Displacement is authored by the bound material."
)


@dataclass(frozen=True)
class CyclesGeometryControlSpec:
    parm_name: str
    label: str
    usd_name: str
    usd_type: str
    default: Any
    kind: str
    menu_items: tuple[str, ...] = ()
    menu_labels: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None


CYCLES_GEOMETRY_VISIBILITY_SPEC = CyclesGeometryControlSpec(
    parm_name="cycles_geometry_visibility",
    label="Render Visibility",
    usd_name="visibility",
    usd_type="token",
    default="inherited",
    kind="string",
    menu_items=("inherited", "invisible"),
    menu_labels=("Visible (Inherited)", "Invisible"),
)

CYCLES_GEOMETRY_SUBDIVISION_SPEC = CyclesGeometryControlSpec(
    parm_name="cycles_subdivision_scheme",
    label="Subdivision",
    usd_name="subdivisionScheme",
    usd_type="token",
    default="none",
    kind="string",
    menu_items=("none", "catmullClark", "bilinear"),
    menu_labels=("None", "Catmull-Clark", "Bilinear"),
)

CYCLES_GEOMETRY_MOTION_SPEC = CyclesGeometryControlSpec(
    parm_name="cycles_motion_blur",
    label="Motion Blur",
    usd_name="primvars:cycles_motion_blur",
    usd_type="bool",
    default=True,
    kind="toggle",
)

# Direct OBJ setting; deliberately not authored by the Solaris compatibility seam.
CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC = CyclesGeometryControlSpec(
    parm_name="cycles_subdivision_level",
    label="Maximum Subdivision Level",
    usd_name="",
    usd_type="",
    default=2,
    kind="int",
    minimum=1,
    maximum=6,
)

CYCLES_GEOMETRY_OBJECT_ID_SPEC = CyclesGeometryControlSpec(
    parm_name="cycles_object_id",
    label="Object AOV ID (0 = Automatic)",
    usd_name="primvars:cycles_object_id",
    usd_type="int",
    default=0,
    kind="int",
    minimum=0,
    maximum=32767,
)

CYCLES_GEOMETRY_RECEIVER_LIGHT_SET_SPEC = CyclesGeometryControlSpec(
    parm_name="cycles_receiver_light_set",
    label="Receiver Light Set (0 = All)",
    usd_name="primvars:cycles_receiver_light_set",
    usd_type="int",
    default=0,
    kind="int",
    minimum=0,
    maximum=63,
)

CYCLES_GEOMETRY_CRYPTOMATTE_ASSET_SPEC = CyclesGeometryControlSpec(
    parm_name="cycles_cryptomatte_asset",
    label="Cryptomatte Asset Name",
    usd_name="primvars:cryptomatte_asset",
    usd_type="string",
    default="",
    kind="string",
)

CYCLES_GEOMETRY_CONTROL_SPECS = (
    CYCLES_GEOMETRY_VISIBILITY_SPEC,
    CYCLES_GEOMETRY_SUBDIVISION_SPEC,
    CYCLES_GEOMETRY_MOTION_SPEC,
    CYCLES_GEOMETRY_OBJECT_ID_SPEC,
    CYCLES_GEOMETRY_RECEIVER_LIGHT_SET_SPEC,
    CYCLES_GEOMETRY_CRYPTOMATTE_ASSET_SPEC,
)


@dataclass(frozen=True)
class CyclesGeometryControlsInstallResult:
    node_path: str
    version: str
    changed: bool
    property_names: tuple[str, ...]


@dataclass(frozen=True)
class CyclesObjectControlsInstallResult:
    node_path: str
    version: str
    changed: bool


@dataclass(frozen=True)
class CyclesObjectControlsSyncResult:
    object_node: Any
    solaris_node: Any
    attached_to_product: bool
    property_names: tuple[str, ...]


def _node_type_name(node: Any) -> str:
    if node is None:
        return ""
    node_type = getattr(node, "type", None)
    if not callable(node_type):
        return ""
    value = node_type()
    name = getattr(value, "name", None)
    return str(name()) if callable(name) else ""


def _is_render_geometry_settings_node(node: Any) -> bool:
    return _node_type_name(node).split("::", 1)[0] == "rendergeometrysettings"


def _node_path(node: Any) -> str:
    path = getattr(node, "path", None)
    return str(path()) if callable(path) else str(node)


def _source_template(hou: Any, spec: CyclesGeometryControlSpec) -> Any:
    if spec.kind == "string":
        return hou.StringParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            default_value=(str(spec.default),),
            menu_items=spec.menu_items,
            menu_labels=spec.menu_labels,
        )
    if spec.kind == "toggle":
        return hou.ToggleParmTemplate(
            spec.parm_name,
            spec.label,
            default_value=bool(spec.default),
        )
    if spec.kind == "int":
        kwargs: dict[str, Any] = {}
        if spec.minimum is not None:
            kwargs.update(min=spec.minimum, min_is_strict=True)
        if spec.maximum is not None:
            kwargs.update(max=spec.maximum, max_is_strict=True)
        return hou.IntParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            default_value=(int(spec.default),),
            **kwargs,
        )
    raise ValueError(f"Unsupported Cycles geometry control kind: {spec.kind}")


def install_cycles_geometry_controls(
    node: Any,
    *,
    hou_module: Any | None = None,
) -> CyclesGeometryControlsInstallResult:
    """Install the bounded standard USD visibility control on a standard LOP."""
    if not _is_render_geometry_settings_node(node):
        raise ValueError(
            "Select a standard Render Geometry Settings LOP before installing Cycles controls."
        )
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    expected_names = tuple(
        name
        for spec in CYCLES_GEOMETRY_CONTROL_SPECS
        for name in (f"{spec.parm_name}_control", spec.parm_name)
    )
    group = node.parmTemplateGroup()
    present = {name: group.find(name) is not None for name in expected_names}
    marker_current = node.userData(CYCLES_GEOMETRY_CONTROLS_MARKER)
    if all(present.values()):
        changed = marker_current != CYCLES_GEOMETRY_CONTROLS_VERSION
        if changed:
            node.setUserData(CYCLES_GEOMETRY_CONTROLS_MARKER, CYCLES_GEOMETRY_CONTROLS_VERSION)
        return CyclesGeometryControlsInstallResult(
            _node_path(node),
            CYCLES_GEOMETRY_CONTROLS_VERSION,
            changed,
            tuple(spec.usd_name for spec in CYCLES_GEOMETRY_CONTROL_SPECS),
        )
    legacy_v1 = all(
        present.get(name, False)
        for name in (
            "cycles_geometry_visibility_control",
            "cycles_geometry_visibility",
        )
    )
    legacy_v2 = all(
        present.get(name, False)
        for spec in CYCLES_GEOMETRY_CONTROL_SPECS[:-1]
        for name in (f"{spec.parm_name}_control", spec.parm_name)
    )
    partial_pairs = [
        spec.parm_name
        for spec in CYCLES_GEOMETRY_CONTROL_SPECS
        if present.get(f"{spec.parm_name}_control", False)
        != present.get(spec.parm_name, False)
    ]
    if partial_pairs:
        raise RuntimeError(
            "Render Geometry Settings LOP has a partial Cycles control interface; "
            f"refusing to overwrite it. Partial controls: {', '.join(partial_pairs)}"
        )
    if any(present.values()) and not (legacy_v1 or legacy_v2):
        missing = ", ".join(sorted(name for name, exists in present.items() if not exists))
        raise RuntimeError(
            "Render Geometry Settings LOP has a partial Cycles control interface; "
            f"refusing to overwrite it. Missing: {missing}"
        )

    upgrading = legacy_v1 or legacy_v2
    folder = (
        group.containingFolder("cycles_geometry_visibility")
        if upgrading
        else hou.FolderParmTemplate(CYCLES_GEOMETRY_CONTROLS_FOLDER, "Cycles")
    )
    for spec in CYCLES_GEOMETRY_CONTROL_SPECS:
        if present.get(spec.parm_name, False):
            continue
        generated = hou.lop.createParmsForParameter(
            _source_template(hou, spec),
            spec.parm_name,
            spec.usd_type,
            True,
            propertyname=spec.usd_name,
        )
        for parm_template in generated.parmTemplates():
            if upgrading:
                group.appendToFolder(folder, parm_template)
            else:
                folder.addParmTemplate(parm_template)
    if not upgrading:
        group.append(folder)
    node.setParmTemplateGroup(group)
    node.setUserData(CYCLES_GEOMETRY_CONTROLS_MARKER, CYCLES_GEOMETRY_CONTROLS_VERSION)
    return CyclesGeometryControlsInstallResult(
        _node_path(node),
        CYCLES_GEOMETRY_CONTROLS_VERSION,
        True,
        tuple(spec.usd_name for spec in CYCLES_GEOMETRY_CONTROL_SPECS),
    )


def install_cycles_geometry_controls_on_selected(
    *, hou_module: Any | None = None
) -> CyclesGeometryControlsInstallResult:
    """Shelf entry point for one selected standard Render Geometry Settings LOP."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    selected = list(hou.selectedNodes())
    if len(selected) != 1 or not _is_render_geometry_settings_node(selected[0]):
        raise ValueError("Select exactly one standard Render Geometry Settings LOP.")
    result = install_cycles_geometry_controls(selected[0], hou_module=hou)
    action = "Installed" if result.changed else "Already present"
    ui_available = not hasattr(hou, "isUIAvailable") or bool(hou.isUIAvailable())
    if hasattr(hou, "ui") and ui_available:
        hou.ui.displayMessage(
            f"{action}: Cycles object controls on {result.node_path}",
            title="Cycles Geometry Settings",
        )
    return result


@artist_action
def install_cycles_geometry_controls_on_context(
    kwargs: dict[str, Any] | None = None, *, hou_module: Any | None = None
) -> CyclesGeometryControlsInstallResult:
    """Context-menu entry point for one Render Geometry Settings LOP."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    context = kwargs if isinstance(kwargs, dict) else {}
    node = context.get("node")
    if node is None and hasattr(hou, "selectedNodes"):
        selected = tuple(hou.selectedNodes())
        node = selected[0] if len(selected) == 1 else None
    result = install_cycles_geometry_controls(node, hou_module=hou)
    if hasattr(hou, "ui") and hasattr(hou.ui, "setStatusMessage"):
        hou.ui.setStatusMessage(f"Cycles object controls: {result.node_path}")
    return result


def _object_callback() -> str:
    return (
        "from cycles_houdini import geometry_settings_bridge; "
        "geometry_settings_bridge.validate_cycles_object_controls(hou.pwd())"
    )


def _object_solaris_callback() -> str:
    return (
        "from cycles_houdini import geometry_settings_bridge; "
        "geometry_settings_bridge.sync_cycles_object_controls(hou.pwd())"
    )


def _object_material_callback() -> str:
    return (
        "from cycles_houdini import material_workflow; "
        "material_workflow.show_material_creator_for_object(kwargs)"
    )


def _with_object_callback(template: Any, hou: Any) -> Any:
    template.setScriptCallback(_object_callback())
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def _is_object_node(node: Any) -> bool:
    return _node_path(node).startswith("/obj/")


def install_cycles_object_controls(
    node: Any, *, hou_module: Any | None = None
) -> CyclesObjectControlsInstallResult:
    """Add a renderer-specific object-properties tab to one OBJ node."""
    if not _is_object_node(node):
        raise ValueError("Select one Object node before installing Cycles Object Properties.")
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    group = node.parmTemplateGroup()
    legacy_expected = (
        "cycles_usd_prim_path",
        *(spec.parm_name for spec in CYCLES_GEOMETRY_CONTROL_SPECS),
        "cycles_solaris_properties_path",
        "cycles_object_sync_status",
        "cycles_sync_object_properties",
    )
    expected = (*legacy_expected, "cycles_create_assign_material")
    present = {name: group.find(name) is not None for name in expected}
    if all(present.values()):
        changed = node.userData(CYCLES_OBJECT_CONTROLS_MARKER) != CYCLES_OBJECT_CONTROLS_VERSION
        if group.find(CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC.parm_name) is None:
            group.insertAfter(
                "cycles_subdivision_scheme",
                _with_object_callback(_source_template(hou, CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC), hou),
            )
            changed = True
        if changed:
            for name in (
                "cycles_usd_prim_path",
                *(spec.parm_name for spec in CYCLES_GEOMETRY_CONTROL_SPECS),
                CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC.parm_name,
            ):
                template = group.find(name)
                if name == CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC.parm_name:
                    template.setLabel(CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC.label)
                template.setScriptCallback(_object_callback())
                template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
                group.replace(name, template)
            sync_button = group.find("cycles_sync_object_properties")
            sync_button.setLabel("Sync Solaris Compatibility")
            sync_button.setScriptCallback(_object_solaris_callback())
            sync_button.setScriptCallbackLanguage(hou.scriptLanguage.Python)
            group.replace("cycles_sync_object_properties", sync_button)
            material_button = group.find("cycles_create_assign_material")
            material_button.setScriptCallback(_object_material_callback())
            material_button.setScriptCallbackLanguage(hou.scriptLanguage.Python)
            group.replace("cycles_create_assign_material", material_button)
            help_label = group.find("cycles_displacement_scope")
            if help_label is not None:
                help_label.setLabel(_OBJECT_MESH_HELP)
                group.replace("cycles_displacement_scope", help_label)
            folder = group.containingFolder("cycles_geometry_visibility")
            if folder is not None:
                folder.setLabel("Cycles Object")
                group.replace(folder.name(), folder)
            node.setParmTemplateGroup(group)
            node.setUserData(CYCLES_OBJECT_CONTROLS_MARKER, CYCLES_OBJECT_CONTROLS_VERSION)
        return CyclesObjectControlsInstallResult(
            _node_path(node), CYCLES_OBJECT_CONTROLS_VERSION, changed
        )
    if all(present[name] for name in legacy_expected) and not present[
        "cycles_create_assign_material"
    ]:
        folder = group.containingFolder("cycles_geometry_visibility")
        if folder is None:
            raise RuntimeError("Cycles Object Properties folder is missing")
        folder.setLabel("Cycles Object")
        folder.addParmTemplate(
            hou.ButtonParmTemplate(
                "cycles_create_assign_material",
                "Create & Assign Cycles Material...",
                script_callback=_object_material_callback(),
                script_callback_language=hou.scriptLanguage.Python,
            )
        )
        group.replace(folder.name(), folder)
        if group.find(CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC.parm_name) is None:
            group.insertAfter(
                "cycles_subdivision_scheme",
                _with_object_callback(_source_template(hou, CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC), hou),
            )
        node.setParmTemplateGroup(group)
        # Complete the same callback/help migration as any existing managed folder.
        node.setUserData(CYCLES_OBJECT_CONTROLS_MARKER, "3")
        return install_cycles_object_controls(node, hou_module=hou)
    if any(present.values()):
        missing = ", ".join(sorted(name for name, exists in present.items() if not exists))
        raise RuntimeError(
            "Object node has a partial Cycles Object Properties interface; "
            f"refusing to overwrite it. Missing: {missing}"
        )

    folder = hou.FolderParmTemplate(CYCLES_OBJECT_CONTROLS_FOLDER, "Cycles Object")
    folder.addParmTemplate(
        hou.ButtonParmTemplate(
            "cycles_create_assign_material",
            "Create & Assign Cycles Material...",
            script_callback=_object_material_callback(),
            script_callback_language=hou.scriptLanguage.Python,
        )
    )
    folder.addParmTemplate(
        _with_object_callback(
            hou.StringParmTemplate(
                "cycles_usd_prim_path",
                "USD Prim Path",
                1,
                default_value=(f"/World/{node.name()}",),
            ),
            hou,
        )
    )
    folder.addParmTemplate(
        hou.LabelParmTemplate(
            "cycles_displacement_scope",
            _OBJECT_MESH_HELP,
        )
    )
    for spec in CYCLES_GEOMETRY_CONTROL_SPECS:
        folder.addParmTemplate(_with_object_callback(_source_template(hou, spec), hou))
        if spec == CYCLES_GEOMETRY_SUBDIVISION_SPEC:
            folder.addParmTemplate(_with_object_callback(
                _source_template(hou, CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC), hou))
    solaris_path = hou.StringParmTemplate(
        "cycles_solaris_properties_path",
        "Solaris Properties Node",
        1,
        default_value=("",),
    )
    solaris_path.hide(True)
    folder.addParmTemplate(solaris_path)
    folder.addParmTemplate(
        hou.StringParmTemplate(
            "cycles_object_sync_status",
            "Status",
            1,
            default_value=("Not synchronized",),
        )
    )
    folder.addParmTemplate(
        hou.ButtonParmTemplate(
            "cycles_sync_object_properties",
            "Sync Solaris Compatibility",
            script_callback=_object_solaris_callback(),
            script_callback_language=hou.scriptLanguage.Python,
        )
    )
    group.append(folder)
    node.setParmTemplateGroup(group)
    node.setUserData(CYCLES_OBJECT_CONTROLS_MARKER, CYCLES_OBJECT_CONTROLS_VERSION)
    return CyclesObjectControlsInstallResult(
        _node_path(node), CYCLES_OBJECT_CONTROLS_VERSION, True
    )


def _eval_object_parm(node: Any, name: str) -> Any:
    parm = node.parm(name)
    if parm is None:
        raise RuntimeError(f"{_node_path(node)} has no required Cycles control: {name}")
    try:
        return parm.eval()
    except Exception:
        return parm.evalAsString()


def _set_object_parm(node: Any, name: str, value: Any) -> None:
    parm = node.parm(name)
    if parm is not None:
        parm.set(value)


def validate_cycles_object_controls(node: Any) -> tuple[int, int]:
    """Validate direct-render object metadata without creating a Solaris graph."""
    object_id = int(_eval_object_parm(node, "cycles_object_id"))
    receiver_set = int(_eval_object_parm(node, "cycles_receiver_light_set"))
    if not 0 <= object_id <= 32767:
        raise ValueError("Object AOV ID must be between 0 and 32767.")
    if not 0 <= receiver_set <= 63:
        raise ValueError("Receiver Light Set must be between 0 and 63.")
    level = node.parm(CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC.parm_name)
    if level is not None and not 1 <= int(level.eval()) <= 6:
        raise ValueError("Subdivision Level must be between 1 and 6.")
    _set_object_parm(
        node,
        "cycles_object_sync_status",
        "Direct Cycles reads these properties from this OBJ node.",
    )
    return object_id, receiver_set


def _object_solaris_node_name(node: Any) -> str:
    safe = "".join(
        character if character.isalnum() or character == "_" else "_"
        for character in node.name()
    ).strip("_")
    return f"cycles_object_properties_{safe or 'object'}"


def object_properties_prim_pattern(prim_path: str) -> str:
    """Target an object prim and the renderable descendants Hydra consumes."""
    from . import solaris_authoring

    normalized = solaris_authoring.validate_single_usd_prim_path(
        prim_path, label="Cycles Object Properties USD Prim Path"
    )
    return f"{normalized} {normalized}/**"


def sync_cycles_object_controls(
    node: Any, *, hou_module: Any | None = None
) -> CyclesObjectControlsSyncResult:
    """Author installed OBJ controls through a standard Render Geometry Settings LOP."""
    if not _is_object_node(node):
        raise ValueError("Cycles Object Properties can only synchronize an Object node.")
    from . import solaris_authoring

    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    prim_path = solaris_authoring.validate_single_usd_prim_path(
        _eval_object_parm(node, "cycles_usd_prim_path"),
        label="Cycles Object Properties USD Prim Path",
    )
    object_id = int(_eval_object_parm(node, "cycles_object_id"))
    receiver_set = int(_eval_object_parm(node, "cycles_receiver_light_set"))
    if not 0 <= object_id <= 32767:
        raise ValueError("Object AOV ID must be between 0 and 32767.")
    if not 0 <= receiver_set <= 63:
        raise ValueError("Receiver Light Set must be between 0 and 63.")

    stage = hou.node("/stage")
    if stage is None:
        stage = solaris_authoring.ensure_stage(hou)
    owner = f"object_properties:{_node_path(node)}"
    configured = str(
        _eval_object_parm(node, "cycles_solaris_properties_path")
    ).strip()
    solaris_node = hou.node(configured) if configured else None
    if not solaris_authoring.generated_node_is_owned(
        solaris_node, stage, owner
    ):
        solaris_node = None
    if solaris_node is None:
        expected = stage.node(_object_solaris_node_name(node))
        if solaris_authoring.generated_node_is_owned(expected, stage, owner):
            solaris_node = expected
    if solaris_node is None:
        node_name = solaris_authoring.unique_child_name(
            stage, _object_solaris_node_name(node)
        )
        solaris_node = stage.createNode(
            "rendergeometrysettings", node_name
        )
        try:
            solaris_authoring.mark_generated_node(solaris_node, owner)
        except Exception:
            destroy = getattr(solaris_node, "destroy", None)
            if callable(destroy):
                destroy()
            raise
    if not _is_render_geometry_settings_node(solaris_node):
        raise RuntimeError(
            f"{solaris_node.path()} is not a standard Render Geometry Settings LOP"
        )
    install_cycles_geometry_controls(solaris_node, hou_module=hou)
    prim_pattern = solaris_node.parm("primpattern")
    if prim_pattern is None:
        raise RuntimeError(f"{solaris_node.path()} has no primpattern control")
    prim_pattern.set(object_properties_prim_pattern(prim_path))
    for spec in CYCLES_GEOMETRY_CONTROL_SPECS:
        control = solaris_node.parm(f"{spec.parm_name}_control")
        value = solaris_node.parm(spec.parm_name)
        if control is None or value is None:
            raise RuntimeError(
                f"{solaris_node.path()} is missing Cycles property {spec.parm_name}"
            )
        control.set("set")
        value.set(_eval_object_parm(node, spec.parm_name))
    from . import universal_light

    attached = universal_light._attach_before_product_bridge(stage, solaris_node)
    _set_object_parm(node, "cycles_solaris_properties_path", solaris_node.path())
    _set_object_parm(
        node,
        "cycles_object_sync_status",
        "Ready" if attached else "Ready — connect before the Cycles Render Setup",
    )
    move = getattr(solaris_node, "moveToGoodPosition", None)
    if callable(move):
        move()
    return CyclesObjectControlsSyncResult(
        node,
        solaris_node,
        attached,
        tuple(spec.usd_name for spec in CYCLES_GEOMETRY_CONTROL_SPECS),
    )


def prepare_cycles_object_controls_removal(node: Any) -> Any | None:
    """Preflight a managed spare folder without deleting artist-added parameters."""
    if node.type().category().name() != "Object":
        raise ValueError("Select Object nodes to remove Cycles Object Properties.")
    group = node.parmTemplateGroup()
    folder = group.find(CYCLES_OBJECT_CONTROLS_FOLDER)
    if folder is None and group.find("cycles_geometry_visibility") is not None:
        # Houdini can rename appended tab folders to stdswitcherN_M.
        folder = group.containingFolder("cycles_geometry_visibility")
    if folder is None:
        return None
    if not node.userData(CYCLES_OBJECT_CONTROLS_MARKER) or not node.isEditable():
        raise RuntimeError(f"{node.path()}: Cycles Object Properties are not managed or editable")
    owned = {
        "cycles_create_assign_material", "cycles_usd_prim_path", "cycles_displacement_scope",
        "cycles_solaris_properties_path", "cycles_object_sync_status",
        "cycles_sync_object_properties", *(spec.parm_name for spec in CYCLES_GEOMETRY_CONTROL_SPECS),
        CYCLES_OBJECT_SUBDIVISION_LEVEL_SPEC.parm_name,
    }
    for template in folder.parmTemplates():
        name = template.name()
        parm = node.parm(name)
        if name not in owned or (parm is not None and not parm.isSpare()):
            raise RuntimeError(
                f"{node.path()}: preserve custom or built-in parameter {name}; "
                "move custom controls outside Cycles Object before removing it"
            )
    group.remove(folder.name())
    return group


def install_cycles_object_controls_on_selected(
    *, hou_module: Any | None = None
) -> tuple[CyclesObjectControlsInstallResult, ...]:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    selected = tuple(node for node in hou.selectedNodes() if _is_object_node(node))
    if not selected:
        raise ArtistRefusal("Select one or more Object nodes.")
    results = tuple(
        install_cycles_object_controls(node, hou_module=hou) for node in selected
    )
    for node in selected:
        validate_cycles_object_controls(node)
    return results


def attach_all_object_controls(
    *, hou_module: Any | None = None
) -> tuple[CyclesObjectControlsSyncResult, ...]:
    """Reattach installed OBJ property surfaces after product creation/repair."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    obj = hou.node("/obj")
    if obj is None:
        return ()
    results = []
    for child in tuple(obj.children()):
        if child.userData(CYCLES_OBJECT_CONTROLS_MARKER) == CYCLES_OBJECT_CONTROLS_VERSION:
            results.append(sync_cycles_object_controls(child, hou_module=hou))
    return tuple(results)


def upgrade_managed_object_controls(*, hou_module: Any | None = None) -> tuple[str, ...]:
    """Migrate known saved OBJ interfaces on load, without creating Solaris nodes."""
    hou = hou_module
    if hou is None:
        import hou as hou
    obj = hou.node("/obj")
    upgraded = []
    for child in tuple(obj.children()) if obj is not None else ():
        if child.userData(CYCLES_OBJECT_CONTROLS_MARKER) not in {"2", "3", "4"}:
            continue
        try:
            install_cycles_object_controls(child, hou_module=hou)
        except Exception as exc:
            print(f"Cycles object migration warning at {child.path()}: {exc}")
        else:
            upgraded.append(child.path())
    return tuple(upgraded)
