"""Python Panel backend for Cycles Solaris render controls."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import weakref
from dataclasses import dataclass, field, replace
from typing import Any

from cycles_houdini import artist_tools
from cycles_houdini import ipr_tools
from cycles_houdini import material_target
from cycles_houdini import object_render_setup
from cycles_houdini import pbr_builder
from cycles_houdini import product_graph
from cycles_houdini import queue_controls
from cycles_houdini import render_setup
from cycles_houdini import render_settings_bridge
from cycles_houdini import render_target_graph
from cycles_houdini import solaris_authoring
from cycles_houdini.device_selection import normalize_device_spec

GPU_BACKENDS = ("OPTIX", "CUDA", "HIPRT", "HIP", "METAL", "ONEAPI")
_device_catalog_cache: dict[tuple[int, str], tuple[float, dict[str, tuple[tuple[str, str], ...]] | None]] = {}


def preferred_gpu_backends() -> tuple[str, ...]:
    """Preference order; actual renderer discovery still decides availability."""
    return ("METAL", "OPTIX", "CUDA", "HIPRT", "HIP", "ONEAPI") if sys.platform == "darwin" else GPU_BACKENDS


def _renderer_device_catalog(hou: Any) -> dict[str, tuple[tuple[str, str], ...]] | None:
    """Read the loaded DSO's exact device menus without starting a renderer.

    None means the renderer DSO is absent; an empty catalog means it is present
    but has no usable GPU. Never replace that result with a driver guess.
    """
    from cycles_houdini import direct_ipr

    native_type = hou.nodeType(hou.ropNodeTypeCategory(), direct_ipr.DIRECT_ROP_TYPE)
    if native_type is None:
        return None
    parent = hou.node("/out")
    if parent is None:
        return {}
    probe = None
    catalog = {}
    try:
        probe = parent.createNode(direct_ipr.DIRECT_ROP_TYPE,
                                  node_name="__cycles_device_catalog", run_init_scripts=False)
        # Older DSOs expose only CUDA/OptiX. Never write an assumed new ordinal:
        # it could select a different backend in an older loaded package.
        exposed = {str(item).upper() for item in probe.parm("device_type").menuItems()}
        binding = direct_ipr.DirectIprBinding(probe.path(), probe)
        for backend in preferred_gpu_backends():
            if backend not in exposed:
                continue
            try:
                devices = direct_ipr.list_available_devices(binding, backend)
            except direct_ipr.DirectIprError:
                catalog[backend] = ()
            else:
                catalog[backend] = tuple((item.label, item.device_id) for item in devices)
    finally:
        if probe is not None:
            probe.destroy()
    return catalog


def discover_device_affinities(device: str, *, hou_module: Any | None = None,
                               refresh: bool = False) -> tuple[tuple[str, str], ...]:
    """Return actual renderer device IDs for a backend, AUTO or valid mask.

    The menu probe is cached for five seconds. NVIDIA CLI discovery is retained
    only as compatibility for a missing renderer DSO; it is never used to infer
    HIP, Metal or oneAPI presence, or to override an empty native device menu.
    """
    try:
        spec = normalize_device_spec(device)
    except ValueError:
        # An editable mask can be incomplete while its parameter menu redraws.
        # The Start/Apply path validates it and reports the actionable error.
        return ()
    if spec == "CPU":
        return ()
    backends = preferred_gpu_backends() if spec == "AUTO" else tuple(dict.fromkeys(
        token.partition(":")[0] for token in spec.split("+") if token.partition(":")[0] != "CPU"))
    hou = hou_module
    if hou is None:
        try:
            import hou as hou
        except ImportError:
            hou = None
    key = (id(hou), os.environ.get("CYCLES_HOUDINI_ROOT", ""))
    cached = _device_catalog_cache.get(key)
    if refresh or cached is None or time.monotonic() - cached[0] >= 5:
        try:
            catalog = _renderer_device_catalog(hou) if hou is not None else None
        except Exception:
            # A present but broken DSO/menu fails closed. Driver data cannot
            # prove what this renderer build actually supports.
            catalog = {}
        _device_catalog_cache[key] = (time.monotonic(), catalog)
    else:
        catalog = cached[1]
    choices = []
    for backend in backends:
        discovered = (catalog.get(backend, ()) if catalog is not None else
                      _discover_nvidia_device_affinities_from_driver(backend))
        for item in discovered:
            if item not in choices:
                choices.append(item)
    return tuple(choices)


PANEL_INTERFACE_NAME = "cycles_houdini_render_controls"
PANEL_LABEL = "Legacy Solaris Render Target"
IPR_PANEL_INTERFACE_NAME = "cycles_houdini_ipr"
IPR_PANEL_LABEL = "Cycles IPR"
CAMERA_PROJECTION_TOKENS = {
    "perspective": "perspective",
    "orthographic": "orthographic",
}
LIGHT_TYPE_TOKENS = {
    "distant": "UsdLuxDistantLight",
    "sphere": "UsdLuxSphereLight",
    "dome": "UsdLuxDomeLight",
}
@dataclass
class RenderControlsValues:
    output_path: str = artist_tools.DEFAULT_OUTPUT
    width: int = artist_tools.DEFAULT_RESOLUTION[0]
    height: int = artist_tools.DEFAULT_RESOLUTION[1]
    start_frame: int = 1
    end_frame: int = 1
    frame_increment: int = 1
    sample_count: int | None = None
    time_limit: float | None = None
    sample_offset: int | None = None
    max_bounces: int | None = None
    max_diffuse_bounces: int | None = None
    max_glossy_bounces: int | None = None
    max_transmission_bounces: int | None = None
    max_volume_bounces: int | None = None
    transparent_max_bounces: int | None = None
    use_direct_light: bool | None = None
    aov_names: tuple[str, ...] = ("beauty",)
    render_now: bool = False
    device: str = ""
    device_id: str = ""
    denoise: bool = False
    denoise_start_sample: int | None = 0
    adaptive_sampling: bool = True
    adaptive_threshold: float = 0.01
    adaptive_min_samples: int = 0

    def to_settings(self) -> render_settings_bridge.RenderSettings:
        """Convert this UI adapter value into the canonical settings module."""
        return render_settings_bridge.RenderSettings.from_mapping(
            {
                "renderer": artist_tools.RENDERER_NAME,
                "output_path": self.output_path,
                "resolution": (int(self.width), int(self.height)),
                "frame_range": (int(self.start_frame), int(self.end_frame)),
                "frame_increment": int(self.frame_increment),
                "sample_count": None if self.sample_count is None else int(self.sample_count),
                "time_limit": None if self.time_limit is None else float(self.time_limit),
                "sample_offset": None if self.sample_offset is None else int(self.sample_offset),
                "max_bounces": None if self.max_bounces is None else int(self.max_bounces),
                "max_diffuse_bounces": None
                if self.max_diffuse_bounces is None
                else int(self.max_diffuse_bounces),
                "max_glossy_bounces": None
                if self.max_glossy_bounces is None
                else int(self.max_glossy_bounces),
                "max_transmission_bounces": None
                if self.max_transmission_bounces is None
                else int(self.max_transmission_bounces),
                "max_volume_bounces": None
                if self.max_volume_bounces is None
                else int(self.max_volume_bounces),
                "transparent_max_bounces": None
                if self.transparent_max_bounces is None
                else int(self.transparent_max_bounces),
                "use_direct_light": self.use_direct_light,
                "denoise": bool(self.denoise),
                "denoise_start_sample": None
                if self.denoise_start_sample is None
                else int(self.denoise_start_sample),
                "adaptive_sampling": bool(self.adaptive_sampling),
                "adaptive_threshold": float(self.adaptive_threshold),
                "adaptive_min_samples": int(self.adaptive_min_samples),
                "device": self.device,
                "device_id": self.device_id.strip(),
            }
        )

    @classmethod
    def from_settings(
        cls,
        settings: render_settings_bridge.RenderSettings,
        *,
        aov_names: tuple[str, ...] = ("beauty",),
        render_now: bool = False,
    ) -> "RenderControlsValues":
        resolution = settings.resolution or artist_tools.DEFAULT_RESOLUTION
        frame_range = settings.frame_range or (1, 1)
        return cls(
            output_path=settings.output_path or artist_tools.DEFAULT_OUTPUT,
            width=int(resolution[0]),
            height=int(resolution[1]),
            start_frame=int(frame_range[0]),
            end_frame=int(frame_range[1]),
            frame_increment=int(settings.frame_increment or 1),
            sample_count=settings.sample_count,
            time_limit=settings.time_limit,
            sample_offset=settings.sample_offset,
            max_bounces=settings.max_bounces,
            max_diffuse_bounces=settings.max_diffuse_bounces,
            max_glossy_bounces=settings.max_glossy_bounces,
            max_transmission_bounces=settings.max_transmission_bounces,
            max_volume_bounces=settings.max_volume_bounces,
            transparent_max_bounces=settings.transparent_max_bounces,
            use_direct_light=settings.use_direct_light,
            aov_names=aov_names,
            render_now=render_now,
            device=settings.device or "",
            device_id=settings.device_id or "",
            denoise=bool(settings.denoise),
            denoise_start_sample=settings.denoise_start_sample,
            adaptive_sampling=True
            if settings.adaptive_sampling is None
            else bool(settings.adaptive_sampling),
            adaptive_threshold=0.01
            if settings.adaptive_threshold is None
            else float(settings.adaptive_threshold),
            adaptive_min_samples=0
            if settings.adaptive_min_samples is None
            else int(settings.adaptive_min_samples),
        )


@dataclass
class CameraControlsValues:
    prim_path: str = "/cameras/cycles_camera"
    projection: str = "perspective"
    focal_length: float = 50.0
    translate: tuple[float, float, float] = (0.0, 1.35, 8.5)
    rotate: tuple[float, float, float] = (-5.0, 0.0, 0.0)
    horizontal_aperture: float = 20.955
    focus_distance: float = 5.0
    f_stop: float = 0.0
    exposure: float = 0.0
    clipping_near: float = 1.0
    clipping_far: float = 1000000.0
    motion_blur_enabled: bool = False
    shutter_open: float = -0.25
    shutter_close: float = 0.25


@dataclass
class LightControlsValues:
    prim_path: str = "/lights/cycles_key"
    light_type: str = "distant"
    intensity: float = 50.0
    exposure: float = 0.0
    angle: float = 0.53
    radius: float = 0.5
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    texture_file: str = ""


@dataclass
class MaterialControlsValues:
    material_path: str = "/World/Looks/CyclesPreviewSurface"
    target_prim_pattern: str = "/World/*"
    base_color_texture_file: str = ""
    diffuse_color: tuple[float, float, float] = (0.8, 0.8, 0.8)
    emissive_color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    roughness: float = 0.5
    metallic: float = 0.0
    opacity: float = 1.0


@dataclass
class SceneControlsValues:
    render: RenderControlsValues | None = None
    camera: CameraControlsValues | None = None
    light: LightControlsValues | None = None
    material: MaterialControlsValues | None = None


@dataclass
class SceneControlsResult:
    render: artist_tools.RenderRopResult
    camera_node_path: str | None
    light_node_path: str | None
    material_library_node_path: str | None
    material_shader_node_path: str | None
    material_texture_node_path: str | None
    material_primvar_node_path: str | None
    material_assign_node_path: str | None
    set_controls: list[str]
    missing_controls: list[str]
    blocked_controls: list[str] = field(default_factory=list)
    render_settings_report: dict[str, Any] = field(default_factory=dict)


@dataclass
class RenderSetupResult:
    node: Any
    scene: SceneControlsResult | None = None
    panel: Any | None = None


@dataclass
class DeviceApplyResult:
    render: artist_tools.RenderRopResult
    report: dict[str, Any]


@dataclass
class DeviceRestartResult:
    requested_device: str
    requested_device_id: str
    readback_device: str
    readback_device_id: str
    render: artist_tools.RenderRopResult
    viewport: artist_tools.ViewportIprResult | None
    success: bool
    messages: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class WorkspaceHeaderState:
    device: str
    device_id: str
    status: str
    proof: str
    telemetry: str
    ipr_active: bool
    ipr_paused: bool


@dataclass(frozen=True)
class IprProductBinding:
    """Graph paths used by the focused IPR panel; scene values stay authoritative."""

    selected_path: str
    selected_type: str
    controller_path: str
    render_target_path: str
    bridge_path: str
    source: str


@dataclass(frozen=True)
class IprProductState:
    binding: IprProductBinding
    requested_device: str
    requested_device_id: str
    active_renderer: str
    ipr_active: bool
    ipr_paused: bool
    viewer_state: str
    render_status: str
    active_device_proof: str
    runtime_telemetry: str
    display_aov: str
    current_samples: int | None
    target_samples: int | None


_IPR_RENDER_WORK_SAMPLES_RE = re.compile(
    r"HDCYCLES_IPR_DISPLAY_DIAG[^\r\n]*"
    r"\bevent=session_render_work_ready\b[^\r\n]*\brendered_samples=(\d+)"
)


def _node_type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _node_path(node: Any) -> str:
    try:
        return str(node.path())
    except Exception:
        return ""


def _node_parm_string(node: Any, name: str) -> str:
    parm = node.parm(name) if node is not None and hasattr(node, "parm") else None
    if parm is None:
        return ""
    reader = getattr(parm, "evalAsString", None)
    if callable(reader):
        try:
            return str(reader()).strip()
        except Exception:
            return ""
    reader = getattr(parm, "eval", None)
    try:
        return str(reader()).strip() if callable(reader) else ""
    except Exception:
        return ""


def _product_controllers(hou: Any) -> tuple[Any, ...]:
    obj = hou.node("/obj") if hasattr(hou, "node") else None
    children = getattr(obj, "children", None)
    if not callable(children):
        return ()
    try:
        return tuple(
            node
            for node in children()
            if _node_type_name(node) == product_graph.SETUP_TYPE
        )
    except Exception:
        return ()


def _binding_from_controller(
    controller: Any,
    *,
    selected: Any,
    source: str,
) -> IprProductBinding:
    return IprProductBinding(
        selected_path=_node_path(selected),
        selected_type=_node_type_name(selected),
        controller_path=_node_path(controller),
        render_target_path=_node_parm_string(controller, "render_target_path"),
        bridge_path=_node_parm_string(controller, "stage_bridge_path"),
        source=source,
    )


def _controller_for_link(hou: Any, parm_name: str, path: str) -> Any | None:
    for controller in _product_controllers(hou):
        if _node_parm_string(controller, parm_name) == path:
            return controller
    return None


def resolve_ipr_product_binding(*, hou_module: Any | None = None) -> IprProductBinding:
    """Bind the panel to the selected Cycles product, then canonical fallbacks."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    selected_reader = getattr(hou, "selectedNodes", None)
    try:
        selected = tuple(selected_reader()) if callable(selected_reader) else ()
    except Exception:
        selected = ()
    for node in reversed(selected):
        type_name = _node_type_name(node)
        path = _node_path(node)
        if type_name == product_graph.SETUP_TYPE:
            return _binding_from_controller(
                node, selected=node, source="selected OBJ Render Setup"
            )
        if type_name == render_target_graph.RENDER_TARGET_TYPE:
            controller = _controller_for_link(hou, "render_target_path", path)
            if controller is not None:
                return _binding_from_controller(
                    controller,
                    selected=node,
                    source="selected MAT Render Target",
                )
        if type_name == render_setup.HDA_TYPE_NAME:
            controller = _controller_for_link(hou, "stage_bridge_path", path)
            if controller is not None:
                return _binding_from_controller(
                    controller,
                    selected=node,
                    source="selected Solaris bridge",
                )
            return IprProductBinding(
                selected_path=path,
                selected_type=type_name,
                controller_path="",
                render_target_path="",
                bridge_path=path,
                source="selected legacy Solaris Render Setup",
            )

    controller = hou.node("/obj/cycles_render_setup") if hasattr(hou, "node") else None
    if _node_type_name(controller) == product_graph.SETUP_TYPE:
        return _binding_from_controller(
            controller,
            selected=controller,
            source="canonical OBJ Render Setup",
        )
    for path in ("/stage/cycles_product_bridge", "/stage/cycles_render_setup"):
        bridge = hou.node(path) if hasattr(hou, "node") else None
        if _node_type_name(bridge) == render_setup.HDA_TYPE_NAME:
            return IprProductBinding(
                selected_path=path,
                selected_type=render_setup.HDA_TYPE_NAME,
                controller_path="",
                render_target_path="",
                bridge_path=path,
                source="canonical Solaris Render Setup",
            )
    raise RuntimeError(
        "No Cycles product is available. Create a Cycles Render Setup in /obj "
        "or select an existing Cycles Render Target/Setup."
    )


def _require_binding_node(hou: Any, path: str, role: str) -> Any:
    node = hou.node(path) if path and hasattr(hou, "node") else None
    if node is None:
        raise RuntimeError(f"Bound Cycles {role} is missing: {path or '<not linked>'}")
    return node


def _bound_product_nodes(
    binding: IprProductBinding,
    hou: Any,
) -> tuple[Any, Any | None, dict[str, Any] | None]:
    bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
    if not binding.render_target_path:
        return bridge, None, None
    target = _require_binding_node(hou, binding.render_target_path, "Render Target")
    return bridge, target, render_target_graph.connected_settings_nodes(target)


def apply_ipr_product_device(
    binding: IprProductBinding,
    device: str,
    device_id: str,
    *,
    hou_module: Any | None = None,
) -> tuple[str, str]:
    """Author device choice on the bound product graph and compile its bridge."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    backend = normalize_device_spec(device)
    affinity = device_id.strip()
    if affinity and backend == "CPU":
        raise ValueError("CPU cannot use GPU affinity; clear the selected GPU")
    bridge, _target, settings_nodes = _bound_product_nodes(binding, hou)
    if settings_nodes is not None:
        kernel = settings_nodes["kernel"]
        kernel.parm("cycles_device").set(backend)
        kernel.parm("cycles_device_id").set(affinity)
        product_graph.compile_product_graph(hou, binding.controller_path)
        readback = (
            normalize_device_spec(_node_parm_string(kernel, "cycles_device")),
            _node_parm_string(kernel, "cycles_device_id"),
        )
    else:
        bridge.parm("cycles_device").set(backend)
        bridge.parm("cycles_device_id").set(affinity)
        render_setup.sync_device_id_for_backend(bridge)
        readback = (
            normalize_device_spec(_node_parm_string(bridge, "cycles_device")),
            _node_parm_string(bridge, "cycles_device_id"),
        )
    if readback != (backend, affinity):
        raise RuntimeError(
            "Cycles device readback mismatch: "
            f"requested {backend} / {affinity or 'all compatible devices'}, "
            f"read {readback[0] or '<blank>'} / {readback[1] or 'all compatible devices'}"
        )
    return readback


def normalize_ipr_device_affinity(device: str, device_id: str) -> str:
    """Clear stale GPU affinity whenever the panel selects the CPU backend."""
    backend = device.strip().upper()
    return device_id.strip() if backend != "CPU" else ""


def read_ipr_progress_samples(
    path: str, *, max_bytes: int = 1024 * 1024
) -> int | None:
    """Read the newest renderer sample count without loading an unbounded log."""
    candidate = os.path.expandvars(os.path.expanduser(path.strip()))
    if not candidate or max_bytes <= 0:
        return None
    try:
        with open(candidate, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - max_bytes), os.SEEK_SET)
            text = stream.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return None
    matches = tuple(_IPR_RENDER_WORK_SAMPLES_RE.finditer(text))
    return int(matches[-1].group(1)) if matches else None


def ipr_progress_diagnostics_path(bridge: Any) -> str:
    """Return the live display-progress log, with legacy bridge fallback."""
    display_path = os.environ.get("HDCYCLES_IPR_DISPLAY_DIAG_FILE", "").strip()
    return display_path or _node_parm_string(bridge, "gpu_diagnostics_file")


def apply_ipr_product_aov(
    binding: IprProductBinding,
    aov: str,
    *,
    hou_module: Any | None = None,
) -> str:
    """Author one supported display AOV and invoke the existing live switch."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    token = aov.strip()
    spec = render_settings_bridge.CYCLES_DISPLAY_CONTROL_SPECS[0]
    if token not in tuple(spec.menu_items):
        raise ValueError(f"Unsupported Cycles IPR display AOV: {token or '<blank>'}")
    bridge, _target, settings_nodes = _bound_product_nodes(binding, hou)
    if settings_nodes is not None:
        settings_nodes["aovs"].parm("ipr_display_aov").set(token)
        product_graph.compile_product_graph(hou, binding.controller_path)
    else:
        bridge.parm("ipr_display_aov").set(token)
    if _node_parm_string(bridge, "ipr_display_aov") != token:
        raise RuntimeError(
            f"Compiled Cycles bridge did not retain display AOV {token!r}"
        )
    return render_setup.select_ipr_aov(bridge)


