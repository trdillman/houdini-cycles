"""Conservative Houdini Solaris viewport/IPR reachability helpers.

These helpers inspect Houdini-side stage and viewport API reachability only.
They do not start an IPR render and do not claim Solaris viewport render
success, image correctness, or renderer parity.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


DEFAULT_STAGE_PATH = "/stage"
DEFAULT_RENDERER_NAME = "HdCyclesPlugin"
DEFAULT_RENDERER_DISPLAY_NAME = "Cycles"
CLAIM_BOUNDARY = (
    "Reachability inspection only: no Solaris viewport/IPR render was started "
    "or proven by this helper."
)
DELEGATE_SELECTION_CLAIM_BOUNDARY = (
    "Viewport renderer/delegate selection only: this does not prove a Cycles "
    "viewport/IPR render, rendered pixels, material correctness, or renderer parity."
)
from cycles_houdini.device_selection import normalize_device_spec

SUPPORTED_DEVICES = ("CPU", "CUDA", "OPTIX", "AUTO", "CUDA+CPU", "OPTIX+CPU", "HIP", "HIPRT", "METAL", "ONEAPI")


@dataclass(frozen=True)
class IprSessionRequest:
    renderer_name: str = DEFAULT_RENDERER_NAME
    stage_path: str = DEFAULT_STAGE_PATH
    device: str = ""
    device_id: str = ""
    restart: bool = False


@dataclass(frozen=True)
class IprSessionSnapshot:
    requested_renderer: str
    active_renderer: str | None
    stage_path: str
    device: str = ""
    device_id: str = ""
    restarted: bool = False
    paused: bool = False
    active: bool = False
    viewer_state: str = ""


@dataclass(frozen=True)
class IprSessionResult:
    ok: bool
    snapshot: IprSessionSnapshot
    error: str | None = None
    legacy_result: Any | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "snapshot": self.snapshot.__dict__.copy(),
            "error": self.error,
        }


def _open_legacy_session(request: IprSessionRequest, hou_module: Any) -> Any:
    from cycles_houdini import artist_tools

    return artist_tools.open_cycles_scene_viewer_ipr_legacy(
        hou_module=hou_module,
        renderer_name=request.renderer_name,
        restart_renderer=request.restart,
    )


def start_session(
    request: IprSessionRequest,
    *,
    hou_module: Any | None = None,
    scheduler: Any | None = None,
    proof: Any | None = None,
    device_applier: Any | None = None,
    device_reader: Any | None = None,
    _legacy_opener: Any | None = None,
) -> IprSessionResult:
    """Start/select one Cycles IPR session through the canonical lifecycle seam."""
    device = request.device.strip().upper()
    device_id = request.device_id.strip()

    def inactive_snapshot() -> IprSessionSnapshot:
        return IprSessionSnapshot(request.renderer_name, None, "")

    stage_path = request.stage_path.strip()
    if stage_path != DEFAULT_STAGE_PATH:
        return IprSessionResult(
            False,
            inactive_snapshot(),
            f"The current IPR adapter only supports {DEFAULT_STAGE_PATH}; "
            f"{stage_path or '<blank>'} was not applied",
        )
    if device:
        try:
            device = normalize_device_spec(device)
        except ValueError as exc:
            return IprSessionResult(False, inactive_snapshot(), str(exc))
    if any(character in request.device_id for character in "\r\n\0"):
        return IprSessionResult(
            False, inactive_snapshot(), "GPU affinity must be one identifier"
        )
    if device_id and not device:
        return IprSessionResult(
            False,
            inactive_snapshot(),
            "GPU affinity requires an explicit renderer backend",
        )
    if device == "CPU" and device_id:
        return IprSessionResult(
            False,
            inactive_snapshot(),
            "CPU cannot use GPU affinity; clear device_id",
        )
    if device_id and (":" in device or "+" in device):
        return IprSessionResult(False, inactive_snapshot(),
                                "An indexed or hybrid device mask cannot also use one GPU affinity")
    if device and (device_applier is None or device_reader is None):
        return IprSessionResult(
            False,
            inactive_snapshot(),
            "An explicit device requires application and active-device readback; "
            "no CPU fallback was attempted",
        )

    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    active_device = ""
    active_device_id = ""
    try:
        if device:
            device_applier(device, device_id, hou)
            active_device, active_device_id = device_reader(hou)
            active_device = normalize_device_spec(str(active_device))
            active_device_id = str(active_device_id).strip()
    except Exception as exc:
        return IprSessionResult(False, inactive_snapshot(), str(exc))
    if device and (active_device, active_device_id) != (device, device_id):
        error = (
            f"Device verification failed: requested {device} {device_id!r}, "
            f"active {active_device or '<unknown>'} {active_device_id!r}; "
            "no CPU fallback was accepted"
        )
        return IprSessionResult(
            False,
            IprSessionSnapshot(
                request.renderer_name,
                None,
                DEFAULT_STAGE_PATH,
                device=active_device,
                device_id=active_device_id,
            ),
            error,
        )
    try:
        legacy = (_legacy_opener or _open_legacy_session)(request, hou)
    except Exception as exc:
        return IprSessionResult(False, inactive_snapshot(), str(exc))
    active_renderer = getattr(
        legacy, "current_renderer", getattr(legacy, "selected_renderer", None)
    )
    missing = tuple(getattr(legacy, "missing_controls", ()))
    error = getattr(legacy, "error", None)
    ok = not error and not missing
    if device:
        try:
            active_device, active_device_id = device_reader(hou)
            active_device = normalize_device_spec(str(active_device))
            active_device_id = str(active_device_id).strip()
        except Exception as exc:
            active_device = ""
            active_device_id = ""
            ok = False
            error = f"Active-device readback failed: {exc}"
        else:
            if active_device != device or active_device_id != device_id:
                ok = False
                error = (
                    f"Device verification failed: requested {device} {device_id!r}, "
                    f"active {active_device or '<unknown>'} {active_device_id!r}; "
                    "no CPU fallback was accepted"
                )
    snapshot = IprSessionSnapshot(
        requested_renderer=getattr(legacy, "requested_renderer", request.renderer_name),
        active_renderer=active_renderer,
        stage_path=getattr(legacy, "stage_path", DEFAULT_STAGE_PATH),
        device=active_device,
        device_id=active_device_id,
        restarted=bool(
            getattr(legacy, "restarted", getattr(legacy, "restarted_panes", 0))
        ),
        active=_renderer_matches_cycles(active_renderer),
    )
    if ok and scheduler is not None and proof is not None:
        scheduler(proof)
    return IprSessionResult(ok, snapshot, error or (", ".join(missing) if missing else None), legacy)


def restart_session(
    request: IprSessionRequest,
    *,
    hou_module: Any | None = None,
    scheduler: Any | None = None,
    proof: Any | None = None,
    device_applier: Any | None = None,
    device_reader: Any | None = None,
    _legacy_opener: Any | None = None,
) -> IprSessionResult:
    return start_session(
        IprSessionRequest(
            renderer_name=request.renderer_name,
            stage_path=request.stage_path,
            device=request.device,
            device_id=request.device_id,
            restart=True,
        ),
        hou_module=hou_module,
        scheduler=scheduler,
        proof=proof,
        device_applier=device_applier,
        device_reader=device_reader,
        _legacy_opener=_legacy_opener,
    )


def _session_pane(hou: Any) -> Any | None:
    try:
        scene_viewers = _find_scene_viewers(hou)
    except Exception:
        return None
    cycles_pane = next(
        (
            pane
            for pane in scene_viewers
            if _renderer_matches_cycles(_read_renderer_name(pane))
        ),
        None,
    )
    if cycles_pane is not None:
        return cycles_pane
    for pane in scene_viewers:
        reader = getattr(pane, "isViewingSceneGraph", None)
        if callable(reader):
            try:
                if reader():
                    return pane
            except Exception:
                pass
    return scene_viewers[0] if scene_viewers else None


def set_session_paused(paused: bool, *, hou_module: Any | None = None) -> bool:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    pane = _session_pane(hou)
    setter = getattr(pane, "setRendererPaused", None) if pane is not None else None
    if not callable(setter):
        raise RuntimeError("Scene Viewer does not expose setRendererPaused()")
    setter(bool(paused))
    return bool(paused)


def cancel_session(*, hou_module: Any | None = None) -> bool:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    pane = _session_pane(hou)
    if pane is None:
        raise RuntimeError("No Houdini Scene Viewer is available")
    pause_setter = getattr(pane, "setRendererPaused", None)
    if callable(pause_setter):
        pause_setter(False)
    setter = getattr(pane, "setHydraRenderer", None) or getattr(
        pane, "setRenderer", None
    )
    if not callable(setter):
        raise RuntimeError("Scene Viewer does not expose a render-delegate setter")
    errors: list[str] = []
    for candidate in ("Houdini GL", "HD_HoudiniRendererPlugin"):
        try:
            setter(candidate)
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        active = _read_renderer_name(pane)
        if active is not None and not _renderer_matches_cycles(active):
            return True
        errors.append(
            f"{candidate}: active delegate remained {active or '<unreadable>'}"
        )
    raise RuntimeError(
        "Could not leave the Cycles Scene Viewer delegate: " + "; ".join(errors)
    )


def inspect_session(*, hou_module: Any | None = None) -> IprSessionSnapshot:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    pane = _session_pane(hou)
    active = _read_renderer_name(pane) if pane is not None else None
    paused_reader = getattr(pane, "isRendererPaused", None) if pane is not None else None
    state_reader = getattr(pane, "currentState", None) if pane is not None else None
    try:
        paused = bool(paused_reader()) if callable(paused_reader) else False
    except Exception:
        paused = False
    try:
        viewer_state = str(state_reader()) if callable(state_reader) else ""
    except Exception:
        viewer_state = ""
    return IprSessionSnapshot(
        DEFAULT_RENDERER_NAME,
        active,
        DEFAULT_STAGE_PATH,
        paused=paused,
        active=_renderer_matches_cycles(active),
        viewer_state=viewer_state,
    )


@dataclass
class StageReachability:
    path: str
    exists: bool
    valid_lop_network: bool
    node_type: str | None = None
    stage_source_path: str | None = None
    stage_source_type: str | None = None
    stage_object_available: bool = False
    stage_object_error: str | None = None
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "exists": self.exists,
            "valid_lop_network": self.valid_lop_network,
            "node_type": self.node_type,
            "stage_source_path": self.stage_source_path,
            "stage_source_type": self.stage_source_type,
            "stage_object_available": self.stage_object_available,
            "stage_object_error": self.stage_object_error,
            "message": self.message,
        }


@dataclass
class ApiReachability:
    name: str
    available: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": self.available,
            "detail": self.detail,
        }


@dataclass
class IprReachabilityStatus:
    status: str
    stage: StageReachability
    apis: list[ApiReachability] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    claim_boundary: str = CLAIM_BOUNDARY

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "stage": self.stage.as_dict(),
            "apis": [api.as_dict() for api in self.apis],
            "actions": list(self.actions),
            "claim_boundary": self.claim_boundary,
        }


@dataclass
class IprDelegateSelectionResult:
    status: str
    requested_renderer: str
    method: str | None = None
    target: str | None = None
    previous_renderer: str | None = None
    current_renderer: str | None = None
    restarted: bool = False
    dry_run: bool = False
    actions: list[str] = field(default_factory=list)
    error: str | None = None
    claim_boundary: str = DELEGATE_SELECTION_CLAIM_BOUNDARY

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "requested_renderer": self.requested_renderer,
            "method": self.method,
            "target": self.target,
            "previous_renderer": self.previous_renderer,
            "current_renderer": self.current_renderer,
            "restarted": self.restarted,
            "dry_run": self.dry_run,
            "actions": list(self.actions),
            "error": self.error,
            "claim_boundary": self.claim_boundary,
        }


def _callable_attr(owner: Any, name: str) -> Any | None:
    value = getattr(owner, name, None)
    return value if callable(value) else None


def _node_type_name(node: Any) -> str | None:
    type_method = _callable_attr(node, "type")
    if type_method is None:
        return None
    try:
        node_type = type_method()
    except Exception:
        return None
    name_method = _callable_attr(node_type, "name")
    if name_method is None:
        return str(node_type)
    try:
        return str(name_method())
    except Exception:
        return None


def _is_lop_network(node: Any, node_type: str | None) -> bool:
    if node is None:
        return False
    if node_type is not None:
        return node_type.lower() in {"lopnet", "stage", "solarisnetwork"}
    return _callable_attr(node, "stage") is not None


def _node_path(node: Any) -> str | None:
    path_method = _callable_attr(node, "path")
    if path_method is None:
        return None
    try:
        return str(path_method())
    except Exception:
        return None


def _iter_stage_source_candidates(node: Any) -> list[Any]:
    candidates: list[Any] = []
    for attr in ("displayNode", "renderNode"):
        method = _callable_attr(node, attr)
        if method is None:
            continue
        try:
            candidate = method()
        except Exception:
            continue
        if candidate is not None and candidate not in candidates:
            candidates.append(candidate)
    children_method = _callable_attr(node, "children")
    if children_method is not None:
        try:
            for child in children_method():
                if child is not None and child not in candidates:
                    candidates.append(child)
        except Exception:
            pass
    return candidates


def _find_stage_source_node(node: Any) -> Any | None:
    stage_method = _callable_attr(node, "stage")
    if stage_method is not None:
        try:
            if stage_method() is not None:
                return node
        except Exception:
            pass
    for candidate in _iter_stage_source_candidates(node):
        if _callable_attr(candidate, "stage") is not None:
            return candidate
    return None


def inspect_solaris_stage(
    *,
    hou_module: Any | None = None,
    stage_path: str = DEFAULT_STAGE_PATH,
    validate_stage_object: bool = False,
) -> StageReachability:
    """Locate a Solaris stage node and optionally check whether a USD stage is reachable."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    node_method = _callable_attr(hou, "node")
    node = node_method(stage_path) if node_method is not None else None
    if node is None:
        return StageReachability(
            path=stage_path,
            exists=False,
            valid_lop_network=False,
            message=f"No Solaris stage node found at {stage_path}.",
        )

    node_type = _node_type_name(node)
    valid_lop_network = _is_lop_network(node, node_type)
    stage_source = _find_stage_source_node(node)
    stage_source_path = _node_path(stage_source) if stage_source is not None else None
    stage_source_type = _node_type_name(stage_source) if stage_source is not None else None
    stage_object_available = False
    stage_object_error = None
    if validate_stage_object:
        stage_method = _callable_attr(stage_source, "stage") if stage_source is not None else None
        if stage_method is None:
            stage_object_error = "No stage-producing LOP node has a callable stage() method."
        else:
            try:
                stage_object_available = stage_method() is not None
            except Exception as exc:  # pragma: no cover - exact Houdini exception type varies.
                stage_object_error = str(exc)

    if not valid_lop_network:
        message = f"Node at {stage_path} is not recognized as a Solaris LOP network."
    elif validate_stage_object and not stage_object_available:
        message = f"Solaris stage node exists at {stage_path}, but USD stage access is not available."
    else:
        message = f"Solaris stage node is reachable at {stage_path}."

    return StageReachability(
        path=stage_path,
        exists=True,
        valid_lop_network=valid_lop_network,
        node_type=node_type,
        stage_source_path=stage_source_path,
        stage_source_type=stage_source_type,
        stage_object_available=stage_object_available,
        stage_object_error=stage_object_error,
        message=message,
    )


