"""Restore the packaged guided lesson's intended Network Editor context."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from time import monotonic
from typing import Any, Callable


@dataclass(frozen=True)
class GuidedSceneBinding:
    network_path: str
    setup_path: str
    camera_path: str


GUIDED_SCENES = {
    PurePosixPath(
        "houdini/scenes/cycles_solaris_material_lighting_studio.hip"
    ): GuidedSceneBinding(
        "/stage",
        "/stage/cycles_render_setup",
        "/World/Cameras/StudioCamera",
    ),
    PurePosixPath("houdini/scenes/cycles_structural_studio.hip"): GuidedSceneBinding(
        "/obj",
        "/obj/cycles_direct_render_setup",
        "/obj/cycles_studio_camera",
    ),
    PurePosixPath("houdini/scenes/cycles_smoke_fire_gallery.hip"): GuidedSceneBinding(
        "/obj",
        "/obj/cycles_direct_render_setup",
        "/obj/cycles_studio_camera",
    ),
    PurePosixPath("houdini/scenes/cycles_particles_points_gallery.hip"): GuidedSceneBinding(
        "/obj",
        "/obj/cycles_direct_render_setup",
        "/obj/cycles_studio_camera",
    ),
    PurePosixPath(
        "houdini/scenes/cycles_solaris_structural_studio.hip"
    ): GuidedSceneBinding(
        "/stage",
        "/stage/cycles_render_setup",
        "/World/Cameras/StudioCamera",
    ),
}
_HIP_CALLBACK_ATTR = "_cycles_guided_scene_startup_callback"
_UI_CALLBACK_ATTR = "_cycles_guided_scene_focus_callback"


def _removal_errors(hou: Any) -> tuple[type[BaseException], ...]:
    errors: tuple[type[BaseException], ...] = (
        AttributeError,
        TypeError,
        RuntimeError,
        ValueError,
    )
    operation_failed = getattr(hou, "OperationFailed", None)
    if isinstance(operation_failed, type) and issubclass(operation_failed, BaseException):
        errors += (operation_failed,)
    return errors


def binding_for_scene(path: str) -> GuidedSceneBinding | None:
    """Return the authored network, setup, and camera for a packaged lesson."""
    normalized = PurePosixPath(str(path).replace("\\", "/"))
    value = normalized.as_posix().lower()
    for suffix, binding in GUIDED_SCENES.items():
        if value.endswith(suffix.as_posix().lower()):
            return binding
    return None


def focus_paths_for_scene(path: str) -> tuple[str, str] | None:
    """Return the Network Editor context and node for a packaged lesson."""
    binding = binding_for_scene(path)
    if binding is None:
        return None
    return binding.network_path, binding.setup_path


def _is_packaged_guided_scene(path: str) -> bool:
    return binding_for_scene(path) is not None


def bind_guided_scene_viewer(hou: Any) -> bool:
    """Bind the first available Scene Viewer to the lesson's authored camera."""
    binding = binding_for_scene(hou.hipFile.path())
    if binding is None:
        return False
    scene_viewer_type = getattr(hou, "SceneViewer", None)
    if scene_viewer_type is None:
        return False
    for pane in hou.ui.paneTabs():
        if not isinstance(pane, scene_viewer_type):
            continue
        try:
            viewport = pane.curViewport()
            viewport.setCamera(binding.camera_path)
            return str(viewport.cameraPath()) == binding.camera_path
        except (AttributeError, TypeError, RuntimeError):
            continue
    return False


