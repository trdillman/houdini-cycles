"""Renderer-level Cycles product actions shared by menus and shelves.

The product shell is deliberately thin: every action calls the authoritative
OBJ/MAT/OUT/Solaris implementation instead of maintaining separate UI state.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
import shutil
import tempfile
import uuid
from typing import Any, Mapping

from . import render_target_graph
from .artist_messages import ArtistCancelled, ArtistRefusal, artist_action
from .direct_hdas import NO_GEOMETRY_MESSAGE
from .direct_product_graph import OUTPUT_TYPE as DIRECT_OUTPUT_TYPE
from .direct_product_graph import SETUP_TYPE as DIRECT_SETUP_TYPE
from .direct_product_graph import TARGET_TYPE as DIRECT_TARGET_TYPE


@dataclass(frozen=True)
class ProductPreset:
    label: str
    kernel: Mapping[str, Any]
    aovs: tuple[str, ...]
    display_aov: str = "beauty"


@dataclass(frozen=True)
class CyclesWorkspaceResult:
    """Result of activating the one direct artist workspace."""

    workspace: str
    ipr_action: str | None


PRODUCT_PRESETS: Mapping[str, ProductPreset] = {
    "lookdev": ProductPreset(
        label="Lookdev",
        kernel={
            "sample_count": 32,
            "denoise": 0,
            "denoise_start_sample": 1,
            "adaptive_sampling": 1,
            "adaptive_threshold": 0.1,
            "adaptive_min_samples": 0,
        },
        aovs=("beauty", "normal", "position", "uv"),
    ),
    "final": ProductPreset(
        label="Final",
        kernel={
            "sample_count": 512,
            "denoise": 1,
            "denoise_start_sample": 32,
            "adaptive_sampling": 1,
            "adaptive_threshold": 0.01,
            "adaptive_min_samples": 32,
        },
        aovs=(
            "beauty",
            "alpha",
            "depth",
            "normal",
            "position",
            "motion",
            "mist",
            "uv",
            "cryptomatte_object",
            "cryptomatte_material",
            "cryptomatte_asset",
        ),
    ),
}

_KERNEL_PARM_NAMES = {
    "sample_count": "cycles_samples",
    "denoise": "cycles_use_denoise",
    "denoise_start_sample": "cycles_denoise_start_sample",
    "adaptive_sampling": "cycles_use_adaptive_sampling",
    "adaptive_threshold": "cycles_adaptive_threshold",
    "adaptive_min_samples": "cycles_adaptive_min_samples",
}


def _hou(hou_module: Any | None) -> Any:
    if hou_module is not None:
        return hou_module
    import hou

    return hou


def _focus(hou: Any, node: Any, *, fit_all: bool = False) -> Any:
    from . import artist_tools

    artist_tools.focus_network_editor(
        hou,
        node.parent(),
        node,
        fit_all=fit_all,
    )
    return node


def create_render_setup(*, hou_module: Any | None = None) -> Any:
    """Create or repair the full OBJ/MAT/OUT/Solaris renderer topology."""
    hou = _hou(hou_module)
    from . import object_render_setup

    selected_before_focus = tuple(
        getattr(hou, "selectedNodes", lambda: ())()
    )
    request = (
        object_render_setup.resolve_selected_obj_request(
            selected_before_focus,
            hou_module=hou,
        )
        if selected_before_focus
        else None
    )
    undo_label = f"Create / Repair Cycles Render Setup [{uuid.uuid4().hex}]"
    undos = getattr(hou, "undos", None)
    group = getattr(undos, "group", None)
    undo_context = group(undo_label) if callable(group) else nullcontext()
    undo_labels_before = tuple(
        getattr(undos, "undoLabels", lambda: ())()
    )
    try:
        with undo_context:
            node = object_render_setup.create_object_render_setup(hou_module=hou)
            if request is not None:
                object_render_setup.clone_selected_obj_to_product(
                    node,
                    request,
                    hou_module=hou,
                )
    except Exception:
        labels = tuple(getattr(undos, "undoLabels", lambda: ())())
        perform_undo = getattr(undos, "performUndo", None)
        if (
            labels != undo_labels_before
            and labels
            and labels[0] == undo_label
            and callable(perform_undo)
        ):
            perform_undo()
        raise
    return _focus(hou, node)


def _name_taken(existing: Any) -> ArtistRefusal:
    label = existing.type().description() if hasattr(existing.type(), "description") else ""
    kind = str(label or existing.type().name())
    return ArtistRefusal(
        f"Cycles needs the name {existing.path()}, but it is already a {kind} node. "
        "Rename that node, then try again."
    )


def _create_or_require_direct_node(
    hou: Any, parent_path: str, type_name: str, node_name: str
) -> Any:
    parent = hou.node(parent_path)
    if parent is None:
        raise RuntimeError(f"Direct Cycles parent network is unavailable: {parent_path}")
    existing = parent.node(node_name)
    if existing is not None:
        if existing.type().name() != type_name:
            raise _name_taken(existing)
        return existing
    return parent.createNode(type_name, node_name)


def _direct_type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _direct_base_type(node: Any) -> str:
    return _direct_type_name(node).split("::", 1)[0]


def _set_direct_parm(node: Any, name: str, value: Any) -> None:
    parm = node.parm(name)
    if parm is None:
        raise RuntimeError(f"Direct Cycles node {node.path()} is missing parameter {name}")
    parm.set(value)


def _set_direct_tuple(node: Any, name: str, value: tuple[float, ...]) -> None:
    reader = getattr(node, "parmTuple", None)
    parm = reader(name) if callable(reader) else None
    if parm is not None:
        parm.set(value)


def _object_displayed(node: Any) -> bool:
    for name in ("isObjectDisplayed", "isDisplayFlagSet"):
        reader = getattr(node, name, None)
        if callable(reader):
            return bool(reader())
    return True


def _renderable_direct_objects(hou: Any, selected: tuple[Any, ...]) -> tuple[Any, ...]:
    obj = hou.node("/obj")
    candidates = tuple(node for node in selected if _direct_base_type(node) == "geo")
    if not candidates and obj is not None:
        # Without a selection, render what the artist can see, as Mantra and
        # Karma do. A selected object is an explicit choice and is kept.
        candidates = tuple(
            child
            for child in obj.children()
            if _direct_base_type(child) == "geo" and _object_displayed(child)
        )
    result = []
    for node in candidates:
        render_reader = getattr(node, "renderNode", None)
        if callable(render_reader) and render_reader() is not None:
            result.append(node)
    return tuple(result)


_NO_GEOMETRY_MESSAGE = NO_GEOMETRY_MESSAGE


def _install_direct_object_controls(hou: Any, geometry: tuple[Any, ...]) -> None:
    from . import geometry_settings_bridge

    for object_node in geometry:
        geometry_settings_bridge.install_cycles_object_controls(
            object_node, hou_module=hou
        )
        geometry_settings_bridge.validate_cycles_object_controls(object_node)


def _direct_source_links(geometry: tuple[Any, ...]) -> tuple[tuple[str, str], ...]:
    return (
        ("source_obj_paths", " ".join(node.path() for node in geometry)),
        ("source_sop_paths", " ".join(node.renderNode().path() for node in geometry)),
    )


def _show_artist_message(hou: Any, message: str) -> None:
    display = getattr(getattr(hou, "ui", None), "displayMessage", None)
    if not callable(display):
        raise RuntimeError(message)
    severity = getattr(getattr(hou, "severityType", None), "Warning", None)
    if severity is None:
        display(message)
    else:
        display(message, severity=severity)


def _link_empty_setup_geometry(hou: Any, setup: Any) -> bool:
    """Link renderable /obj geometry into a setup created before any existed.

    Returns False when the scene still has nothing renderable. Explicit links
    are artist choices and are never replaced.
    """
    geometry = _unlinked_setup_geometry(hou, setup)
    if geometry is None:
        return False
    if geometry:
        _install_direct_object_controls(hou, geometry)
        _link_setup_geometry(setup, geometry)
    return True


def _unlinked_setup_geometry(hou: Any, setup: Any) -> tuple[Any, ...] | None:
    """Return the geometry a Setup without source links would link.

    Returns () when the Setup already has its own links and None when the
    scene has nothing renderable.
    """
    if _parm_string(setup, "source_obj_paths").strip():
        return ()
    selected = tuple(getattr(hou, "selectedNodes", lambda: ())())
    return _renderable_direct_objects(hou, selected) or None


def _link_setup_geometry(setup: Any, geometry: tuple[Any, ...]) -> None:
    for name, value in _direct_source_links(geometry):
        _set_direct_parm(setup, name, value)
    destroy = getattr(setup, "destroyUserData", None)
    if callable(destroy) and setup.userData("cycles_direct_setup_warning") is not None:
        destroy("cycles_direct_setup_warning")


def _first_direct_object(hou: Any, base_type: str) -> Any | None:
    obj = hou.node("/obj")
    if obj is None:
        return None
    return next(
        (child for child in obj.children() if _direct_base_type(child) == base_type),
        None,
    )


def _direct_light_roles(hou: Any) -> tuple[list[Any], Any | None]:
    from . import direct_light

    obj = hou.node("/obj")
    lights: list[Any] = []
    environment = None
    for child in obj.children() if obj is not None else ():
        type_name = _direct_type_name(child)
        base_type = _direct_base_type(child)
        if type_name == direct_light.HDA_TYPE_NAME:
            reference = direct_light.resolve_reference(child)
            if reference.role == "environment" and environment is None:
                environment = child
            elif reference.role == "light":
                lights.append(child)
        elif base_type == "envlight" and environment is None:
            environment = child
        elif base_type in {"hlight", "light"}:
            lights.append(child)
    return lights, environment


def _create_default_key_light(hou: Any, created: list[str] | None = None) -> Any:
    from . import direct_light

    key = direct_light.create_direct_light(hou_module=hou, node_name="cycles_key_light")
    if created is not None:
        created.append(key.path())
    _set_direct_parm(key, "light_mode", "area")
    _set_direct_parm(key, "intensity", 6.0)
    _set_direct_tuple(key, "t", (3.0, 2.5, 3.5))
    _set_direct_tuple(key, "r", (-35.0, 28.0, 0.0))
    return key


def _create_default_environment(hou: Any, created: list[str] | None = None) -> Any:
    from . import direct_light

    environment = direct_light.create_direct_light(
        hou_module=hou, node_name="cycles_environment"
    )
    if created is not None:
        created.append(environment.path())
    _set_direct_parm(environment, "light_mode", "dome")
    _set_direct_parm(environment, "intensity", 0.03)
    return environment


def _linked_node(hou: Any, setup: Any, name: str) -> Any | None:
    path = _parm_string(setup, name)
    return hou.node(path) if path else None


def _create_missing_node(
    hou: Any, parent_path: str, type_name: str, node_name: str, created: list[str]
) -> Any:
    parent = hou.node(parent_path)
    existed = parent is not None and parent.node(node_name) is not None
    node = _create_or_require_direct_node(hou, parent_path, type_name, node_name)
    if not existed:
        created.append(node.path())
    return node


def _link_direct_product_graph(hou: Any, setup: Any) -> None:
    """Record the Setup, Target and ROP as one product once all three are real."""
    from . import direct_product_graph

    target = _linked_node(hou, setup, "material_target_path")
    output = _linked_node(hou, setup, "direct_rop_path")
    if target is None or _direct_type_name(target) != DIRECT_TARGET_TYPE:
        return
    if output is None or _direct_type_name(output) != DIRECT_OUTPUT_TYPE:
        return
    direct_product_graph.ensure_direct_product_graph(
        hou,
        direct_product_graph.DirectProductPaths(
            object_setup=setup.path(),
            render_target=target.path(),
            render_output=output.path(),
        ),
    )


def ensure_direct_setup_output(setup: Any, *, hou_module: Any | None = None) -> Any:
    """Return the Setup's Cycles ROP, creating and linking one when it has none.

    The ROP is named after the Setup so two Setups never share one by accident.
    An existing link is the artist's choice and is returned as it is.
    """
    hou = _hou(hou_module)
    rop = _linked_node(hou, setup, "direct_rop_path")
    if rop is not None:
        return rop
    rop = _create_or_require_direct_node(
        hou, "/out", DIRECT_OUTPUT_TYPE, f"{setup.name()}_rop"
    )
    _set_direct_parm(setup, "direct_rop_path", rop.path())
    _link_direct_product_graph(hou, setup)
    return rop


def _announce_created(hou: Any, created: list[str]) -> None:
    ui = getattr(hou, "ui", None)
    status = getattr(ui, "setStatusMessage", None)
    if not created or not callable(status):
        return
    status("Cycles added what the Render Setup was missing: " + ", ".join(created))


def complete_direct_setup(setup: Any, *, hou_module: Any | None = None) -> tuple[str, ...]:
    """Fill in whatever a Render Setup still lacks, so it can render as it is.

    A Setup placed from the Tab menu starts with no links. Starting the viewport
    or rendering from it links the displayed geometry and the scene's own camera
    and lights, and creates only what the scene does not have: the Cycles ROP,
    the Render Target, a default material, a camera, and a key light with a dim
    dome. A link the artist made is never replaced unless its node is gone.
    Returns the paths of the nodes it created; a complete Setup is left as it is.
    """
    hou = _hou(hou_module)
    created: list[str] = []
    links = _snapshot_setup_links(setup)
    undos = getattr(hou, "undos", None)
    group = getattr(undos, "group", None)
    with group("Complete Cycles Render Setup") if callable(group) else nullcontext():
        try:
            _complete_direct_setup(hou, setup, created)
        except Exception:
            # A half-completed Setup would point at nodes that are then left
            # behind; put the scene back exactly as the artist had it.
            _roll_back_setup(hou, setup, created, links)
            raise
    _announce_created(hou, created)
    return tuple(created)


_SETUP_LINK_PARMS = (
    "direct_rop_path",
    "material_target_path",
    "material_path",
    "camera_path",
    "light_paths",
    "environment_path",
    "source_obj_paths",
    "source_sop_paths",
)


def _snapshot_setup_links(setup: Any) -> dict[str, Any]:
    from . import direct_hdas

    links: dict[str, Any] = {
        name: _parm_string(setup, name)
        for name in _SETUP_LINK_PARMS
        if setup.parm(name) is not None
    }
    # Linking a camera copies its lens into the Setup's camera tab.
    for name in direct_hdas.SETUP_CAMERA_PARM_MAP:
        parm = setup.parm(name)
        if parm is not None:
            links[name] = parm.eval()
    return links


def _check_setup_names_free(hou: Any, setup: Any) -> None:
    """Refuse before anything changes if a node Cycles would create is taken."""
    from . import shader_nodes

    name = setup.name()
    needed = []
    if _linked_node(hou, setup, "direct_rop_path") is None:
        needed.append(("/out", DIRECT_OUTPUT_TYPE, f"{name}_rop"))
    target = _linked_node(hou, setup, "material_target_path")
    if target is None:
        needed.append(("/mat", DIRECT_TARGET_TYPE, f"{name}_target"))
    if (
        target is None or _direct_type_name(target) == DIRECT_TARGET_TYPE
    ) and _linked_node(hou, setup, "material_path") is None:
        needed.append(
            ("/mat", shader_nodes.MATERIAL_BUILDER_TYPE_NAME, f"{name}_material")
        )
    for parent_path, type_name, node_name in needed:
        parent = hou.node(parent_path)
        existing = parent.node(node_name) if parent is not None else None
        if existing is not None and existing.type().name() != type_name:
            raise _name_taken(existing)


def _roll_back_setup(
    hou: Any, setup: Any, created: list[str], links: Mapping[str, Any]
) -> None:
    for path in reversed(created):
        node = hou.node(path)
        if node is not None:
            try:
                node.destroy()
            except Exception:
                pass
    for name, value in links.items():
        parm = setup.parm(name)
        if parm is not None:
            try:
                parm.set(value)
            except Exception:
                pass
    created.clear()


def _complete_direct_setup(hou: Any, setup: Any, created: list[str]) -> None:
    from . import direct_hdas, shader_nodes

    # Nothing is created for a scene that has nothing to render, or when a
    # name Cycles needs is already taken.
    geometry = _unlinked_setup_geometry(hou, setup)
    if geometry is None:
        raise direct_hdas.DirectSetupIncomplete(direct_hdas.NO_GEOMETRY_MESSAGE)
    _check_setup_names_free(hou, setup)
    if geometry:
        _link_setup_geometry(setup, geometry)
    name = setup.name()

    rop = _linked_node(hou, setup, "direct_rop_path")
    if rop is None:
        rop = _create_missing_node(
            hou, "/out", DIRECT_OUTPUT_TYPE, f"{name}_rop", created
        )
        _set_direct_parm(setup, "direct_rop_path", rop.path())
    new_rop = rop.path() in created

    target = _linked_node(hou, setup, "material_target_path")
    if target is None:
        target = _create_missing_node(
            hou, "/mat", DIRECT_TARGET_TYPE, f"{name}_target", created
        )
        _set_direct_parm(setup, "material_target_path", target.path())
    new_target = target.path() in created
    # A pre-TASK-239 Setup keeps its material in the Target link; leave it be.
    target_is_real = _direct_type_name(target) == DIRECT_TARGET_TYPE
    if target_is_real and _linked_node(hou, setup, "material_path") is None:
        material = _create_missing_node(
            hou, "/mat", shader_nodes.MATERIAL_BUILDER_TYPE_NAME, f"{name}_material", created
        )
        _set_direct_parm(setup, "material_path", material.path())
    if new_rop or new_target:
        _link_direct_product_graph(hou, setup)

    if _linked_node(hou, setup, "camera_path") is None:
        camera = _first_direct_object(hou, "cam")
        if camera is None:
            camera = hou.node("/obj").createNode("cam", "cycles_camera")
            created.append(camera.path())
            _set_direct_tuple(camera, "t", (0.0, 0.0, 5.0))
        _set_direct_parm(setup, "camera_path", camera.path())
        direct_hdas.sync_setup_camera_from_bound(setup, hou_module=hou)

    if not _parm_string(setup, "light_paths"):
        lights, environment = _direct_light_roles(hou)
        if not lights:
            # The scene is unlit, so give it the same starter rig as a new product.
            lights = [_create_default_key_light(hou, created)]
            if environment is None and not _parm_string(setup, "environment_path"):
                environment = _create_default_environment(hou, created)
        _set_direct_parm(setup, "light_paths", " ".join(node.path() for node in lights))
        if environment is not None and not _parm_string(setup, "environment_path"):
            _set_direct_parm(setup, "environment_path", environment.path())

    if new_rop or new_target:
        direct_hdas._ensure_setup_device(setup, hou_module=hou)
    if new_target:
        # Edits made before the first render stayed on the Setup; carry them over.
        direct_hdas.copy_setup_render_settings_to_target(setup, target)
    if new_rop and target_is_real:
        direct_hdas.apply_target_settings_to_rop(target, rop)
    # Last, once nothing else can fail: the rollback cannot remove these from
    # the artist's own objects.
    if geometry:
        _install_direct_object_controls(hou, geometry)


_DIRECT_PRODUCT_SETUP = "/obj/cycles_direct_render_setup"


def _direct_product_names() -> tuple[tuple[str, str, str], ...]:
    from . import shader_nodes

    return (
        ("/obj", DIRECT_SETUP_TYPE, "cycles_direct_render_setup"),
        ("/mat", DIRECT_TARGET_TYPE, "cycles_direct_render_target"),
        ("/mat", shader_nodes.MATERIAL_BUILDER_TYPE_NAME, "cycles_material"),
        ("/out", DIRECT_OUTPUT_TYPE, "cycles_direct_render"),
    )


def _run_product_creation_transaction(hou: Any, create: Any) -> Any:
    """Run product construction as one verified Houdini undo transaction."""
    undos = getattr(hou, "undos", None)
    group = getattr(undos, "group", None)
    undo_labels = getattr(undos, "undoLabels", None)
    perform_undo = getattr(undos, "performUndo", None)
    if not all(callable(item) for item in (group, undo_labels, perform_undo)):
        raise RuntimeError("Houdini undo is unavailable; direct product creation was not started")

    label = f"Create Cycles Direct Product [{uuid.uuid4().hex}]"
    labels_before = tuple(undo_labels())
    try:
        with group(label):
            return create()
    except BaseException as exc:
        labels_after = tuple(undo_labels())
        if labels_after == labels_before or not labels_after or labels_after[0] != label:
            raise RuntimeError(
                "Direct Cycles product construction failed and its undo entry could not be verified"
            ) from exc
        try:
            perform_undo()
        except BaseException as undo_error:
            raise RuntimeError(
                f"Direct Cycles product construction failed ({exc}); scene rollback failed ({undo_error})"
            ) from exc
        raise


@artist_action
def create_direct_product(*, hou_module: Any | None = None) -> Any:
    """Create a linked, renderer-ready OBJ/MAT/OUT product without `/stage`.

    Choosing it again when the scene already has this Render Setup selects that
    Setup rather than rewriting the links the artist has made on it.
    """
    hou = _hou(hou_module)
    from . import (
        direct_hdas,
        direct_ipr,
        direct_product_graph,
    )

    existing = hou.node(_DIRECT_PRODUCT_SETUP)
    if existing is not None and _direct_type_name(existing) == DIRECT_SETUP_TYPE:
        status = getattr(getattr(hou, "ui", None), "setStatusMessage", None)
        if callable(status):
            status(f"This scene already has {existing.path()}; it is selected.")
        return _focus(hou, existing)
    # Refuse before creating anything, so a name clash never leaves half a product.
    for parent_path, type_name, node_name in _direct_product_names():
        parent = hou.node(parent_path)
        clash = parent.node(node_name) if parent is not None else None
        if clash is not None and _direct_type_name(clash) != type_name:
            raise _name_taken(clash)

    def construct() -> Any:
        selected = tuple(getattr(hou, "selectedNodes", lambda: ())())
        geometry = _renderable_direct_objects(hou, selected)
        setup, target, material, output = (
            _create_or_require_direct_node(hou, parent_path, type_name, node_name)
            for parent_path, type_name, node_name in _direct_product_names()
        )
        direct_product_graph.ensure_direct_product_graph(
            hou,
            direct_product_graph.DirectProductPaths(
                object_setup=setup.path(),
                render_target=target.path(),
                render_output=output.path(),
            ),
        )

        camera = _first_direct_object(hou, "cam")
        if camera is None:
            camera = hou.node("/obj").createNode("cam", "cycles_camera")
            _set_direct_tuple(camera, "t", (0.0, 0.0, 5.0))

        lights, environment = _direct_light_roles(hou)
        if not lights:
            lights = [_create_default_key_light(hou)]
        if environment is None:
            environment = _create_default_environment(hou)

        for name, value in (
            ("direct_rop_path", output.path()),
            *_direct_source_links(geometry),
            ("camera_path", camera.path()),
            ("light_paths", " ".join(node.path() for node in lights)),
            ("environment_path", environment.path()),
            ("material_target_path", target.path()),
            ("material_path", material.path()),
        ):
            _set_direct_parm(setup, name, value)
        direct_hdas.copy_target_render_settings_to_setup(target, setup)
        direct_hdas.sync_setup_camera_from_bound(setup, hou_module=hou)

        binding = direct_ipr.resolve_direct_ipr_rop(hou, output.path())
        selected_device = None
        for backend in direct_product_graph.GPU_BACKEND_PREFERENCE:
            try:
                devices = direct_ipr.list_available_devices(binding, backend)
            except direct_ipr.DirectIprError:
                continue
            if devices:
                selected_device = direct_ipr.select_device(hou, binding, devices[0])
                break
        if selected_device is None:
            setup.setUserData(
                "cycles_direct_setup_warning",
                "No compatible GPU is currently reported; choose a renderer-discovered device before rendering.",
            )
        else:
            direct_hdas.apply_target_settings_to_rop(target, output)
            if geometry:
                direct_hdas.apply_setup_to_rop(setup, hou_module=hou)
            else:
                setup.setUserData(
                    "cycles_direct_setup_warning",
                    "Add or select a renderable Geometry Object, then connect it in Render Setup > Connections.",
                )
        _install_direct_object_controls(hou, geometry)
        return _focus(hou, setup)

    return _run_product_creation_transaction(hou, construct)


def _direct_setups(hou: Any) -> tuple[Any, ...]:
    obj = hou.node("/obj")
    return tuple(
        child
        for child in (obj.children() if obj is not None else ())
        if _direct_type_name(child) == DIRECT_SETUP_TYPE
    )


@artist_action
def create_direct_light(*, hou_module: Any | None = None) -> Any:
    """Create the renderer-native OBJ light facade used by direct render/IPR.

    A Setup that already lists its lights gets the new light added, so it shows
    up in the viewport at once; a Setup with no list picks up every light when
    its viewport starts.
    """
    hou = _hou(hou_module)
    from . import direct_light

    light = direct_light.create_direct_light(hou_module=hou)
    if direct_light.resolve_reference(light).role == "light":
        for setup in _direct_setups(hou):
            listed = _parm_string(setup, "light_paths").split()
            if listed and light.path() not in listed:
                _set_direct_parm(setup, "light_paths", " ".join((*listed, light.path())))
    return _focus(hou, light)


def _selected_legacy_setup(hou: Any, source_setup_path: str | None) -> Any:
    from . import direct_product_graph

    if source_setup_path:
        source = hou.node(source_setup_path)
    else:
        selected = tuple(getattr(hou, "selectedNodes", lambda: ())())
        source = selected[0] if len(selected) == 1 else None
    if source is None or source.type().name() != direct_product_graph.LEGACY_SETUP_TYPE:
        raise ArtistRefusal(
            "Select exactly one legacy Cycles Render Setup "
            f"({direct_product_graph.LEGACY_SETUP_TYPE}) before migration"
        )
    return source


def _parm_string(node: Any, name: str) -> str:
    parm = node.parm(name)
    if parm is None:
        return ""
    reader = getattr(parm, "evalAsString", None)
    value = reader() if callable(reader) else parm.eval()
    return str(value).strip()


def _legacy_device_selection(hou: Any, source: Any) -> Any:
    from . import direct_product_graph

    target_path = source.userData("cycles_product_render_target")
    target = hou.node(target_path) if target_path else None
    if target is None:
        raise ArtistRefusal(
            "Legacy setup has no resolvable Render Target; migration will not infer a device"
        )
    try:
        return direct_product_graph.DirectDeviceSelection(
            _parm_string(target, "cycles_device"),
            _parm_string(target, "cycles_device_id"),
        )
    except ValueError as error:
        raise ArtistRefusal(
            "Legacy device is unsupported or ambiguous; choose and save an explicit CUDA "
            "or OptiX device with an ID before migration"
        ) from error


def _confirm_direct_migration(hou: Any, preview: Any) -> None:
    ui = getattr(hou, "ui", None)
    display = getattr(ui, "displayMessage", None)
    if not callable(display):
        raise RuntimeError("Migrate to Direct Cycles requires interactive confirmation")
    choice = display(
        "Create a separate Direct Cycles OBJ/MAT/OUT graph? Existing legacy "
        "Cycles and /stage nodes will remain unchanged.",
        buttons=("Cancel", "Migrate to Direct Cycles"),
        default_choice=0,
        close_choice=0,
    )
    if choice != 1:
        raise ArtistCancelled("Migrate to Direct Cycles was cancelled")


@artist_action
def migrate_to_direct_cycles(
    *, hou_module: Any | None = None, source_setup_path: str | None = None
) -> Any:
    """Preview then explicitly create a separate direct graph from one legacy setup."""
    hou = _hou(hou_module)
    from . import direct_product_graph

    source = _selected_legacy_setup(hou, source_setup_path)
    source_name = source.name()
    paths = direct_product_graph.DirectProductPaths(
        f"/obj/{source_name}_direct",
        f"/mat/{source_name}_direct_target",
        f"/out/{source_name}_direct_rop",
    )
    request = direct_product_graph.DirectMigrationRequest(
        source_setup=source.path(),
        source_type=source.type().name(),
        target_paths=paths,
        user_confirmed=True,
        undo_group=direct_product_graph.MIGRATION_ACTION,
        device=_legacy_device_selection(hou, source),
    )
    preview = direct_product_graph.preview_direct_migration(hou, request)
    _confirm_direct_migration(hou, preview)
    result = direct_product_graph.apply_direct_migration(hou, preview)
    return _focus(hou, hou.node(result.paths.object_setup))


def open_direct_ipr_panel(*, hou_module: Any | None = None) -> Any:
    """Compatibility alias for the primary direct IPR workspace action."""
    return open_cycles_workspace(hou_module=hou_module, start_ipr=True)


def _direct_setup_for_rop(hou: Any, rop_path: str) -> Any:
    """Return the one graph-visible setup that owns the selected direct ROP."""
    obj = hou.node("/obj")
    matches = tuple(
        child
        for child in (obj.children() if obj is not None else ())
        if _direct_type_name(child) == DIRECT_SETUP_TYPE
        and _parm_string(child, "direct_rop_path") == str(rop_path)
    )
    if len(matches) != 1:
        raise ArtistRefusal(
            f"{len(matches) or 'No'} Cycles Render Setup"
            f"{'s use' if len(matches) > 1 else ' uses'} {rop_path}. "
            "Select the Cycles Render Setup to view instead, then try again."
        )
    return matches[0]


def _workspace_setup(hou: Any) -> Any | None:
    """Return the Render Setup Open IPR should view, or None when there is none.

    A selected Setup wins, then the Setup that owns a selected Cycles ROP, then
    the scene's only Setup. With several and no selection the artist chooses.
    """
    selected = tuple(getattr(hou, "selectedNodes", lambda: ())())
    chosen = [node for node in selected if _direct_type_name(node) == DIRECT_SETUP_TYPE]
    rops = [node for node in selected if _direct_type_name(node) == DIRECT_OUTPUT_TYPE]
    if not chosen and len(rops) == 1:
        return _direct_setup_for_rop(hou, rops[0].path())
    candidates = chosen or list(_direct_setups(hou))
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        return None
    raise ArtistRefusal(
        f"This scene has {len(candidates)} Cycles Render Setups. Select the one "
        "to view, then choose Open IPR again."
    )


@artist_action
def open_cycles_workspace(
    *,
    hou_module: Any | None = None,
    start_ipr: bool = False,
) -> CyclesWorkspaceResult:
    """Activate the packaged Cycles desktop and optionally ensure IPR is running."""
    hou = _hou(hou_module)
    if hasattr(hou, "isUIAvailable") and not hou.isUIAvailable():
        raise RuntimeError("The Cycles workspace requires Houdini's graphical interface")

    output, error = hou.hscript("desk set Cycles")
    if str(error).strip():
        raise RuntimeError(f"Could not activate the packaged Cycles workspace: {error.strip()}")

    if not start_ipr:
        return CyclesWorkspaceResult(workspace="Cycles", ipr_action=None)

    from . import direct_hdas, direct_ipr

    setup = _workspace_setup(hou)
    if setup is None:
        selected = tuple(getattr(hou, "selectedNodes", lambda: ())())
        if not _renderable_direct_objects(hou, selected):
            # Nothing to render: guide the artist and leave the scene untouched.
            _show_artist_message(hou, _NO_GEOMETRY_MESSAGE)
            return CyclesWorkspaceResult(workspace="Cycles", ipr_action="needs_geometry")
        setup = create_direct_product(hou_module=hou)

    # A Setup placed from the Tab menu has no ROP yet; starting creates one.
    rop = _linked_node(hou, setup, "direct_rop_path")
    state = direct_ipr.read_ipr_state(direct_ipr.resolve_direct_ipr_rop(hou, rop.path())) if rop else None
    active_states = {"running", "rendering", "starting", "paused"}
    if state is not None and str(state.state).strip().lower() in active_states:
        action = "already_active"
    elif not _link_empty_setup_geometry(hou, setup):
        # Guide the artist instead of surfacing the renderer's link error.
        _show_artist_message(hou, _NO_GEOMETRY_MESSAGE)
        action = "needs_geometry"
    else:
        direct_hdas.run_setup_ipr_action(setup, "start", hou_module=hou)
        action = "start"
    _focus(hou, setup)
    return CyclesWorkspaceResult(workspace="Cycles", ipr_action=action)


@artist_action
def toggle_direct_ipr(*, hou_module: Any | None = None) -> Any:
    """Toggle direct Cycles IPR for the current direct product."""
    from . import direct_ipr

    return direct_ipr.toggle_ipr(hou_module=hou_module)


@artist_action
def restart_direct_ipr(*, hou_module: Any | None = None) -> Any:
    """Restart direct Cycles IPR for the current direct product."""
    from . import direct_ipr

    return direct_ipr.restart_ipr(hou_module=hou_module)


@artist_action
def render_current_frame(*, hou_module: Any | None = None) -> Any:
    """Render the current frame through the direct Cycles product."""
    from . import direct_ipr

    return direct_ipr.render_current_frame(hou_module=hou_module)


def create_render_target(*, hou_module: Any | None = None) -> Any:
    """Create or focus the typed MAT/VOP Cycles Render Target graph."""
    hou = _hou(hou_module)
    node = render_target_graph.create_render_target_graph(hou_module=hou)
    return _focus(hou, node, fit_all=True)


def create_render_output(*, hou_module: Any | None = None) -> Any:
    """Create or focus the dedicated OUT Cycles renderer ROP."""
    hou = _hou(hou_module)
    from . import render_output

    node = render_output.create_render_output(hou_module=hou)
    return _focus(hou, node)


def create_universal_light(*, hou_module: Any | None = None) -> Any:
    """Create the Cycles Universal Light and its standard Solaris light."""
    hou = _hou(hou_module)
    from . import universal_light

    node = universal_light.create_universal_light(hou_module=hou)
    return _focus(hou, node)


def open_ipr_panel(*, hou_module: Any | None = None) -> Any:
    """Open or focus the dedicated product-aware Cycles IPR panel."""
    from . import render_controls_panel

    return render_controls_panel.open_ipr_panel(
        hou_module=_hou(hou_module),
        docked=True,
    )


def structural_studio_path() -> Path:
    """Return the immutable packaged direct structural-studio scene."""
    return houdini_root() / "scenes" / "cycles_structural_studio.hip"


def smoke_fire_gallery_path() -> Path:
    """Return the immutable packaged Smoke, Fire & VDB gallery scene."""
    return houdini_root() / "scenes" / "cycles_smoke_fire_gallery.hip"


def particles_points_gallery_path() -> Path:
    """Return the immutable packaged Particles & Points gallery scene."""
    return houdini_root() / "scenes" / "cycles_particles_points_gallery.hip"


def solaris_structural_studio_path() -> Path:
    """Return the immutable packaged Solaris compatibility studio scene."""
    return (
        houdini_root()
        / "scenes"
        / "cycles_solaris_structural_studio.hip"
    )


def _open_writable_studio(
    source: Path,
    *,
    temporary_prefix: str,
    hou_module: Any | None = None,
) -> Path:
    """Copy a packaged studio into an isolated writable lesson directory."""
    hou = _hou(hou_module)
    if not source.is_file():
        raise RuntimeError(f"Packaged Cycles studio is missing: {source}")

    lesson_root = Path(tempfile.mkdtemp(prefix=temporary_prefix))
    scene_dir = lesson_root / "houdini" / "scenes"
    scene_dir.mkdir(parents=True, exist_ok=True)
    (scene_dir / "render").mkdir(parents=True, exist_ok=True)
    scene = scene_dir / source.name
    shutil.copy2(source, scene)
    try:
        # Houdini 21.0.440 can parse Windows backslashes as escapes in
        # the Python HIP event arguments it constructs during load.
        hou.hipFile.load(scene.as_posix(), suppress_save_prompt=False)
    except hou.LoadWarning as warning:
        if not hou.isUIAvailable():
            raise
        _show_artist_message(hou, f"The scene loaded with warnings:\n\n{warning}")

    from . import guided_scene_startup

    guided_scene_startup.schedule_guided_scene_focus(hou)
    return scene


@artist_action
def open_structural_studio(*, hou_module: Any | None = None) -> Path:
    """Open a writable copy of the direct OBJ/SOP/MAT/OUT learning studio."""
    return _open_writable_studio(
        structural_studio_path(),
        temporary_prefix="cycles_structural_studio_",
        hou_module=hou_module,
    )


@artist_action
def open_smoke_fire_gallery(*, hou_module: Any | None = None) -> Path:
    """Open a writable copy of the Pyro fire/smoke, cloud and VDB gallery."""
    return _open_writable_studio(
        smoke_fire_gallery_path(),
        temporary_prefix="cycles_smoke_fire_gallery_",
        hou_module=hou_module,
    )


@artist_action
def open_particles_points_gallery(*, hou_module: Any | None = None) -> Path:
    """Open a writable copy of the POP, Vellum grain and point-cloud gallery."""
    return _open_writable_studio(
        particles_points_gallery_path(),
        temporary_prefix="cycles_particles_points_gallery_",
        hou_module=hou_module,
    )


def open_solaris_structural_studio(*, hou_module: Any | None = None) -> Path:
    """Open a writable copy of the legacy Solaris compatibility studio."""
    return _open_writable_studio(
        solaris_structural_studio_path(),
        temporary_prefix="cycles_solaris_structural_studio_",
        hou_module=hou_module,
    )


@artist_action
def install_object_properties(
    *,
    node: Any | None = None,
    hou_module: Any | None = None,
) -> Any:
    """Install direct Cycles controls on a context or selected OBJ node."""
    from . import geometry_settings_bridge

    hou = _hou(hou_module)
    if node is not None:
        result = geometry_settings_bridge.install_cycles_object_controls(
            node,
            hou_module=hou,
        )
        geometry_settings_bridge.validate_cycles_object_controls(node)
        return (result,)
    return geometry_settings_bridge.install_cycles_object_controls_on_selected(
        hou_module=hou
    )


@artist_action
def remove_object_properties(*, node: Any | None = None, hou_module: Any | None = None) -> tuple[str, ...]:
    """Remove managed OBJ controls in one undo step, leaving scene objects intact."""
    from . import geometry_settings_bridge as bridge

    hou = _hou(hou_module)
    nodes = (node,) if node is not None else tuple(
        item for item in hou.selectedNodes() if item.type().category().name() == "Object"
    )
    if not nodes:
        raise ArtistRefusal("Select one or more Object nodes.")
    prepared = tuple((item, bridge.prepare_cycles_object_controls_removal(item)) for item in nodes)
    changed = tuple((item, group) for item, group in prepared if group is not None)
    if changed:
        with hou.undos.group("Remove Cycles OBJ Properties"):
            for item, group in changed:
                item.setParmTemplateGroup(group)
                item.destroyUserData(bridge.CYCLES_OBJECT_CONTROLS_MARKER)
    return tuple(item.path() for item, _group in changed)


def _aov_path(name: str) -> str:
    suffix = "color" if name == "beauty" else name
    return f"/Render/Products/Vars/{suffix}"


def _set_required(node: Any, name: str, value: Any, role: str) -> None:
    parm = node.parm(name) if node is not None else None
    if parm is None:
        raise RuntimeError(f"Cycles {role} node is missing required parameter: {name}")
    parm.set(value)


def apply_render_preset_to_target(target: Any, preset_name: str) -> dict[str, Any]:
    """Apply one fixed product preset to the connected authoritative nodes."""
    key = str(preset_name).strip().lower()
    preset = PRODUCT_PRESETS.get(key)
    if preset is None:
        raise ValueError(f"Unknown Cycles product preset: {preset_name}")

    nodes = render_target_graph.connected_settings_nodes(target)
    for name, value in preset.kernel.items():
        _set_required(
            nodes["kernel"],
            _KERNEL_PARM_NAMES[name],
            value,
            "Kernel",
        )

    enabled_aovs = ", ".join(preset.aovs)
    aov_paths = " ".join(_aov_path(name) for name in preset.aovs)
    _set_required(nodes["aovs"], "enabled_aovs", enabled_aovs, "AOV Group")
    _set_required(nodes["aovs"], "aov_prim_paths", aov_paths, "AOV Group")
    _set_required(nodes["aovs"], "ipr_display_aov", preset.display_aov, "AOV Group")
    return {
        "name": key,
        "label": preset.label,
        **dict(preset.kernel),
        "enabled_aovs": enabled_aovs,
        "aov_prim_paths": aov_paths,
        "ipr_display_aov": preset.display_aov,
    }


def _selected_render_setup(hou: Any) -> Any:
    from . import product_graph

    selected = tuple(
        node
        for node in getattr(hou, "selectedNodes", lambda: ())()
        if node.type().name() == product_graph.SETUP_TYPE
    )
    if len(selected) > 1:
        raise ValueError("Select exactly one Cycles Render Setup.")
    if selected:
        return selected[0]
    setup = hou.node("/obj/cycles_render_setup")
    if setup is None or setup.type().name() != product_graph.SETUP_TYPE:
        raise ValueError("Create or select a Cycles Render Setup first.")
    return setup


def apply_product_preset(
    preset_name: str,
    *,
    hou_module: Any | None = None,
) -> dict[str, Any]:
    """Apply and compile one preset through the connected structural product."""
    hou = _hou(hou_module)
    from . import object_render_setup, product_graph

    setup = _selected_render_setup(hou)
    status = product_graph.inspect_product_graph(hou, setup.path())
    target = hou.node(status.paths.render_target)
    if target is None:
        raise RuntimeError(
            f"Linked Cycles Render Target is missing: {status.paths.render_target}"
        )
    values = apply_render_preset_to_target(target, preset_name)
    product_graph.compile_product_graph(hou, setup.path())
    object_render_setup.refresh_status(setup, hou_module=hou)
    _focus(hou, target, fit_all=True)
    return values


def _scene_viewer(hou: Any) -> Any:
    from . import artist_tools

    panes = artist_tools.existing_scene_viewer_panes(hou)
    if panes:
        return panes[0]
    desktop = hou.ui.curDesktop() if hasattr(hou.ui, "curDesktop") else None
    creator = getattr(desktop, "createFloatingPaneTab", None)
    if creator is None:
        raise ArtistRefusal("Open a Houdini Scene Viewer before using Cycles viewer tools.")
    try:
        return creator(hou.paneTabType.SceneViewer, immediate=True)
    except TypeError:
        return creator(hou.paneTabType.SceneViewer)


def _activate_viewer_state(hou: Any, state_name: str, network_path: str) -> Any:
    pane = _scene_viewer(hou)
    network = hou.node(network_path)
    if network is None:
        raise RuntimeError(f"Houdini network is unavailable: {network_path}")
    set_pwd = getattr(pane, "setPwd", None)
    if callable(set_pwd):
        set_pwd(network)
    setter = getattr(pane, "setCurrentState", None)
    if setter is None:
        raise ArtistRefusal("This Scene Viewer cannot activate Cycles viewer tools.")
    setter(state_name)
    return pane


@artist_action
def activate_focus_picker(*, hou_module: Any | None = None) -> Any:
    """Activate the packaged Cycles Solaris focus-picker viewer state."""
    return _activate_viewer_state(_hou(hou_module), "cyclesFocusPicker", "/stage")


@artist_action
def activate_direct_focus_picker(
    *,
    node: Any | None = None,
    hou_module: Any | None = None,
) -> Any:
    """Activate the direct OBJ-camera focus picker after resolving one product."""
    hou = _hou(hou_module)
    from . import direct_camera

    setup = direct_camera.resolve_setup(hou_module=hou, node=node)
    if _linked_node(hou, setup, "camera_path") is None:
        # A Setup placed from the Tab menu has no camera yet; give it one first.
        complete_direct_setup(setup, hou_module=hou)
    direct_camera.resolve_camera(setup, hou_module=hou)
    setup.setSelected(True, clear_all_selected=True)
    setup.setCurrent(True)
    return _activate_viewer_state(hou, "cyclesDirectFocusPicker", "/obj")


@artist_action
def activate_direct_light_placer(*, node: Any | None = None, hou_module: Any | None = None) -> Any:
    """Enter direct surface placement for one explicitly selected Cycles Light."""
    hou = _hou(hou_module)
    from . import direct_light

    selected = (node,) if node is not None else tuple(hou.selectedNodes())
    lights = tuple(n for n in selected if n.type().name() == direct_light.HDA_TYPE_NAME)
    if len(lights) != 1:
        raise ArtistRefusal("Select exactly one Cycles Light before placement")
    light = lights[0]
    if direct_light.resolve_reference(light).mode == "dome":
        raise ArtistRefusal("Dome lighting has no position; use its rotation controls")
    light.setSelected(True, clear_all_selected=True)
    light.setCurrent(True)
    return light, _activate_viewer_state(hou, "cyclesDirectLightPlacer", "/obj")


@artist_action
def activate_light_placer(
    *,
    node: Any | None = None,
    hou_module: Any | None = None,
) -> Any:
    """Place a context/selected Universal Light, creating one only when absent."""
    hou = _hou(hou_module)
    from . import universal_light

    if node is not None:
        if node.type().name() != universal_light.HDA_TYPE_NAME:
            raise ValueError("Cycles Light Placer requires a Cycles Universal Light.")
        light = node
    else:
        selected = tuple(
            selected_node
            for selected_node in getattr(hou, "selectedNodes", lambda: ())()
            if selected_node.type().name() == universal_light.HDA_TYPE_NAME
        )
        if len(selected) > 1:
            raise ValueError("Select at most one Cycles Universal Light before placement.")
        light = (
            selected[0]
            if selected
            else universal_light.create_universal_light(hou_module=hou)
        )
    light.setSelected(True, clear_all_selected=True)
    light.setCurrent(True)
    pane = _activate_viewer_state(hou, "cyclesLightPlacer", "/obj")
    return light, pane