def _inspect_api(name: str, owner: Any, attr: str) -> ApiReachability:
    value = getattr(owner, attr, None)
    if value is None:
        return ApiReachability(name=name, available=False, detail=f"Missing {attr}.")
    if callable(value):
        return ApiReachability(name=name, available=True, detail=f"Callable {attr} is present.")
    return ApiReachability(name=name, available=True, detail=f"Attribute {attr} is present.")


def _scene_viewer_type(hou: Any) -> Any | None:
    pane_tab_type = getattr(hou, "paneTabType", None)
    return getattr(pane_tab_type, "SceneViewer", None) if pane_tab_type is not None else None


def _find_scene_viewers(hou: Any) -> list[Any]:
    ui = getattr(hou, "ui", None)
    pane_tabs = _callable_attr(ui, "paneTabs") if ui is not None else None
    scene_viewer_type = _scene_viewer_type(hou)
    if pane_tabs is None or scene_viewer_type is None:
        return []
    return [tab for tab in pane_tabs() if getattr(tab, "type", lambda: None)() == scene_viewer_type]


def _first_scene_viewer(hou: Any) -> Any | None:
    try:
        scene_viewers = _find_scene_viewers(hou)
    except Exception:
        return None
    return scene_viewers[0] if scene_viewers else None


def _active_viewport(scene_viewer: Any) -> Any | None:
    cur_viewport = _callable_attr(scene_viewer, "curViewport")
    if cur_viewport is None:
        return None
    try:
        return cur_viewport()
    except Exception:
        return None