def current_ipr_product_state(
    binding: IprProductBinding,
    *,
    hou_module: Any | None = None,
) -> IprProductState:
    """Read panel state from the connected graph, bridge, and active viewer."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    bridge, _target, settings_nodes = _bound_product_nodes(binding, hou)
    kernel = settings_nodes["kernel"] if settings_nodes is not None else bridge
    aovs = settings_nodes["aovs"] if settings_nodes is not None else bridge
    snapshot = ipr_tools.inspect_session(hou_module=hou)
    telemetry = _node_parm_string(bridge, "runtime_telemetry")
    sample_match = re.search(r"latest batch\s+(\d+)\s+samples", telemetry, re.IGNORECASE)
    live_samples = None
    if bool(getattr(snapshot, "active", False)):
        live_samples = read_ipr_progress_samples(
            ipr_progress_diagnostics_path(bridge)
        )
    sample_parm = kernel.parm("cycles_samples") if hasattr(kernel, "parm") else None
    target_samples: int | None = None
    if sample_parm is not None:
        try:
            target_samples = int(sample_parm.eval())
        except Exception:
            target_samples = None
    return IprProductState(
        binding=binding,
        requested_device=_node_parm_string(kernel, "cycles_device").upper(),
        requested_device_id=_node_parm_string(kernel, "cycles_device_id"),
        active_renderer=str(getattr(snapshot, "active_renderer", "") or ""),
        ipr_active=bool(getattr(snapshot, "active", False)),
        ipr_paused=bool(getattr(snapshot, "paused", False)),
        viewer_state=str(getattr(snapshot, "viewer_state", "") or ""),
        render_status=_node_parm_string(bridge, "render_status") or "Ready",
        active_device_proof=_node_parm_string(bridge, "active_device_proof"),
        runtime_telemetry=telemetry,
        display_aov=_node_parm_string(aovs, "ipr_display_aov") or "beauty",
        current_samples=(
            live_samples
            if live_samples is not None
            else int(sample_match.group(1)) if sample_match else None
        ),
        target_samples=target_samples,
    )


def start_ipr_product(
    binding: IprProductBinding,
    *,
    restart: bool,
    hou_module: Any | None = None,
) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    if binding.controller_path:
        controller = _require_binding_node(hou, binding.controller_path, "OBJ controller")
        return object_render_setup.start_ipr(
            controller, restart=restart, hou_module=hou
        )
    bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
    return render_setup.start_ipr(bridge, restart=restart)


def restart_compiled_ipr_product(
    binding: IprProductBinding,
    *,
    hou_module: Any | None = None,
) -> Any:
    """Restart the compiled Solaris bridge without recompiling its OBJ graph."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
    return render_setup.start_ipr(bridge, restart=True)


def set_ipr_product_paused(
    binding: IprProductBinding,
    *,
    paused: bool,
    hou_module: Any | None = None,
) -> bool:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
    return render_setup.set_ipr_paused(bridge, paused=paused)


def cancel_ipr_product(
    binding: IprProductBinding,
    *,
    hou_module: Any | None = None,
) -> str:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
    return render_setup.cancel_ipr(bridge)


def activate_ipr_product_region(
    binding: IprProductBinding,
    *,
    hou_module: Any | None = None,
) -> str:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
    return render_setup.activate_render_region(bridge)


def schedule_deferred_apply(widget: Any, values: SceneControlsValues, execute_deferred: Any) -> None:
    """Schedule one click-time Apply snapshot without retaining the panel."""
    widget_ref = weakref.ref(widget)

    def run() -> None:
        current = widget_ref()
        if current is None:
            return
        try:
            from shiboken2 import isValid

            if not isValid(current):
                return
        except ImportError:
            pass
        current._apply(values)

    try:
        execute_deferred(run)
    except Exception as exc:
        widget._apply_in_progress = False
        widget.status.setText(f"Apply failed: {exc}")
        raise


def schedule_deferred_device_restart(
    widget: Any,
    values: RenderControlsValues,
    execute_deferred: Any,
) -> None:
    """Schedule an apply-and-restart snapshot outside the Qt click callback."""
    widget_ref = weakref.ref(widget)

    def run() -> None:
        current = widget_ref()
        if current is None:
            return
        try:
            from shiboken2 import isValid

            if not isValid(current):
                return
        except ImportError:
            pass
        current._apply_device_restart(values)

    try:
        execute_deferred(run)
    except Exception as exc:
        widget._apply_in_progress = False
        widget.status.setText(f"Device apply/restart failed: {exc}")
        raise


def schedule_deferred_ipr_action(
    widget: Any,
    action_name: str,
    execute_deferred: Any,
    *,
    payload: Any | None = None,
) -> None:
    """Run one renderer-changing panel action after its Qt callback returns."""
    widget_ref = weakref.ref(widget)

    def run() -> None:
        current = widget_ref()
        if current is None:
            return
        try:
            from shiboken2 import isValid

            if not isValid(current):
                return
        except ImportError:
            pass
        current._execute_deferred_ipr_action(action_name, payload)

    execute_deferred(run)


@dataclass
class DelegateReadinessResult:
    renderer_token: str
    renderer_available: bool | None
    available_renderers: list[str]
    stage_available: bool
    current_rop_path: str | None
    current_rop_renderer: str | None
    pxr_pluginpath_name: str
    houdini_path: str
    package_root: str
    houdini_version: str | None

    def as_status_text(self) -> str:
        listed = "unknown" if self.renderer_available is None else str(self.renderer_available)
        renderers = ", ".join(self.available_renderers) if self.available_renderers else "unreported"
        return "\n".join(
            (
                f"Delegate token: {self.renderer_token}",
                f"Renderer listed: {listed}",
                f"Available renderers: {renderers}",
                f"Stage available: {self.stage_available}",
                f"Current ROP: {self.current_rop_path or 'none'}",
                f"Current ROP renderer: {self.current_rop_renderer or 'unreported'}",
                f"PXR_PLUGINPATH_NAME: {self.pxr_pluginpath_name or 'unset'}",
                f"HOUDINI_PATH: {self.houdini_path or 'unset'}",
                f"Package root: {self.package_root or 'unset'}",
                f"Houdini version: {self.houdini_version or 'unreported'}",
            )
        )


def _parm(node: Any, name: str) -> Any | None:
    return node.parm(name) if node is not None else None


def _set_parm(node: Any, name: str, value: Any, label: str, result: SceneControlsResult) -> bool:
    parm = _parm(node, name)
    if parm is None:
        result.missing_controls.append(label)
        return False
    if hasattr(parm, "deleteAllKeyframes"):
        try:
            parm.deleteAllKeyframes()
        except Exception:
            pass
    try:
        parm.set(value)
    except Exception:
        reasons: list[str] = []
        try:
            if parm.isLocked():
                reasons.append("locked")
        except Exception:
            pass
        try:
            if parm.isDisabled():
                reasons.append("disabled")
        except Exception:
            pass
        if reasons:
            result.blocked_controls.append(f"{label}:{name}:{'+'.join(reasons)}")
            return False
        result.missing_controls.append(label)
        return False
    result.set_controls.append(f"{label}:{name}")
    return True


def _set_first_parm(
    node: Any,
    names: tuple[str, ...],
    value: Any,
    label: str,
    result: SceneControlsResult,
) -> bool:
    for name in names:
        if _parm(node, name) is not None:
            return _set_parm(node, name, value, label, result)
    result.missing_controls.append(label)
    return False


def _set_input(node: Any, input_index: int, input_node: Any, label: str, result: SceneControlsResult) -> bool:
    if node is None or input_node is None or not hasattr(node, "setInput"):
        result.missing_controls.append(label)
        return False
    node.setInput(input_index, input_node)
    result.set_controls.append(label)
    return True


def _connector_index(node: Any, name: str, *, output: bool) -> int | None:
    method = getattr(node, "outputNames" if output else "inputNames", None)
    if not callable(method):
        return None
    try:
        return tuple(method()).index(name)
    except (ValueError, TypeError):
        return None


def _set_named_input(
    node: Any,
    input_name: str,
    input_node: Any,
    output_name: str,
    label: str,
    result: SceneControlsResult,
) -> bool:
    input_index = _connector_index(node, input_name, output=False)
    output_index = _connector_index(input_node, output_name, output=True)
    if input_index is None or output_index is None or not hasattr(node, "setInput"):
        result.missing_controls.append(label)
        return False
    try:
        node.setInput(input_index, input_node, output_index)
    except Exception:
        result.missing_controls.append(label)
        return False
    result.set_controls.append(label)
    return True


def _disconnect_named_input(
    node: Any,
    input_name: str,
    label: str,
    result: SceneControlsResult,
) -> bool:
    input_index = _connector_index(node, input_name, output=False)
    if input_index is None or not hasattr(node, "setInput"):
        result.missing_controls.append(label)
        return False
    try:
        node.setInput(input_index, None)
    except Exception:
        result.missing_controls.append(label)
        return False
    result.set_controls.append(label)
    return True


def _input_node(node: Any, input_index: int) -> Any | None:
    if node is None:
        return None
    if hasattr(node, "input"):
        try:
            return node.input(input_index)
        except Exception:
            return None
    inputs = getattr(node, "inputs", None)
    if isinstance(inputs, dict):
        return inputs.get(input_index)
    return None


def _find_or_create_child(stage: Any, type_names: tuple[str, ...], node_name: str) -> Any:
    existing = stage.node(node_name) if hasattr(stage, "node") else None
    if existing is not None:
        return existing
    for type_name in type_names:
        try:
            return stage.createNode(type_name, node_name)
        except Exception:
            continue
    raise RuntimeError(f"Could not create Houdini LOP node {node_name}")


def _normalized_camera_projection(projection: str | None) -> str:
    value = (projection or "").strip().lower()
    return value if value in CAMERA_PROJECTION_TOKENS else "perspective"


def _normalized_light_type(light_type: str | None) -> str:
    value = (light_type or "").strip().lower()
    return value if value in LIGHT_TYPE_TOKENS else "distant"


def _validate_render_controls(values: RenderControlsValues) -> None:
    values.to_settings().validate()


def apply_render_controls(
    values: RenderControlsValues | None = None,
    *,
    hou_module: Any | None = None,
) -> artist_tools.RenderRopResult:
    """Apply the panel values to the Solaris Cycles render setup."""
    values = values or RenderControlsValues()
    _validate_render_controls(values)
    return artist_tools.create_cycles_usd_render_rop(
        hou_module=hou_module,
        output_path=values.output_path,
        resolution=(int(values.width), int(values.height)),
        frame_range=(int(values.start_frame), int(values.end_frame)),
        frame_increment=int(values.frame_increment),
        samples=int(values.sample_count) if values.sample_count is not None else None,
        aov_names=values.aov_names,
        render_now=bool(values.render_now),
    )


def _artist_render_settings_payload(values: RenderControlsValues) -> dict[str, Any]:
    return values.to_settings().to_mapping(include_unset=False)


def apply_render_device_controls(
    values: RenderControlsValues,
    *,
    hou_module: Any | None = None,
) -> DeviceApplyResult:
    """Author only the renderer-consumed scene device controls."""
    _validate_render_controls(values)
    requested_device = render_settings_bridge.normalize_device_spec(values.device)

    render = apply_render_controls(replace(values, render_now=False), hou_module=hou_module)
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    render_node = hou.node(render.node_path)
    settings_path = render.render_settings_node_path
    render_settings = hou.node(settings_path) if settings_path else None
    if render_node is None or render_settings is None:
        raise RuntimeError("Cycles USD Render ROP and Render Settings nodes are required before IPR restart")

    render_settings_bridge.install_cycles_render_settings_controls(
        render_settings,
        hou_module=hou,
    )
    report = render_settings_bridge.apply_artist_render_settings(
        render_node,
        {
            "renderer": artist_tools.RENDERER_NAME,
            "device": requested_device,
            "device_id": values.device_id.strip(),
        },
        render_settings_node=render_settings,
        stage_node=_input_node(render_node, 0),
    ).as_dict()
    return DeviceApplyResult(render=render, report=report)


def _entry_names(entries: list[dict[str, Any]]) -> str:
    return ", ".join(str(entry.get("control")) for entry in entries if entry.get("control")) or "none"


def _parm_string(parm: Any | None) -> str | None:
    if parm is None:
        return None
    for method_name in ("evalAsString", "eval"):
        method = getattr(parm, method_name, None)
        if callable(method):
            try:
                value = method()
            except Exception:
                continue
            if value is not None:
                return str(value)
    value = getattr(parm, "value", None)
    return None if value is None else str(value)


def _combo_value(combo: Any) -> str:
    """Return item data verbatim, including the meaningful empty-device token."""
    if combo.isEditable() and combo.currentIndex() >= 0 and combo.currentText() != combo.itemText(combo.currentIndex()):
        return combo.currentText().strip()
    data = combo.currentData()
    return (combo.currentText() if data is None else str(data)).strip()


def _compact_active_device_proof(proof: str) -> str:
    match = re.fullmatch(r"(VERIFIED\s+\S+):.*\(([^()]+)\)", proof)
    return f"{match.group(1)}: {match.group(2)}" if match else proof


def _compact_runtime_telemetry(telemetry: str) -> str:
    parts = telemetry.split(" | ")
    if len(parts) < 3:
        return telemetry
    return " | ".join((parts[0].split(":", 1)[0], parts[1], parts[2]))


def current_render_controls_values(*, hou_module: Any | None = None) -> RenderControlsValues:
    """Read the current package-authored /stage render values for panel seeding."""
    defaults = RenderControlsValues(
        sample_count=16,
        time_limit=0.0,
        sample_offset=0,
        max_bounces=7,
        max_diffuse_bounces=7,
        max_glossy_bounces=7,
        max_transmission_bounces=7,
        max_volume_bounces=7,
        transparent_max_bounces=7,
        use_direct_light=True,
        denoise=False,
        denoise_start_sample=0,
        adaptive_sampling=True,
        adaptive_threshold=0.01,
        adaptive_min_samples=0,
    )
    hou = hou_module
    if hou is None:
        try:
            import hou as hou  # type: ignore[no-redef]
        except Exception:
            return defaults

    rop = hou.node(f"/stage/{artist_tools.DEFAULT_NODE_NAME}") if hasattr(hou, "node") else None
    settings = hou.node(f"/stage/{artist_tools.DEFAULT_RENDER_SETTINGS_NODE_NAME}") if hasattr(hou, "node") else None
    if rop is None:
        return defaults

    observed = render_settings_bridge.read_render_settings(rop, settings)
    default_settings = defaults.to_settings()
    merged = {
        key: value if value is not None else default_settings.to_mapping()[key]
        for key, value in observed.to_mapping().items()
    }
    return RenderControlsValues.from_settings(
        render_settings_bridge.RenderSettings.from_mapping(merged),
        aov_names=defaults.aov_names,
        render_now=defaults.render_now,
    )


def current_workspace_header_state(*, hou_module: Any | None = None) -> WorkspaceHeaderState:
    """Read the persistent workspace header from authoritative scene/runtime state."""
    hou = hou_module
    if hou is None:
        try:
            import hou as hou  # type: ignore[no-redef]
        except Exception:
            hou = None
    values = current_render_controls_values(hou_module=hou)
    setup = hou.node("/stage/cycles_render_setup") if hou is not None and hasattr(hou, "node") else None
    setup_device = _parm(setup, "cycles_device")
    setup_device_id = _parm(setup, "cycles_device_id")
    ipr_active = False
    ipr_paused = False
    try:
        panes = artist_tools.existing_scene_viewer_panes(hou) if hou is not None else []
    except Exception:
        panes = []
    for pane in panes:
        selected = artist_tools.selected_scene_viewer_renderer(pane)
        if not artist_tools.scene_viewer_renderer_matches(
            selected, artist_tools.RENDERER_NAME
        ):
            continue
        ipr_active = True
        paused_reader = getattr(pane, "isRendererPaused", None)
        try:
            ipr_paused = bool(paused_reader()) if callable(paused_reader) else False
        except Exception:
            ipr_paused = False
        break
    return WorkspaceHeaderState(
        device=(
            (_parm_string(setup_device) or "").strip().upper()
            if setup_device is not None
            else values.device
        ),
        device_id=(
            (_parm_string(setup_device_id) or "").strip()
            if setup_device_id is not None
            else values.device_id
        ),
        status=(
            (_parm_string(_parm(setup, "render_status")) or "Ready").strip()
            if setup is not None
            else "Create Cycles Render Setup to start IPR."
        ),
        proof=(_parm_string(_parm(setup, "active_device_proof")) or "").strip(),
        telemetry=(_parm_string(_parm(setup, "runtime_telemetry")) or "").strip(),
        ipr_active=ipr_active,
        ipr_paused=ipr_paused,
    )


def apply_device_and_restart_ipr(
    values: RenderControlsValues,
    *,
    hou_module: Any | None = None,
) -> DeviceRestartResult:
    """Author a scene device, verify readback, then restart the Cycles delegate."""
    requested_device = normalize_device_spec(values.device) if values.device.strip() else ""
    requested_device_id = values.device_id.strip()
    applied = apply_render_device_controls(values, hou_module=hou_module)
    readback = current_render_controls_values(hou_module=hou_module)
    readback_device = normalize_device_spec(readback.device) if readback.device.strip() else ""
    readback_device_id = readback.device_id.strip()
    messages: list[str] = []

    if (readback_device, readback_device_id) != (requested_device, requested_device_id):
        messages.append(
            "Device readback mismatch: "
            f"requested {requested_device or 'DEFAULT'} / {requested_device_id or 'all'}, "
            f"read {readback_device or 'DEFAULT'} / {readback_device_id or 'all'}."
        )
        return DeviceRestartResult(
            requested_device=requested_device,
            requested_device_id=requested_device_id,
            readback_device=readback_device,
            readback_device_id=readback_device_id,
            render=applied.render,
            viewport=None,
            success=False,
            messages=messages,
        )

    if "render_settings_active_node" in getattr(
        applied.render,
        "missing_controls",
        (),
    ):
        messages.append(
            "Active Render Settings metadata is unavailable; refusing to restart the Cycles delegate."
        )
        return DeviceRestartResult(
            requested_device=requested_device,
            requested_device_id=requested_device_id,
            readback_device=readback_device,
            readback_device_id=readback_device_id,
            render=applied.render,
            viewport=None,
            success=False,
            messages=messages,
        )

    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    binding = resolve_ipr_product_binding(hou_module=hou)
    apply_ipr_product_device(
        binding,
        requested_device,
        requested_device_id,
        hou_module=hou,
    )
    try:
        render_node = hou.node(applied.render.node_path)
        stage_node = _input_node(render_node, 0)
        if stage_node is None or not callable(getattr(stage_node, "cook", None)):
            raise RuntimeError("USD Render ROP input stage is unavailable")
        stage_node.cook(force=True)
    except Exception as exc:
        messages.append(f"Device stage cook failed before IPR restart: {exc}")
        return DeviceRestartResult(
            requested_device=requested_device,
            requested_device_id=requested_device_id,
            readback_device=readback_device,
            readback_device_id=readback_device_id,
            render=applied.render,
            viewport=None,
            success=False,
            messages=messages,
        )

    bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
    viewport = render_setup.start_ipr(bridge, restart=True)
    messages.extend(viewport.messages)
    return DeviceRestartResult(
        requested_device=requested_device,
        requested_device_id=requested_device_id,
        readback_device=readback_device,
        readback_device_id=readback_device_id,
        render=applied.render,
        viewport=viewport,
        success=viewport.restarted_panes == 1 and not viewport.missing_controls,
        messages=messages,
    )


def discover_nvidia_device_affinities(device: str) -> tuple[tuple[str, str], ...]:
    """Compatibility entry point for callers limited to CUDA and OptiX."""
    return discover_device_affinities(device) if device.strip().upper() in {"CUDA", "OPTIX"} else ()


