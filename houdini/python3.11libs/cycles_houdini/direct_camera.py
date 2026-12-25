"""Direct OBJ-camera selection and focus tools for the Cycles product shell."""

from __future__ import annotations

import math
from typing import Any

from cycles_houdini.artist_messages import ArtistRefusal


def _type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _parm_string(node: Any, name: str) -> str:
    parm = node.parm(name)
    return parm.evalAsString().strip() if parm is not None else ""


def _direct_setup_type() -> str:
    from . import direct_hdas

    return direct_hdas.SETUP_HDA_TYPE


def resolve_setup(
    *,
    hou_module: Any,
    node: Any | None = None,
) -> Any:
    """Resolve one intended Direct Render Setup without guessing between products."""
    setup_type = _direct_setup_type()
    if node is not None and _type_name(node) == setup_type:
        return node

    selected = tuple(getattr(hou_module, "selectedNodes", lambda: ())())
    selected_setups = tuple(item for item in selected if _type_name(item) == setup_type)
    if len(selected_setups) == 1:
        return selected_setups[0]
    if len(selected_setups) > 1:
        raise ArtistRefusal("Select one Cycles Direct Render Setup before choosing a camera")

    camera_path = ""
    if node is not None and _type_name(node).split("::", 1)[0] == "cam":
        camera_path = str(node.path())
    elif len(selected) == 1 and _type_name(selected[0]).split("::", 1)[0] == "cam":
        camera_path = str(selected[0].path())

    obj = hou_module.node("/obj")
    setups = tuple(
        child
        for child in (obj.children() if obj is not None else ())
        if _type_name(child) == setup_type
    )
    if camera_path:
        matches = tuple(
            setup for setup in setups if _parm_string(setup, "camera_path") == camera_path
        )
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ArtistRefusal(
                f"Camera {camera_path} is linked by multiple Cycles Direct Render Setups"
            )
        raise ArtistRefusal(f"Camera {camera_path} is not linked to a Cycles Direct Render Setup")
    if len(setups) == 1:
        return setups[0]
    if not setups:
        raise ArtistRefusal("Create a Cycles Direct Product before choosing a camera")
    raise ArtistRefusal("Select one Cycles Direct Render Setup before choosing a camera")


def resolve_camera(setup: Any, *, hou_module: Any) -> Any:
    """Return the setup's one standard OBJ camera, failing before any mutation."""
    camera_path = _parm_string(setup, "camera_path")
    camera = hou_module.node(camera_path) if camera_path else None
    if camera is None:
        from . import direct_hdas

        raise direct_hdas.missing_setup_link("camera")
    if _type_name(camera).split("::", 1)[0] != "cam":
        raise ArtistRefusal(f"Direct Cycles requires a standard OBJ camera: {camera_path}")
    return camera


def create_or_select_camera(setup: Any, *, hou_module: Any | None = None) -> Any:
    """Select the valid bound camera, or create and bind one when the link is empty/stale."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    if _type_name(setup) != _direct_setup_type():
        raise ArtistRefusal("Create Camera requires a Cycles Direct Render Setup")
    camera_path = _parm_string(setup, "camera_path")
    if camera_path:
        camera = hou.node(camera_path)
        if camera is not None:
            if _type_name(camera).split("::", 1)[0] != "cam":
                raise ArtistRefusal(f"Direct Cycles requires a standard OBJ camera: {camera_path}")
            from . import direct_hdas

            direct_hdas.sync_setup_camera_from_bound(setup, hou_module=hou)
            camera.setSelected(True, clear_all_selected=True)
            camera.setCurrent(True)
            return camera

    obj = hou.node("/obj")
    if obj is None:
        raise RuntimeError("Houdini /obj network is unavailable")
    camera = obj.createNode("cam", "cycles_camera")
    translate = camera.parmTuple("t")
    if translate is not None:
        translate.set((0.0, 0.0, 5.0))
    camera_parm = setup.parm("camera_path")
    if camera_parm is None:
        camera.destroy()
        raise RuntimeError("Cycles Direct Render Setup has no writable Camera control")
    camera_parm.set(camera.path())
    from . import direct_hdas

    direct_hdas.sync_setup_camera_from_bound(setup, hou_module=hou)
    camera.setSelected(True, clear_all_selected=True)
    camera.setCurrent(True)
    return camera


def select_bound_camera(setup: Any, *, hou_module: Any | None = None) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    camera = resolve_camera(setup, hou_module=hou)
    from . import direct_hdas

    direct_hdas.sync_setup_camera_from_bound(setup, hou_module=hou)
    camera.setSelected(True, clear_all_selected=True)
    camera.setCurrent(True)
    return camera


def focus_camera_on_world_point(
    camera: Any,
    world_point: Any,
    *,
    hou_module: Any,
) -> float:
    """Set a standard OBJ camera's focus distance from one visible world point."""
    values = tuple(float(component) for component in world_point)
    if len(values) != 3 or not all(math.isfinite(component) for component in values):
        raise ArtistRefusal("Focus point must contain three finite world coordinates")
    camera_space = hou_module.Vector4((*values, 1.0)) * camera.worldTransform().inverted()
    distance = -float(camera_space[2])
    if not math.isfinite(distance) or distance <= 0.0:
        raise ArtistRefusal("Focus point is not in front of the camera")
    focus = camera.parm("focus")
    if focus is None:
        raise RuntimeError("The selected OBJ camera has no writable Focus Distance")
    focus.set(distance)
    return distance


def focus_camera_at_viewport_pixel(
    viewport: Any,
    x: int,
    y: int,
    *,
    hou_module: Any | None = None,
) -> tuple[tuple[float, float, float], float]:
    """Focus the selected direct product camera on geometry below one viewport pixel."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    setup = resolve_setup(hou_module=hou)
    camera = resolve_camera(setup, hou_module=hou)
    from . import direct_light

    direction, origin = viewport.mapToWorld(int(x), int(y))
    position, _normal = direct_light.pick_visible_surface(origin, direction, hou_module=hou)
    world_position = tuple(float(component) for component in position)
    distance = focus_camera_on_world_point(camera, world_position, hou_module=hou)

    from . import direct_hdas

    direct_hdas.sync_setup_camera_from_bound(setup, hou_module=hou)
    state = _parm_string(setup, "ipr_state").lower()
    if state in {"running", "rendering"}:
        direct_hdas.apply_setup_ipr_update(setup, "camera", hou_module=hou)
    return world_position, distance