def _read_renderer_name(target: Any) -> str | None:
    for name in ("currentHydraRenderer", "hydraRenderer", "renderer", "renderDelegate"):
        method = _callable_attr(target, name)
        if method is None:
            continue
        try:
            value = method()
        except Exception:
            continue
        if value is not None:
            return str(value)
    return None


def _renderer_matches_cycles(renderer: Any) -> bool:
    normalized = str(renderer or "").strip().lower()
    return normalized in {
        DEFAULT_RENDERER_NAME.lower(),
        DEFAULT_RENDERER_DISPLAY_NAME.lower(),
    }


def inspect_viewport_ipr_apis(*, hou_module: Any | None = None) -> list[ApiReachability]:
    """Report Houdini viewport/IPR-adjacent API presence without invoking rendering."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    apis = [
        _inspect_api("desktop_ui", hou, "ui"),
        _inspect_api("pane_tab_types", hou, "paneTabType"),
    ]

    ui = getattr(hou, "ui", None)
    if ui is None:
        apis.append(ApiReachability("pane_tabs", False, "hou.ui is unavailable."))
    else:
        apis.append(_inspect_api("pane_tabs", ui, "paneTabs"))

    scene_viewer_type = _scene_viewer_type(hou)
    apis.append(
        ApiReachability(
            "scene_viewer_type",
            scene_viewer_type is not None,
            "hou.paneTabType.SceneViewer is present."
            if scene_viewer_type is not None
            else "hou.paneTabType.SceneViewer is missing.",
        )
    )

    if ui is None or scene_viewer_type is None:
        return apis

    try:
        scene_viewers = _find_scene_viewers(hou)
    except Exception as exc:
        apis.append(ApiReachability("scene_viewer_instances", False, f"Could not enumerate pane tabs: {exc}"))
        return apis

    apis.append(
        ApiReachability(
            "scene_viewer_instances",
            bool(scene_viewers),
            f"Found {len(scene_viewers)} SceneViewer pane tab(s).",
        )
    )
    if not scene_viewers:
        return apis

    viewer = scene_viewers[0]
    viewport_api_names = ("curViewport", "viewports", "setHydraRenderer", "setRenderDelegate", "setRenderer", "restartRenderer")
    for api_name in viewport_api_names:
        apis.append(_inspect_api(f"active_scene_viewer_{api_name}", viewer, api_name))

    cur_viewport = _callable_attr(viewer, "curViewport")
    if cur_viewport is None:
        return apis
    try:
        viewport = cur_viewport()
    except Exception as exc:
        apis.append(ApiReachability("active_viewport", False, f"curViewport() failed: {exc}"))
        return apis
    apis.append(ApiReachability("active_viewport", viewport is not None, "curViewport() returned a viewport."))
    if viewport is None:
        return apis

    for api_name in ("settings", "renderer", "renderDelegate", "setRenderer", "setRenderDelegate"):
        apis.append(_inspect_api(f"active_viewport_{api_name}", viewport, api_name))

    return apis


def _renderer_tokens(renderer: str) -> tuple[str, ...]:
    if renderer == DEFAULT_RENDERER_NAME:
        return (DEFAULT_RENDERER_DISPLAY_NAME, renderer)
    return (renderer,)


def select_viewport_renderer_delegate(
    *,
    hou_module: Any | None = None,
    renderer: str = DEFAULT_RENDERER_NAME,
    restart: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Try to select the requested renderer on the active Scene Viewer/viewport.

    This is a UI-control helper for shelf/panel entrypoints. It deliberately
    reports delegate-selection status only; it does not claim a successful
    viewport/IPR render.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    viewer = _first_scene_viewer(hou)
    if viewer is None:
        return IprDelegateSelectionResult(
            status="needs_action",
            requested_renderer=renderer,
            dry_run=dry_run,
            actions=["Open a Houdini Scene Viewer pane before selecting the Cycles viewport renderer."],
        ).as_dict()

    viewport = _active_viewport(viewer)
    candidates: tuple[tuple[str, Any, str], ...] = (
        ("scene_viewer", viewer, "setHydraRenderer"),
        ("scene_viewer", viewer, "setRenderer"),
        ("scene_viewer", viewer, "setRenderDelegate"),
    )
    if viewport is not None:
        candidates = (
            ("active_viewport", viewport, "setRenderer"),
            ("active_viewport", viewport, "setRenderDelegate"),
            *candidates,
        )
    previous_renderer = _read_renderer_name(viewport) or _read_renderer_name(viewer)
    setter_failures: list[str] = []
    for target_name, target, method_name in candidates:
        method = _callable_attr(target, method_name)
        if method is None:
            continue
        for token in _renderer_tokens(renderer):
            try:
                if not dry_run:
                    method(token)
                restarted = False
                if restart and not dry_run:
                    restart_method = _callable_attr(viewer, "restartRenderer") or _callable_attr(viewport, "restartRenderer")
                    if restart_method is not None:
                        restart_method()
                        restarted = True
                current_renderer = _read_renderer_name(target) or _read_renderer_name(viewport) or _read_renderer_name(viewer)
                return IprDelegateSelectionResult(
                    status="ready" if dry_run else "applied",
                    requested_renderer=renderer,
                    method=method_name,
                    target=target_name,
                    previous_renderer=previous_renderer,
                    current_renderer=current_renderer,
                    restarted=restarted,
                    dry_run=dry_run,
                ).as_dict()
            except Exception as exc:
                setter_failures.append(f"{target_name}.{method_name}:{token}: {exc}")
                continue

    if setter_failures:
        return IprDelegateSelectionResult(
            status="failed",
            requested_renderer=renderer,
            previous_renderer=previous_renderer,
            dry_run=dry_run,
            error="; ".join(setter_failures),
        ).as_dict()

    return IprDelegateSelectionResult(
        status="needs_action",
        requested_renderer=renderer,
        previous_renderer=previous_renderer,
        dry_run=dry_run,
        actions=["No supported Scene Viewer or viewport renderer/delegate setter was detected."],
    ).as_dict()


def select_cycles_viewport_renderer(
    *,
    hou_module: Any | None = None,
    renderer: str = DEFAULT_RENDERER_NAME,
    restart: bool = True,
    dry_run: bool = False,
    show_message: bool = True,
) -> dict[str, Any]:
    """Shelf-friendly entrypoint for selecting the Cycles viewport renderer."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    result = select_viewport_renderer_delegate(
        hou_module=hou,
        renderer=renderer,
        restart=restart,
        dry_run=dry_run,
    )
    if show_message:
        lines = [
            f"Cycles viewport renderer selection: {result['status']}",
            f"Requested renderer: {result['requested_renderer']}",
        ]
        if result.get("method"):
            lines.append(f"Control path: {result['target']}.{result['method']}")
        if result.get("previous_renderer") is not None:
            lines.append(f"Previous renderer: {result['previous_renderer']}")
        if result.get("current_renderer") is not None:
            lines.append(f"Current renderer: {result['current_renderer']}")
        if result.get("actions"):
            lines.extend(str(action) for action in result["actions"])
        if result.get("error"):
            lines.append(f"Error: {result['error']}")
        lines.append(result["claim_boundary"])
        ui = getattr(hou, "ui", None)
        display_message = _callable_attr(ui, "displayMessage") if ui is not None else None
        if display_message is not None:
            display_message("\n".join(lines))
    return result