def _discover_nvidia_device_affinities_from_driver(device: str) -> tuple[tuple[str, str], ...]:
    """Return display labels and exact Cycles IDs for local NVIDIA GPUs."""
    device = device.strip().upper()
    if device not in {"CUDA", "OPTIX"}:
        return ()
    executable = shutil.which("nvidia-smi.exe") or shutil.which("nvidia-smi")
    if not executable:
        return ()
    try:
        probe = subprocess.run(
            [
                executable,
                "--query-gpu=index,name,pci.bus_id",
                "--format=csv,noheader,nounits",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if probe.returncode != 0:
        return ()

    affinities: list[tuple[str, str]] = []
    for line in probe.stdout.splitlines():
        parts = [part.strip() for part in line.split(",", 2)]
        if len(parts) != 3:
            continue
        index, name, raw_bus_id = parts
        bus_id = _normalized_nvidia_bus_id(raw_bus_id)
        if bus_id is None:
            continue
        device_id = f"CUDA_{name}_{bus_id}"
        if device == "OPTIX":
            device_id += "_OptiX"
        affinities.append((f"GPU {index}: {name} ({bus_id})", device_id))
    return tuple(affinities)


def _normalized_nvidia_bus_id(raw_bus_id: str) -> str | None:
    match = re.fullmatch(
        r"([0-9a-fA-F]{4,8}):([0-9a-fA-F]{2}):([0-9a-fA-F]{2})\.[0-7]",
        raw_bus_id.strip(),
    )
    if not match:
        return None
    return f"{match.group(1)[-4:]}:{match.group(2)}:{match.group(3)}".lower()


def query_nvidia_device_telemetry(device_id: str) -> dict[str, Any] | None:
    """Return one current nvidia-smi sample for the selected Cycles device."""
    executable = shutil.which("nvidia-smi.exe") or shutil.which("nvidia-smi")
    if not executable:
        return None
    bus_match = re.search(
        r"([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2})(?:_OptiX)?$",
        device_id,
    )
    target_bus = bus_match.group(1).lower() if bus_match else None
    try:
        probe = subprocess.run(
            [
                executable,
                "--query-gpu=index,name,pci.bus_id,utilization.gpu,"
                "memory.used,memory.total,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if probe.returncode != 0:
        return None

    for line in probe.stdout.splitlines():
        parts = [part.strip() for part in line.split(",", 7)]
        if len(parts) != 8:
            continue
        index, name, raw_bus_id, utilization, used, total, temperature, power = parts
        bus_id = _normalized_nvidia_bus_id(raw_bus_id)
        if bus_id is None or (target_bus and bus_id != target_bus):
            continue
        try:
            return {
                "index": int(index),
                "name": name,
                "bus_id": bus_id,
                "utilization_percent": int(utilization),
                "memory_used_mib": int(used),
                "memory_total_mib": int(total),
                "temperature_c": int(temperature),
                "power_w": float(power),
            }
        except ValueError:
            continue
    return None


def _available_lop_renderers(hou: Any) -> list[str] | None:
    lop = getattr(hou, "lop", None)
    if lop is None:
        return None
    for method_name in ("availableRendererNames", "availableRenderers", "renderers"):
        method = getattr(lop, method_name, None)
        if callable(method):
            try:
                return [str(item) for item in method()]
            except Exception:
                continue
    info_method = getattr(lop, "availableRendererInfo", None)
    if callable(info_method):
        try:
            return [str(item["name"]) for item in info_method() if isinstance(item, dict) and "name" in item]
        except Exception:
            return None
    return None


def inspect_delegate_readiness(
    *,
    hou_module: Any | None = None,
    renderer_token: str = artist_tools.RENDERER_NAME,
) -> DelegateReadinessResult:
    """Inspect package/runtime delegate state without mutating the scene."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    stage = hou.node("/stage") if hasattr(hou, "node") else None
    rop = hou.node(f"/stage/{artist_tools.DEFAULT_NODE_NAME}") if hasattr(hou, "node") else None
    available_renderers = _available_lop_renderers(hou)
    renderer_available = renderer_token in available_renderers if available_renderers is not None else None
    version_method = getattr(hou, "applicationVersionString", None)
    houdini_version = None
    if callable(version_method):
        try:
            houdini_version = str(version_method())
        except Exception:
            houdini_version = None

    return DelegateReadinessResult(
        renderer_token=renderer_token,
        renderer_available=renderer_available,
        available_renderers=available_renderers or [],
        stage_available=stage is not None,
        current_rop_path=rop.path() if rop is not None and hasattr(rop, "path") else None,
        current_rop_renderer=_parm_string(_parm(rop, "renderer")),
        pxr_pluginpath_name=os.environ.get("PXR_PLUGINPATH_NAME", ""),
        houdini_path=os.environ.get("HOUDINI_PATH", ""),
        package_root=os.environ.get("CYCLES_HOUDINI_PACKAGE_ROOT", ""),
        houdini_version=houdini_version,
    )


def apply_scene_controls(
    values: SceneControlsValues | None = None,
    *,
    hou_module: Any | None = None,
) -> SceneControlsResult:
    """Apply render, camera, and light panel values to a standard Solaris graph."""
    values = values or SceneControlsValues()
    render_values = values.render or RenderControlsValues()
    camera_values = values.camera or CameraControlsValues()
    light_values = values.light or LightControlsValues()
    material_values = values.material or MaterialControlsValues()
    _validate_render_controls(render_values)

    shutter_open = float(camera_values.shutter_open)
    shutter_close = float(camera_values.shutter_close)
    if camera_values.motion_blur_enabled and shutter_open > shutter_close:
        raise ValueError("Camera shutter open must be less than or equal to shutter close")
    effective_shutter = (shutter_open, shutter_close) if camera_values.motion_blur_enabled else (0.0, 0.0)

    render_requested = render_values.render_now
    render_result = apply_render_controls(replace(render_values, render_now=False), hou_module=hou_module)

    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    stage = solaris_authoring.ensure_stage(hou)
    render_node = hou.node(render_result.node_path)
    existing_scene_input = _input_node(render_node, 0)
    existing_camera = stage.node("cycles_camera") if hasattr(stage, "node") else None
    if existing_scene_input is existing_camera:
        existing_matlib = stage.node("cycles_material_library") if hasattr(stage, "node") else None
        existing_scene_input = _input_node(existing_matlib, 0)

    result = SceneControlsResult(
        render=render_result,
        camera_node_path=None,
        light_node_path=None,
        material_library_node_path=None,
        material_shader_node_path=None,
        material_texture_node_path=None,
        material_primvar_node_path=None,
        material_assign_node_path=None,
        set_controls=[],
        missing_controls=[],
    )

    camera = _find_or_create_child(stage, ("camera",), "cycles_camera")
    result.camera_node_path = camera.path()
    _set_parm(camera, "primpath", camera_values.prim_path, "camera_prim_path", result)
    _set_parm(camera, "tx", float(camera_values.translate[0]), "camera_tx", result)
    _set_parm(camera, "ty", float(camera_values.translate[1]), "camera_ty", result)
    _set_parm(camera, "tz", float(camera_values.translate[2]), "camera_tz", result)
    _set_parm(camera, "rx", float(camera_values.rotate[0]), "camera_rx", result)
    _set_parm(camera, "ry", float(camera_values.rotate[1]), "camera_ry", result)
    _set_parm(camera, "rz", float(camera_values.rotate[2]), "camera_rz", result)
    _set_parm(camera, "projection_control", "set", "camera_projection_control", result)
    _set_parm(
        camera,
        "projection",
        CAMERA_PROJECTION_TOKENS[_normalized_camera_projection(camera_values.projection)],
        "camera_projection",
        result,
    )
    _set_parm(camera, "focalLength_control", "set", "camera_focal_length_control", result)
    _set_parm(camera, "focalLength", float(camera_values.focal_length), "camera_focal_length", result)
    _set_parm(camera, "horizontalAperture_control", "set", "camera_horizontal_aperture_control", result)
    _set_parm(camera, "horizontalAperture", float(camera_values.horizontal_aperture), "camera_horizontal_aperture", result)
    _set_parm(camera, "focusDistance_control", "set", "camera_focus_distance_control", result)
    _set_parm(camera, "focusDistance", float(camera_values.focus_distance), "camera_focus_distance", result)
    _set_parm(camera, "fStop_control", "set", "camera_f_stop_control", result)
    _set_parm(camera, "fStop", float(camera_values.f_stop), "camera_f_stop", result)
    _set_parm(camera, "exposure_control", "none", "camera_exposure_disabled", result)
    if float(camera_values.exposure) != 0.0:
        result.blocked_controls.append("camera_exposure:unsupported_by_hdcycles")
    _set_parm(camera, "clippingRange_control", "set", "camera_clipping_range_control", result)
    _set_parm(camera, "clippingRange1", float(camera_values.clipping_near), "camera_clipping_near", result)
    _set_parm(camera, "clippingRange2", float(camera_values.clipping_far), "camera_clipping_far", result)
    _set_parm(camera, "sample_shuttermode", "manual", "camera_shutter_sample_mode", result)
    _set_parm(camera, "sample_shutterrange1", effective_shutter[0], "camera_shutter_sample_open", result)
    _set_parm(camera, "sample_shutterrange2", effective_shutter[1], "camera_shutter_sample_close", result)
    _set_parm(camera, "xn__shutteropen_control_16a", "set", "camera_shutter_open_control", result)
    _set_parm(camera, "xn__shutteropen_0ta", effective_shutter[0], "camera_shutter_open", result)
    _set_parm(camera, "xn__shutterclose_control_o8a", "set", "camera_shutter_close_control", result)
    _set_parm(camera, "xn__shutterclose_nva", effective_shutter[1], "camera_shutter_close", result)

    light_type = _normalized_light_type(light_values.light_type)
    if light_type == "sphere":
        light = _find_or_create_child(stage, ("light", "light::2.0"), "cycles_sphere_light")
        _set_parm(light, "lighttype", LIGHT_TYPE_TOKENS[light_type], "light_type", result)
        _set_parm(light, "xn__inputsradius_control_n8a", "set", "light_radius_control", result)
        _set_parm(light, "xn__inputsradius_mva", float(light_values.radius), "light_radius", result)
    elif light_type == "dome":
        light = _find_or_create_child(stage, ("domelight",), "cycles_dome_light")
    else:
        light = _find_or_create_child(stage, ("distantlight",), "cycles_key_light")
    result.light_node_path = light.path()
    _set_parm(light, "primpath", light_values.prim_path, "light_prim_path", result)
    _set_parm(light, "xn__inputsintensity_control_jeb", "set", "light_intensity_control", result)
    _set_parm(light, "xn__inputsintensity_i0a", float(light_values.intensity), "light_intensity", result)
    _set_parm(light, "xn__inputsexposure_control_wcb", "set", "light_exposure_control", result)
    _set_parm(light, "xn__inputsexposure_vya", float(light_values.exposure), "light_exposure", result)
    if light_type in {"distant", "sphere"}:
        _set_parm(light, "xn__inputsangle_control_06a", "set", "light_angle_control", result)
        _set_parm(light, "xn__inputsangle_zta", float(light_values.angle), "light_angle", result)
    _set_parm(light, "xn__inputscolor_control_06a", "set", "light_color_control", result)
    for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), light_values.color):
        _set_parm(light, f"xn__inputscolor_zta{suffix}", float(value), f"light_color_{component}", result)
    if light_type == "dome" and light_values.texture_file.strip():
        _set_parm(light, "xn__inputstexturefile_control_shbh", "set", "dome_texture_file_control", result)
        _set_parm(light, "xn__inputstexturefile_r3ah", light_values.texture_file.strip(), "dome_texture_file", result)

    matlib = _find_or_create_child(stage, ("materiallibrary",), "cycles_material_library")
    result.material_library_node_path = matlib.path()
    if existing_scene_input is not None:
        _set_input(matlib, 0, existing_scene_input, "material_library_input:0", result)
    shader = _find_or_create_child(matlib, ("usdpreviewsurface",), "CyclesPreviewSurface")
    result.material_shader_node_path = shader.path()
    if hasattr(shader, "setMaterialFlag"):
        shader.setMaterialFlag(True)
    for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), material_values.diffuse_color):
        _set_parm(shader, f"diffuseColor{suffix}", float(value), f"material_diffuse_color_{component}", result)
    for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), material_values.emissive_color):
        _set_parm(shader, f"emissiveColor{suffix}", float(value), f"material_emissive_color_{component}", result)
    _set_parm(shader, "roughness", float(material_values.roughness), "material_roughness", result)
    _set_parm(shader, "metallic", float(material_values.metallic), "material_metallic", result)
    _set_parm(shader, "opacity", float(material_values.opacity), "material_opacity", result)
    texture_file = material_values.base_color_texture_file.strip()
    existing_texture = matlib.node("CyclesBaseColorTexture") if hasattr(matlib, "node") else None
    if texture_file:
        primvar = _find_or_create_child(matlib, ("usdprimvarreader",), "CyclesStReader")
        texture = _find_or_create_child(matlib, ("usduvtexture",), "CyclesBaseColorTexture")
        result.material_primvar_node_path = primvar.path()
        result.material_texture_node_path = texture.path()
        _set_first_parm(
            primvar,
            ("signature",),
            "float2",
            "material_texture_primvar_signature",
            result,
        )
        _set_first_parm(
            primvar,
            ("varname", "primvar", "primvarname"),
            "st",
            "material_texture_primvar_name",
            result,
        )
        _set_first_parm(
            texture,
            ("sourcecolorspace", "sourceColorSpace"),
            "sRGB",
            "material_texture_color_space",
            result,
        )
        _set_first_parm(texture, ("wraps", "wrapS"), "repeat", "material_texture_wrap_s", result)
        _set_first_parm(texture, ("wrapt", "wrapT"), "repeat", "material_texture_wrap_t", result)
        _set_first_parm(texture, ("file", "filename"), texture_file, "material_texture_file", result)
        _set_named_input(
            texture,
            "st",
            primvar,
            "result",
            "material_texture_st_input",
            result,
        )
        _set_named_input(
            shader,
            "diffuseColor",
            texture,
            "rgb",
            "material_texture_diffuse_input",
            result,
        )
    elif existing_texture is not None:
        _disconnect_named_input(
            shader,
            "diffuseColor",
            "material_texture_diffuse_disconnect",
            result,
        )
    _set_parm(matlib, "materials", 1, "material_library_count", result)
    _set_parm(matlib, "matnode1", shader.path(), "material_library_shader_node", result)
    _set_parm(matlib, "matpath1", material_values.material_path, "material_library_material_path", result)
    _set_parm(matlib, "assign1", 0, "material_library_disable_internal_assign", result)
    if hasattr(matlib, "layoutChildren"):
        matlib.layoutChildren()

    assign = _find_or_create_child(stage, ("assignmaterial",), "cycles_assign_material")
    result.material_assign_node_path = assign.path()
    _set_parm(assign, "nummaterials", 1, "material_assign_count", result)
    _set_parm(assign, "primpattern1", material_values.target_prim_pattern, "material_assign_target_prim", result)
    _set_parm(assign, "matspecmethod1", "path", "material_assign_spec_method", result)
    _set_parm(assign, "matspecpath1", material_values.material_path, "material_assign_material_path", result)
    _set_parm(assign, "bindstrength1", "strong", "material_assign_bind_strength", result)
    _set_parm(assign, "bindmethod1", "direct", "material_assign_bind_method", result)

    _set_input(assign, 0, matlib, "material_assign_input:0", result)
    _set_input(light, 0, assign, "light_input:0", result)
    _set_input(camera, 0, light, "camera_input:0", result)
    if render_node is not None:
        _set_input(render_node, 0, camera, "render_rop_input:0", result)
        if _parm(render_node, "camera") is not None:
            _set_parm(render_node, "camera", camera_values.prim_path, "render_camera", result)
    if render_result.render_product_node_path is not None:
        render_product = hou.node(render_result.render_product_node_path)
        if render_product is not None:
            _set_parm(render_product, "camera_control", "set", "render_product_camera_control", result)
            _set_parm(render_product, "camera", camera_values.prim_path, "render_product_camera", result)
    if render_result.render_settings_node_path is not None:
        render_settings = hou.node(render_result.render_settings_node_path)
        if render_settings is not None and render_node is not None:
            live_parm_authoring = callable(
                getattr(getattr(hou, "lop", None), "createParmsForParameter", None)
            )
            explicit_cycles_values = any(
                value is not None
                for value in (
                    render_values.time_limit,
                    render_values.sample_offset,
                    render_values.max_bounces,
                    render_values.max_diffuse_bounces,
                    render_values.max_glossy_bounces,
                    render_values.max_transmission_bounces,
                    render_values.max_volume_bounces,
                    render_values.transparent_max_bounces,
                    render_values.use_direct_light,
                    render_values.device or None,
                    render_values.device_id or None,
                )
            )
            if live_parm_authoring or explicit_cycles_values:
                render_settings_bridge.install_cycles_render_settings_controls(
                    render_settings,
                    hou_module=hou,
                )
            if _parm(render_settings, "camera") is not None:
                _set_parm(render_settings, "camera", camera_values.prim_path, "render_settings_camera", result)
            result.render_settings_report = render_settings_bridge.apply_artist_render_settings(
                render_node,
                _artist_render_settings_payload(render_values),
                render_settings_node=render_settings,
                stage_node=camera,
            ).as_dict()

    if render_requested:
        execute = _parm(render_node, "execute")
        if execute is None:
            result.missing_controls.append("render_now")
        else:
            execute.pressButton()
            result.render.set_controls.append("render_now")

    return result


def focus_camera_on_world_point(
    camera_node: Any,
    camera_prim_path: str,
    world_point: Any,
    *,
    hou_module: Any | None = None,
) -> float:
    """Author the camera-space depth of one world-space point as focus distance."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    stage = camera_node.stage()
    if stage is None:
        raise RuntimeError("The Cycles Camera LOP did not produce a USD stage")

    from pxr import Gf, Usd, UsdGeom

    camera_prim = stage.GetPrimAtPath(camera_prim_path)
    if not camera_prim:
        raise ValueError(f"Camera prim does not exist: {camera_prim_path}")

    frame = getattr(hou, "frame", None)
    time_code = Usd.TimeCode(float(frame())) if callable(frame) else Usd.TimeCode.Default()
    target_camera_space = (
        UsdGeom.Xformable(camera_prim)
        .ComputeLocalToWorldTransform(time_code)
        .GetInverse()
        .Transform(Gf.Vec3d(*(float(component) for component in world_point)))
    )
    focus_distance = -float(target_camera_space[2])
    if not math.isfinite(focus_distance) or focus_distance <= 0.0:
        raise ValueError("Focus point is not in front of the camera")

    focus_control = _parm(camera_node, "focusDistance_control")
    focus_value = _parm(camera_node, "focusDistance")
    if focus_control is None or focus_value is None:
        raise RuntimeError("The Camera LOP has no writable focus-distance controls")
    focus_control.set("set")
    focus_value.set(focus_distance)
    return focus_distance


def focus_camera_on_selected_prim(
    camera_node: Any,
    camera_prim_path: str,
    *,
    hou_module: Any | None = None,
) -> tuple[str, float]:
    """Focus a standard Camera LOP on the selected USD prim's world-bound center."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    panes = artist_tools.existing_scene_viewer_panes(hou)
    if not panes:
        raise ValueError("Open a Solaris Scene Viewer and select one USD prim")
    selection = tuple(panes[0].currentSceneGraphSelection())
    if len(selection) != 1:
        raise ValueError("Select exactly one USD prim in the Solaris Scene Viewer")

    stage = camera_node.stage()
    if stage is None:
        raise RuntimeError("The Cycles Camera LOP did not produce a USD stage")

    from pxr import Usd, UsdGeom

    target_prim = stage.GetPrimAtPath(selection[0])
    if not target_prim:
        raise ValueError(f"Selected prim does not exist: {selection[0]}")
    frame = getattr(hou, "frame", None)
    time_code = Usd.TimeCode(float(frame())) if callable(frame) else Usd.TimeCode.Default()
    purposes = [UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy]
    aligned_range = UsdGeom.BBoxCache(time_code, purposes).ComputeWorldBound(target_prim).ComputeAlignedRange()
    if aligned_range.IsEmpty():
        raise ValueError(f"Selected prim has no world bound: {selection[0]}")

    focus_distance = focus_camera_on_world_point(
        camera_node,
        camera_prim_path,
        aligned_range.GetMidpoint(),
        hou_module=hou,
    )
    return selection[0], focus_distance


def viewport_pixel_from_ui_event(
    ui_event: Any,
) -> tuple[Any, int, int]:
    """Return the event viewport and Houdini 20.5's query pixel coordinates."""
    viewport = ui_event.curViewport()
    device = ui_event.device()
    return viewport, int(device.mouseX()), int(device.mouseY())


def _focus_setup_from_node(node: Any, hou: Any) -> Any | None:
    type_name = _node_type_name(node)
    if type_name == render_setup.HDA_TYPE_NAME:
        return node
    if type_name != object_render_setup.HDA_TYPE_NAME:
        return None
    bridge_path_parm = _parm(node, "stage_bridge_path")
    bridge_path = (
        bridge_path_parm.evalAsString().strip()
        if bridge_path_parm is not None
        else ""
    )
    if not bridge_path:
        raise ValueError("The selected Cycles Render Setup has no Solaris bridge link")
    bridge = hou.node(bridge_path)
    if bridge is None or _node_type_name(bridge) != render_setup.HDA_TYPE_NAME:
        raise ValueError(f"The selected Cycles Solaris bridge is unavailable: {bridge_path}")
    return bridge


def _focus_setup_node(hou: Any) -> Any | None:
    selected_setups = []
    for node in tuple(getattr(hou, "selectedNodes", lambda: ())()):
        setup = _focus_setup_from_node(node, hou)
        if setup is not None and all(setup is not item for item in selected_setups):
            selected_setups.append(setup)
    if len(selected_setups) == 1:
        return selected_setups[0]
    if len(selected_setups) > 1:
        raise ValueError("Select one Cycles Render Setup before focus picking")

    object_network = hou.node("/obj")
    object_setups = (
        tuple(
            node
            for node in object_network.children()
            if _node_type_name(node) == object_render_setup.HDA_TYPE_NAME
        )
        if object_network is not None
        else ()
    )
    if len(object_setups) == 1:
        return _focus_setup_from_node(object_setups[0], hou)
    if len(object_setups) > 1:
        raise ValueError("Select one Cycles Render Setup before focus picking")

    stage_network = hou.node("/stage")
    stage_setups = (
        tuple(
            node
            for node in stage_network.children()
            if _node_type_name(node) == render_setup.HDA_TYPE_NAME
        )
        if stage_network is not None
        else ()
    )
    if len(stage_setups) == 1:
        return stage_setups[0]
    if len(stage_setups) > 1:
        raise ValueError("Select one Cycles Render Setup before focus picking")
    return None


def _focus_camera_node(hou: Any) -> Any:
    """Resolve the writable Camera LOP owned by one intended Cycles product."""
    setup = _focus_setup_node(hou)
    if setup is not None:
        camera = render_setup._find_bound_camera_lop(setup)
        if camera is None:
            raise ValueError(
                "The selected Cycles Render Setup has no bound standard Camera LOP"
            )
        if (
            _parm(camera, "focusDistance_control") is None
            or _parm(camera, "focusDistance") is None
        ):
            raise ValueError(
                "The selected Cycles Camera LOP has no writable focus-distance controls"
            )
        return camera

    legacy_camera = hou.node("/stage/cycles_camera")
    if legacy_camera is not None:
        return legacy_camera
    raise ValueError("Apply to Solaris before picking focus")


def focus_camera_at_viewport_pixel(
    viewport: Any,
    x: int,
    y: int,
    *,
    hou_module: Any | None = None,
) -> tuple[tuple[float, float, float], float]:
    """Focus the package Camera LOP on visible geometry under one viewport pixel."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    position, _normal, hit = viewport.queryWorldPositionAndNormal(int(x), int(y))
    if not hit:
        raise ValueError("No visible geometry under the cursor")
    camera_node = _focus_camera_node(hou)
    prim_path_parm = _parm(camera_node, "primpath")
    camera_prim_path = prim_path_parm.evalAsString().strip() if prim_path_parm is not None else ""
    distance = focus_camera_on_world_point(
        camera_node,
        camera_prim_path or "/cameras/cycles_camera",
        position,
        hou_module=hou,
    )
    return tuple(float(component) for component in position), distance


def _label_render_controls_panel(pane_tab: Any) -> None:
    _label_python_panel(pane_tab, PANEL_LABEL)


def _label_python_panel(pane_tab: Any, label: str) -> None:
    if hasattr(pane_tab, "setLabel"):
        pane_tab.setLabel(label)
    root_widget = getattr(pane_tab, "activeInterfaceRootWidget", lambda: None)()
    window = root_widget.window() if root_widget is not None else None
    if window is not None and hasattr(window, "setWindowTitle"):
        window.setWindowTitle(label)


def _create_docked_render_controls_tab(hou: Any, visible_tabs: Any) -> Any | None:
    """Create the Cycles panel beside an existing Houdini workspace tab."""
    for host_tab in visible_tabs:
        pane_getter = getattr(host_tab, "pane", None)
        host_pane = pane_getter() if callable(pane_getter) else None
        create_tab = getattr(host_pane, "createTab", None)
        if not callable(create_tab):
            continue
        try:
            return create_tab(hou.paneTabType.PythonPanel)
        except Exception:
            continue
    return None


def open_render_controls_panel(
    *,
    hou_module: Any | None = None,
    docked: bool = False,
) -> Any:
    """Open or focus the package-discovered panel in the current Houdini desktop."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    interface = hou.pypanel.interfaceByName(PANEL_INTERFACE_NAME)
    if interface is None:
        raise RuntimeError(f"Python Panel interface not found: {PANEL_INTERFACE_NAME}")

    desktop = hou.ui.curDesktop() if hasattr(hou.ui, "curDesktop") else None
    visible_tabs = hou.ui.paneTabs() if hasattr(hou.ui, "paneTabs") else ()
    for pane_tab in visible_tabs:
        active_interface = getattr(pane_tab, "activeInterface", None)
        active = active_interface() if callable(active_interface) else None
        active_name = getattr(active, "name", None)
        if active is interface or (
            callable(active_name) and active_name() == PANEL_INTERFACE_NAME
        ):
            _label_render_controls_panel(pane_tab)
            if desktop is not None and hasattr(desktop, "setCurrentPaneTab"):
                desktop.setCurrentPaneTab(pane_tab)
            return pane_tab

    pane_tab = (
        _create_docked_render_controls_tab(hou, visible_tabs) if docked else None
    )
    if pane_tab is not None:
        pass
    elif desktop is not None and hasattr(desktop, "createFloatingPaneTab"):
        try:
            pane_tab = desktop.createFloatingPaneTab(
                hou.paneTabType.PythonPanel,
                python_panel_interface=PANEL_INTERFACE_NAME,
                immediate=True,
            )
        except TypeError:
            pane_tab = desktop.createFloatingPaneTab(hou.paneTabType.PythonPanel)
    else:
        pane_tabs = hou.ui.paneTabs() if hasattr(hou.ui, "paneTabs") else []
        if not pane_tabs:
            raise RuntimeError("Could not find a Houdini pane to host the Cycles Render Controls panel")
        pane_tab = pane_tabs[0].pane().createTab(hou.paneTabType.PythonPanel)

    active_interface = getattr(pane_tab, "activeInterface", None)
    active = active_interface() if callable(active_interface) else None
    active_name = getattr(active, "name", None)
    if active is not interface and not (
        callable(active_name) and active_name() == PANEL_INTERFACE_NAME
    ):
        pane_tab.setActiveInterface(interface)
    _label_render_controls_panel(pane_tab)
    return pane_tab


def open_ipr_panel(
    *,
    hou_module: Any | None = None,
    docked: bool = False,
) -> Any:
    """Open or focus the dedicated product-aware Cycles IPR panel."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    interface = hou.pypanel.interfaceByName(IPR_PANEL_INTERFACE_NAME)
    if interface is None:
        raise RuntimeError(
            f"Python Panel interface not found: {IPR_PANEL_INTERFACE_NAME}"
        )
    desktop = hou.ui.curDesktop() if hasattr(hou.ui, "curDesktop") else None
    visible_tabs = hou.ui.paneTabs() if hasattr(hou.ui, "paneTabs") else ()
    for pane_tab in visible_tabs:
        active_interface = getattr(pane_tab, "activeInterface", None)
        active = active_interface() if callable(active_interface) else None
        active_name = getattr(active, "name", None)
        if active is interface or (
            callable(active_name) and active_name() == IPR_PANEL_INTERFACE_NAME
        ):
            _label_python_panel(pane_tab, IPR_PANEL_LABEL)
            if desktop is not None and hasattr(desktop, "setCurrentPaneTab"):
                desktop.setCurrentPaneTab(pane_tab)
            return pane_tab

    pane_tab = _create_docked_render_controls_tab(hou, visible_tabs) if docked else None
    if pane_tab is None and desktop is not None and hasattr(
        desktop, "createFloatingPaneTab"
    ):
        try:
            pane_tab = desktop.createFloatingPaneTab(
                hou.paneTabType.PythonPanel,
                python_panel_interface=IPR_PANEL_INTERFACE_NAME,
                immediate=True,
            )
        except TypeError:
            pane_tab = desktop.createFloatingPaneTab(hou.paneTabType.PythonPanel)
    if pane_tab is None:
        pane_tabs = hou.ui.paneTabs() if hasattr(hou.ui, "paneTabs") else []
        if not pane_tabs:
            raise RuntimeError("Could not find a Houdini pane to host the Cycles IPR panel")
        pane_tab = pane_tabs[0].pane().createTab(hou.paneTabType.PythonPanel)

    active_interface = getattr(pane_tab, "activeInterface", None)
    active = active_interface() if callable(active_interface) else None
    active_name = getattr(active, "name", None)
    if active is not interface and not (
        callable(active_name) and active_name() == IPR_PANEL_INTERFACE_NAME
    ):
        pane_tab.setActiveInterface(interface)
    _label_python_panel(pane_tab, IPR_PANEL_LABEL)
    return pane_tab


def open_cycles_ipr_workspace(
    *,
    hou_module: Any | None = None,
) -> tuple[Any, artist_tools.ViewportIprResult]:
    """Open the dedicated Cycles IPR panel before selecting the delegate."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    panel = open_ipr_panel(hou_module=hou)
    viewport = artist_tools.open_cycles_scene_viewer_ipr(
        hou_module=hou,
        restart_renderer=False,
    )
    return panel, viewport


def show_cycles_ipr_workspace() -> tuple[Any, artist_tools.ViewportIprResult] | None:
    import hou  # type: ignore

    try:
        return open_cycles_ipr_workspace(hou_module=hou)
    except Exception as exc:
        hou.ui.displayMessage(f"Could not open Cycles IPR: {exc}")
        return None


def show_render_controls_panel() -> Any | None:
    import hou  # type: ignore

    try:
        return open_render_controls_panel(hou_module=hou)
    except Exception as exc:
        hou.ui.displayMessage(f"Could not open Cycles Render Controls: {exc}")
        return None


def create_default_lookdev_stage(*, hou_module: Any | None = None, show_message: bool = True) -> SceneControlsResult:
    """Create a useful default Solaris Cycles render/camera/light/material setup."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    result = apply_scene_controls(
        SceneControlsValues(
            render=RenderControlsValues(sample_count=64),
            camera=CameraControlsValues(),
            light=LightControlsValues(),
            material=MaterialControlsValues(),
        ),
        hou_module=hou,
    )

    if show_message and hasattr(hou, "ui"):
        render_result = result.render
        missing_controls = render_result.missing_controls + result.missing_controls
        blocked_controls = render_result.blocked_controls + result.blocked_controls
        missing = ", ".join(missing_controls) if missing_controls else "none"
        blocked = ", ".join(blocked_controls) if blocked_controls else "none"
        hou.ui.displayMessage(
            "\n".join(
                [
                    f"Cycles USD Render ROP: {render_result.node_path}",
                    f"Render Settings: {render_result.render_settings_node_path}",
                    f"Camera: {result.camera_node_path}",
                    f"Light: {result.light_node_path}",
                    f"Material: {result.material_shader_node_path}",
                    f"Assign: {result.material_assign_node_path}",
                    f"Missing optional controls: {missing}",
                    f"Blocked controls: {blocked}",
                ]
            )
        )
    return result


def create_cycles_render_setup(*, hou_module: Any | None = None, show_message: bool = True) -> RenderSetupResult:
    """Create the graph-visible Cycles Render Setup HDA."""
    from cycles_houdini import render_setup

    node = render_setup.create_cycles_render_setup_node(
        hou_module=hou_module,
        show_message=show_message,
    )
    return RenderSetupResult(node=node)


def create_control_center_render_setup() -> Any:
    """Create the same compact product workflow exposed by Houdini's Render menu."""
    return artist_tools.create_cycles_render_node_from_main_menu()


def create_control_center_pbr_material() -> Any:
    """Create the graph-visible native Cycles Material product node."""
    return material_target.create_cycles_material_node(show_message=False)


def create_native_sop_gallery_shortcut(
    *,
    hou_module: Any | None = None,
    render_now: bool = False,
    open_viewport: bool = False,
    output_path: str | None = None,
    resolution: tuple[int, int] | None = None,
    samples: int | None = 64,
    aov_names: tuple[str, ...] = ("beauty",),
) -> artist_tools.NativeSopGalleryResult:
    """Create or render the package-delivered native SOP gallery from the panel."""
    return artist_tools.create_native_sop_gallery_demo(
        hou_module=hou_module,
        output_path=output_path or artist_tools.DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
        resolution=resolution or artist_tools.DEFAULT_RESOLUTION,
        frame_range=(1, 1),
        samples=samples,
        aov_names=aov_names,
        open_viewport=open_viewport,
        render_now=render_now,
    )


def create_native_sop_pighead_shortcut(
    *,
    hou_module: Any | None = None,
    render_now: bool = False,
    open_viewport: bool = False,
    output_path: str | None = None,
    resolution: tuple[int, int] | None = None,
    samples: int | None = 64,
    aov_names: tuple[str, ...] = ("beauty",),
    material_base_color: tuple[float, float, float] | None = None,
    material_path: str = "/cyclesDemo/Looks/PigHeadPreview",
    material_target_prim: str = "/cyclesDemo/pighead",
    material_roughness: float = 0.5,
    material_metallic: float = 0.0,
    material_opacity: float = 1.0,
    material_emissive_color: tuple[float, float, float] = (0.0, 0.0, 0.0),
    light_prim_path: str = "/cyclesDemo/lights/key",
    light_intensity: float = 1.25,
    camera_prim_path: str = "/cyclesDemo/cameras/camera1",
    camera_translate: tuple[float, float, float] = (0.0, 1.35, 8.5),
    camera_rotate: tuple[float, float, float] = (-5.0, 0.0, 0.0),
    camera_focal_length: float = 50.0,
) -> artist_tools.NativeSopDemoResult:
    """Create or render the package-delivered native Houdini Pig Head demo from the panel."""
    return artist_tools.create_native_sop_pighead_demo(
        hou_module=hou_module,
        output_path=output_path or artist_tools.DEFAULT_NATIVE_SOP_OUTPUT,
        resolution=resolution or artist_tools.DEFAULT_RESOLUTION,
        frame_range=(1, 1),
        samples=samples,
        aov_names=aov_names,
        material_base_color=material_base_color,
        material_path=material_path,
        material_target_prim=material_target_prim,
        material_roughness=material_roughness,
        material_metallic=material_metallic,
        material_opacity=material_opacity,
        material_emissive_color=material_emissive_color,
        light_prim_path=light_prim_path,
        light_intensity=light_intensity,
        camera_prim_path=camera_prim_path,
        camera_translate=camera_translate,
        camera_rotate=camera_rotate,
        camera_focal_length=camera_focal_length,
        open_viewport=open_viewport,
        render_now=render_now,
    )


def open_scene_viewer_ipr_shortcut(
    *,
    hou_module: Any | None = None,
) -> artist_tools.ViewportIprResult:
    """Open the package-delivered SceneViewer IPR control from the panel."""
    return artist_tools.open_cycles_scene_viewer_ipr(
        hou_module=hou_module,
        restart_renderer=True,
    )


def queue_manifest_json(manifest: dict[str, Any]) -> str:
    """Return stable, copyable JSON for panel queue/output inspection."""
    return json.dumps(manifest, indent=2, sort_keys=True)


def latest_queue_output_path(manifest: dict[str, Any]) -> str:
    for job in reversed(manifest.get("jobs", ())):
        output_path = str(job.get("output_path") or "").strip()
        if output_path:
            return output_path
    return ""


def latest_queue_output_folder(manifest: dict[str, Any]) -> str:
    output_path = latest_queue_output_path(manifest)
    if not output_path:
        return ""
    expanded = os.path.expanduser(os.path.expandvars(output_path))
    return os.path.dirname(expanded) or expanded


def open_review_path(path: str) -> bool:
    target = path.strip()
    if not target:
        return False
    starter = getattr(os, "startfile", None)
    if starter is None:
        return False
    try:
        starter(target)
    except OSError:
        return False
    return True


def create_panel_widget() -> Any:
    from hutil.Qt import QtCore, QtWidgets

    class CyclesRenderControls(QtWidgets.QWidget):
        def __init__(self) -> None:
            super(CyclesRenderControls, self).__init__()
            self._latest_queue_manifest: dict[str, Any] | None = None
            values = current_render_controls_values()
            self.output_path = QtWidgets.QLineEdit(values.output_path)

            self.width = QtWidgets.QSpinBox()
            self.width.setRange(1, 16384)
            self.width.setValue(values.width)

            self.height = QtWidgets.QSpinBox()
            self.height.setRange(1, 16384)
            self.height.setValue(values.height)

            self.start_frame = QtWidgets.QSpinBox()
            self.start_frame.setRange(-100000, 100000)
            self.start_frame.setValue(values.start_frame)

            self.end_frame = QtWidgets.QSpinBox()
            self.end_frame.setRange(-100000, 100000)
            self.end_frame.setValue(values.end_frame)

            self.frame_increment = QtWidgets.QSpinBox()
            self.frame_increment.setRange(1, 100000)
            self.frame_increment.setValue(max(1, values.frame_increment))

            self.sample_count = QtWidgets.QSpinBox()
            self.sample_count.setRange(0, 4096)
            self.sample_count.setSpecialValueText("unchanged")
            self.sample_count.setValue(values.sample_count or 0)

            self.time_limit = QtWidgets.QDoubleSpinBox()
            self.time_limit.setRange(0.0, 86400.0)
            self.time_limit.setValue(values.time_limit or 0.0)

            self.sample_offset = QtWidgets.QSpinBox()
            self.sample_offset.setRange(0, 2147483647)
            self.sample_offset.setValue(values.sample_offset or 0)

            self.max_bounces = QtWidgets.QSpinBox()
            self.max_bounces.setRange(0, 1024)
            self.max_bounces.setValue(values.max_bounces or 0)

            self.max_diffuse_bounces = QtWidgets.QSpinBox()
            self.max_diffuse_bounces.setRange(0, 1024)
            self.max_diffuse_bounces.setValue(values.max_diffuse_bounces or 0)

            self.max_glossy_bounces = QtWidgets.QSpinBox()
            self.max_glossy_bounces.setRange(0, 1024)
            self.max_glossy_bounces.setValue(values.max_glossy_bounces or 0)

            self.max_transmission_bounces = QtWidgets.QSpinBox()
            self.max_transmission_bounces.setRange(0, 1024)
            self.max_transmission_bounces.setValue(values.max_transmission_bounces or 0)

            self.max_volume_bounces = QtWidgets.QSpinBox()
            self.max_volume_bounces.setRange(0, 1024)
            self.max_volume_bounces.setValue(values.max_volume_bounces or 0)

            self.transparent_max_bounces = QtWidgets.QSpinBox()
            self.transparent_max_bounces.setRange(0, 1024)
            self.transparent_max_bounces.setValue(values.transparent_max_bounces or 0)

            self.use_direct_light = QtWidgets.QCheckBox("Use direct light")
            self.use_direct_light.setChecked(bool(values.use_direct_light))

            self.device = QtWidgets.QComboBox()
            self.device.addItem("Default", "")
            self.device.addItem("CPU", "CPU")
            self.device.addItem("CUDA", "CUDA")
            self.device.addItem("OptiX", "OPTIX")
            for token in ("AUTO", "CUDA+CPU", "OPTIX+CPU", "HIP", "HIPRT", "METAL", "ONEAPI"):
                self.device.addItem(token, token)
            self.device.setEditable(True)
            self.device.setToolTip(
                "Authors cycles:device on the Solaris Render Settings prim. "
                "Start a new render or restart an active Cycles IPR delegate after changing it."
            )
            device_index = self.device.findData(values.device)
            if device_index >= 0:
                self.device.setCurrentIndex(device_index)
            elif values.device:
                self.device.setEditText(values.device)
            self.device_id = QtWidgets.QComboBox()
            self.device_id.setEditable(True)
            self.device_id.setToolTip(
                "Select one discovered GPU or enter an exact Cycles device ID. "
                "Authors cycles:device_id; blank uses all devices of the selected type."
            )
            self._refresh_device_affinity(values.device_id)
            self.device.currentIndexChanged.connect(
                lambda *_args: self._refresh_device_affinity("")
            )
            self.denoise = QtWidgets.QCheckBox("Denoise Beauty")
            self.denoise.setChecked(bool(values.denoise))
            self.denoise.setToolTip(
                "Write the OpenImageDenoise Combined result to the Solaris beauty AOV."
            )
            self.denoise_start_sample = QtWidgets.QSpinBox()
            self.denoise_start_sample.setRange(0, 2147483647)
            self.denoise_start_sample.setValue(values.denoise_start_sample or 0)
            self.adaptive_sampling = QtWidgets.QCheckBox("Adaptive Sampling")
            self.adaptive_sampling.setChecked(bool(values.adaptive_sampling))
            self.adaptive_sampling.setToolTip(
                "Stop sampling converged pixels before the maximum sample count."
            )
            self.adaptive_threshold = QtWidgets.QDoubleSpinBox()
            self.adaptive_threshold.setRange(0.0, 1.0)
            self.adaptive_threshold.setSingleStep(0.005)
            self.adaptive_threshold.setValue(values.adaptive_threshold)
            self.adaptive_min_samples = QtWidgets.QSpinBox()
            self.adaptive_min_samples.setRange(0, 4096)
            self.adaptive_min_samples.setValue(values.adaptive_min_samples)
            self.render_now = QtWidgets.QCheckBox("Render now")
            self.depth_aov = QtWidgets.QCheckBox("Depth AOV")
            self.alpha_aov = QtWidgets.QCheckBox("Alpha AOV")
            self.alpha_aov.setToolTip(
                "Author the standard Combined alpha RenderVar alongside beauty."
            )
            self.normal_aov = QtWidgets.QCheckBox("Normal AOV")
            self.normal_aov.setToolTip("Author a normal RenderVar alongside beauty.")
            self.position_aov = QtWidgets.QCheckBox("Position AOV")
            self.position_aov.setToolTip("Author a position RenderVar alongside beauty.")
            self.emission_aov = QtWidgets.QCheckBox("Emission AOV")
            self.emission_aov.setToolTip("Author the supported emission RenderVar alongside beauty.")
            self.sample_count_aov = QtWidgets.QCheckBox("Sample Count AOV")
            self.sample_count_aov.setToolTip(
                "Author Cycles' normalized per-pixel sample fraction for inspecting adaptive sampling."
            )
            self.motion_aov = QtWidgets.QCheckBox("Motion Vector AOV")
            self.motion_aov.setToolTip(
                "Author the standard float4 motion pass; requesting it produces sharp rather than motion-blurred beauty."
            )
            self.uv_aov = QtWidgets.QCheckBox("UV AOV")
            self.uv_aov.setToolTip("Author the reviewed face-varying UV pass alongside beauty.")
            self.background_aov = QtWidgets.QCheckBox("Background AOV")
            self.background_aov.setToolTip("Author the reviewed environment background pass alongside beauty.")
            self.mist_aov = QtWidgets.QCheckBox("Mist AOV")
            self.mist_aov.setToolTip("Author the reviewed camera-distance mist pass alongside beauty.")
            self.element_id_aov = QtWidgets.QCheckBox("Element ID AOV")
            self.element_id_aov.setToolTip("Author the standard integer coarse-face elementId pass alongside beauty.")
            self.volume_direct_aov = QtWidgets.QCheckBox("Volume Direct AOV")
            self.volume_direct_aov.setToolTip(
                "Author the reviewed direct volume light-transport pass alongside beauty."
            )
            self.volume_indirect_aov = QtWidgets.QCheckBox("Volume Indirect AOV")
            self.volume_indirect_aov.setToolTip(
                "Author the reviewed bounced volume light-transport pass alongside beauty."
            )
            self.ao_aov = QtWidgets.QCheckBox("Ambient Occlusion AOV")
            self.ao_aov.setToolTip(
                "Author the standard ambient-occlusion surface utility pass alongside beauty."
            )
            self.roughness_aov = QtWidgets.QCheckBox("Roughness AOV")
            self.roughness_aov.setToolTip(
                "Author the standard scalar roughness surface utility pass alongside beauty."
            )
            self.diffuse_direct_aov = QtWidgets.QCheckBox("Diffuse Direct AOV")
            self.diffuse_direct_aov.setToolTip("Author Cycles' direct diffuse light-transport pass.")
            self.diffuse_indirect_aov = QtWidgets.QCheckBox("Diffuse Indirect AOV")
            self.diffuse_indirect_aov.setToolTip("Author Cycles' indirect diffuse light-transport pass.")
            self.glossy_direct_aov = QtWidgets.QCheckBox("Glossy / Reflection Direct AOV")
            self.glossy_direct_aov.setToolTip("Author Cycles' direct glossy light-transport pass.")
            self.glossy_indirect_aov = QtWidgets.QCheckBox("Glossy / Reflection Indirect AOV")
            self.glossy_indirect_aov.setToolTip("Author Cycles' indirect glossy light-transport pass.")
            self.diffuse_color_aov = QtWidgets.QCheckBox("Diffuse Color Factor AOV")
            self.diffuse_color_aov.setToolTip("Author the diffuse color factor required to composite diffuse transport.")
            self.glossy_color_aov = QtWidgets.QCheckBox("Glossy Color Factor AOV")
            self.glossy_color_aov.setToolTip("Author the glossy color factor required to composite glossy transport.")
            self.cryptomatte_object_aov = QtWidgets.QCheckBox("Cryptomatte Object")
            self.cryptomatte_object_aov.setToolTip("Author the native Cycles object Cryptomatte RenderVar.")
            self.cryptomatte_material_aov = QtWidgets.QCheckBox("Cryptomatte Material")
            self.cryptomatte_material_aov.setToolTip("Author the native Cycles material Cryptomatte RenderVar.")
            self.cryptomatte_asset_aov = QtWidgets.QCheckBox("Cryptomatte Asset")
            self.cryptomatte_asset_aov.setToolTip(
                "Author the native Cycles asset Cryptomatte RenderVar, including explicit per-instance asset IDs."
            )
            self.cryptomatte_depth2_aov = QtWidgets.QCheckBox("Cryptomatte Extra Depth (4 IDs)")
            self.cryptomatte_depth2_aov.setToolTip(
                "Add a second float4 rank layer for each enabled Cryptomatte ID type."
            )
            self.albedo_aov = QtWidgets.QCheckBox("Albedo AOV (unsupported)")
            self.albedo_aov.setEnabled(False)
            self.albedo_aov.setToolTip("Named albedo/diffuse_color is excluded because its qualified witness is constant zero.")
            self.alpha_demo_lookdev_aovs = QtWidgets.QCheckBox("Alpha demo lookdev AOV preset")
            self.alpha_demo_lookdev_aovs.setChecked(True)
            self.alpha_demo_lookdev_aovs.setToolTip("Use the Alpha Demo Pack lookdev AOV preset for that button.")
            self.camera_prim_path = QtWidgets.QLineEdit("/cameras/cycles_camera")
            self.camera_projection = QtWidgets.QComboBox()
            self.camera_projection.addItem("Perspective", "perspective")
            self.camera_projection.addItem("Orthographic", "orthographic")
            self.focal_length = QtWidgets.QDoubleSpinBox()
            self.focal_length.setRange(1.0, 500.0)
            self.focal_length.setValue(50.0)
            self.camera_tx = QtWidgets.QDoubleSpinBox()
            self.camera_tx.setRange(-100000.0, 100000.0)
            self.camera_tx.setValue(0.0)
            self.camera_ty = QtWidgets.QDoubleSpinBox()
            self.camera_ty.setRange(-100000.0, 100000.0)
            self.camera_ty.setValue(1.35)
            self.camera_tz = QtWidgets.QDoubleSpinBox()
            self.camera_tz.setRange(-100000.0, 100000.0)
            self.camera_tz.setValue(8.5)
            self.camera_rx = QtWidgets.QDoubleSpinBox()
            self.camera_rx.setRange(-360.0, 360.0)
            self.camera_rx.setValue(-5.0)
            self.camera_ry = QtWidgets.QDoubleSpinBox()
            self.camera_ry.setRange(-360.0, 360.0)
            self.camera_ry.setValue(0.0)
            self.camera_rz = QtWidgets.QDoubleSpinBox()
            self.camera_rz.setRange(-360.0, 360.0)
            self.camera_rz.setValue(0.0)
            self.horizontal_aperture = QtWidgets.QDoubleSpinBox()
            self.horizontal_aperture.setRange(1.0, 100.0)
            self.horizontal_aperture.setValue(20.955)
            self.focus_distance = QtWidgets.QDoubleSpinBox()
            self.focus_distance.setRange(0.001, 100000.0)
            self.focus_distance.setValue(5.0)
            self.f_stop = QtWidgets.QDoubleSpinBox()
            self.f_stop.setRange(0.0, 128.0)
            self.f_stop.setValue(0.0)
            self.camera_exposure = QtWidgets.QDoubleSpinBox()
            self.camera_exposure.setRange(-20.0, 20.0)
            self.camera_exposure.setValue(0.0)
            if hasattr(self.camera_exposure, "setEnabled"):
                self.camera_exposure.setEnabled(False)
            if hasattr(self.camera_exposure, "setToolTip"):
                self.camera_exposure.setToolTip(
                    "Unsupported by the current HdCycles camera adapter; use Render Settings exposure instead."
                )
            self.clipping_near = QtWidgets.QDoubleSpinBox()
            self.clipping_near.setRange(0.001, 1000000.0)
            self.clipping_near.setValue(1.0)
            self.clipping_far = QtWidgets.QDoubleSpinBox()
            self.clipping_far.setRange(0.001, 1000000000.0)
            self.clipping_far.setValue(1000000.0)
            self.motion_blur_enabled = QtWidgets.QCheckBox("Motion blur")
            self.shutter_open = QtWidgets.QDoubleSpinBox()
            self.shutter_open.setRange(-10.0, 10.0)
            self.shutter_open.setValue(-0.25)
            self.shutter_close = QtWidgets.QDoubleSpinBox()
            self.shutter_close.setRange(-10.0, 10.0)
            self.shutter_close.setValue(0.25)

            self.light_type = QtWidgets.QComboBox()
            self.light_type.addItem("Distant", "distant")
            self.light_type.addItem("Sphere", "sphere")
            self.light_type.addItem("Dome", "dome")
            self.light_prim_path = QtWidgets.QLineEdit("/lights/cycles_key")
            self.light_intensity = QtWidgets.QDoubleSpinBox()
            self.light_intensity.setRange(0.0, 1000000.0)
            self.light_intensity.setValue(50.0)
            self.light_exposure = QtWidgets.QDoubleSpinBox()
            self.light_exposure.setRange(-20.0, 20.0)
            self.light_exposure.setValue(0.0)
            self.light_angle = QtWidgets.QDoubleSpinBox()
            self.light_angle.setRange(0.0, 90.0)
            self.light_angle.setValue(0.53)
            self.light_radius = QtWidgets.QDoubleSpinBox()
            self.light_radius.setRange(0.0, 100000.0)
            self.light_radius.setValue(0.5)
            self.light_color_r = QtWidgets.QDoubleSpinBox()
            self.light_color_r.setRange(0.0, 100.0)
            self.light_color_r.setSingleStep(0.1)
            self.light_color_r.setValue(1.0)
            self.light_color_g = QtWidgets.QDoubleSpinBox()
            self.light_color_g.setRange(0.0, 100.0)
            self.light_color_g.setSingleStep(0.1)
            self.light_color_g.setValue(1.0)
            self.light_color_b = QtWidgets.QDoubleSpinBox()
            self.light_color_b.setRange(0.0, 100.0)
            self.light_color_b.setSingleStep(0.1)
            self.light_color_b.setValue(1.0)
            self.light_texture_file = QtWidgets.QLineEdit("")
            self.material_path = QtWidgets.QLineEdit("/World/Looks/CyclesPreviewSurface")
            self.material_target = QtWidgets.QLineEdit("/World/*")
            self.material_texture_file = QtWidgets.QLineEdit("")
            self.material_color_r = QtWidgets.QDoubleSpinBox()
            self.material_color_r.setRange(0.0, 100.0)
            self.material_color_r.setSingleStep(0.1)
            self.material_color_r.setValue(0.8)
            self.material_color_g = QtWidgets.QDoubleSpinBox()
            self.material_color_g.setRange(0.0, 100.0)
            self.material_color_g.setSingleStep(0.1)
            self.material_color_g.setValue(0.8)
            self.material_color_b = QtWidgets.QDoubleSpinBox()
            self.material_color_b.setRange(0.0, 100.0)
            self.material_color_b.setSingleStep(0.1)
            self.material_color_b.setValue(0.8)
            self.material_emissive_r = QtWidgets.QDoubleSpinBox()
            self.material_emissive_r.setRange(0.0, 100.0)
            self.material_emissive_r.setSingleStep(0.1)
            self.material_emissive_r.setValue(0.0)
            self.material_emissive_g = QtWidgets.QDoubleSpinBox()
            self.material_emissive_g.setRange(0.0, 100.0)
            self.material_emissive_g.setSingleStep(0.1)
            self.material_emissive_g.setValue(0.0)
            self.material_emissive_b = QtWidgets.QDoubleSpinBox()
            self.material_emissive_b.setRange(0.0, 100.0)
            self.material_emissive_b.setSingleStep(0.1)
            self.material_emissive_b.setValue(0.0)
            self.material_roughness = QtWidgets.QDoubleSpinBox()
            self.material_roughness.setRange(0.0, 1.0)
            self.material_roughness.setSingleStep(0.05)
            self.material_roughness.setValue(0.5)
            self.material_metallic = QtWidgets.QDoubleSpinBox()
            self.material_metallic.setRange(0.0, 1.0)
            self.material_metallic.setSingleStep(0.05)
            self.material_metallic.setValue(0.0)
            self.material_opacity = QtWidgets.QDoubleSpinBox()
            self.material_opacity.setRange(0.0, 1.0)
            self.material_opacity.setSingleStep(0.05)
            self.material_opacity.setValue(1.0)
            self.status = QtWidgets.QLabel("")
            self.status.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            self.workspace_status = QtWidgets.QLabel("")
            self.workspace_status.setWordWrap(True)
            self.workspace_status.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            self._apply_in_progress = False

            create_render_setup_button = QtWidgets.QPushButton("Create Cycles Render Target")
            create_render_setup_button.clicked.connect(self._create_control_center_render_setup)
            create_pbr_material_button = QtWidgets.QPushButton("Create Cycles Material")
            create_pbr_material_button.clicked.connect(self._create_control_center_pbr_material)
            apply_button = QtWidgets.QPushButton("Apply to Solaris")
            apply_button.clicked.connect(self._request_apply)
            focus_selected_button = QtWidgets.QPushButton("Focus Selected Prim")
            focus_selected_button.clicked.connect(self._focus_selected_prim)
            focus_selected_button.setToolTip(
                "Set the Cycles Camera LOP focus distance from one selected USD prim. Apply to Solaris first."
            )
            focus_picker_button = QtWidgets.QPushButton("Pick Focus in Viewport")
            focus_picker_button.clicked.connect(self._activate_focus_picker)
            focus_picker_button.setToolTip("Click visible Solaris geometry to set camera focus distance.")
            open_ipr_button = QtWidgets.QPushButton("Start IPR")
            open_ipr_button.clicked.connect(self._start_workspace_ipr)
            device_restart_button = QtWidgets.QPushButton("Apply / Restart IPR")
            device_restart_button.clicked.connect(self._request_device_restart)
            device_restart_button.setToolTip(
                "Author the selected device and exact affinity, verify stage readback, then perform a "
                "restart-mediated device change. This is not an in-place hot switch."
            )
            ipr_pause_button = QtWidgets.QPushButton("Pause")
            ipr_pause_button.clicked.connect(lambda *_args: self._set_workspace_ipr_paused(True))
            ipr_resume_button = QtWidgets.QPushButton("Resume")
            ipr_resume_button.clicked.connect(lambda *_args: self._set_workspace_ipr_paused(False))
            ipr_stop_button = QtWidgets.QPushButton("Stop")
            ipr_stop_button.clicked.connect(self._stop_workspace_ipr)
            ipr_refresh_button = QtWidgets.QPushButton("Refresh")
            ipr_refresh_button.clicked.connect(self._refresh_workspace_active_device)
            self.workspace_start_button = open_ipr_button
            self.workspace_pause_button = ipr_pause_button
            self.workspace_resume_button = ipr_resume_button
            self.workspace_stop_button = ipr_stop_button
            self.workspace_refresh_button = ipr_refresh_button
            queue_button = QtWidgets.QPushButton("Queue Render")
            queue_button.clicked.connect(self._queue)
            refresh_queue_button = QtWidgets.QPushButton("Refresh Queue Status")
            refresh_queue_button.clicked.connect(self._refresh_queue_status)
            run_next_button = QtWidgets.QPushButton("Run Next")
            run_next_button.clicked.connect(self._run_next)
            run_all_button = QtWidgets.QPushButton("Run All")
            run_all_button.clicked.connect(self._run_all)
            pause_button = QtWidgets.QPushButton("Pause Queue")
            pause_button.clicked.connect(self._pause_queue)
            resume_button = QtWidgets.QPushButton("Resume Queue")
            resume_button.clicked.connect(self._resume_queue)
            cancel_button = QtWidgets.QPushButton("Cancel Pending")
            cancel_button.clicked.connect(self._cancel_pending)
            cancel_active_button = QtWidgets.QPushButton("Cancel Active")
            cancel_active_button.clicked.connect(self._cancel_active)
            restart_button = QtWidgets.QPushButton("Restart Finished")
            restart_button.clicked.connect(self._restart_finished)
            requeue_failed_button = QtWidgets.QPushButton("Requeue Failed")
            requeue_failed_button.clicked.connect(self._requeue_failed)
            clear_pending_button = QtWidgets.QPushButton("Clear Pending")
            clear_pending_button.clicked.connect(self._clear_pending)
            clear_completed_button = QtWidgets.QPushButton("Clear Completed")
            clear_completed_button.clicked.connect(self._clear_completed)
            clear_failed_button = QtWidgets.QPushButton("Clear Failed")
            clear_failed_button.clicked.connect(self._clear_failed)
            clear_button = QtWidgets.QPushButton("Clear Finished")
            clear_button.clicked.connect(self._clear_finished)
            copy_manifest_button = QtWidgets.QPushButton("Copy Queue Manifest")
            copy_manifest_button.clicked.connect(self._copy_queue_manifest)
            open_output_folder_button = QtWidgets.QPushButton("Open Output Folder")
            open_output_folder_button.clicked.connect(self._open_output_folder)
            open_latest_output_button = QtWidgets.QPushButton("Open Latest Output")
            open_latest_output_button.clicked.connect(self._open_latest_output)
            create_pighead_button = QtWidgets.QPushButton("Create Pig Head Demo")
            create_pighead_button.clicked.connect(self._create_native_sop_pighead)
            render_pighead_button = QtWidgets.QPushButton("Render Pig Head Demo")
            render_pighead_button.clicked.connect(self._render_native_sop_pighead)
            queue_pighead_button = QtWidgets.QPushButton("Queue Pig Head")
            queue_pighead_button.clicked.connect(self._queue_native_sop_pighead)
            create_gallery_button = QtWidgets.QPushButton("Create SOP Gallery")
            create_gallery_button.clicked.connect(self._create_native_sop_gallery)
            render_gallery_button = QtWidgets.QPushButton("Render SOP Gallery")
            render_gallery_button.clicked.connect(self._render_native_sop_gallery)
            queue_gallery_button = QtWidgets.QPushButton("Queue SOP Gallery")
            queue_gallery_button.clicked.connect(self._queue_native_sop_gallery)
            queue_demo_pack_button = QtWidgets.QPushButton("Queue Demo Pack")
            queue_demo_pack_button.clicked.connect(self._queue_native_sop_demo_pack)
            queue_alpha_demo_pack_button = QtWidgets.QPushButton("Queue Alpha Demo Pack")
            queue_alpha_demo_pack_button.clicked.connect(self._queue_alpha_demo_pack)
            inspect_delegate_button = QtWidgets.QPushButton("Inspect Delegate")
            inspect_delegate_button.clicked.connect(self._inspect_delegate)

            def add_shortcut(button: Any, shortcut: str) -> None:
                if hasattr(button, "setShortcut"):
                    button.setShortcut(shortcut)
                if hasattr(button, "setToolTip"):
                    button.setToolTip(f"{button.text()} ({shortcut})")

            add_shortcut(apply_button, "Ctrl+Return")
            add_shortcut(open_ipr_button, "Ctrl+I")
            add_shortcut(queue_button, "Ctrl+Shift+Q")
            add_shortcut(run_next_button, "Ctrl+R")
            add_shortcut(run_all_button, "Ctrl+Shift+R")
            add_shortcut(cancel_active_button, "Ctrl+.")

            def make_button_row(*buttons: Any) -> Any:
                row = QtWidgets.QHBoxLayout()
                for button in buttons:
                    row.addWidget(button)
                row.addStretch(1)
                return row

            def make_group(title: str, form: Any) -> Any:
                group = QtWidgets.QGroupBox(title)
                group.setLayout(form)
                return group

            def make_page(*items: Any) -> Any:
                body = QtWidgets.QWidget()
                page_layout = QtWidgets.QVBoxLayout()
                layout_type = getattr(QtWidgets, "QLayout", None)
                for item in items:
                    if layout_type is not None and isinstance(item, layout_type):
                        page_layout.addLayout(item)
                    else:
                        page_layout.addWidget(item)
                page_layout.addStretch(1)
                body.setLayout(page_layout)
                scroll = QtWidgets.QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setWidget(body)
                return scroll

            workspace_device_form = QtWidgets.QFormLayout()
            workspace_device_form.addRow("Device", self.device)
            workspace_device_form.addRow("GPU affinity", self.device_id)
            workspace_header_layout = QtWidgets.QVBoxLayout()
            workspace_header_layout.addLayout(workspace_device_form)
            workspace_header_layout.addLayout(
                make_button_row(device_restart_button, open_ipr_button)
            )
            workspace_header_layout.addLayout(
                make_button_row(ipr_pause_button, ipr_resume_button, ipr_stop_button, ipr_refresh_button)
            )
            workspace_header_layout.addWidget(self.workspace_status)
            workspace_header = make_group("Cycles IPR", workspace_header_layout)

            demo_form = QtWidgets.QFormLayout()
            self.demo_scene_preset = QtWidgets.QComboBox()
            self.demo_scene_preset.addItem("Pig Head", "pighead")
            self.demo_scene_preset.addItem("SOP Gallery", "gallery")
            self.demo_scene_preset.addItem("Alpha Demo Pack", "alpha_demo_pack")
            self.resolution_preset = QtWidgets.QComboBox()
            self.resolution_preset.addItem("Custom", "custom")
            self.resolution_preset.addItem("640 x 360", "640x360")
            self.resolution_preset.addItem("1280 x 720", "1280x720")
            self.sample_preset = QtWidgets.QComboBox()
            self.sample_preset.addItem("Custom", "custom")
            self.sample_preset.addItem("Fast preview", 12)
            self.sample_preset.addItem("IPR capped", 32)
            self.quick_aov_preset = QtWidgets.QComboBox()
            self.quick_aov_preset.addItem("Lookdev", "lookdev")
            self.quick_aov_preset.addItem("Beauty only", "beauty")
            self.quick_aov_preset.addItem("Beauty + depth", "beauty_depth")
            self.quick_aov_preset.addItem("Beauty + alpha", "beauty_alpha")
            self.quick_aov_preset.addItem("Beauty + emission", "beauty_emission")
            self.quick_aov_preset.addItem("Beauty + Utility IDs", "beauty_utility_ids")
            self.quick_aov_preset.addItem("Beauty + Volume Transport", "beauty_volume_transport")
            self.quick_aov_preset.addItem("Beauty + Surface Utilities", "beauty_surface_utilities")
            self.quick_aov_preset.addItem("Lighting breakdown", "lighting")
            self.quick_aov_preset.addItem("Cryptomatte IDs", "cryptomatte")
            self.quick_aov_preset.addItem("Cryptomatte IDs (Depth 2)", "cryptomatte_depth2")
            self.quick_aov_preset.addItem("Custom", "custom")
            demo_form.addRow("Demo scene preset", self.demo_scene_preset)
            demo_form.addRow("Resolution preset", self.resolution_preset)
            demo_form.addRow("Sample preset", self.sample_preset)
            demo_form.addRow("AOV preset", self.quick_aov_preset)
            setup_actions = QtWidgets.QFormLayout()
            setup_actions.addRow("Renderer", create_render_setup_button)
            setup_actions.addRow("Material", create_pbr_material_button)
            quick_page = make_page(
                make_group("Create", setup_actions),
                make_group("Guided Demo", demo_form),
                make_button_row(create_pighead_button, create_gallery_button, apply_button),
                make_button_row(render_pighead_button, render_gallery_button),
                make_button_row(queue_pighead_button, queue_gallery_button, queue_demo_pack_button),
                make_button_row(queue_alpha_demo_pack_button, run_all_button, refresh_queue_button),
            )

            queue_page = make_page(
                make_group("Queue", QtWidgets.QFormLayout()),
                make_button_row(queue_button, run_next_button, run_all_button),
                make_button_row(pause_button, resume_button, refresh_queue_button),
                make_button_row(cancel_button, cancel_active_button, restart_button, clear_button),
                make_button_row(requeue_failed_button, clear_pending_button, clear_completed_button, clear_failed_button),
                make_button_row(copy_manifest_button, open_output_folder_button, open_latest_output_button),
            )

            render_form = QtWidgets.QFormLayout()
            render_form.addRow("Output EXR", self.output_path)
            render_form.addRow("Width", self.width)
            render_form.addRow("Height", self.height)
            render_form.addRow("Start frame", self.start_frame)
            render_form.addRow("End frame", self.end_frame)
            render_form.addRow("Frame increment", self.frame_increment)
            render_form.addRow("", self.render_now)
            kernel_quality_form = QtWidgets.QFormLayout()
            kernel_quality_form.addRow("Samples", self.sample_count)
            kernel_quality_form.addRow("Time limit (seconds)", self.time_limit)
            kernel_quality_form.addRow("Sample offset", self.sample_offset)
            kernel_quality_form.addRow("Max bounces", self.max_bounces)
            kernel_quality_form.addRow("", self.use_direct_light)
            ray_depth_form = QtWidgets.QFormLayout()
            ray_depth_form.addRow("Diffuse", self.max_diffuse_bounces)
            ray_depth_form.addRow("Glossy", self.max_glossy_bounces)
            ray_depth_form.addRow("Transmission", self.max_transmission_bounces)
            ray_depth_form.addRow("Volume", self.max_volume_bounces)
            ray_depth_form.addRow("Transparent", self.transparent_max_bounces)
            noise_form = QtWidgets.QFormLayout()
            noise_form.addRow("", self.denoise)
            noise_form.addRow("Start sample", self.denoise_start_sample)
            adaptive_form = QtWidgets.QFormLayout()
            adaptive_form.addRow("", self.adaptive_sampling)
            adaptive_form.addRow("Noise threshold", self.adaptive_threshold)
            adaptive_form.addRow("Minimum samples", self.adaptive_min_samples)
            render_page = make_page(
                make_group("Render Output", render_form),
                make_group("Kernel Quality", kernel_quality_form),
                make_group("Ray Depth", ray_depth_form),
                make_group("Noise Control", noise_form),
                make_group("Adaptive Sampling", adaptive_form),
            )

            camera_form = QtWidgets.QFormLayout()
            camera_form.addRow("Camera prim", self.camera_prim_path)
            camera_form.addRow("Camera projection", self.camera_projection)
            camera_form.addRow("Focal length", self.focal_length)
            camera_form.addRow("Camera TX", self.camera_tx)
            camera_form.addRow("Camera TY", self.camera_ty)
            camera_form.addRow("Camera TZ", self.camera_tz)
            camera_form.addRow("Camera RX", self.camera_rx)
            camera_form.addRow("Camera RY", self.camera_ry)
            camera_form.addRow("Camera RZ", self.camera_rz)
            camera_form.addRow("Horizontal aperture", self.horizontal_aperture)
            camera_form.addRow("Focus distance", self.focus_distance)
            camera_form.addRow("F-stop", self.f_stop)
            camera_form.addRow("Camera exposure (unsupported)", self.camera_exposure)
            camera_form.addRow("Clip near", self.clipping_near)
            camera_form.addRow("Clip far", self.clipping_far)
            camera_form.addRow("", self.motion_blur_enabled)
            camera_form.addRow("Shutter open", self.shutter_open)
            camera_form.addRow("Shutter close", self.shutter_close)
            camera_page = make_page(
                make_group("Camera", camera_form),
                make_button_row(focus_selected_button, focus_picker_button),
            )

            lighting_form = QtWidgets.QFormLayout()
            lighting_form.addRow("Light type", self.light_type)
            lighting_form.addRow("Light prim", self.light_prim_path)
            lighting_form.addRow("Light intensity", self.light_intensity)
            lighting_form.addRow("Light exposure", self.light_exposure)
            lighting_form.addRow("Light angle", self.light_angle)
            lighting_form.addRow("Light radius", self.light_radius)
            lighting_form.addRow("Light color R", self.light_color_r)
            lighting_form.addRow("Light color G", self.light_color_g)
            lighting_form.addRow("Light color B", self.light_color_b)
            lighting_form.addRow("Dome texture file", self.light_texture_file)
            lighting_page = make_page(make_group("Lighting", lighting_form))

            material_form = QtWidgets.QFormLayout()
            self.material_preset = QtWidgets.QComboBox()
            self.material_preset.addItem("Custom", "custom")
            self.material_preset.addItem("Matte preview", "matte_preview")
            self.material_preset.addItem("Emission witness", "emission_witness")
            material_form.addRow("Material preset", self.material_preset)
            material_form.addRow("Material path", self.material_path)
            material_form.addRow("Material target", self.material_target)
            material_form.addRow("Base color texture", self.material_texture_file)
            material_form.addRow("Base color R", self.material_color_r)
            material_form.addRow("Base color G", self.material_color_g)
            material_form.addRow("Base color B", self.material_color_b)
            material_form.addRow("Emission R", self.material_emissive_r)
            material_form.addRow("Emission G", self.material_emissive_g)
            material_form.addRow("Emission B", self.material_emissive_b)
            material_form.addRow("Roughness", self.material_roughness)
            material_form.addRow("Metallic", self.material_metallic)
            material_form.addRow("Opacity", self.material_opacity)
            material_page = make_page(make_group("Materials", material_form))

            aov_form = QtWidgets.QFormLayout()
            self.aov_preset = QtWidgets.QComboBox()
            self.aov_preset.addItem("Lookdev", "lookdev")
            self.aov_preset.addItem("Beauty only", "beauty")
            self.aov_preset.addItem("Beauty + depth", "beauty_depth")
            self.aov_preset.addItem("Beauty + alpha", "beauty_alpha")
            self.aov_preset.addItem("Beauty + emission", "beauty_emission")
            self.aov_preset.addItem("Beauty + Utility IDs", "beauty_utility_ids")
            self.aov_preset.addItem("Beauty + Volume Transport", "beauty_volume_transport")
            self.aov_preset.addItem("Beauty + Surface Utilities", "beauty_surface_utilities")
            self.aov_preset.addItem("Lighting breakdown", "lighting")
            self.aov_preset.addItem("Cryptomatte IDs", "cryptomatte")
            self.aov_preset.addItem("Cryptomatte IDs (Depth 2)", "cryptomatte_depth2")
            self.aov_preset.addItem("Custom", "custom")
            aov_form.addRow("AOV preset", self.aov_preset)
            aov_form.addRow("", self.depth_aov)
            aov_form.addRow("", self.alpha_aov)
            aov_form.addRow("", self.normal_aov)
            aov_form.addRow("", self.position_aov)
            aov_form.addRow("", self.emission_aov)
            aov_form.addRow("", self.sample_count_aov)
            aov_form.addRow("", self.motion_aov)
            aov_form.addRow("", self.uv_aov)
            aov_form.addRow("", self.background_aov)
            aov_form.addRow("", self.mist_aov)
            aov_form.addRow("", self.element_id_aov)
            aov_form.addRow("", self.volume_direct_aov)
            aov_form.addRow("", self.volume_indirect_aov)
            aov_form.addRow("", self.ao_aov)
            aov_form.addRow("", self.roughness_aov)
            aov_form.addRow("", self.diffuse_direct_aov)
            aov_form.addRow("", self.diffuse_indirect_aov)
            aov_form.addRow("", self.glossy_direct_aov)
            aov_form.addRow("", self.glossy_indirect_aov)
            aov_form.addRow("", self.diffuse_color_aov)
            aov_form.addRow("", self.glossy_color_aov)
            aov_form.addRow("", self.cryptomatte_object_aov)
            aov_form.addRow("", self.cryptomatte_material_aov)
            aov_form.addRow("", self.cryptomatte_asset_aov)
            aov_form.addRow("", self.cryptomatte_depth2_aov)
            aov_form.addRow("", self.albedo_aov)
            aov_form.addRow("", self.alpha_demo_lookdev_aovs)
            aov_page = make_page(make_group("AOVs / Outputs", aov_form))

            diagnostics_form = QtWidgets.QFormLayout()
            self.diagnostics_note = QtWidgets.QLabel("Package/runtime provenance and crash-log delta appear in status output.")
            self.diagnostics_note.setWordWrap(True)
            diagnostics_form.addRow("Diagnostics", self.diagnostics_note)
            diagnostics_page = make_page(
                make_group("Advanced / Diagnostics", diagnostics_form),
                make_button_row(inspect_delegate_button),
            )

            self.tabs = QtWidgets.QTabWidget()
            self.tabs.addTab(quick_page, "Setup")
            self.tabs.addTab(render_page, "Render")
            self.tabs.addTab(camera_page, "Camera")
            self.tabs.addTab(lighting_page, "Lights")
            self.tabs.addTab(material_page, "Materials")
            self.tabs.addTab(aov_page, "AOVs")
            self.tabs.addTab(queue_page, "Queue")
            self.tabs.addTab(diagnostics_page, "Diagnostics")
            self.tabs.setCurrentIndex(0)

            layout = QtWidgets.QVBoxLayout()
            layout.addWidget(workspace_header)
            layout.addWidget(self.tabs)
            layout.addWidget(self.status)
            self.setLayout(layout)
            self.resolution_preset.currentIndexChanged.connect(lambda *_args: self._apply_resolution_preset())
            self.sample_preset.currentIndexChanged.connect(lambda *_args: self._apply_sample_preset())
            self.quick_aov_preset.currentIndexChanged.connect(lambda *_args: self._apply_aov_preset(self.quick_aov_preset))
            self.aov_preset.currentIndexChanged.connect(lambda *_args: self._apply_aov_preset(self.aov_preset))
            self.material_preset.currentIndexChanged.connect(lambda *_args: self._apply_material_preset())
            self._refresh_workspace_state()

        def _apply_resolution_preset(self) -> None:
            preset = self.resolution_preset.currentData()
            if preset == "640x360":
                self.width.setValue(640)
                self.height.setValue(360)
            elif preset == "1280x720":
                self.width.setValue(1280)
                self.height.setValue(720)

        def _refresh_device_affinity(self, selected: str = "") -> None:
            device = _combo_value(self.device)
            self.device_id.blockSignals(True)
            self.device_id.clear()
            self.device_id.addItem("All available GPUs", "")
            for label, device_id in discover_device_affinities(device):
                self.device_id.addItem(label, device_id)
            selected = selected.strip()
            index = self.device_id.findData(selected)
            if selected and index < 0:
                self.device_id.addItem(f"Saved: {selected}", selected)
                index = self.device_id.count() - 1
            self.device_id.setCurrentIndex(max(index, 0))
            self.device_id.setEnabled(device != "CPU" and ":" not in device and "+" not in device)
            self.device_id.blockSignals(False)

        def _render_setup_node(self) -> Any:
            import hou

            node = hou.node("/stage/cycles_render_setup")
            if node is None:
                node = create_cycles_render_setup(hou_module=hou, show_message=False).node
            return node

        def _sync_workspace_device_to_setup(self) -> Any:
            from cycles_houdini import render_setup

            node = self._render_setup_node()
            node.parm("cycles_device").set(_combo_value(self.device) or "CPU")
            node.parm("cycles_device_id").set(_combo_value(self.device_id))
            render_setup.sync_device_id_for_backend(node)
            return node

        def _refresh_workspace_state(self) -> None:
            state = current_workspace_header_state()
            device_index = self.device.findData(state.device)
            if device_index >= 0:
                self.device.blockSignals(True)
                self.device.setCurrentIndex(device_index)
                self.device.blockSignals(False)
            self._refresh_device_affinity(state.device_id)
            requested = state.device or "DEFAULT"
            affinity = state.device_id or "all compatible devices"
            proof = state.proof or "not yet verified by the renderer"
            telemetry = state.telemetry or "no live GPU telemetry"
            proof_label = "Active" if state.ipr_active else "Last verified"
            telemetry_label = "Live" if state.ipr_active else "Last sample"
            self.workspace_start_button.setEnabled(not state.ipr_active)
            self.workspace_pause_button.setEnabled(state.ipr_active and not state.ipr_paused)
            self.workspace_resume_button.setEnabled(state.ipr_active and state.ipr_paused)
            self.workspace_stop_button.setEnabled(state.ipr_active)
            self.workspace_refresh_button.setEnabled(state.ipr_active)
            self.workspace_status.setText(
                f"Requested: {requested} / {affinity}\n"
                f"State: {state.status}\n"
                f"{proof_label}: {_compact_active_device_proof(proof)}\n"
                f"{telemetry_label}: {_compact_runtime_telemetry(telemetry)}"
            )
            if hasattr(self.workspace_status, "setToolTip"):
                self.workspace_status.setToolTip(
                    f"{proof_label} device proof: {proof}\n{telemetry_label} telemetry: {telemetry}"
                )

        def _start_workspace_ipr(self) -> None:
            try:
                from cycles_houdini import render_setup

                result = render_setup.start_ipr(
                    self._sync_workspace_device_to_setup(), restart=False
                )
                self._set_ipr_status(result)
            except Exception as exc:
                self.status.setText(f"Cycles IPR failed: {exc}")
            finally:
                self._refresh_workspace_state()

        def _set_workspace_ipr_paused(self, paused: bool) -> None:
            try:
                from cycles_houdini import render_setup

                actual = render_setup.set_ipr_paused(self._render_setup_node(), paused=paused)
                self.status.setText("Cycles IPR paused." if actual else "Cycles IPR resumed.")
            except Exception as exc:
                self.status.setText(f"Cycles IPR {'pause' if paused else 'resume'} failed: {exc}")
            finally:
                self._refresh_workspace_state()

        def _stop_workspace_ipr(self) -> None:
            try:
                from cycles_houdini import render_setup

                selected = render_setup.cancel_ipr(self._render_setup_node())
                self.status.setText(f"Cycles IPR stopped; Scene Viewer: {selected}")
            except Exception as exc:
                self.status.setText(f"Cycles IPR stop failed: {exc}")
            finally:
                self._refresh_workspace_state()

        def _refresh_workspace_active_device(self) -> None:
            try:
                from cycles_houdini import render_setup

                proof = render_setup.refresh_active_device_proof(self._render_setup_node())
                self.status.setText(f"Active Cycles device: {proof}")
            except Exception as exc:
                self.status.setText(f"Active Cycles device refresh failed: {exc}")
            finally:
                self._refresh_workspace_state()

        def _apply_sample_preset(self) -> None:
            preset = self.sample_preset.currentData()
            if isinstance(preset, int):
                self.sample_count.setValue(preset)

        def _apply_aov_preset(self, combo: Any) -> None:
            preset = combo.currentData()
            mapping = {
                "lookdev": ("depth", "normal", "position", "emission"),
                "beauty": (),
                "beauty_depth": ("depth",),
                "beauty_alpha": ("alpha",),
                "beauty_emission": ("emission",),
                "beauty_utility_ids": (
                    "motion",
                    "uv",
                    "background",
                    "mist",
                    "element_id",
                ),
                "beauty_volume_transport": (
                    "volume_direct",
                    "volume_indirect",
                ),
                "beauty_surface_utilities": (
                    "ao",
                    "roughness",
                ),
                "lighting": (
                    "diffuse_direct",
                    "diffuse_indirect",
                    "glossy_direct",
                    "glossy_indirect",
                    "diffuse_color",
                    "glossy_color",
                ),
                "cryptomatte": (
                    "cryptomatte_object",
                    "cryptomatte_material",
                    "cryptomatte_asset",
                ),
                "cryptomatte_depth2": (
                    "cryptomatte_object",
                    "cryptomatte_material",
                    "cryptomatte_asset",
                    "cryptomatte_depth2",
                ),
            }
            if preset not in mapping:
                return
            enabled = set(mapping[preset])
            self.depth_aov.setChecked("depth" in enabled)
            self.alpha_aov.setChecked("alpha" in enabled)
            self.normal_aov.setChecked("normal" in enabled)
            self.position_aov.setChecked("position" in enabled)
            self.emission_aov.setChecked("emission" in enabled)
            self.sample_count_aov.setChecked("sample_count" in enabled)
            self.motion_aov.setChecked("motion" in enabled)
            self.uv_aov.setChecked("uv" in enabled)
            self.background_aov.setChecked("background" in enabled)
            self.mist_aov.setChecked("mist" in enabled)
            self.element_id_aov.setChecked("element_id" in enabled)
            self.volume_direct_aov.setChecked("volume_direct" in enabled)
            self.volume_indirect_aov.setChecked("volume_indirect" in enabled)
            self.ao_aov.setChecked("ao" in enabled)
            self.roughness_aov.setChecked("roughness" in enabled)
            self.diffuse_direct_aov.setChecked("diffuse_direct" in enabled)
            self.diffuse_indirect_aov.setChecked("diffuse_indirect" in enabled)
            self.glossy_direct_aov.setChecked("glossy_direct" in enabled)
            self.glossy_indirect_aov.setChecked("glossy_indirect" in enabled)
            self.diffuse_color_aov.setChecked("diffuse_color" in enabled)
            self.glossy_color_aov.setChecked("glossy_color" in enabled)
            self.cryptomatte_object_aov.setChecked("cryptomatte_object" in enabled)
            self.cryptomatte_material_aov.setChecked("cryptomatte_material" in enabled)
            self.cryptomatte_asset_aov.setChecked("cryptomatte_asset" in enabled)
            self.cryptomatte_depth2_aov.setChecked("cryptomatte_depth2" in enabled)
            self.albedo_aov.setChecked(False)

        def _apply_material_preset(self) -> None:
            preset = self.material_preset.currentData()
            if preset == "matte_preview":
                self.material_texture_file.setText("")
                self.material_color_r.setValue(0.8)
                self.material_color_g.setValue(0.8)
                self.material_color_b.setValue(0.8)
                self.material_emissive_r.setValue(0.0)
                self.material_emissive_g.setValue(0.0)
                self.material_emissive_b.setValue(0.0)
                self.material_roughness.setValue(0.5)
                self.material_metallic.setValue(0.0)
                self.material_opacity.setValue(1.0)
            elif preset == "emission_witness":
                self.material_texture_file.setText("")
                self.material_color_r.setValue(0.2)
                self.material_color_g.setValue(0.2)
                self.material_color_b.setValue(0.2)
                self.material_emissive_r.setValue(1.0)
                self.material_emissive_g.setValue(0.25)
                self.material_emissive_b.setValue(0.0)
                self.material_roughness.setValue(0.35)
                self.material_metallic.setValue(0.0)
                self.material_opacity.setValue(1.0)

        def _render_values(self) -> RenderControlsValues:
            sample_count = self.sample_count.value()
            aov_names = ["beauty"]
            if self.depth_aov.isChecked():
                aov_names.append("depth")
            if self.alpha_aov.isChecked():
                aov_names.append("alpha")
            if self.normal_aov.isChecked():
                aov_names.append("normal")
            if self.position_aov.isChecked():
                aov_names.append("position")
            if self.emission_aov.isChecked():
                aov_names.append("emission")
            if self.sample_count_aov.isChecked():
                aov_names.append("sample_count")
            if self.motion_aov.isChecked():
                aov_names.append("motion")
            if self.uv_aov.isChecked():
                aov_names.append("uv")
            if self.background_aov.isChecked():
                aov_names.append("background")
            if self.mist_aov.isChecked():
                aov_names.append("mist")
            if self.element_id_aov.isChecked():
                aov_names.append("element_id")
            if self.volume_direct_aov.isChecked():
                aov_names.append("volume_direct")
            if self.volume_indirect_aov.isChecked():
                aov_names.append("volume_indirect")
            if self.ao_aov.isChecked():
                aov_names.append("ao")
            if self.roughness_aov.isChecked():
                aov_names.append("roughness")
            if self.diffuse_direct_aov.isChecked():
                aov_names.append("diffuse_direct")
            if self.diffuse_indirect_aov.isChecked():
                aov_names.append("diffuse_indirect")
            if self.glossy_direct_aov.isChecked():
                aov_names.append("glossy_direct")
            if self.glossy_indirect_aov.isChecked():
                aov_names.append("glossy_indirect")
            if self.diffuse_color_aov.isChecked():
                aov_names.append("diffuse_color")
            if self.glossy_color_aov.isChecked():
                aov_names.append("glossy_color")
            if self.cryptomatte_object_aov.isChecked():
                aov_names.append("cryptomatte_object")
                if self.cryptomatte_depth2_aov.isChecked():
                    aov_names.append("cryptomatte_object01")
            if self.cryptomatte_material_aov.isChecked():
                aov_names.append("cryptomatte_material")
                if self.cryptomatte_depth2_aov.isChecked():
                    aov_names.append("cryptomatte_material01")
            if self.cryptomatte_asset_aov.isChecked():
                aov_names.append("cryptomatte_asset")
                if self.cryptomatte_depth2_aov.isChecked():
                    aov_names.append("cryptomatte_asset01")
            return RenderControlsValues(
                output_path=self.output_path.text().strip() or artist_tools.DEFAULT_OUTPUT,
                width=self.width.value(),
                height=self.height.value(),
                start_frame=self.start_frame.value(),
                end_frame=self.end_frame.value(),
                frame_increment=self.frame_increment.value(),
                sample_count=sample_count if sample_count > 0 else None,
                time_limit=self.time_limit.value(),
                sample_offset=self.sample_offset.value(),
                max_bounces=self.max_bounces.value(),
                max_diffuse_bounces=self.max_diffuse_bounces.value(),
                max_glossy_bounces=self.max_glossy_bounces.value(),
                max_transmission_bounces=self.max_transmission_bounces.value(),
                max_volume_bounces=self.max_volume_bounces.value(),
                transparent_max_bounces=self.transparent_max_bounces.value(),
                use_direct_light=self.use_direct_light.isChecked(),
                aov_names=tuple(aov_names),
                device=_combo_value(self.device),
                device_id=_combo_value(self.device_id),
                denoise=self.denoise.isChecked(),
                denoise_start_sample=self.denoise_start_sample.value(),
                adaptive_sampling=self.adaptive_sampling.isChecked(),
                adaptive_threshold=self.adaptive_threshold.value(),
                adaptive_min_samples=self.adaptive_min_samples.value(),
                render_now=self.render_now.isChecked(),
            )

        def _demo_render_kwargs(self) -> dict[str, Any]:
            values = self._render_values()
            return {
                "output_path": values.output_path,
                "resolution": (values.width, values.height),
                "samples": values.sample_count,
                "aov_names": values.aov_names,
            }

        def _alpha_demo_render_kwargs(self) -> dict[str, Any]:
            kwargs = self._demo_render_kwargs()
            aov_names = kwargs.get("aov_names")
            lookdev_aovs = queue_controls.ALPHA_DEMO_AOV_PRESETS.get("lookdev", ())
            if self.alpha_demo_lookdev_aovs.isChecked() or set(aov_names or ()) == set(lookdev_aovs):
                kwargs.pop("aov_names", None)
            return kwargs

        def _pighead_demo_kwargs(self) -> dict[str, Any]:
            kwargs = self._demo_render_kwargs()
            scene_values = self._scene_values()
            material = scene_values.material or MaterialControlsValues()
            light = scene_values.light or LightControlsValues()
            camera = scene_values.camera or CameraControlsValues()
            kwargs.update(
                {
                "material_base_color": material.diffuse_color,
                "material_path": material.material_path,
                "material_target_prim": material.target_prim_pattern,
                "material_roughness": material.roughness,
                "material_metallic": material.metallic,
                "material_opacity": material.opacity,
                "material_emissive_color": material.emissive_color,
                "light_prim_path": light.prim_path,
                "light_intensity": light.intensity,
                "camera_prim_path": camera.prim_path,
                "camera_translate": camera.translate,
                "camera_rotate": camera.rotate,
                "camera_focal_length": camera.focal_length,
                }
            )
            return kwargs

        def _scene_values(self) -> SceneControlsValues:
            return SceneControlsValues(
                render=self._render_values(),
                camera=CameraControlsValues(
                    prim_path=self.camera_prim_path.text().strip() or "/cameras/cycles_camera",
                    projection=self.camera_projection.currentData() or "perspective",
                    focal_length=self.focal_length.value(),
                    translate=(self.camera_tx.value(), self.camera_ty.value(), self.camera_tz.value()),
                    rotate=(self.camera_rx.value(), self.camera_ry.value(), self.camera_rz.value()),
                    horizontal_aperture=self.horizontal_aperture.value(),
                    focus_distance=self.focus_distance.value(),
                    f_stop=self.f_stop.value(),
                    exposure=self.camera_exposure.value(),
                    clipping_near=self.clipping_near.value(),
                    clipping_far=self.clipping_far.value(),
                    motion_blur_enabled=self.motion_blur_enabled.isChecked(),
                    shutter_open=self.shutter_open.value(),
                    shutter_close=self.shutter_close.value(),
                ),
                light=LightControlsValues(
                    prim_path=self.light_prim_path.text().strip() or "/lights/cycles_key",
                    light_type=self.light_type.currentData() or "distant",
                    intensity=self.light_intensity.value(),
                    exposure=self.light_exposure.value(),
                    angle=self.light_angle.value(),
                    radius=self.light_radius.value(),
                    color=(
                        self.light_color_r.value(),
                        self.light_color_g.value(),
                        self.light_color_b.value(),
                    ),
                    texture_file=self.light_texture_file.text().strip(),
                ),
                material=MaterialControlsValues(
                    material_path=self.material_path.text().strip() or "/World/Looks/CyclesPreviewSurface",
                    target_prim_pattern=self.material_target.text().strip() or "/World/*",
                    base_color_texture_file=self.material_texture_file.text().strip(),
                    diffuse_color=(
                        self.material_color_r.value(),
                        self.material_color_g.value(),
                        self.material_color_b.value(),
                    ),
                    emissive_color=(
                        self.material_emissive_r.value(),
                        self.material_emissive_g.value(),
                        self.material_emissive_b.value(),
                    ),
                    roughness=self.material_roughness.value(),
                    metallic=self.material_metallic.value(),
                    opacity=self.material_opacity.value(),
                ),
            )

        def _create_control_center_render_setup(self) -> None:
            try:
                target = create_control_center_render_setup()
                material = target.input(0) if target is not None else None
                self.status.setText(
                    "Cycles Render Target created\n"
                    f"Render Target: {target.path()}\n"
                    f"Cycles Material: {material.path() if material is not None else 'none'}"
                )
            except Exception as exc:
                self.status.setText(f"Cycles Render Target failed: {exc}")

        def _create_control_center_pbr_material(self) -> None:
            try:
                material = create_control_center_pbr_material()
                self.status.setText(
                    "Cycles Material created\n"
                    f"Material: {material.path()}\n"
                    "Use Edit Material Graph to enter the native Cycles node context."
                )
            except Exception as exc:
                self.status.setText(f"Cycles Material failed: {exc}")

        def _request_apply(self) -> None:
            if self._apply_in_progress:
                return
            values = self._scene_values()
            self._apply_in_progress = True
            self.status.setText("Applying controls to Solaris...")
            import hdefereval

            schedule_deferred_apply(self, values, hdefereval.executeDeferred)

        def _request_device_restart(self) -> None:
            if self._apply_in_progress:
                return
            values = self._render_values()
            self._apply_in_progress = True
            self.status.setText("Applying device controls before Scene Viewer restart...")
            import hdefereval

            schedule_deferred_device_restart(self, values, hdefereval.executeDeferred)

        def _apply_device_restart(self, values: RenderControlsValues | None = None) -> None:
            try:
                from cycles_houdini import render_setup

                snapshot = values or self._render_values()
                device_index = self.device.findData(snapshot.device)
                if device_index >= 0:
                    self.device.setCurrentIndex(device_index)
                self._refresh_device_affinity(snapshot.device_id)
                result = render_setup.start_ipr(
                    self._sync_workspace_device_to_setup(), restart=True
                )
                self._set_ipr_status(result)
            except Exception as exc:
                self.status.setText(f"Device apply/restart failed: {exc}")
            finally:
                self._apply_in_progress = False
                self._refresh_workspace_state()

        def _apply(self, values: SceneControlsValues | None = None) -> None:
            try:
                values = values or self._scene_values()
                result = apply_scene_controls(values)
                render_result = result.render
                settings = ""
                if render_result.render_settings_node_path:
                    settings = f"\nRender Settings: {render_result.render_settings_node_path}"
                missing_controls = render_result.missing_controls + result.missing_controls
                blocked_controls = render_result.blocked_controls + result.blocked_controls
                missing = ", ".join(missing_controls) if missing_controls else "none"
                blocked = ", ".join(blocked_controls) if blocked_controls else "none"
                settings_report = result.render_settings_report or {"applied": [], "unsupported": [], "missing": []}
                applied_settings = _entry_names(settings_report.get("applied", []))
                unsupported_settings = _entry_names(settings_report.get("unsupported", []))
                missing_settings = _entry_names(settings_report.get("missing", []))
                self.status.setText(
                    f"ROP: {render_result.node_path}\nRenderer: {render_result.renderer}{settings}"
                    f"\nCamera: {result.camera_node_path}\nLight: {result.light_node_path}"
                    f"\nMaterial: {result.material_shader_node_path}\nAssign: {result.material_assign_node_path}"
                    f"\nRender settings applied: {applied_settings}"
                    f"\nUnsupported render settings: {unsupported_settings}"
                    f"\nMissing render settings: {missing_settings}"
                    f"\nMissing optional controls: {missing}\nBlocked controls: {blocked}"
                )
            except Exception as exc:
                self.status.setText(f"Apply failed: {exc}")
                raise
            finally:
                self._apply_in_progress = False

        def _focus_selected_prim(self) -> None:
            try:
                import hou

                camera_node = _focus_camera_node(hou)
                camera_prim_parm = _parm(camera_node, "primpath")
                camera_prim_path = (
                    camera_prim_parm.evalAsString().strip()
                    if camera_prim_parm is not None
                    else ""
                )
                target, distance = focus_camera_on_selected_prim(
                    camera_node,
                    camera_prim_path
                    or self.camera_prim_path.text().strip()
                    or "/cameras/cycles_camera",
                    hou_module=hou,
                )
                self.focus_distance.setValue(distance)
                self.status.setText(f"Focused {target} at {distance:.6g} stage units")
            except Exception as exc:
                self.status.setText(f"Focus Selected Prim failed: {exc}")

        def _activate_focus_picker(self) -> None:
            try:
                import hou

                panes = artist_tools.existing_scene_viewer_panes(hou)
                if not panes:
                    raise ValueError("Open a Solaris Scene Viewer first")
                panes[0].setCurrentState("cyclesFocusPicker")
                self.status.setText("Focus picker active: click visible Solaris geometry")
            except Exception as exc:
                self.status.setText(f"Focus picker failed: {exc}")

        def _set_queue_status(self, snapshot: queue_controls.QueueSnapshot) -> None:
            state = snapshot.as_dict()
            result_manifest = queue_controls.queue_result_manifest(snapshot)
            self._latest_queue_manifest = result_manifest
            progress = result_manifest["progress"]
            job_lines = []
            for job in state["jobs"][-5:]:
                message = job.get("message") or ""
                execute = job.get("execute_control") or "none"
                output = job.get("output_path") or "unreadable"
                job_lines.append(
                    f"{job['status']}: {job['node_path']} execute={execute} "
                    f"pressed={job['pressed_execute']} output={output} {message}".rstrip()
                )
            jobs = "\n".join(job_lines) if job_lines else "No queued ROP jobs"
            self.status.setText(
                f"Queue paused: {state['paused']}\n"
                f"Queued: {state['queued_count']} Running: {state['running_count']} "
                f"Completed: {state['completed_count']} Failed: {state['failed_count']} "
                f"Cancelled: {state['cancelled_count']}\n"
                f"Result manifest: {result_manifest['status']} "
                f"{progress['finished']}/{progress['total']} finished\n"
                f"Last action: {state['last_action'] or 'none'} "
                f"(supported: {state['last_action_supported']})\n"
                f"{state['last_message'] or 'Queue status refreshed.'}\n"
                f"{jobs}"
            )

        def _queue(self) -> None:
            self._set_queue_status(queue_controls.queue_scene_controls(self._scene_values()))

        def _queue_native_sop_gallery(self) -> None:
            self._set_queue_status(queue_controls.queue_native_sop_gallery_demo(**self._demo_render_kwargs()))

        def _queue_native_sop_pighead(self) -> None:
            self._set_queue_status(queue_controls.queue_native_sop_pighead_demo(**self._pighead_demo_kwargs()))

        def _queue_native_sop_demo_pack(self) -> None:
            self._set_queue_status(queue_controls.queue_native_sop_demo_pack(**self._demo_render_kwargs()))

        def _queue_alpha_demo_pack(self) -> None:
            self._set_queue_status(queue_controls.queue_alpha_demo_pack(**self._alpha_demo_render_kwargs()))

        def _refresh_queue_status(self) -> None:
            self._set_queue_status(queue_controls.refresh_running_outputs())

        def _run_next(self) -> None:
            self._set_queue_status(queue_controls.run_next(foreground=False))

        def _run_all(self) -> None:
            self._set_queue_status(queue_controls.run_all(foreground=False))

        def _pause_queue(self) -> None:
            self._set_queue_status(queue_controls.pause_queue())

        def _resume_queue(self) -> None:
            self._set_queue_status(queue_controls.resume_queue())

        def _cancel_pending(self) -> None:
            self._set_queue_status(queue_controls.cancel_pending())

        def _cancel_active(self) -> None:
            self._set_queue_status(queue_controls.cancel_active())

        def _restart_finished(self) -> None:
            self._set_queue_status(queue_controls.restart_finished())

        def _requeue_failed(self) -> None:
            self._set_queue_status(queue_controls.requeue_failed())

        def _clear_pending(self) -> None:
            self._set_queue_status(queue_controls.clear_pending())

        def _clear_completed(self) -> None:
            self._set_queue_status(queue_controls.clear_completed())

        def _clear_failed(self) -> None:
            self._set_queue_status(queue_controls.clear_failed())

        def _clear_finished(self) -> None:
            self._set_queue_status(queue_controls.clear_finished())

        def _current_queue_manifest(self) -> dict[str, Any]:
            if self._latest_queue_manifest is not None:
                return self._latest_queue_manifest
            manifest = queue_controls.queue_result_manifest(queue_controls.default_controller().snapshot())
            self._latest_queue_manifest = manifest
            return manifest

        def _copy_queue_manifest(self) -> None:
            manifest = self._current_queue_manifest()
            clipboard_getter = getattr(getattr(QtWidgets, "QApplication", None), "clipboard", None)
            if clipboard_getter is None:
                self.status.setText(queue_manifest_json(manifest))
                return
            clipboard_getter().setText(queue_manifest_json(manifest))
            progress = manifest["progress"]
            self.status.setText(
                f"Copied queue manifest: {manifest['status']} "
                f"{progress['finished']}/{progress['total']} finished"
            )

        def _open_output_folder(self) -> None:
            folder = latest_queue_output_folder(self._current_queue_manifest())
            if not folder:
                self.status.setText("No queue output folder is available yet.")
                return
            if open_review_path(folder):
                self.status.setText(f"Opened output folder: {folder}")
            else:
                self.status.setText(f"Output folder: {folder}")

        def _open_latest_output(self) -> None:
            output_path = latest_queue_output_path(self._current_queue_manifest())
            if not output_path:
                self.status.setText("No queue output path is available yet.")
                return
            expanded = os.path.expanduser(os.path.expandvars(output_path))
            if open_review_path(expanded):
                self.status.setText(f"Opened latest output: {output_path}")
            else:
                self.status.setText(f"Latest output: {output_path}")

        def _inspect_delegate(self) -> None:
            self.status.setText(inspect_delegate_readiness().as_status_text())

        def _set_ipr_status(self, result: artist_tools.ViewportIprResult) -> None:
            missing = ", ".join(result.missing_controls) if result.missing_controls else "none"
            messages = "\n".join(result.messages)
            if messages:
                messages = f"\n{messages}"
            self.status.setText(
                f"Scene Viewer IPR\n"
                f"Requested renderer: {result.renderer}\n"
                f"Selected renderer: {result.selected_renderer or 'unreadable'}\n"
                f"Panes: {result.pane_count}\n"
                f"Opened new pane: {result.opened_new_pane}\n"
                f"Missing optional controls: {missing}{messages}"
            )

        def _open_scene_viewer_ipr(self) -> None:
            self._set_ipr_status(open_scene_viewer_ipr_shortcut())
            self._refresh_workspace_state()

        def _set_gallery_status(self, result: artist_tools.NativeSopGalleryResult, action: str) -> None:
            missing_controls = result.missing_controls + result.render_result.missing_controls
            blocked_controls = result.render_result.blocked_controls
            missing = ", ".join(missing_controls) if missing_controls else "none"
            blocked = ", ".join(blocked_controls) if blocked_controls else "none"
            sources = ", ".join(source.label for source in result.sources)
            self.status.setText(
                f"{action}: native SOP gallery\n"
                f"SOP sources: {sources}\n"
                f"ROP: {result.render_result.node_path}\n"
                f"Camera: {result.camera_node_path}\n"
                f"Light: {result.light_node_path}\n"
                f"Missing optional controls: {missing}\n"
                f"Blocked controls: {blocked}"
            )

        def _set_pighead_status(self, result: artist_tools.NativeSopDemoResult, action: str) -> None:
            missing_controls = result.missing_controls + result.render_result.missing_controls
            blocked_controls = result.render_result.blocked_controls
            missing = ", ".join(missing_controls) if missing_controls else "none"
            blocked = ", ".join(blocked_controls) if blocked_controls else "none"
            self.status.setText(
                f"{action}: native SOP Pig Head demo\n"
                f"Test geometry: {result.test_geometry_path}\n"
                f"SOP Import: {result.sopimport_node_path}\n"
                f"ROP: {result.render_result.node_path}\n"
                f"Camera: {result.camera_node_path}\n"
                f"Light: {result.light_node_path}\n"
                f"Missing optional controls: {missing}\n"
                f"Blocked controls: {blocked}"
            )

        def _create_native_sop_pighead(self) -> None:
            self._set_pighead_status(
                create_native_sop_pighead_shortcut(render_now=False, **self._pighead_demo_kwargs()),
                "Created",
            )

        def _render_native_sop_pighead(self) -> None:
            self._set_pighead_status(
                create_native_sop_pighead_shortcut(render_now=True, **self._pighead_demo_kwargs()),
                "Rendered",
            )

        def _create_native_sop_gallery(self) -> None:
            self._set_gallery_status(
                create_native_sop_gallery_shortcut(render_now=False, **self._demo_render_kwargs()),
                "Created",
            )

        def _render_native_sop_gallery(self) -> None:
            self._set_gallery_status(
                create_native_sop_gallery_shortcut(render_now=True, **self._demo_render_kwargs()),
                "Rendered",
            )

    return CyclesRenderControls()


def create_ipr_panel_widget() -> Any:
    """Create the focused, graph-bound Cycles IPR product panel."""
    from hutil.Qt import QtCore, QtWidgets

    class CyclesIprPanel(QtWidgets.QWidget):
        def __init__(self) -> None:
            super(CyclesIprPanel, self).__init__()
            self._binding: IprProductBinding | None = None
            self._ipr_action_in_progress = False

            title = QtWidgets.QLabel("CYCLES IPR")
            title_font = title.font()
            title_font.setBold(True)
            title_font.setPointSize(max(12, title_font.pointSize() + 2))
            title.setFont(title_font)
            self.binding_label = QtWidgets.QLabel("No Cycles product bound")
            self.binding_label.setWordWrap(True)
            bind_button = QtWidgets.QPushButton("Bind Selected Cycles Graph")
            create_button = QtWidgets.QPushButton("Create / Repair Cycles Product")

            start_button = QtWidgets.QPushButton("Start IPR")
            self.pause_button = QtWidgets.QPushButton("Pause")
            self.resume_button = QtWidgets.QPushButton("Resume")
            restart_button = QtWidgets.QPushButton("Restart")
            self.stop_button = QtWidgets.QPushButton("Stop")

            self.device = QtWidgets.QComboBox()
            self.device.addItem("CPU", "CPU")
            self.device.addItem("CUDA", "CUDA")
            self.device.addItem("OptiX", "OPTIX")
            for token in ("AUTO", "CUDA+CPU", "OPTIX+CPU", "HIP", "HIPRT", "METAL", "ONEAPI"):
                self.device.addItem(token, token)
            self.device.setEditable(True)
            self.device_id = QtWidgets.QComboBox()
            self.device_id.setEditable(True)
            apply_device_button = QtWidgets.QPushButton("Apply Device + Restart IPR")
            self.active_device = QtWidgets.QLabel("Renderer readback: not verified")
            self.active_device.setWordWrap(True)

            self.aov = QtWidgets.QComboBox()
            display_spec = render_settings_bridge.CYCLES_DISPLAY_CONTROL_SPECS[0]
            for token, label in zip(display_spec.menu_items, display_spec.menu_labels):
                self.aov.addItem(label, token)
            show_aov_button = QtWidgets.QPushButton("Show Selected AOV")

            region_button = QtWidgets.QPushButton("Activate Render Region Tool")
            self.region_status = QtWidgets.QLabel(
                "Uses Houdini's standard Scene Viewer Render Region state."
            )
            self.region_status.setWordWrap(True)

            self.progress = QtWidgets.QProgressBar()
            self.progress.setRange(0, 0)
            self.progress.setFormat("Waiting for renderer samples")
            self.render_status = QtWidgets.QLabel("Ready")
            self.render_status.setWordWrap(True)

            refresh_button = QtWidgets.QPushButton("Refresh Renderer Proof")
            self.diagnostics = QtWidgets.QLabel(
                "Requested settings and active renderer proof are reported separately."
            )
            self.diagnostics.setWordWrap(True)
            self.status = QtWidgets.QLabel("")
            self.status.setWordWrap(True)

            def button_row(*buttons: Any) -> Any:
                row = QtWidgets.QWidget()
                layout = QtWidgets.QHBoxLayout(row)
                layout.setContentsMargins(0, 0, 0, 0)
                for button in buttons:
                    layout.addWidget(button)
                layout.addStretch(1)
                return row

            def group(label: str, content: Any) -> Any:
                box = QtWidgets.QGroupBox(label)
                box_layout = QtWidgets.QVBoxLayout(box)
                box_layout.addWidget(content)
                return box

            header = QtWidgets.QWidget()
            header_layout = QtWidgets.QVBoxLayout(header)
            header_layout.setContentsMargins(0, 0, 0, 0)
            header_layout.addWidget(title)
            header_layout.addWidget(self.binding_label)
            header_layout.addWidget(button_row(bind_button, create_button))

            render_content = QtWidgets.QWidget()
            render_layout = QtWidgets.QVBoxLayout(render_content)
            render_layout.setContentsMargins(0, 0, 0, 0)
            render_layout.addWidget(
                button_row(
                    start_button,
                    self.pause_button,
                    self.resume_button,
                    restart_button,
                    self.stop_button,
                )
            )

            device_content = QtWidgets.QWidget()
            device_layout = QtWidgets.QFormLayout(device_content)
            device_layout.setContentsMargins(0, 0, 0, 0)
            device_layout.addRow("Backend", self.device)
            device_layout.addRow("GPU", self.device_id)
            device_layout.addRow("", apply_device_button)
            device_layout.addRow("", self.active_device)

            aov_content = QtWidgets.QWidget()
            aov_layout = QtWidgets.QFormLayout(aov_content)
            aov_layout.setContentsMargins(0, 0, 0, 0)
            aov_layout.addRow("Viewport pass", self.aov)
            aov_layout.addRow("", show_aov_button)

            region_content = QtWidgets.QWidget()
            region_layout = QtWidgets.QVBoxLayout(region_content)
            region_layout.setContentsMargins(0, 0, 0, 0)
            region_layout.addWidget(region_button)
            region_layout.addWidget(self.region_status)

            progress_content = QtWidgets.QWidget()
            progress_layout = QtWidgets.QVBoxLayout(progress_content)
            progress_layout.setContentsMargins(0, 0, 0, 0)
            progress_layout.addWidget(self.progress)
            progress_layout.addWidget(self.render_status)

            diagnostics_content = QtWidgets.QWidget()
            diagnostics_layout = QtWidgets.QVBoxLayout(diagnostics_content)
            diagnostics_layout.setContentsMargins(0, 0, 0, 0)
            diagnostics_layout.addWidget(refresh_button)
            diagnostics_layout.addWidget(self.diagnostics)

            body = QtWidgets.QWidget()
            body_layout = QtWidgets.QVBoxLayout(body)
            body_layout.setContentsMargins(0, 0, 0, 0)
            body_layout.addWidget(header)
            body_layout.addWidget(group("Render", render_content))
            body_layout.addWidget(group("Device", device_content))
            body_layout.addWidget(group("AOV", aov_content))
            body_layout.addWidget(group("Region", region_content))
            body_layout.addWidget(group("Progress", progress_content))
            body_layout.addWidget(group("Diagnostics", diagnostics_content))
            body_layout.addStretch(1)

            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(body)
            layout = QtWidgets.QVBoxLayout(self)
            layout.addWidget(scroll)
            layout.addWidget(self.status)

            bind_button.clicked.connect(self._bind_selected)
            create_button.clicked.connect(self._create_product)
            start_button.clicked.connect(lambda: self._start(False))
            restart_button.clicked.connect(lambda: self._start(True))
            self.pause_button.clicked.connect(lambda: self._pause(True))
            self.resume_button.clicked.connect(lambda: self._pause(False))
            self.stop_button.clicked.connect(self._stop)
            self.device.currentIndexChanged.connect(self._device_changed)
            apply_device_button.clicked.connect(self._apply_device)
            show_aov_button.clicked.connect(self._show_aov)
            region_button.clicked.connect(self._activate_region)
            refresh_button.clicked.connect(self._refresh_renderer_proof)

            self._timer = QtCore.QTimer(self)
            self._timer.setInterval(1000)
            self._timer.timeout.connect(self._poll)
            self._timer.start()
            self._bind_selected(silent=True)

        def _require_binding(self) -> IprProductBinding:
            if self._binding is None:
                raise RuntimeError(
                    "Bind or create a Cycles Render Setup before using IPR controls."
                )
            return self._binding

        def _bind_selected(self, *_args: Any, silent: bool = False) -> None:
            try:
                self._binding = resolve_ipr_product_binding()
                binding = self._binding
                self.binding_label.setText(
                    f"{binding.source}: {binding.selected_path}\n"
                    f"Solaris bridge: {binding.bridge_path}"
                )
                if not silent:
                    self.status.setText("Bound to the selected Cycles product graph.")
                self._refresh_state()
            except Exception as exc:
                self._binding = None
                self.binding_label.setText("No Cycles product bound")
                self.status.setText(str(exc))

        def _create_product(self) -> None:
            try:
                artist_tools.create_cycles_render_node_from_main_menu()
                self._bind_selected()
            except Exception as exc:
                self.status.setText(f"Cycles product creation failed: {exc}")

        def _device_changed(self, *_args: Any) -> None:
            backend = _combo_value(self.device) or "CPU"
            selected = normalize_ipr_device_affinity(
                backend,
                _combo_value(self.device_id) if self.device_id.count() else "",
            )
            self.device_id.blockSignals(True)
            self.device_id.clear()
            self.device_id.addItem("All compatible devices", "")
            for label, device_id in discover_device_affinities(backend):
                self.device_id.addItem(label, device_id)
            index = self.device_id.findData(selected)
            if selected and index < 0:
                self.device_id.addItem(f"Saved: {selected}", selected)
                index = self.device_id.count() - 1
            self.device_id.setCurrentIndex(max(0, index))
            self.device_id.setEnabled(backend != "CPU" and ":" not in backend and "+" not in backend)
            self.device_id.blockSignals(False)

        def _start(self, restart: bool) -> None:
            self._queue_ipr_action("restart" if restart else "start")

        def _execute_start(self, restart: bool) -> None:
            try:
                result = start_ipr_product(
                    self._require_binding(), restart=restart
                )
                selected = getattr(result, "selected_renderer", None) or getattr(
                    result, "renderer", "Cycles"
                )
                self.status.setText(
                    f"Cycles IPR {'restarted' if restart else 'started'}: {selected}"
                )
            except Exception as exc:
                self.status.setText(f"Cycles IPR failed: {exc}")

        def _pause(self, paused: bool) -> None:
            try:
                set_ipr_product_paused(
                    self._require_binding(), paused=paused
                )
                self.status.setText("Cycles IPR paused." if paused else "Cycles IPR resumed.")
            except Exception as exc:
                self.status.setText(
                    f"Cycles IPR {'pause' if paused else 'resume'} failed: {exc}"
                )
            self._refresh_state()

        def _stop(self) -> None:
            try:
                selected = cancel_ipr_product(self._require_binding())
                self.status.setText(f"Cycles IPR stopped; Scene Viewer: {selected}")
            except Exception as exc:
                self.status.setText(f"Cycles IPR stop failed: {exc}")
            self._refresh_state()

        def _apply_device(self) -> None:
            backend = _combo_value(self.device) or "CPU"
            affinity = normalize_ipr_device_affinity(
                backend, _combo_value(self.device_id)
            )
            self._queue_ipr_action("device", (backend, affinity))

        def _execute_apply_device(
            self, request: tuple[str, str] | None = None
        ) -> None:
            try:
                binding = self._require_binding()
                backend, affinity = request or (
                    _combo_value(self.device) or "CPU",
                    normalize_ipr_device_affinity(
                        _combo_value(self.device) or "CPU",
                        _combo_value(self.device_id),
                    ),
                )
                backend, affinity = apply_ipr_product_device(
                    binding,
                    backend,
                    affinity,
                )
                restart_compiled_ipr_product(binding)
                self.status.setText(
                    f"Requested {backend} / {affinity or 'all compatible devices'}; "
                    "renderer verification is pending."
                )
            except Exception as exc:
                self.status.setText(f"Device apply/restart failed: {exc}")

        def _show_aov(self) -> None:
            self._queue_ipr_action("aov", str(self.aov.currentData() or "beauty"))

        def _execute_show_aov(self, aov: str | None = None) -> None:
            try:
                selected = apply_ipr_product_aov(
                    self._require_binding(),
                    aov or str(self.aov.currentData() or "beauty"),
                )
                self.status.setText(f"Cycles IPR display AOV: {selected}")
            except Exception as exc:
                self.status.setText(f"IPR AOV switch failed: {exc}")

        def _activate_region(self) -> None:
            try:
                state = activate_ipr_product_region(self._require_binding())
                self.status.setText(f"Render Region tool active: {state}")
            except Exception as exc:
                self.status.setText(f"Render Region failed: {exc}")
            self._refresh_state()

        def _refresh_renderer_proof(self) -> None:
            self._queue_ipr_action("proof")

        def _execute_refresh_renderer_proof(self) -> None:
            try:
                binding = self._require_binding()
                import hou

                bridge = _require_binding_node(hou, binding.bridge_path, "Solaris bridge")
                proof = render_setup.refresh_active_device_proof(bridge)
                telemetry = render_setup.refresh_runtime_diagnostics(bridge)
                self.status.setText(f"Renderer proof refreshed: {proof}\n{telemetry}")
            except Exception as exc:
                self.status.setText(f"Renderer proof refresh failed: {exc}")

        def _queue_ipr_action(
            self, action_name: str, payload: Any | None = None
        ) -> None:
            if self._ipr_action_in_progress:
                self.status.setText(
                    "A Cycles renderer action is already in progress; wait for it to finish."
                )
                return
            self._ipr_action_in_progress = True
            self.status.setText(f"Cycles IPR {action_name} scheduled...")
            try:
                import hdefereval

                schedule_deferred_ipr_action(
                    self,
                    action_name,
                    hdefereval.executeDeferred,
                    payload=payload,
                )
            except Exception as exc:
                self._ipr_action_in_progress = False
                self.status.setText(
                    f"Cycles IPR {action_name} could not be scheduled: {exc}"
                )

        def _execute_deferred_ipr_action(
            self, action_name: str, payload: Any | None = None
        ) -> None:
            try:
                if action_name == "start":
                    self._execute_start(False)
                elif action_name == "restart":
                    self._execute_start(True)
                elif action_name == "device":
                    self._execute_apply_device(payload)
                elif action_name == "aov":
                    self._execute_show_aov(payload)
                elif action_name == "proof":
                    self._execute_refresh_renderer_proof()
                else:
                    raise ValueError(f"Unknown Cycles IPR action: {action_name}")
            except Exception as exc:
                self.status.setText(f"Cycles IPR {action_name} failed: {exc}")
            finally:
                self._ipr_action_in_progress = False
                self._refresh_state()

        def _poll(self) -> None:
            if self._binding is not None and not self._ipr_action_in_progress:
                self._refresh_state()

        def _refresh_state(self) -> None:
            try:
                state = current_ipr_product_state(self._require_binding())
            except Exception:
                return
            device_index = self.device.findData(state.requested_device)
            if device_index < 0 and state.requested_device:
                self.device.addItem(f"Saved: {state.requested_device}", state.requested_device)
                device_index = self.device.count() - 1
            if device_index >= 0 and self.device.currentIndex() != device_index:
                self.device.blockSignals(True)
                self.device.setCurrentIndex(device_index)
                self.device.blockSignals(False)
                self._device_changed()
            affinity_index = self.device_id.findData(state.requested_device_id)
            if state.requested_device_id and affinity_index < 0:
                self.device_id.addItem(
                    f"Saved: {state.requested_device_id}", state.requested_device_id
                )
                affinity_index = self.device_id.count() - 1
            self.device_id.setCurrentIndex(max(0, affinity_index))
            aov_index = self.aov.findData(state.display_aov)
            if aov_index >= 0:
                self.aov.setCurrentIndex(aov_index)
            self.pause_button.setEnabled(state.ipr_active and not state.ipr_paused)
            self.resume_button.setEnabled(state.ipr_active and state.ipr_paused)
            self.stop_button.setEnabled(state.ipr_active)
            self.active_device.setText(
                f"Requested: {state.requested_device or 'DEFAULT'} / "
                f"{state.requested_device_id or 'all compatible devices'}\n"
                f"Active delegate: {state.active_renderer or 'none'}\n"
                f"Renderer readback: {state.active_device_proof or 'not verified'}"
            )
            self.render_status.setText(state.render_status)
            self.region_status.setText(
                "Viewer state: "
                + (state.viewer_state or "standard view")
                + ". Activate Houdini's Render Region tool above."
            )
            if state.current_samples is not None and state.target_samples:
                self.progress.setRange(0, state.target_samples)
                self.progress.setValue(min(state.current_samples, state.target_samples))
                self.progress.setFormat(
                    f"{state.current_samples} / {state.target_samples} samples"
                )
            elif state.ipr_active:
                self.progress.setRange(0, 0)
                self.progress.setFormat("Cycles IPR rendering")
            else:
                self.progress.setRange(0, 1)
                self.progress.setValue(0)
                self.progress.setFormat("IPR inactive")
            self.diagnostics.setText(
                f"Status: {state.render_status}\n"
                f"Telemetry: {state.runtime_telemetry or 'not sampled'}\n"
                "An unavailable explicit GPU is an error; CPU fallback is never accepted silently."
            )

    return CyclesIprPanel()
