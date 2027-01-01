"""Native connected MAT/VOP settings graph for the Cycles product."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any

from . import render_settings_bridge


HDA_FILE_NAME = "cycles_render_target_graph.hda"
RENDER_TARGET_TYPE = "cycles::render_target::1.0"
RENDER_TARGET_LABEL = "Legacy Solaris Cycles Render Target"
KERNEL_TYPE = "cycles::kernel::1.0"
ENVIRONMENT_TYPE = "cycles::environment::1.0"
IMAGER_TYPE = "cycles::imager::1.0"
AOV_TYPE = "cycles::aov_group::1.0"
CAMERA_TYPE = "cycles::camera_settings::1.0"
OUTPUT_TYPE = "cycles::output_settings::1.0"
ICON = "Cycles_RenderTarget.svg"
SETTINGS_ICON = "Cycles_RenderSetup.svg"


@dataclass(frozen=True)
class NodeSpec:
    input_name: str
    type_name: str
    label: str
    data_type: str


NODE_SPECS = (
    NodeSpec("kernel", KERNEL_TYPE, "Legacy Solaris Cycles Kernel", "CyclesKernelSettings"),
    NodeSpec(
        "environment",
        ENVIRONMENT_TYPE,
        "Legacy Solaris Cycles Environment",
        "CyclesEnvironmentSettings",
    ),
    NodeSpec("imager", IMAGER_TYPE, "Legacy Solaris Cycles Imager", "CyclesImagerSettings"),
    NodeSpec("aovs", AOV_TYPE, "Legacy Solaris Cycles AOV Group", "CyclesAovSettings"),
    NodeSpec(
        "camera", CAMERA_TYPE, "Legacy Solaris Cycles Camera Settings", "CyclesCameraSettings"
    ),
    NodeSpec(
        "output", OUTPUT_TYPE, "Legacy Solaris Cycles Output Settings", "CyclesOutputSettings"
    ),
)


class RenderTargetGraphError(RuntimeError):
    pass


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _eval(node: Any, name: str, default: Any = None) -> Any:
    parm = node.parm(name) if node is not None else None
    if parm is None:
        return default
    try:
        return parm.eval()
    except Exception:
        return getattr(parm, "value", default)


def _eval_tuple(node: Any, name: str, default: Any = None) -> Any:
    parm_tuple = node.parmTuple(name) if hasattr(node, "parmTuple") else None
    if parm_tuple:
        return tuple(parm.eval() for parm in parm_tuple)
    value = _eval(node, name, default)
    return tuple(value) if isinstance(value, (tuple, list)) else value


def _type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def connected_settings_nodes(root: Any) -> dict[str, Any]:
    names = tuple(root.inputNames())
    inputs = tuple(root.inputs())
    by_name = dict(zip(names, inputs))
    result: dict[str, Any] = {}
    for spec in NODE_SPECS:
        node = by_name.get(spec.input_name)
        if node is None:
            raise RenderTargetGraphError(
                f"Cycles Render Target input {spec.input_name!r} is not connected"
            )
        actual = _type_name(node)
        if actual != spec.type_name:
            raise RenderTargetGraphError(
                f"Cycles Render Target input {spec.input_name!r} requires "
                f"{spec.type_name}; connected {actual or '<unknown>'}"
            )
        result[spec.input_name] = node
    return result


_KERNEL_FIELDS = {
    "cycles_samples": "sample_count",
    "cycles_time_limit": "time_limit",
    "cycles_sample_offset": "sample_offset",
    "cycles_max_bounce": "max_bounces",
    "cycles_max_diffuse_bounce": "max_diffuse_bounces",
    "cycles_max_glossy_bounce": "max_glossy_bounces",
    "cycles_max_transmission_bounce": "max_transmission_bounces",
    "cycles_max_volume_bounce": "max_volume_bounces",
    "cycles_transparent_max_bounce": "transparent_max_bounces",
    "cycles_use_direct_light": "use_direct_light",
    "cycles_use_denoise": "denoise",
    "cycles_denoise_start_sample": "denoise_start_sample",
    "cycles_use_adaptive_sampling": "adaptive_sampling",
    "cycles_use_deterministic_gpu": "deterministic_gpu",
    "cycles_adaptive_threshold": "adaptive_threshold",
    "cycles_adaptive_min_samples": "adaptive_min_samples",
    "cycles_denoising_history_id": "denoising_history_id",
    "cycles_denoise_aovs": "denoise_aovs",
    "cycles_denoising_temporal": "denoising_temporal",
    "cycles_guiding_training_samples": "guiding_training_samples",
    "cycles_use_guiding": "use_guiding",
    "cycles_use_gsplat_peeling": "use_gsplat_peeling",
    "cycles_gsplat_peel_transmittance_min": "gsplat_peel_transmittance_min",
    "cycles_device": "device",
    "cycles_device_id": "device_id",
}
_TOGGLE_FIELDS = {
    "use_direct_light",
    "denoise",
    "adaptive_sampling",
    "deterministic_gpu",
    "denoising_temporal",
    "use_guiding",
    "use_gsplat_peeling",
}


def _unexpanded(node: Any, name: str, fallback: Any) -> Any:
    parm = node.parm(name) if node is not None else None
    reader = getattr(parm, "unexpandedString", None)
    if callable(reader):
        try:
            return reader()
        except Exception:
            pass
    return fallback


def read_render_target_settings(
    root: Any, *, preserve_tokens: bool = False
) -> render_settings_bridge.RenderSettings:
    nodes = connected_settings_nodes(root)
    kernel = nodes["kernel"]
    environment = nodes["environment"]
    imager = nodes["imager"]
    aovs = nodes["aovs"]
    camera = nodes["camera"]
    output = nodes["output"]
    kernel_values = {field: _eval(kernel, parm) for parm, field in _KERNEL_FIELDS.items()}
    for field in _TOGGLE_FIELDS:
        if kernel_values[field] in (0, 1):
            kernel_values[field] = bool(kernel_values[field])
    values = {
        "renderer": "HdCyclesPlugin",
        **kernel_values,
        "camera_prim_path": _eval(camera, "camera_prim_path"),
        "use_environment_override": bool(_eval(environment, "use_environment_override", 0)),
        "environment_prim_path": _eval(environment, "environment_prim_path"),
        "environment_texture": _eval(environment, "environment_texture"),
        "environment_color": _eval_tuple(environment, "environment_color"),
        "environment_intensity": _eval(environment, "environment_intensity"),
        "environment_exposure": _eval(environment, "environment_exposure"),
        "film_exposure": _eval(imager, "cycles_film_exposure"),
        "film_mist_start": _eval(imager, "cycles_film_mist_start"),
        "film_mist_depth": _eval(imager, "cycles_film_mist_depth"),
        "film_mist_falloff": _eval(imager, "cycles_film_mist_falloff"),
        "enabled_aovs": _eval(aovs, "enabled_aovs"),
        "aov_prim_paths": _eval(aovs, "aov_prim_paths"),
        "ipr_display_aov": _eval(aovs, "ipr_display_aov"),
        "output_path": _eval(output, "output_path"),
        "resolution": _eval_tuple(output, "resolution"),
        "frame_range": _eval_tuple(output, "frame_range"),
        "frame_increment": _eval(output, "frame_increment", 1),
    }
    if preserve_tokens:
        for field, node, parm in (
            ("device", kernel, "cycles_device"),
            ("device_id", kernel, "cycles_device_id"),
            ("denoise_aovs", kernel, "cycles_denoise_aovs"),
            ("camera_prim_path", camera, "camera_prim_path"),
            ("environment_prim_path", environment, "environment_prim_path"),
            ("environment_texture", environment, "environment_texture"),
            ("enabled_aovs", aovs, "enabled_aovs"),
            ("aov_prim_paths", aovs, "aov_prim_paths"),
            ("ipr_display_aov", aovs, "ipr_display_aov"),
            ("output_path", output, "output_path"),
        ):
            values[field] = _unexpanded(node, parm, values[field])
    return render_settings_bridge.RenderSettings.from_mapping(values).validate()


def _connected_parms(
    node: Any,
    name: str,
    value: Any,
    missing: list[str],
) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (tuple, list)):
        parm_tuple = node.parmTuple(name)
        if parm_tuple is None or len(parm_tuple) != len(value):
            missing.append(f"{node.path()}:{name}")
            return ()
        return tuple(parm_tuple)
    parm = node.parm(name)
    if parm is None:
        missing.append(f"{node.path()}:{name}")
        return ()
    return (parm,)


def apply_render_target_settings(
    root: Any,
    settings: render_settings_bridge.RenderSettings,
) -> None:
    """Import one canonical settings state into the connected MAT graph."""
    nodes = connected_settings_nodes(root)
    groups = (
        (
            nodes["kernel"],
            {
                parm: getattr(settings, field)
                for parm, field in _KERNEL_FIELDS.items()
            },
        ),
        (
            nodes["environment"],
            {
                "use_environment_override": settings.use_environment_override,
                "environment_prim_path": settings.environment_prim_path,
                "environment_texture": settings.environment_texture,
                "environment_color": settings.environment_color,
                "environment_intensity": settings.environment_intensity,
                "environment_exposure": settings.environment_exposure,
            },
        ),
        (
            nodes["imager"],
            {
                "cycles_film_exposure": settings.film_exposure,
                "cycles_film_mist_start": settings.film_mist_start,
                "cycles_film_mist_depth": settings.film_mist_depth,
                "cycles_film_mist_falloff": settings.film_mist_falloff,
            },
        ),
        (
            nodes["aovs"],
            {
                "enabled_aovs": settings.enabled_aovs,
                "aov_prim_paths": settings.aov_prim_paths,
                "ipr_display_aov": settings.ipr_display_aov,
            },
        ),
        (nodes["camera"], {"camera_prim_path": settings.camera_prim_path}),
        (
            nodes["output"],
            {
                "output_path": settings.output_path,
                "resolution": settings.resolution,
                "frame_range": settings.frame_range,
                "frame_increment": settings.frame_increment,
            },
        ),
    )
    missing: list[str] = []
    destinations: list[tuple[tuple[Any, ...], tuple[Any, ...]]] = []
    for node, values in groups:
        for name, value in values.items():
            parms = _connected_parms(node, name, value, missing)
            if not parms:
                continue
            components = (
                tuple(value)
                if isinstance(value, (tuple, list))
                else (value,)
            )
            destinations.append((parms, components))
    if missing:
        raise RenderTargetGraphError(
            "Connected Cycles Render Target is missing controls: "
            + ", ".join(sorted(missing))
        )
    for parms, components in destinations:
        for parm, component in zip(parms, components):
            parm.deleteAllKeyframes()
            parm.set(component)


def apply_bridge_controls(bridge: Any, settings: render_settings_bridge.RenderSettings) -> None:
    """Apply the connected product state through the generated bridge's public controls."""
    values = {
        **{
            parm: getattr(settings, field)
            for parm, field in _KERNEL_FIELDS.items()
        },
        "camera_prim_path": settings.camera_prim_path,
        "use_environment_override": settings.use_environment_override,
        "environment_prim_path": settings.environment_prim_path,
        "environment_texture": settings.environment_texture,
        "environment_color": settings.environment_color,
        "environment_intensity": settings.environment_intensity,
        "environment_exposure": settings.environment_exposure,
        "cycles_film_exposure": settings.film_exposure,
        "cycles_film_mist_start": settings.film_mist_start,
        "cycles_film_mist_depth": settings.film_mist_depth,
        "cycles_film_mist_falloff": settings.film_mist_falloff,
        "enabled_aovs": settings.enabled_aovs,
        "aov_prim_paths": settings.aov_prim_paths,
        "ipr_display_aov": settings.ipr_display_aov,
        "output_path": settings.output_path,
    }
    missing: list[str] = []
    for name, value in values.items():
        if value is None:
            continue
        if name == "environment_color":
            parm_tuple = bridge.parmTuple(name)
            if parm_tuple is None:
                missing.append(name)
                continue
            for parm, component in zip(parm_tuple, value):
                parm.deleteAllKeyframes()
                parm.set(component)
            continue
        parm = bridge.parm(name)
        if parm is None:
            missing.append(name)
            continue
        parm.deleteAllKeyframes()
        parm.set(value)
    if settings.resolution is not None:
        for name, value in zip(("resolutionx", "resolutiony"), settings.resolution):
            parm = bridge.parm(name)
            if parm is None:
                missing.append(name)
            else:
                parm.deleteAllKeyframes()
                parm.set(value)
    if settings.frame_range is not None:
        for name, value in zip(("frame_rangex", "frame_rangey"), settings.frame_range):
            parm = bridge.parm(name)
            if parm is None:
                missing.append(name)
            else:
                parm.deleteAllKeyframes()
                parm.set(value)
    if missing:
        raise RenderTargetGraphError(
            f"Generated Solaris bridge {bridge.path()} is missing controls: {', '.join(sorted(missing))}"
        )