def schedule_guided_scene_focus(
    hou: Any,
    *,
    focus: Callable[..., bool] | None = None,
    bind_viewer: Callable[[Any], bool] | None = None,
    clock: Callable[[], float] = monotonic,
    max_wait_seconds: float = 120.0,
    retry_interval_seconds: float = 0.25,
) -> bool:
    """Focus the packaged lesson after Houdini's desktop finishes restoring."""

    if not hasattr(hou, "ui"):
        return False
    if not _is_packaged_guided_scene(hou.hipFile.path()):
        return False

    if focus is None:
        from cycles_houdini.artist_tools import focus_network_editor

        focus = focus_network_editor
    if bind_viewer is None:
        bind_viewer = bind_guided_scene_viewer

    session = getattr(hou, "session", None)
    previous = getattr(session, _UI_CALLBACK_ATTR, None) if session is not None else None
    if previous is not None:
        try:
            hou.ui.removeEventLoopCallback(previous)
        except _removal_errors(hou):
            pass

    started_at = clock()
    deadline = started_at + max(0.0, float(max_wait_seconds))
    retry_interval = max(0.0, float(retry_interval_seconds))
    next_attempt_at = started_at
    focused = False
    camera_bound = False

    def remove_focus_callback() -> None:
        try:
            hou.ui.removeEventLoopCallback(focus_when_ready)
        except _removal_errors(hou):
            pass
        if session is not None and getattr(session, _UI_CALLBACK_ATTR, None) is focus_when_ready:
            delattr(session, _UI_CALLBACK_ATTR)

    def focus_when_ready() -> None:
        nonlocal camera_bound, focused, next_attempt_at
        now = clock()
        if not _is_packaged_guided_scene(hou.hipFile.path()) or now >= deadline:
            remove_focus_callback()
            return
        if now < next_attempt_at:
            return
        next_attempt_at = now + retry_interval
        focus_paths = focus_paths_for_scene(hou.hipFile.path())
        if focus_paths is None:
            return
        if not camera_bound:
            camera_bound = bool(bind_viewer(hou))
        if not focused:
            network = hou.node(focus_paths[0])
            setup = hou.node(focus_paths[1])
            focused = bool(
                network is not None
                and setup is not None
                and focus(hou, network, setup, fit_all=True)
            )
        if focused and camera_bound:
            remove_focus_callback()

    hou.ui.addEventLoopCallback(focus_when_ready)
    if session is not None:
        setattr(session, _UI_CALLBACK_ATTR, focus_when_ready)
    return True


def install_guided_scene_startup(
    hou: Any,
    *,
    focus: Callable[..., bool] | None = None,
    bind_viewer: Callable[[Any], bool] | None = None,
    clock: Callable[[], float] = monotonic,
    max_wait_seconds: float = 120.0,
    retry_interval_seconds: float = 0.25,
) -> bool:
    """Install an event-driven guided-scene watcher and focus the current lesson."""

    if not hasattr(hou, "ui"):
        return False
    hip_file = getattr(hou, "hipFile", None)
    event_types = getattr(hou, "hipFileEventType", None)
    after_load = getattr(event_types, "AfterLoad", None)
    add_event_callback = getattr(hip_file, "addEventCallback", None)
    remove_event_callback = getattr(hip_file, "removeEventCallback", None)
    session = getattr(hou, "session", None)

    registered = False
    if after_load is not None and callable(add_event_callback):
        previous = getattr(session, _HIP_CALLBACK_ATTR, None) if session is not None else None
        if previous is not None and callable(remove_event_callback):
            try:
                remove_event_callback(previous)
            except _removal_errors(hou):
                pass

        def focus_after_load(event_type: Any) -> None:
            if event_type != after_load or not _is_packaged_guided_scene(hip_file.path()):
                return
            schedule_guided_scene_focus(
                hou,
                focus=focus,
                bind_viewer=bind_viewer,
                clock=clock,
                max_wait_seconds=max_wait_seconds,
                retry_interval_seconds=retry_interval_seconds,
            )

        add_event_callback(focus_after_load)
        if session is not None:
            setattr(session, _HIP_CALLBACK_ATTR, focus_after_load)
        registered = True

    scheduled = False
    if _is_packaged_guided_scene(hip_file.path()):
        scheduled = schedule_guided_scene_focus(
            hou,
            focus=focus,
            bind_viewer=bind_viewer,
            clock=clock,
            max_wait_seconds=max_wait_seconds,
            retry_interval_seconds=retry_interval_seconds,
        )
    return bool(registered or scheduled)