def build_ipr_reachability_status(
    *,
    hou_module: Any | None = None,
    stage_path: str = DEFAULT_STAGE_PATH,
    validate_stage_object: bool = False,
) -> IprReachabilityStatus:
    """Build structured actionable status for future shelf/panel IPR entrypoints."""
    stage = inspect_solaris_stage(
        hou_module=hou_module,
        stage_path=stage_path,
        validate_stage_object=validate_stage_object,
    )
    apis = inspect_viewport_ipr_apis(hou_module=hou_module)
    actions: list[str] = []

    if not stage.exists:
        actions.append("Create or switch to a Solaris /stage network before attempting viewport/IPR controls.")
    elif not stage.valid_lop_network:
        actions.append(f"Use a Solaris LOP network for {stage.path}; current node type is {stage.node_type!r}.")
    elif validate_stage_object and not stage.stage_object_available:
        actions.append("Open or cook the Solaris network until a USD stage object is available.")

    if not any(api.name == "scene_viewer_instances" and api.available for api in apis):
        actions.append("Open a Houdini Scene Viewer pane on the Solaris stage before using viewport/IPR controls.")

    if not any(
        api.name in {
            "active_viewport_setRenderer",
            "active_viewport_setRenderDelegate",
            "active_scene_viewer_setHydraRenderer",
            "active_scene_viewer_setRenderer",
            "active_scene_viewer_setRenderDelegate",
        }
        and api.available
        for api in apis
    ):
        actions.append("No active viewport renderer-switch API was detected; fall back to native Houdini UI controls.")

    status = "reachable" if stage.valid_lop_network and len(actions) == 0 else "needs_action"
    return IprReachabilityStatus(status=status, stage=stage, apis=apis, actions=actions)


def inspect_current_session(
    *,
    hou_module: Any | None = None,
    stage_path: str = DEFAULT_STAGE_PATH,
    validate_stage_object: bool = False,
) -> dict[str, Any]:
    """Shelf/panel-friendly dict wrapper around build_ipr_reachability_status()."""
    return build_ipr_reachability_status(
        hou_module=hou_module,
        stage_path=stage_path,
        validate_stage_object=validate_stage_object,
    ).as_dict()