def _parm_template(hou: Any, spec: Any) -> Any:
    kwargs = {"default_value": (spec.default,)}
    if spec.minimum is not None:
        kwargs["min"] = spec.minimum
    if spec.kind == "int":
        return hou.IntParmTemplate(spec.parm_name, spec.label, 1, **kwargs)
    if spec.kind == "float":
        return hou.FloatParmTemplate(spec.parm_name, spec.label, 1, **kwargs)
    if spec.kind == "toggle":
        return hou.ToggleParmTemplate(spec.parm_name, spec.label, default_value=bool(spec.default))
    if spec.kind == "string_menu":
        return hou.StringParmTemplate(spec.parm_name, spec.label, 1, menu_items=spec.menu_items, menu_labels=spec.menu_labels, menu_type=hou.menuType.Normal, **kwargs)
    return hou.StringParmTemplate(spec.parm_name, spec.label, 1, **kwargs)


def _leaf_templates(hou: Any, spec: NodeSpec) -> tuple[Any, ...]:
    if spec.type_name == KERNEL_TYPE:
        return tuple(_parm_template(hou, item) for item in render_settings_bridge.render_setting_specs() if item.parm_name != "ipr_display_aov")
    if spec.type_name == ENVIRONMENT_TYPE:
        return (
            hou.ToggleParmTemplate("use_environment_override", "Enable Environment", default_value=False),
            hou.StringParmTemplate("environment_prim_path", "Environment Prim", 1, default_value=("/World/Lights/CyclesEnvironment",)),
            hou.StringParmTemplate("environment_texture", "Environment Texture", 1, default_value=("",), string_type=hou.stringParmType.FileReference, file_type=hou.fileType.Image),
            hou.FloatParmTemplate("environment_color", "Environment Color", 3, default_value=(1.0, 1.0, 1.0), naming_scheme=hou.parmNamingScheme.RGBA),
            hou.FloatParmTemplate("environment_intensity", "Intensity", 1, default_value=(1.0,), min=0.0),
            hou.FloatParmTemplate("environment_exposure", "Exposure", 1, default_value=(0.0,)),
        )
    if spec.type_name == IMAGER_TYPE:
        return tuple(_parm_template(hou, item) for item in render_settings_bridge.CYCLES_FILM_CONTROL_SPECS)
    if spec.type_name == AOV_TYPE:
        return (
            hou.StringParmTemplate("enabled_aovs", "Enabled Passes", 1, default_value=("beauty, alpha, depth, normal, position, motion, mist, uv",)),
            hou.StringParmTemplate("aov_prim_paths", "Ordered Render Vars", 1, default_value=("/Render/Products/Vars/color /Render/Products/Vars/alpha /Render/Products/Vars/depth /Render/Products/Vars/normal /Render/Products/Vars/position /Render/Products/Vars/motion /Render/Products/Vars/mist /Render/Products/Vars/uv",)),
            _parm_template(hou, render_settings_bridge.CYCLES_DISPLAY_CONTROL_SPECS[0]),
        )
    if spec.type_name == CAMERA_TYPE:
        return (hou.StringParmTemplate("camera_prim_path", "Camera", 1, default_value=("/cameras/camera1",)),)
    return (
        hou.StringParmTemplate("output_path", "Output EXR", 1, default_value=("$HIP/render/cycles.$F4.exr",), string_type=hou.stringParmType.FileReference, file_type=hou.fileType.Image),
        hou.IntParmTemplate("resolution", "Resolution", 2, default_value=(1280, 720)),
        hou.IntParmTemplate("frame_range", "Frame Range", 2, default_value=(1, 1)),
        hou.IntParmTemplate("frame_increment", "Frame Increment", 1, default_value=(1,), min=1),
    )


