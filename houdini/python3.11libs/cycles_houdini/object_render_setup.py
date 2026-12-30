"""Object-level controller for one connected Cycles renderer product graph."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
import re
from typing import Any

from . import (
    product_graph,
    render_output,
    render_setup,
    render_target_graph,
    solaris_authoring,
)


HDA_TYPE_NAME = product_graph.SETUP_TYPE
HDA_LABEL = "Legacy Solaris Cycles Render Setup"
HDA_FILE_NAME = "cycles_object_render_setup.hda"
HDA_NODE_NAME = "cycles_render_setup"
LINK_PARMS = {
    "render_target": "render_target_path",
    "render_output": "render_output_path",
    "stage_bridge": "stage_bridge_path",
}
CLONE_CONTROLLER_PARMS = {
    "source_obj": "clone_source_obj_path",
    "source_sop": "clone_source_sop_path",
    "usd_root": "clone_usd_root",
    "sop_import": "clone_import_path",
    "xform": "clone_xform_path",
}
CLONE_OWNER_PREFIX = "cycles_selected_obj:"
CONTROLLER_PARMS = (
    *LINK_PARMS.values(),
    *CLONE_CONTROLLER_PARMS.values(),
    "product_status",
    "product_revision",
)
SETTINGS_NODE_ROLES = {
    "kernel": "kernel",
    "devices": "kernel",
    "environment": "environment",
    "camera": "camera",
    "imager": "imager",
    "aovs": "aovs",
    "output_settings": "output",
}


@dataclass(frozen=True)
class CloneSelectedObjRequest:
    source_obj_path: str
    source_sop_path: str
    usd_root: str = "/World/Geometry"


@dataclass(frozen=True)
class CloneSelectedObjResult:
    controller_path: str
    source_obj_path: str
    source_sop_path: str
    usd_root: str
    sop_import_path: str
    xform_path: str
    bridge_path: str
    reused: bool


def _node_category_name(node: Any) -> str:
    try:
        return str(node.type().category().name())
    except Exception:
        return ""


def _node_type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _safe_usd_component(value: str) -> str:
    component = re.sub(r"[^A-Za-z0-9_]", "_", str(value).strip())
    if not component:
        raise ValueError("Selected geometry OBJ has no usable name")
    if component[0].isdigit():
        component = f"obj_{component}"
    return component


def validate_clone_request(
    request: CloneSelectedObjRequest,
    *,
    hou_module: Any | None = None,
) -> tuple[Any, Any, str]:
    """Resolve one supported OBJ/SOP source without changing the scene."""
    hou = _hou(hou_module)
    source_obj = hou.node(str(request.source_obj_path))
    if source_obj is None:
        raise ValueError(f"Source geometry OBJ is missing: {request.source_obj_path}")
    if (
        _node_category_name(source_obj) != "Object"
        or _node_type_name(source_obj).split("::", 1)[0] != "geo"
    ):
        raise ValueError(
            f"Source must be one geometry OBJ, got {request.source_obj_path} "
            f"({_node_type_name(source_obj) or 'unknown type'})"
        )
    parent = source_obj.parent()
    if parent is None or str(parent.path()) != "/obj":
        raise ValueError("Selected geometry must be a top-level /obj node")
    if any(node is not None for node in tuple(source_obj.inputs())):
        raise ValueError("Selected geometry uses unsupported object parenting")
    pre_transform = source_obj.preTransform()
    identity_transform = hou.hmath.identityTransform()
    if pre_transform is None or tuple(pre_transform.asTuple()) != tuple(
        identity_transform.asTuple()
    ):
        raise ValueError("Selected geometry has an unsupported OBJ pre-transform")
    for name in ("t", "r", "s"):
        if source_obj.parmTuple(name) is None:
            raise ValueError(
                f"Selected geometry is missing the supported OBJ transform tuple: {name}"
            )
    for name in ("p", "pr"):
        parm_tuple = source_obj.parmTuple(name)
        if parm_tuple is not None and any(float(value) != 0.0 for value in parm_tuple.eval()):
            raise ValueError(
                f"Selected geometry uses unsupported OBJ transform controls: {name}"
            )
    for name, expected in (("rOrd", "xyz"), ("xOrd", "srt")):
        parm = source_obj.parm(name)
        if parm is not None and str(parm.evalAsString()) != expected:
            raise ValueError(
                f"Selected geometry uses unsupported OBJ transform controls: {name}"
            )
    for name in ("lookatpath", "pathobjpath"):
        parm = source_obj.parm(name)
        if parm is not None and str(parm.evalAsString()).strip():
            raise ValueError(
                f"Selected geometry uses unsupported OBJ transform controls: {name}"
            )

    source_sop = hou.node(str(request.source_sop_path))
    if source_sop is None:
        raise ValueError(f"Terminal SOP is missing: {request.source_sop_path}")
    if _node_category_name(source_sop) != "Sop":
        raise ValueError(f"Terminal source must be a SOP: {request.source_sop_path}")
    sop_parent = source_sop.parent()
    if sop_parent is None or str(sop_parent.path()) != str(source_obj.path()):
        raise ValueError("Terminal SOP must be a direct child of the selected geometry OBJ")

    usd_root = solaris_authoring.validate_single_usd_prim_path(
        request.usd_root,
        label="Clone USD root",
    )
    return source_obj, source_sop, usd_root


def resolve_selected_obj_request(
    selected_nodes: Any,
    *,
    hou_module: Any | None = None,
) -> CloneSelectedObjRequest:
    """Convert a snapshotted Houdini selection into one explicit clone request."""
    selected = tuple(selected_nodes)
    if len(selected) != 1:
        raise ValueError("Select exactly one geometry OBJ before creating Cycles Render Setup")
    source_obj = selected[0]
    if (
        _node_category_name(source_obj) != "Object"
        or _node_type_name(source_obj).split("::", 1)[0] != "geo"
    ):
        raise ValueError("Select exactly one geometry OBJ before creating Cycles Render Setup")
    display_sop = source_obj.displayNode()
    render_sop = source_obj.renderNode()
    if display_sop is None or render_sop is None:
        raise ValueError("Selected geometry requires one explicit display/render terminal SOP")
    if str(display_sop.path()) != str(render_sop.path()):
        raise ValueError(
            "Selected geometry display and render SOPs differ; choose one explicit terminal SOP"
        )
    component = _safe_usd_component(source_obj.name())
    request = CloneSelectedObjRequest(
        source_obj_path=str(source_obj.path()),
        source_sop_path=str(render_sop.path()),
        usd_root=f"/World/Geometry/{component}",
    )
    validate_clone_request(request, hou_module=hou_module)
    return request


def _eval_string(node: Any, name: str) -> str:
    parm = node.parm(name)
    if parm is None:
        return ""
    return str(parm.evalAsString()).strip()


def _set_required(node: Any, name: str, value: Any, *, label: str) -> None:
    parm = node.parm(name)
    if parm is None:
        raise RuntimeError(f"{label} is missing required parameter: {name}")
    parm.set(value)


def _clone_node(
    stage: Any,
    *,
    name: str,
    type_name: str,
    owner: str,
    created_nodes: list[Any],
) -> tuple[Any, bool]:
    node = stage.node(name)
    if node is not None:
        if not solaris_authoring.generated_node_is_owned(node, stage, owner):
            raise RuntimeError(
                f"Cannot create selected-OBJ ingestion because /stage/{name} "
                "already exists without matching Cycles ownership"
            )
        if _node_type_name(node).split("::", 1)[0] != type_name:
            raise RuntimeError(
                f"Owned selected-OBJ node has unexpected type: {node.path()} "
                f"({_node_type_name(node)})"
            )
        return node, True
    node = stage.createNode(type_name, name)
    solaris_authoring.mark_generated_node(node, owner)
    created_nodes.append(node)
    return node, False


def _set_live_obj_tuple(
    xform_node: Any,
    tuple_name: str,
    source_obj_path: str,
    hou: Any,
) -> None:
    target = xform_node.parmTuple(tuple_name)
    if target is None or len(target) != 3:
        raise RuntimeError(
            f"Generated Xform LOP is missing required tuple: {tuple_name}"
        )
    suffixes = ("x", "y", "z")
    for parm, suffix in zip(target, suffixes):
        parm.setExpression(
            f'ch("{source_obj_path}/{tuple_name}{suffix}")',
            language=hou.exprLanguage.Hscript,
        )


def _stored_clone_identity(controller: Any) -> dict[str, str]:
    return {
        role: _eval_string(controller, parm_name)
        for role, parm_name in CLONE_CONTROLLER_PARMS.items()
    }


def _capture_parm_state(parm: Any) -> tuple[tuple[Any, ...], Any]:
    keyframes = tuple(parm.keyframes())
    return keyframes, None if keyframes else parm.eval()


def _restore_parm_state(parm: Any, state: tuple[tuple[Any, ...], Any]) -> None:
    keyframes, value = state
    parm.deleteAllKeyframes()
    if keyframes:
        parm.setKeyframes(keyframes)
    else:
        parm.set(value)


def _clone_node_state(import_node: Any, xform_node: Any) -> dict[str, Any]:
    parms: list[tuple[Any, tuple[tuple[Any, ...], Any]]] = []
    for node, names in (
        (import_node, ("soppath", "enable_pathprefix", "pathprefix", "primpath")),
        (xform_node, ("primpattern",)),
    ):
        for name in names:
            parm = node.parm(name)
            if parm is not None:
                parms.append((parm, _capture_parm_state(parm)))
    for tuple_name in ("t", "r", "s"):
        parm_tuple = xform_node.parmTuple(tuple_name)
        if parm_tuple is not None:
            parms.extend((parm, _capture_parm_state(parm)) for parm in parm_tuple)
    return {
        "import_input": import_node.input(0),
        "xform_input": xform_node.input(0),
        "parms": parms,
    }


def _restore_clone_node_state(
    import_node: Any,
    xform_node: Any,
    state: dict[str, Any],
) -> None:
    xform_node.setInput(0, state["xform_input"])
    import_node.setInput(0, state["import_input"])
    for parm, parm_state in state["parms"]:
        _restore_parm_state(parm, parm_state)


def _verify_clone_world_transform(source_obj: Any, imported_prim: Any) -> None:
    """Fail before product attachment if the supported OBJ transform was not preserved."""
    from pxr import Usd, UsdGeom  # type: ignore

    source_values = tuple(float(value) for value in source_obj.worldTransform().asTuple())
    usd_matrix = UsdGeom.Xformable(imported_prim).ComputeLocalToWorldTransform(
        Usd.TimeCode.Default()
    )
    usd_values = tuple(float(value) for row in usd_matrix for value in tuple(row))
    max_error = max(
        abs(source_value - usd_value)
        for source_value, usd_value in zip(source_values, usd_values)
    )
    if max_error > 1.0e-6:
        raise RuntimeError(
            "Selected-OBJ ingestion did not preserve the supported OBJ world transform "
            f"(maximum matrix error {max_error:.9g})"
        )


def clone_selected_obj_to_product(
    controller: Any,
    request: CloneSelectedObjRequest,
    *,
    hou_module: Any | None = None,
) -> CloneSelectedObjResult:
    """Insert one owned SOP Import/Xform tail before the product bridge."""
    hou = _hou(hou_module)
    source_obj, source_sop, usd_root = validate_clone_request(
        request,
        hou_module=hou,
    )
    bridge = _bridge(controller, hou)
    stage = bridge.parent()
    if stage is None or str(stage.path()) != "/stage":
        raise RuntimeError(
            f"Generated Cycles bridge is not under /stage: {bridge.path()}"
        )

    component = _safe_usd_component(source_obj.name()).lower()
    import_name = f"cycles_clone_{component}_import"
    xform_name = f"cycles_clone_{component}_xform"
    import_path = f"/stage/{import_name}"
    xform_path = f"/stage/{xform_name}"
    owner = f"{CLONE_OWNER_PREFIX}{controller.path()}"
    expected_identity = {
        "source_obj": str(source_obj.path()),
        "source_sop": str(source_sop.path()),
        "usd_root": usd_root,
        "sop_import": import_path,
        "xform": xform_path,
    }
    stored_identity = _stored_clone_identity(controller)
    identity_claimed = any(
        stored_identity[role]
        for role in ("source_obj", "source_sop", "sop_import", "xform")
    )
    if identity_claimed and stored_identity != expected_identity:
        raise RuntimeError(
            "Cycles Render Setup already owns a different selected-OBJ ingestion; "
            "remove it explicitly before changing source identity"
        )

    old_input = bridge.input(0)
    existing_import = stage.node(import_name)
    existing_xform = stage.node(xform_name)
    identity_verified = False
    if identity_claimed:
        identity_verified = bool(
            existing_import is not None
            and existing_xform is not None
            and solaris_authoring.generated_node_is_owned(
                existing_import, stage, owner
            )
            and solaris_authoring.generated_node_is_owned(existing_xform, stage, owner)
            and _node_type_name(existing_import).split("::", 1)[0] == "sopimport"
            and _node_type_name(existing_xform).split("::", 1)[0] == "xform"
            and existing_xform.input(0) == existing_import
            and old_input == existing_xform
        )
        if not identity_verified:
            raise RuntimeError(
                "Cycles Render Setup selected-OBJ identity is stale or tampered; "
                "its owned bridge tail could not be verified"
            )
    elif existing_import is not None or existing_xform is not None:
        existing_nodes = tuple(
            node for node in (existing_import, existing_xform) if node is not None
        )
        unowned = tuple(
            node
            for node in existing_nodes
            if not solaris_authoring.generated_node_is_owned(node, stage, owner)
        )
        if unowned:
            raise RuntimeError(
                "Cannot create selected-OBJ ingestion because "
                f"{unowned[0].path()} already exists without matching Cycles ownership"
            )
        raise RuntimeError(
            "Selected-OBJ nodes already exist but the Cycles Render Setup does not "
            "hold a matching verified identity"
        )

    if old_input is not None:
        old_stage = old_input.stage()
        old_prim = old_stage.GetPrimAtPath(usd_root)
        if old_prim.IsValid() and not identity_verified:
            raise RuntimeError(
                f"USD root already exists upstream and is not owned by this import: {usd_root}"
            )

    old_controller_values = {
        parm_name: _eval_string(controller, parm_name)
        for parm_name in CLONE_CONTROLLER_PARMS.values()
    }
    created_nodes: list[Any] = []
    reused_node_state: dict[str, Any] | None = None
    attached = False
    try:
        import_node, reused_import = _clone_node(
            stage,
            name=import_name,
            type_name="sopimport",
            owner=owner,
            created_nodes=created_nodes,
        )
        xform_node, reused_xform = _clone_node(
            stage,
            name=xform_name,
            type_name="xform",
            owner=owner,
            created_nodes=created_nodes,
        )
        if reused_import or reused_xform:
            if not (reused_import and reused_xform and identity_verified):
                raise RuntimeError(
                    "Selected-OBJ reuse requires a complete verified owned bridge tail"
                )
            reused_node_state = _clone_node_state(import_node, xform_node)

        _set_required(
            import_node,
            "soppath",
            str(source_sop.path()),
            label="Generated SOP Import LOP",
        )
        enable_prefix = import_node.parm("enable_pathprefix")
        if enable_prefix is not None:
            enable_prefix.set(1)
        path_prefix = import_node.parm("pathprefix")
        if path_prefix is not None:
            path_prefix.set(usd_root)
        _set_required(
            import_node,
            "primpath",
            usd_root,
            label="Generated SOP Import LOP",
        )
        base_input = import_node.input(0) if old_input == xform_node else old_input
        import_node.setInput(0, base_input)

        _set_required(
            xform_node,
            "primpattern",
            usd_root,
            label="Generated Xform LOP",
        )
        _set_live_obj_tuple(xform_node, "t", str(source_obj.path()), hou)
        _set_live_obj_tuple(xform_node, "r", str(source_obj.path()), hou)
        _set_live_obj_tuple(xform_node, "s", str(source_obj.path()), hou)
        xform_node.setInput(0, import_node)

        cooked_stage = xform_node.stage()
        imported_prim = cooked_stage.GetPrimAtPath(usd_root)
        if not imported_prim.IsValid():
            raise RuntimeError(
                f"SOP Import did not produce the requested USD root: {usd_root}"
            )
        _verify_clone_world_transform(source_obj, imported_prim)

        bridge.setInput(0, xform_node)
        attached = True
        for role, parm_name in CLONE_CONTROLLER_PARMS.items():
            _set_required(
                controller,
                parm_name,
                expected_identity[role],
                label="Cycles Render Setup",
            )
    except Exception as exc:
        rollback_errors: list[str] = []
        if attached or bridge.input(0) != old_input:
            try:
                bridge.setInput(0, old_input)
            except Exception as rollback_exc:
                rollback_errors.append(f"bridge restore: {rollback_exc}")
        if reused_node_state is not None:
            try:
                _restore_clone_node_state(
                    import_node,
                    xform_node,
                    reused_node_state,
                )
            except Exception as rollback_exc:
                rollback_errors.append(f"reused clone-node restore: {rollback_exc}")
        for parm_name, value in old_controller_values.items():
            parm = controller.parm(parm_name)
            if parm is not None:
                try:
                    parm.set(value)
                except Exception as rollback_exc:
                    rollback_errors.append(
                        f"controller parameter {parm_name}: {rollback_exc}"
                    )
        for node in reversed(created_nodes):
            try:
                if solaris_authoring.generated_node_is_owned(node, stage, owner):
                    node.destroy()
            except Exception as rollback_exc:
                rollback_errors.append(
                    f"owned node cleanup {node.path()}: {rollback_exc}"
                )
        if rollback_errors and hasattr(exc, "add_note"):
            exc.add_note("Selected-OBJ rollback warnings: " + "; ".join(rollback_errors))
        raise

    return CloneSelectedObjResult(
        controller_path=str(controller.path()),
        source_obj_path=str(source_obj.path()),
        source_sop_path=str(source_sop.path()),
        usd_root=usd_root,
        sop_import_path=str(import_node.path()),
        xform_path=str(xform_node.path()),
        bridge_path=str(bridge.path()),
        reused=bool(reused_import and reused_xform),
    )


def clone_controller_source(
    controller: Any,
    *,
    hou_module: Any | None = None,
) -> CloneSelectedObjResult:
    """Refresh the explicit source stored on one Render Setup controller."""
    request = CloneSelectedObjRequest(
        source_obj_path=_eval_string(
            controller, CLONE_CONTROLLER_PARMS["source_obj"]
        ),
        source_sop_path=_eval_string(
            controller, CLONE_CONTROLLER_PARMS["source_sop"]
        ),
        usd_root=_eval_string(controller, CLONE_CONTROLLER_PARMS["usd_root"]),
    )
    if not request.source_obj_path:
        raise ValueError("Choose one Source OBJ before importing into Cycles")
    if not request.source_sop_path:
        raise ValueError("Choose one terminal Source SOP before importing into Cycles")
    if not request.usd_root:
        raise ValueError("Choose one absolute USD Root before importing into Cycles")
    return clone_selected_obj_to_product(
        controller,
        request,
        hou_module=hou_module,
    )


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _hou(hou_module: Any | None) -> Any:
    if hou_module is not None:
        return hou_module
    import hou  # type: ignore
    return hou


def _set(node: Any, name: str, value: Any) -> None:
    parm = node.parm(name)
    if parm is not None:
        parm.set(value)


def _bridge(node: Any, hou: Any) -> Any:
    status = product_graph.inspect_product_graph(hou, node.path())
    bridge = hou.node(status.paths.stage_bridge)
    if bridge is None:
        raise RuntimeError(f"Generated Cycles bridge is missing: {status.paths.stage_bridge}")
    return bridge


def refresh_status(node: Any, *, hou_module: Any | None = None) -> Any:
    hou = _hou(hou_module)
    status = product_graph.inspect_product_graph(hou, node.path())
    label = "Detached" if not status.attached else ("Stale" if status.stale else "Ready")
    _set(node, "product_status", label)
    _set(node, "product_revision", status.revision or "Not compiled")
    return status


def create_or_repair(node: Any, *, hou_module: Any | None = None) -> Any:
    hou = _hou(hou_module)
    target = render_target_graph.create_render_target_graph(hou_module=hou)
    output = render_output.create_render_output(hou_module=hou)
    bridge = render_setup.create_cycles_render_setup_node(
        hda_path=render_setup.package_hda_path(),
        hou_module=hou,
        node_name="cycles_product_bridge",
        show_message=False,
    )
    paths = product_graph.ProductPaths(node.path(), target.path(), output.path(), bridge.path())
    product_graph.ensure_product_graph(hou, paths)
    _set(node, LINK_PARMS["render_target"], target.path())
    _set(node, LINK_PARMS["render_output"], output.path())
    _set(node, LINK_PARMS["stage_bridge"], bridge.path())
    _set(output, render_output.CONTROLLER_PARM, node.path())
    compiled = product_graph.compile_product_graph(hou, node.path())
    from . import geometry_settings_bridge, universal_light

    universal_light.attach_all_to_product(hou_module=hou)
    geometry_settings_bridge.attach_all_object_controls(hou_module=hou)
    _set(node, "product_status", "Ready")
    _set(node, "product_revision", compiled.revision)
    return compiled


def adopt_solaris(node: Any, *, hou_module: Any | None = None) -> Any:
    hou = _hou(hou_module)
    parm = node.parm("adopt_solaris_path")
    source = parm.evalAsString().strip() if parm is not None else ""
    if not source:
        raise RuntimeError("Choose a legacy Solaris Render Setup to adopt")
    result = product_graph.adopt_solaris_setup(hou, source, setup_path=node.path())
    refresh_status(node, hou_module=hou)
    return result


def detach(node: Any, *, hou_module: Any | None = None) -> Any:
    result = product_graph.detach_product_graph(_hou(hou_module), node.path())
    _set(node, "product_status", "Detached")
    _set(node, "product_revision", result.revision)
    return result


def start_ipr(node: Any, *, restart: bool = False, hou_module: Any | None = None) -> Any:
    hou = _hou(hou_module)
    product_graph.compile_product_graph(hou, node.path())
    result = render_setup.start_ipr(_bridge(node, hou), restart=restart)
    refresh_status(node, hou_module=hou)
    return result


def pause_ipr(
    node: Any, *, paused: bool, hou_module: Any | None = None
) -> bool:
    hou = _hou(hou_module)
    result = render_setup.set_ipr_paused(_bridge(node, hou), paused=paused)
    refresh_status(node, hou_module=hou)
    return result


def cancel_ipr(node: Any, *, hou_module: Any | None = None) -> str:
    hou = _hou(hou_module)
    result = render_setup.cancel_ipr(_bridge(node, hou))
    refresh_status(node, hou_module=hou)
    return result


def render_to_disk(node: Any, *, hou_module: Any | None = None) -> Any:
    hou = _hou(hou_module)
    status = product_graph.inspect_product_graph(hou, node.path())
    output = hou.node(status.paths.render_output)
    if output is None:
        raise RuntimeError(
            f"Linked Cycles Render output is missing: {status.paths.render_output}"
        )
    result = render_output.execute(output, hou_module=hou)
    refresh_status(node, hou_module=hou)
    return result


def select_product_node(
    node: Any,
    role: str,
    *,
    hou_module: Any | None = None,
) -> Any:
    """Select the authoritative node for a visible Render Setup tab."""
    hou = _hou(hou_module)
    status = product_graph.inspect_product_graph(hou, node.path())
    direct_paths = {
        "render_target": status.paths.render_target,
        "render_output": status.paths.render_output,
        "stage_bridge": status.paths.stage_bridge,
    }
    if role in direct_paths:
        selected = hou.node(direct_paths[role])
    else:
        input_name = SETTINGS_NODE_ROLES.get(role)
        if input_name is None:
            raise ValueError(f"Unknown Cycles product role: {role}")
        target = hou.node(status.paths.render_target)
        if target is None:
            raise RuntimeError(
                f"Generated Cycles Render Target is missing: {status.paths.render_target}"
            )
        selected = render_target_graph.connected_settings_nodes(target)[input_name]
    if selected is None:
        raise RuntimeError(f"Generated Cycles product node is missing for role: {role}")
    from . import artist_tools

    artist_tools.focus_network_editor(
        hou,
        selected.parent(),
        selected,
        fit_all=role == "render_target",
    )
    return selected


def _button(hou: Any, name: str, label: str, callback: str) -> Any:
    return hou.ButtonParmTemplate(
        name,
        label,
        script_callback=callback,
        script_callback_language=hou.scriptLanguage.Python,
    )


def _edit_button(hou: Any, name: str, label: str, role: str) -> Any:
    return _button(
        hou,
        name,
        label,
        "from cycles_houdini import object_render_setup; "
        f"object_render_setup.select_product_node(hou.pwd(), {role!r})",
    )


def _settings_folder(
    hou: Any,
    name: str,
    label: str,
    role: str,
    description: str,
) -> Any:
    return hou.FolderParmTemplate(
        name,
        label,
        (
            hou.LabelParmTemplate(f"{name}_summary", description),
            _edit_button(hou, f"edit_{role}", f"Edit {label}", role),
        ),
    )


def _parm_group(hou: Any) -> Any:
    group = hou.ParmTemplateGroup()
    links = tuple(
        hou.StringParmTemplate(name, label, 1, default_value=(default,), string_type=hou.stringParmType.NodeReference)
        for name, label, default in (
            ("render_target_path", "Render Target", "/mat/cycles_render_target"),
            ("render_output_path", "Render Output", "/out/cycles_render"),
            ("stage_bridge_path", "Solaris Bridge", "/stage/cycles_product_bridge"),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_product",
            "Render Setup",
            (
                hou.LabelParmTemplate(
                    "cycles_intro",
                    "One connected OBJ / MAT / OUT / Solaris Cycles renderer product.",
                ),
                *links,
                _button(hou, "create_repair", "Create / Repair Product", "from cycles_houdini import object_render_setup; object_render_setup.create_or_repair(hou.pwd())"),
                _edit_button(hou, "edit_render_target", "Open Render Target Graph", "render_target"),
                _edit_button(hou, "edit_stage_bridge", "Open Solaris Bridge", "stage_bridge"),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_source_scene",
            "Source Scene",
            (
                hou.LabelParmTemplate(
                    "cycles_source_scene_intro",
                    "Reference one existing OBJ/SOP source; generated USD remains internal.",
                ),
                hou.StringParmTemplate(
                    "clone_source_obj_path",
                    "Source OBJ",
                    1,
                    default_value=("",),
                    string_type=hou.stringParmType.NodeReference,
                ),
                hou.StringParmTemplate(
                    "clone_source_sop_path",
                    "Source SOP",
                    1,
                    default_value=("",),
                    string_type=hou.stringParmType.NodeReference,
                ),
                hou.StringParmTemplate(
                    "clone_usd_root",
                    "USD Root",
                    1,
                    default_value=("/World/Geometry",),
                ),
                _button(
                    hou,
                    "import_refresh_source_obj",
                    "Import / Refresh Source OBJ",
                    "from cycles_houdini import object_render_setup; "
                    "object_render_setup.clone_controller_source(hou.pwd())",
                ),
                hou.StringParmTemplate(
                    "clone_import_path",
                    "Generated SOP Import",
                    1,
                    default_value=("",),
                    string_type=hou.stringParmType.NodeReference,
                ),
                hou.StringParmTemplate(
                    "clone_xform_path",
                    "Generated Xform",
                    1,
                    default_value=("",),
                    string_type=hou.stringParmType.NodeReference,
                ),
            ),
        )
    )
    group.append(
        _settings_folder(
            hou,
            "cycles_kernel",
            "Kernel",
            "kernel",
            "Sampling, light paths, denoising, adaptive sampling, and time limits.",
        )
    )
    group.append(
        _settings_folder(
            hou,
            "cycles_devices",
            "Devices",
            "devices",
            "CPU, CUDA, OptiX, device affinity, and deterministic GPU controls.",
        )
    )
    group.append(
        _settings_folder(
            hou,
            "cycles_environment",
            "Environment",
            "environment",
            "Environment texture, color, intensity, exposure, and dome override.",
        )
    )
    group.append(
        _settings_folder(
            hou,
            "cycles_camera",
            "Camera",
            "camera",
            "Authoritative USD camera binding for IPR and final rendering.",
        )
    )
    group.append(
        _settings_folder(
            hou,
            "cycles_imager",
            "Imager",
            "imager",
            "Film transparency, exposure, and mist controls.",
        )
    )
    group.append(
        _settings_folder(
            hou,
            "cycles_aovs",
            "AOVs",
            "aovs",
            "Beauty, utility, transport, denoising, and Cryptomatte pass selection.",
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_ipr",
            "IPR",
            (
                _button(hou, "start_ipr", "Open IPR", "from cycles_houdini import object_render_setup; object_render_setup.start_ipr(hou.pwd())"),
                _button(hou, "restart_ipr", "Restart IPR", "from cycles_houdini import object_render_setup; object_render_setup.start_ipr(hou.pwd(), restart=True)"),
                _button(hou, "pause_ipr", "Pause IPR", "from cycles_houdini import object_render_setup; object_render_setup.pause_ipr(hou.pwd(), paused=True)"),
                _button(hou, "resume_ipr", "Resume IPR", "from cycles_houdini import object_render_setup; object_render_setup.pause_ipr(hou.pwd(), paused=False)"),
                _button(hou, "cancel_ipr", "Stop IPR", "from cycles_houdini import object_render_setup; object_render_setup.cancel_ipr(hou.pwd())"),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_output",
            "Output",
            (
                _edit_button(hou, "edit_output_settings", "Edit Output Settings", "output_settings"),
                _edit_button(hou, "edit_render_output", "Select OUT Render Node", "render_output"),
                _button(hou, "render_to_disk", "Render to Disk", "from cycles_houdini import object_render_setup; object_render_setup.render_to_disk(hou.pwd())"),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_migration",
            "Migration",
            (
                hou.StringParmTemplate("adopt_solaris_path", "Legacy Solaris Setup", 1, default_value=("",), string_type=hou.stringParmType.NodeReference),
                _button(hou, "adopt_solaris", "Adopt Solaris Setup", "from cycles_houdini import object_render_setup; object_render_setup.adopt_solaris(hou.pwd())"),
                _button(hou, "detach_product", "Detach to Solaris", "from cycles_houdini import object_render_setup; object_render_setup.detach(hou.pwd())"),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_diagnostics",
            "Diagnostics",
            (
                hou.StringParmTemplate("product_status", "Product Status", 1, default_value=("Not created",)),
                hou.StringParmTemplate("product_revision", "Compiled Revision", 1, default_value=("Not compiled",)),
                _button(hou, "refresh_status", "Refresh Status", "from cycles_houdini import object_render_setup; object_render_setup.refresh_status(hou.pwd())"),
            ),
        )
    )
    return group


def build_object_render_setup_hda(output_path: str | Path, *, hou_module: Any | None = None) -> dict[str, str]:
    hou = _hou(hou_module)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    obj = hou.node("/obj")
    source = obj.createNode("subnet", "build_cycles_render_setup")
    group = _parm_group(hou)
    source.setParmTemplateGroup(group)
    asset = source.createDigitalAsset(
        name=HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=HDA_LABEL,
        min_num_inputs=0,
        max_num_inputs=0,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = asset.type().definition()
    definition.setParmTemplateGroup(group)
    definition.setIcon("Cycles_RenderSetup.svg")
    return {"hda_path": str(output), "type_name": HDA_TYPE_NAME}


def create_object_render_setup(*, hou_module: Any | None = None, create_product: bool = True) -> Any:
    hou = _hou(hou_module)
    hou.hda.installFile(str(package_hda_path()), change_oplibraries_file=False, force_use_assets=True)
    obj = hou.node("/obj")
    node = obj.node(HDA_NODE_NAME)
    if node is not None and node.type().name() != HDA_TYPE_NAME:
        raise RuntimeError(f"/obj/{HDA_NODE_NAME} exists with type {node.type().name()}")
    node = node or obj.createNode(HDA_TYPE_NAME, HDA_NODE_NAME)
    if create_product:
        create_or_repair(node, hou_module=hou)
    return node