def _connector(node: Any, kind: str, name: str, label: str, data_type: str) -> Any:
    connector = node.createNode("subnetconnector", f"{name}_{kind}")
    connector.parm("connectorkind").set(kind)
    connector.parm("parmname").set(name)
    connector.parm("parmlabel").set(label)
    connector.parm("parmtype").set("struct")
    connector.parm("parmtypename").set(data_type)
    return connector


def build_render_target_graph_hdas(output_path: str | Path, *, hou_module: Any | None = None) -> dict[str, Any]:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    mat = hou.node("/mat")
    if mat is None:
        raise RuntimeError("Houdini /mat context is unavailable")
    created: list[str] = []
    for spec in NODE_SPECS:
        source = mat.createNode("subnet", f"build_{spec.input_name}")
        _connector(source, "output", spec.input_name, spec.label, spec.data_type)
        group = source.parmTemplateGroup()
        folder = hou.FolderParmTemplate(f"cycles_{spec.input_name}", spec.label, _leaf_templates(hou, spec))
        group.append(folder); source.setParmTemplateGroup(group)
        asset = source.createDigitalAsset(name=spec.type_name, hda_file_name=str(output), description=spec.label, min_num_inputs=0, max_num_inputs=0, ignore_external_references=True, create_backup=False)
        definition = asset.type().definition(); definition.setParmTemplateGroup(group); definition.setIcon(SETTINGS_ICON)
        created.append(spec.type_name)
    root = mat.createNode("subnet", "build_render_target")
    for spec in NODE_SPECS:
        _connector(root, "input", spec.input_name, spec.label, spec.data_type)
    root.layoutChildren()
    asset = root.createDigitalAsset(name=RENDER_TARGET_TYPE, hda_file_name=str(output), description=RENDER_TARGET_LABEL, min_num_inputs=len(NODE_SPECS), max_num_inputs=len(NODE_SPECS), ignore_external_references=True, create_backup=False)
    definition = asset.type().definition(); definition.setIcon(ICON)
    created.append(RENDER_TARGET_TYPE)
    hou.hda.reloadFile(str(output))
    return {"hda_path": str(output), "types": created}


def create_render_target_graph(*, hou_module: Any | None = None, parent: Any | None = None) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    hou.hda.installFile(str(package_hda_path()), change_oplibraries_file=False, force_use_assets=True)
    parent = parent or hou.node("/mat")
    existing = parent.node("cycles_render_target")
    if existing is not None:
        if existing.type().name() != RENDER_TARGET_TYPE:
            raise RuntimeError(
                f"{existing.path()} exists with type {existing.type().name()}"
            )
        connected_settings_nodes(existing)
        return existing
    root = parent.createNode(RENDER_TARGET_TYPE, "cycles_render_target")
    x = -8.0
    for index, spec in enumerate(NODE_SPECS):
        node = parent.createNode(spec.type_name, f"cycles_{spec.input_name}")
        node.setPosition(hou.Vector2(x, 3.0 - index * 1.5))
        root.setInput(index, node)
    root.setPosition(hou.Vector2(0.0, 0.0)); parent.layoutChildren()
    return root
