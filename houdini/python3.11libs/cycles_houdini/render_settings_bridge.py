"""Narrow artist-facing render controls bridge for Solaris Cycles renders.

This module intentionally supports a small set of standard USD Render ROP
controls plus package-authored, renderer-consumed Cycles quality properties on
a standard Solaris Render Settings LOP.
"""
from __future__ import annotations

import math
from cycles_houdini.device_selection import normalize_device_spec
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping


TASK_ID = "IA-ALPHA-RENDER-SETTINGS-UI-BRIDGE"
RENDERER_NAME = "HdCyclesPlugin"
SUPPORTED_SETTING = "standard_solaris_render_settings_sample_count"
DEFAULT_SAMPLE_COUNT = 32
DEFAULT_UX004_ROP_PATH = "/stage/ux004_render_to_disk_hdcycles"
DEFAULT_UX004_SETTINGS_PATH = "/stage/ux004_render_settings"
DEFAULT_SETTINGS_NODE_NAME = "cycles_render_settings"
DEFAULT_SETTINGS_PRIM_PATH = "/Render/Settings/cycles_minimal_solaris_setup"
FALLBACK_SETTINGS_PRIM_PATH = "/Render/cycles_settings"

CLAIM_BOUNDARY = (
    "Package-delivered Houdini UI bridge supports standard USD Render ROP "
    "controls plus a bounded set of renderer-consumed Cycles device, kernel-quality, ray-depth, denoised-beauty, adaptive-sampling, CPU guiding, and final OptiX temporal-denoising "
    "properties wired through a standard Render Settings prim."
)
UNSUPPORTED_SETTINGS = (
    "camera controls",
    "multi-GPU scheduling or hot-switching an active delegate",
    "denoiser selection, prefilter, quality, or denoising-guiding-pass selection",
    "integrator controls beyond samples, time limit, sample offset, global/per-ray bounces, direct light, denoised beauty, adaptive sampling, and CPU path guiding",
    "material or light controls",
    "render var or AOV controls",
    "tile or performance controls",
    "viewport/IPR behavior",
)
SUPPORTED_PAYLOAD_CONTROLS = {
    "renderer",
    "output_path",
    "resolution",
    "width",
    "height",
    "frame_range",
    "frame_start",
    "frame_end",
    "frame_increment",
    "sample_count",
    "time_limit",
    "sample_offset",
    "max_bounces",
    "max_diffuse_bounces",
    "max_glossy_bounces",
    "max_transmission_bounces",
    "max_volume_bounces",
    "transparent_max_bounces",
    "use_direct_light",
    "denoise",
    "denoise_start_sample",
    "adaptive_sampling",
    "deterministic_gpu",
    "adaptive_threshold",
    "adaptive_min_samples",
    "denoising_history_id",
    "denoise_aovs",
    "denoising_temporal",
    "guiding_training_samples",
    "use_guiding",
    "use_gsplat_peeling",
    "gsplat_peel_transmittance_min",
    "device",
    "device_id",
    "render_settings_prim_path",
    "camera_prim_path",
    "use_environment_override",
    "environment_prim_path",
    "environment_texture",
    "environment_color",
    "environment_intensity",
    "environment_exposure",
    "film_exposure",
    "film_mist_start",
    "film_mist_depth",
    "film_mist_falloff",
    "enabled_aovs",
    "aov_prim_paths",
    "ipr_display_aov",
}

CYCLES_DEVICE_TOKENS = ("CPU", "CUDA", "OPTIX", "AUTO", "CUDA+CPU", "OPTIX+CPU", "HIP", "HIPRT", "METAL", "ONEAPI")
CYCLES_RENDER_SETTINGS_CONTROLS_VERSION = "12"
CYCLES_RENDER_SETTINGS_CONTROLS_MARKER = "cycles_render_settings_controls_version"
CYCLES_RENDER_SETTINGS_CONTROLS_FOLDER = "cycles_render_settings_controls"
CYCLES_RENDER_SETTINGS_RAY_DEPTH_FOLDER = "cycles_render_settings_ray_depth"
CYCLES_RENDER_SETTINGS_NOISE_FOLDER = "cycles_render_settings_noise"
CYCLES_RENDER_SETTINGS_ADAPTIVE_FOLDER = "cycles_render_settings_adaptive"
CYCLES_RENDER_SETTINGS_DEVICE_FOLDER = "cycles_render_settings_device"
CYCLES_RENDER_SETTINGS_DISPLAY_FOLDER = "cycles_render_settings_display"
CYCLES_RENDER_SETTINGS_DETERMINISTIC_FOLDER = "cycles_render_settings_deterministic"
CYCLES_RENDER_SETTINGS_GUIDING_FOLDER = "cycles_render_settings_guiding"
CYCLES_RENDER_SETTINGS_TEMPORAL_FOLDER = "cycles_render_settings_temporal"
CYCLES_RENDER_SETTINGS_GSPLAT_FOLDER = "cycles_render_settings_gsplat"


@dataclass(frozen=True)
class CyclesRenderSettingControlSpec:
    parm_name: str
    label: str
    usd_name: str
    usd_type: str
    default: int | float | bool | str
    kind: str
    minimum: int | float | None = None
    menu_items: tuple[str, ...] = ()
    menu_labels: tuple[str, ...] = ()
    help: str = ""


CYCLES_KERNEL_QUALITY_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_samples", "Samples", "cycles:samples", "int", 128, "int", 1
    ),
    CyclesRenderSettingControlSpec(
        "cycles_time_limit", "Time Limit (seconds)", "cycles:time_limit", "double", 0.0, "float", 0.0
    ),
    CyclesRenderSettingControlSpec(
        "cycles_sample_offset", "Sample Offset", "cycles:sample_offset", "int", 0, "int", 0
    ),
    CyclesRenderSettingControlSpec(
        "cycles_max_bounce", "Max Bounces", "cycles:integrator:max_bounce", "int", 7, "int", 0
    ),
    CyclesRenderSettingControlSpec(
        "cycles_use_direct_light",
        "Use Direct Light",
        "cycles:integrator:use_direct_light",
        "bool",
        True,
        "toggle",
    ),
)

CYCLES_RAY_DEPTH_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_max_diffuse_bounce",
        "Diffuse Bounces",
        "cycles:integrator:max_diffuse_bounce",
        "int",
        7,
        "int",
        0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_max_glossy_bounce",
        "Glossy Bounces",
        "cycles:integrator:max_glossy_bounce",
        "int",
        7,
        "int",
        0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_max_transmission_bounce",
        "Transmission Bounces",
        "cycles:integrator:max_transmission_bounce",
        "int",
        7,
        "int",
        0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_max_volume_bounce",
        "Volume Bounces",
        "cycles:integrator:max_volume_bounce",
        "int",
        7,
        "int",
        0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_transparent_max_bounce",
        "Transparent Bounces",
        "cycles:integrator:transparent_max_bounce",
        "int",
        7,
        "int",
        0,
    ),
)

CYCLES_NOISE_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_use_denoise",
        "Denoise Beauty",
        "cycles:integrator:use_denoise",
        "bool",
        False,
        "toggle",
    ),
    CyclesRenderSettingControlSpec(
        "cycles_denoise_start_sample",
        "Start Sample",
        "cycles:integrator:denoise_start_sample",
        "int",
        0,
        "int",
        0,
    ),
)

CYCLES_ADAPTIVE_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_use_adaptive_sampling",
        "Adaptive Sampling",
        "cycles:integrator:use_adaptive_sampling",
        "bool",
        True,
        "toggle",
    ),
    CyclesRenderSettingControlSpec(
        "cycles_adaptive_threshold",
        "Noise Threshold",
        "cycles:integrator:adaptive_threshold",
        "float",
        0.01,
        "float",
        0.0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_adaptive_min_samples",
        "Minimum Samples",
        "cycles:integrator:adaptive_min_samples",
        "int",
        0,
        "int",
        0,
    ),
)

CYCLES_GUIDING_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_use_guiding", "Path Guiding (CPU)", "cycles:use_guiding", "bool", False, "toggle",
        help="Train directional light sampling on an active CPU device with OpenPGL support. Unsupported devices report an error."
    ),
    CyclesRenderSettingControlSpec(
        "cycles_guiding_training_samples", "Guiding Training Samples", "cycles:guiding_training_samples",
        "int", 128, "int", 1,
        help="Training samples for the CPU guiding field. Guiding state is not restored by render checkpoints."
    ),
)

CYCLES_GSPLAT_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_use_gsplat_peeling", "Gaussian Splat Depth Peeling",
        "cycles:integrator:use_gsplat_peeling", "bool", False, "toggle",
        help="Composite Gaussian splats in depth order.",
    ),
    CyclesRenderSettingControlSpec(
        "cycles_gsplat_peel_transmittance_min", "Splat Transmittance Cutoff",
        "cycles:integrator:gsplat_peel_transmittance_min", "float", 0.0001, "float", 0.0,
        help="Stop collecting splats when remaining transmittance falls below this value (0 to 1).",
    ),
)


CYCLES_TEMPORAL_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_denoise_aovs", "Denoise AOVs", "cycles:denoise_aovs", "string[]", "", "string",
        help="Space-separated RenderVar or husk AOV names to denoise when denoising is enabled. Beauty is denoised by default; light passes, light groups and LPEs require a request. Explicit per-RenderVar denoise settings override this list.",
    ),
    CyclesRenderSettingControlSpec(
        "cycles_denoising_temporal", "Temporal Denoising (OptiX)",
        "cycles:denoising_temporal", "bool", False, "toggle",
        help="Reuse denoising history for final renders with the active OptiX denoiser and denoising enabled. Requires no motion blur. This does not enable temporal IPR.",
    ),
    CyclesRenderSettingControlSpec(
        "cycles_denoising_history_id", "Denoising History ID", "cycles:denoising_history_id",
        "int", 0, "int", 0,
        help="Change this ID at camera cuts or other discontinuities to discard temporal denoising history.",
    ),
)


CYCLES_DETERMINISTIC_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_use_deterministic_gpu",
        "Deterministic GPU Accumulation",
        "cycles:integrator:use_deterministic_gpu",
        "bool",
        False,
        "toggle",
    ),
)

CYCLES_FILM_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_film_exposure",
        "Film Exposure Multiplier",
        "cycles:film:exposure",
        "float",
        1.0,
        "float",
        0.0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_film_mist_start",
        "Mist Start",
        "cycles:film:mist_start",
        "float",
        0.0,
        "float",
        0.0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_film_mist_depth",
        "Mist Depth",
        "cycles:film:mist_depth",
        "float",
        100.0,
        "float",
        0.0,
    ),
    CyclesRenderSettingControlSpec(
        "cycles_film_mist_falloff",
        "Mist Falloff",
        "cycles:film:mist_falloff",
        "float",
        1.0,
        "float",
        0.0,
    ),
)

CYCLES_DEVICE_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "cycles_device",
        "Render Device",
        "cycles:device",
        "string",
        "CPU",
        "string_menu",
        menu_items=CYCLES_DEVICE_TOKENS,
        menu_labels=("CPU", "CUDA", "OptiX", "Automatic", "CUDA + CPU", "OptiX + CPU", "HIP", "HIP RT", "Metal", "oneAPI"),
    ),
    CyclesRenderSettingControlSpec(
        "cycles_device_id",
        "GPU Affinity",
        "cycles:device_id",
        "string",
        "",
        "string",
    ),
)

CYCLES_DISPLAY_CONTROL_SPECS = (
    CyclesRenderSettingControlSpec(
        "ipr_display_aov",
        "IPR Display AOV",
        "cycles:display_aov",
        "string",
        "beauty",
        "string_menu",
        menu_items=("beauty", "normal", "position", "motion", "uv"),
        menu_labels=("Beauty", "Normal", "Position", "Motion", "UV"),
    ),
)

CYCLES_RENDER_SETTINGS_CONTROL_SPECS = (
    CYCLES_KERNEL_QUALITY_CONTROL_SPECS
    + CYCLES_RAY_DEPTH_CONTROL_SPECS
    + CYCLES_NOISE_CONTROL_SPECS
    + CYCLES_ADAPTIVE_CONTROL_SPECS
    + CYCLES_DEVICE_CONTROL_SPECS
    + CYCLES_DISPLAY_CONTROL_SPECS
    + CYCLES_DETERMINISTIC_CONTROL_SPECS
    + CYCLES_GUIDING_CONTROL_SPECS
    + CYCLES_TEMPORAL_CONTROL_SPECS
    + CYCLES_GSPLAT_CONTROL_SPECS
)


def render_setting_specs() -> tuple[CyclesRenderSettingControlSpec, ...]:
    """Return the canonical ordered Cycles Render Settings control contract."""
    return CYCLES_RENDER_SETTINGS_CONTROL_SPECS


@dataclass(frozen=True)
class CyclesRenderSettingsControlsInstallResult:
    node_path: str
    version: str
    changed: bool
    property_names: tuple[str, ...]


def validate_kernel_quality_values(
    *,
    sample_count: Any = None,
    time_limit: Any = None,
    sample_offset: Any = None,
    max_bounces: Any = None,
    max_diffuse_bounces: Any = None,
    max_glossy_bounces: Any = None,
    max_transmission_bounces: Any = None,
    max_volume_bounces: Any = None,
    transparent_max_bounces: Any = None,
    use_direct_light: Any = None,
    denoise: Any = None,
    denoise_start_sample: Any = None,
    adaptive_sampling: Any = None,
    deterministic_gpu: Any = None,
    adaptive_threshold: Any = None,
    adaptive_min_samples: Any = None,
    denoising_history_id: Any = None,
    denoise_aovs: Any = None,
    denoising_temporal: Any = None,
    guiding_training_samples: Any = None,
    use_guiding: Any = None,
    use_gsplat_peeling: Any = None,
    gsplat_peel_transmittance_min: Any = None,
    device: Any = None,
    device_id: Any = None,
) -> None:
    """Reject invalid kernel-quality values before any Houdini node mutation."""

    for value, label, minimum in (
        (sample_count, "Samples", 1),
        (sample_offset, "Sample offset", 0),
        (max_bounces, "Max bounces", 0),
        (max_diffuse_bounces, "Diffuse bounces", 0),
        (max_glossy_bounces, "Glossy bounces", 0),
        (max_transmission_bounces, "Transmission bounces", 0),
        (max_volume_bounces, "Volume bounces", 0),
        (transparent_max_bounces, "Transparent bounces", 0),
        (denoise_start_sample, "Denoise start sample", 0),
        (adaptive_min_samples, "Adaptive minimum samples", 0),
        (guiding_training_samples, "Guiding training samples", 1),
        (denoising_history_id, "Denoising history ID", 0),
    ):
        if value is None:
            continue
        if isinstance(value, bool):
            raise ValueError(f"{label} must be an integer")
        try:
            integer_value = int(value)
            numeric_value = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{label} must be an integer") from exc
        if not math.isfinite(numeric_value) or numeric_value != integer_value:
            raise ValueError(f"{label} must be a finite integer")
        if integer_value < minimum:
            raise ValueError(f"{label} must be at least {minimum}")

    if time_limit is not None:
        if isinstance(time_limit, bool):
            raise ValueError("Time limit must be a finite number")
        try:
            numeric_time_limit = float(time_limit)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Time limit must be a finite number") from exc
        if not math.isfinite(numeric_time_limit):
            raise ValueError("Time limit must be a finite number")
        if numeric_time_limit < 0.0:
            raise ValueError("Time limit must be at least 0")

    if use_direct_light is not None and not isinstance(use_direct_light, bool):
        raise ValueError("Use direct light must be a boolean")
    if denoise is not None and not isinstance(denoise, bool):
        raise ValueError("Denoise must be a boolean")
    if adaptive_sampling is not None and not isinstance(adaptive_sampling, bool):
        raise ValueError("Adaptive sampling must be a boolean")
    if deterministic_gpu is not None and not isinstance(deterministic_gpu, bool):
        raise ValueError("Deterministic GPU accumulation must be a boolean")
    if denoise_aovs is not None and not isinstance(denoise_aovs, str):
        raise ValueError("Denoise AOVs must be a whitespace-separated string")
    if use_guiding is not None and not isinstance(use_guiding, bool):
        raise ValueError("Use guiding must be a boolean")
    if use_gsplat_peeling is not None and not isinstance(use_gsplat_peeling, bool):
        raise ValueError("Gaussian splat depth peeling must be a boolean")
    if gsplat_peel_transmittance_min is not None:
        if isinstance(gsplat_peel_transmittance_min, bool):
            raise ValueError("Splat cutoff must be a finite number between 0 and 1")
        try:
            cutoff = float(gsplat_peel_transmittance_min)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Splat cutoff must be a finite number between 0 and 1") from exc
        if not math.isfinite(cutoff) or not 0 <= cutoff <= 1:
            raise ValueError("Splat cutoff must be a finite number between 0 and 1")
    if denoising_temporal is not None and not isinstance(denoising_temporal, bool):
        raise ValueError("Temporal denoising must be a boolean")
    if adaptive_threshold is not None:
        if isinstance(adaptive_threshold, bool):
            raise ValueError("Adaptive threshold must be a finite number")
        try:
            threshold = float(adaptive_threshold)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Adaptive threshold must be a finite number") from exc
        if not math.isfinite(threshold):
            raise ValueError("Adaptive threshold must be a finite number")
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("Adaptive threshold must be between 0 and 1")
    if device is not None:
        if device != "":
            normalize_device_spec(device)
    if device_id is not None:
        if not isinstance(device_id, str):
            raise ValueError("GPU affinity must be a string")
        if any(character in device_id for character in "\r\n\0"):
            raise ValueError("GPU affinity must be one device identifier")


def _cycles_render_setting_source_template(hou: Any, spec: CyclesRenderSettingControlSpec) -> Any:
    common: dict[str, Any] = {"help": spec.help} if spec.help else {}
    if spec.minimum is not None:
        common.update(min=spec.minimum, min_is_strict=True)
    if spec.kind == "int":
        return hou.IntParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            default_value=(int(spec.default),),
            **common,
        )
    if spec.kind == "float":
        return hou.FloatParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            default_value=(float(spec.default),),
            **common,
        )
    if spec.kind == "toggle":
        return hou.ToggleParmTemplate(
            spec.parm_name,
            spec.label,
            default_value=bool(spec.default),
            **common,
        )
    if spec.kind == "string_menu":
        return hou.StringParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            default_value=(str(spec.default),),
            menu_items=spec.menu_items,
            menu_labels=spec.menu_labels,
            menu_type=hou.menuType.Normal,
        )
    if spec.kind == "string":
        return hou.StringParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            default_value=(str(spec.default),),
        )
    raise ValueError(f"Unsupported Cycles render-setting control kind: {spec.kind}")


# Public compatibility-safe constructor used by the Render Setup HDA adapter.
render_setting_source_template = _cycles_render_setting_source_template


def _append_cycles_render_settings_folder(
    parm_group: Any,
    hou: Any,
    folder_name: str,
    folder_label: str,
    specs: tuple[CyclesRenderSettingControlSpec, ...],
) -> None:
    folder = hou.FolderParmTemplate(folder_name, folder_label)
    for spec in specs:
        source = _cycles_render_setting_source_template(hou, spec)
        generated = hou.lop.createParmsForParameter(
            source,
            spec.parm_name,
            spec.usd_type,
            True,
            propertyname=spec.usd_name,
        )
        for parm_template in generated.parmTemplates():
            folder.addParmTemplate(parm_template)
    parm_group.append(folder)


def install_cycles_render_settings_controls(
    node: Any,
    *,
    hou_module: Any | None = None,
) -> CyclesRenderSettingsControlsInstallResult:
    """Install typed Cycles USD properties on a standard Render Settings LOP."""
    if not _is_render_settings_node(node):
        raise ValueError("Select a standard Render Settings LOP before installing Cycles controls.")

    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    parm_group = node.parmTemplateGroup()
    kernel_names = [CYCLES_RENDER_SETTINGS_CONTROLS_FOLDER]
    for spec in CYCLES_KERNEL_QUALITY_CONTROL_SPECS:
        kernel_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    # Houdini may rename an appended spare folder on HIP reopen while retaining
    # its label and child parameter pairs. The renderer contract is the pairs,
    # so idempotence and migration must not depend on the folder identifier.
    ray_depth_names: list[str] = []
    for spec in CYCLES_RAY_DEPTH_CONTROL_SPECS:
        ray_depth_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    noise_names: list[str] = []
    for spec in CYCLES_NOISE_CONTROL_SPECS:
        noise_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    adaptive_names: list[str] = []
    for spec in CYCLES_ADAPTIVE_CONTROL_SPECS:
        adaptive_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    device_names: list[str] = []
    for spec in CYCLES_DEVICE_CONTROL_SPECS:
        device_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    display_names: list[str] = []
    for spec in CYCLES_DISPLAY_CONTROL_SPECS:
        display_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    deterministic_names: list[str] = []
    for spec in CYCLES_DETERMINISTIC_CONTROL_SPECS:
        deterministic_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    legacy_names = kernel_names + ray_depth_names + noise_names + adaptive_names + device_names
    guiding_names = []
    for spec in CYCLES_GUIDING_CONTROL_SPECS:
        guiding_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    temporal_names = []
    for spec in CYCLES_TEMPORAL_CONTROL_SPECS:
        temporal_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    gsplat_names = []
    for spec in CYCLES_GSPLAT_CONTROL_SPECS:
        gsplat_names.extend((f"{spec.parm_name}_control", spec.parm_name))
    previous_names = legacy_names + display_names + deterministic_names + guiding_names + temporal_names
    expected_names = previous_names + gsplat_names
    present = {name: parm_group.find(name) is not None for name in expected_names}
    marker_current = node.userData(CYCLES_RENDER_SETTINGS_CONTROLS_MARKER)
    if marker_current != CYCLES_RENDER_SETTINGS_CONTROLS_VERSION and present.get("cycles_device"):
        template = parm_group.find("cycles_device")
        spec = CYCLES_DEVICE_CONTROL_SPECS[0]
        template.setMenuItems(spec.menu_items)
        template.setMenuLabels(spec.menu_labels)
        parm_group.replace("cycles_device", template)

    # v10 used a scalar USD type for the space-separated editor. Houdini's
    # string[] metadata performs tokenization while preserving the source parm.
    if marker_current != CYCLES_RENDER_SETTINGS_CONTROLS_VERSION and present.get("cycles_denoise_aovs"):
        template = parm_group.find("cycles_denoise_aovs")
        tags = template.tags()
        tags.update(usdvaluename="cycles:denoise_aovs", usdvaluetype="string[]")
        template.setTags(tags)
        parm_group.replace("cycles_denoise_aovs", template)

    def append_missing_current_folders() -> None:
        for names, folder_name, folder_label, specs in (
            (
                display_names,
                CYCLES_RENDER_SETTINGS_DISPLAY_FOLDER,
                "Cycles Display",
                CYCLES_DISPLAY_CONTROL_SPECS,
            ),
            (
                deterministic_names,
                CYCLES_RENDER_SETTINGS_DETERMINISTIC_FOLDER,
                "Cycles Final Output Repeatability",
                CYCLES_DETERMINISTIC_CONTROL_SPECS,
            ),
            (
                guiding_names,
                CYCLES_RENDER_SETTINGS_GUIDING_FOLDER,
                "Cycles CPU Path Guiding",
                CYCLES_GUIDING_CONTROL_SPECS,
            ),
            (
                temporal_names, CYCLES_RENDER_SETTINGS_TEMPORAL_FOLDER,
                "Cycles Advanced Denoising", CYCLES_TEMPORAL_CONTROL_SPECS,
            ),
            (
                gsplat_names, CYCLES_RENDER_SETTINGS_GSPLAT_FOLDER,
                "Cycles Gaussian Splats", CYCLES_GSPLAT_CONTROL_SPECS,
            ),
        ):
            states = [present[name] for name in names]
            if all(states):
                continue
            if any(states):
                missing = sorted(name for name in names if not present[name])
                raise RuntimeError(
                    "Render Settings LOP has a partial Cycles control interface; "
                    f"refusing to overwrite it. Missing: {', '.join(missing)}"
                )
            _append_cycles_render_settings_folder(
                parm_group,
                hou,
                folder_name,
                folder_label,
                specs,
            )

    if all(present.values()):
        changed = marker_current != CYCLES_RENDER_SETTINGS_CONTROLS_VERSION
        if changed:
            node.setParmTemplateGroup(parm_group)
        if changed:
            node.setUserData(
                CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
                CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=changed,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if all(present[name] for name in previous_names) and not any(present[name] for name in gsplat_names):
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(CYCLES_RENDER_SETTINGS_CONTROLS_MARKER, CYCLES_RENDER_SETTINGS_CONTROLS_VERSION)
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node), version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True, property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if all(present[name] for name in legacy_names + display_names) and not any(
        present[name] for name in deterministic_names
    ):
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(
            CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
            CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if all(present[name] for name in legacy_names) and not any(
        present[name] for name in display_names
    ):
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(
            CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
            CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    device_pair_state = [
        (present[f"{spec.parm_name}_control"], present[spec.parm_name])
        for spec in CYCLES_DEVICE_CONTROL_SPECS
    ]
    if (
        all(
            present[name]
            for name in kernel_names + ray_depth_names + noise_names + adaptive_names
        )
        and device_pair_state[0] == (True, True)
        and all(control == value for control, value in device_pair_state)
    ):
        for spec, state in zip(CYCLES_DEVICE_CONTROL_SPECS, device_pair_state):
            if state == (True, True):
                continue
            generated = hou.lop.createParmsForParameter(
                _cycles_render_setting_source_template(hou, spec),
                spec.parm_name,
                spec.usd_type,
                True,
                propertyname=spec.usd_name,
            )
            for parm_template in generated.parmTemplates():
                # Houdini returns a deep copy here; reacquire it after every
                # append so the next call matches the updated group.
                parm_group.appendToFolder(
                    parm_group.containingFolder(CYCLES_DEVICE_CONTROL_SPECS[0].parm_name),
                    parm_template,
                )
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(
            CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
            CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if (
        all(
            present[name]
            for name in kernel_names + ray_depth_names + noise_names + adaptive_names
        )
        and not any(present[name] for name in device_names)
    ):
        _append_cycles_render_settings_folder(
            parm_group,
            hou,
            CYCLES_RENDER_SETTINGS_DEVICE_FOLDER,
            "Cycles Device",
            CYCLES_DEVICE_CONTROL_SPECS,
        )
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(
            CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
            CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if (
        all(present[name] for name in kernel_names + ray_depth_names + noise_names)
        and not any(present[name] for name in adaptive_names)
        and not any(present[name] for name in device_names)
    ):
        adaptive_folder = hou.FolderParmTemplate(
            CYCLES_RENDER_SETTINGS_ADAPTIVE_FOLDER, "Cycles Adaptive Sampling"
        )
        for spec in CYCLES_ADAPTIVE_CONTROL_SPECS:
            source = _cycles_render_setting_source_template(hou, spec)
            generated = hou.lop.createParmsForParameter(
                source,
                spec.parm_name,
                spec.usd_type,
                True,
                propertyname=spec.usd_name,
            )
            for parm_template in generated.parmTemplates():
                adaptive_folder.addParmTemplate(parm_template)
        parm_group.append(adaptive_folder)
        _append_cycles_render_settings_folder(
            parm_group,
            hou,
            CYCLES_RENDER_SETTINGS_DEVICE_FOLDER,
            "Cycles Device",
            CYCLES_DEVICE_CONTROL_SPECS,
        )
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(
            CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
            CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if (
        all(present[name] for name in kernel_names + ray_depth_names)
        and not any(present[name] for name in noise_names)
        and not any(present[name] for name in adaptive_names)
        and not any(present[name] for name in device_names)
    ):
        noise_folder = hou.FolderParmTemplate(
            CYCLES_RENDER_SETTINGS_NOISE_FOLDER, "Cycles Noise Control"
        )
        for spec in CYCLES_NOISE_CONTROL_SPECS:
            source = _cycles_render_setting_source_template(hou, spec)
            generated = hou.lop.createParmsForParameter(
                source,
                spec.parm_name,
                spec.usd_type,
                True,
                propertyname=spec.usd_name,
            )
            for parm_template in generated.parmTemplates():
                noise_folder.addParmTemplate(parm_template)
        parm_group.append(noise_folder)
        adaptive_folder = hou.FolderParmTemplate(
            CYCLES_RENDER_SETTINGS_ADAPTIVE_FOLDER, "Cycles Adaptive Sampling"
        )
        for spec in CYCLES_ADAPTIVE_CONTROL_SPECS:
            source = _cycles_render_setting_source_template(hou, spec)
            generated = hou.lop.createParmsForParameter(
                source,
                spec.parm_name,
                spec.usd_type,
                True,
                propertyname=spec.usd_name,
            )
            for parm_template in generated.parmTemplates():
                adaptive_folder.addParmTemplate(parm_template)
        parm_group.append(adaptive_folder)
        _append_cycles_render_settings_folder(
            parm_group,
            hou,
            CYCLES_RENDER_SETTINGS_DEVICE_FOLDER,
            "Cycles Device",
            CYCLES_DEVICE_CONTROL_SPECS,
        )
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(
            CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
            CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if (
        all(present[name] for name in kernel_names)
        and not any(present[name] for name in ray_depth_names)
        and not any(present[name] for name in noise_names)
        and not any(present[name] for name in adaptive_names)
        and not any(present[name] for name in device_names)
    ):
        ray_depth_folder = hou.FolderParmTemplate(
            CYCLES_RENDER_SETTINGS_RAY_DEPTH_FOLDER, "Cycles Ray Depth"
        )
        for spec in CYCLES_RAY_DEPTH_CONTROL_SPECS:
            source = _cycles_render_setting_source_template(hou, spec)
            generated = hou.lop.createParmsForParameter(
                source,
                spec.parm_name,
                spec.usd_type,
                True,
                propertyname=spec.usd_name,
            )
            for parm_template in generated.parmTemplates():
                ray_depth_folder.addParmTemplate(parm_template)
        parm_group.append(ray_depth_folder)
        noise_folder = hou.FolderParmTemplate(
            CYCLES_RENDER_SETTINGS_NOISE_FOLDER, "Cycles Noise Control"
        )
        for spec in CYCLES_NOISE_CONTROL_SPECS:
            source = _cycles_render_setting_source_template(hou, spec)
            generated = hou.lop.createParmsForParameter(
                source,
                spec.parm_name,
                spec.usd_type,
                True,
                propertyname=spec.usd_name,
            )
            for parm_template in generated.parmTemplates():
                noise_folder.addParmTemplate(parm_template)
        parm_group.append(noise_folder)
        adaptive_folder = hou.FolderParmTemplate(
            CYCLES_RENDER_SETTINGS_ADAPTIVE_FOLDER, "Cycles Adaptive Sampling"
        )
        for spec in CYCLES_ADAPTIVE_CONTROL_SPECS:
            source = _cycles_render_setting_source_template(hou, spec)
            generated = hou.lop.createParmsForParameter(
                source,
                spec.parm_name,
                spec.usd_type,
                True,
                propertyname=spec.usd_name,
            )
            for parm_template in generated.parmTemplates():
                adaptive_folder.addParmTemplate(parm_template)
        parm_group.append(adaptive_folder)
        _append_cycles_render_settings_folder(
            parm_group,
            hou,
            CYCLES_RENDER_SETTINGS_DEVICE_FOLDER,
            "Cycles Device",
            CYCLES_DEVICE_CONTROL_SPECS,
        )
        append_missing_current_folders()
        node.setParmTemplateGroup(parm_group)
        node.setUserData(
            CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
            CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        )
        return CyclesRenderSettingsControlsInstallResult(
            node_path=_node_path(node),
            version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
            changed=True,
            property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
        )
    if any(present.values()):
        missing = sorted(name for name, exists in present.items() if not exists)
        raise RuntimeError(
            "Render Settings LOP has a partial Cycles control interface; "
            f"refusing to overwrite it. Missing: {', '.join(missing)}"
        )

    folder = hou.FolderParmTemplate(CYCLES_RENDER_SETTINGS_CONTROLS_FOLDER, "Cycles")
    for spec in CYCLES_KERNEL_QUALITY_CONTROL_SPECS:
        source = _cycles_render_setting_source_template(hou, spec)
        generated = hou.lop.createParmsForParameter(
            source,
            spec.parm_name,
            spec.usd_type,
            True,
            propertyname=spec.usd_name,
        )
        for parm_template in generated.parmTemplates():
            folder.addParmTemplate(parm_template)
    parm_group.append(folder)
    ray_depth_folder = hou.FolderParmTemplate(
        CYCLES_RENDER_SETTINGS_RAY_DEPTH_FOLDER, "Cycles Ray Depth"
    )
    for spec in CYCLES_RAY_DEPTH_CONTROL_SPECS:
        source = _cycles_render_setting_source_template(hou, spec)
        generated = hou.lop.createParmsForParameter(
            source,
            spec.parm_name,
            spec.usd_type,
            True,
            propertyname=spec.usd_name,
        )
        for parm_template in generated.parmTemplates():
            ray_depth_folder.addParmTemplate(parm_template)
    parm_group.append(ray_depth_folder)
    noise_folder = hou.FolderParmTemplate(
        CYCLES_RENDER_SETTINGS_NOISE_FOLDER, "Cycles Noise Control"
    )
    for spec in CYCLES_NOISE_CONTROL_SPECS:
        source = _cycles_render_setting_source_template(hou, spec)
        generated = hou.lop.createParmsForParameter(
            source,
            spec.parm_name,
            spec.usd_type,
            True,
            propertyname=spec.usd_name,
        )
        for parm_template in generated.parmTemplates():
            noise_folder.addParmTemplate(parm_template)
    parm_group.append(noise_folder)
    adaptive_folder = hou.FolderParmTemplate(
        CYCLES_RENDER_SETTINGS_ADAPTIVE_FOLDER, "Cycles Adaptive Sampling"
    )
    for spec in CYCLES_ADAPTIVE_CONTROL_SPECS:
        source = _cycles_render_setting_source_template(hou, spec)
        generated = hou.lop.createParmsForParameter(
            source,
            spec.parm_name,
            spec.usd_type,
            True,
            propertyname=spec.usd_name,
        )
        for parm_template in generated.parmTemplates():
            adaptive_folder.addParmTemplate(parm_template)
    parm_group.append(adaptive_folder)
    _append_cycles_render_settings_folder(
        parm_group,
        hou,
        CYCLES_RENDER_SETTINGS_DEVICE_FOLDER,
        "Cycles Device",
        CYCLES_DEVICE_CONTROL_SPECS,
    )
    _append_cycles_render_settings_folder(
        parm_group,
        hou,
        CYCLES_RENDER_SETTINGS_DISPLAY_FOLDER,
        "Cycles Display",
        CYCLES_DISPLAY_CONTROL_SPECS,
    )
    _append_cycles_render_settings_folder(
        parm_group,
        hou,
        CYCLES_RENDER_SETTINGS_DETERMINISTIC_FOLDER,
        "Cycles Final Output Repeatability",
        CYCLES_DETERMINISTIC_CONTROL_SPECS,
    )
    _append_cycles_render_settings_folder(
        parm_group, hou, CYCLES_RENDER_SETTINGS_GUIDING_FOLDER,
        "Cycles CPU Path Guiding", CYCLES_GUIDING_CONTROL_SPECS,
    )
    _append_cycles_render_settings_folder(
        parm_group, hou, CYCLES_RENDER_SETTINGS_TEMPORAL_FOLDER,
        "Cycles Advanced Denoising", CYCLES_TEMPORAL_CONTROL_SPECS,
    )
    _append_cycles_render_settings_folder(
        parm_group, hou, CYCLES_RENDER_SETTINGS_GSPLAT_FOLDER,
        "Cycles Gaussian Splats", CYCLES_GSPLAT_CONTROL_SPECS,
    )
    node.setParmTemplateGroup(parm_group)
    node.setUserData(
        CYCLES_RENDER_SETTINGS_CONTROLS_MARKER,
        CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
    )
    return CyclesRenderSettingsControlsInstallResult(
        node_path=_node_path(node),
        version=CYCLES_RENDER_SETTINGS_CONTROLS_VERSION,
        changed=True,
        property_names=tuple(spec.usd_name for spec in CYCLES_RENDER_SETTINGS_CONTROL_SPECS),
    )


def install_cycles_render_settings_controls_on_selected(
    *, hou_module: Any | None = None
) -> CyclesRenderSettingsControlsInstallResult:
    """Shelf entry point for installing controls on one selected LOP."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    selected = list(hou.selectedNodes())
    if len(selected) != 1 or not _is_render_settings_node(selected[0]):
        raise ValueError("Select exactly one standard Render Settings LOP.")
    result = install_cycles_render_settings_controls(selected[0], hou_module=hou)
    action = "Installed" if result.changed else "Already present"
    ui_available = not hasattr(hou, "isUIAvailable") or bool(hou.isUIAvailable())
    if hasattr(hou, "ui") and ui_available:
        hou.ui.displayMessage(
            f"{action}: Cycles authored-USD controls on {result.node_path}",
            title="Cycles Render Settings",
        )
    return result


@dataclass
class RenderSettingsBridgeResult:
    task_id: str
    supported_setting: str
    sample_count: int
    rop_path: str
    render_settings_node_path: str
    render_settings_prim_path: str
    set_controls: list[str] = field(default_factory=list)
    missing_controls: list[str] = field(default_factory=list)
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    claim_boundary: str = CLAIM_BOUNDARY
    unsupported_settings: tuple[str, ...] = UNSUPPORTED_SETTINGS

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "supported_setting": self.supported_setting,
            "sample_count": self.sample_count,
            "rop_path": self.rop_path,
            "render_settings_node_path": self.render_settings_node_path,
            "render_settings_prim_path": self.render_settings_prim_path,
            "set_controls": list(self.set_controls),
            "missing_controls": list(self.missing_controls),
            "before": self.before,
            "after": self.after,
            "claim_boundary": self.claim_boundary,
            "unsupported_settings": list(self.unsupported_settings),
        }


@dataclass(frozen=True)
class RenderSettings:
    renderer: str | None = RENDERER_NAME
    output_path: str | None = None
    resolution: tuple[int, int] | None = None
    frame_range: tuple[int, int] | None = None
    frame_increment: int | None = 1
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
    denoise: bool | None = None
    denoise_start_sample: int | None = None
    adaptive_sampling: bool | None = None
    deterministic_gpu: bool | None = None
    adaptive_threshold: float | None = None
    adaptive_min_samples: int | None = None
    denoising_history_id: int | None = None
    denoise_aovs: str | None = None
    denoising_temporal: bool | None = None
    guiding_training_samples: int | None = None
    use_guiding: bool | None = None
    use_gsplat_peeling: bool | None = None
    gsplat_peel_transmittance_min: float | None = None
    device: str | None = None
    device_id: str | None = None
    render_settings_prim_path: str = FALLBACK_SETTINGS_PRIM_PATH
    camera_prim_path: str | None = None
    use_environment_override: bool | None = None
    environment_prim_path: str | None = None
    environment_texture: str | None = None
    environment_color: tuple[float, float, float] | None = None
    environment_intensity: float | None = None
    environment_exposure: float | None = None
    film_exposure: float | None = None
    film_mist_start: float | None = None
    film_mist_depth: float | None = None
    film_mist_falloff: float | None = None
    enabled_aovs: str | None = None
    aov_prim_paths: str | None = None
    ipr_display_aov: str | None = None

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> "RenderSettings":
        """Normalize panel, preset, and callback aliases into one value object."""
        raw = dict(payload)
        resolution = raw.get("resolution")
        if resolution is None:
            width = raw.get("width")
            height = raw.get("height")
            if width is not None or height is not None:
                resolution = (width, height)

        frame_range = raw.get("frame_range")
        if frame_range is None:
            start = raw.get("frame_start")
            end = raw.get("frame_end")
            if start is not None or end is not None:
                frame_range = (start, end)

        has_supported_render_control = any(
            control in raw for control in SUPPORTED_PAYLOAD_CONTROLS - {"renderer"}
        )
        device = raw.get("device")
        return cls(
            renderer=raw.get(
                "renderer", RENDERER_NAME if has_supported_render_control else None
            ),
            output_path=raw.get("output_path"),
            resolution=tuple(resolution) if resolution is not None else None,
            frame_range=tuple(frame_range) if frame_range is not None else None,
            frame_increment=raw.get("frame_increment", 1),
            sample_count=raw.get("sample_count"),
            time_limit=raw.get("time_limit"),
            sample_offset=raw.get("sample_offset"),
            max_bounces=raw.get("max_bounces"),
            max_diffuse_bounces=raw.get("max_diffuse_bounces"),
            max_glossy_bounces=raw.get("max_glossy_bounces"),
            max_transmission_bounces=raw.get("max_transmission_bounces"),
            max_volume_bounces=raw.get("max_volume_bounces"),
            transparent_max_bounces=raw.get("transparent_max_bounces"),
            use_direct_light=raw.get("use_direct_light"),
            denoise=raw.get("denoise"),
            denoise_start_sample=raw.get("denoise_start_sample"),
            adaptive_sampling=raw.get("adaptive_sampling"),
            deterministic_gpu=raw.get("deterministic_gpu"),
            adaptive_threshold=raw.get("adaptive_threshold"),
            adaptive_min_samples=raw.get("adaptive_min_samples"),
            denoising_history_id=raw.get("denoising_history_id"),
            denoise_aovs=raw.get("denoise_aovs"),
            denoising_temporal=raw.get("denoising_temporal"),
            guiding_training_samples=raw.get("guiding_training_samples"),
            use_guiding=raw.get("use_guiding"),
            use_gsplat_peeling=raw.get("use_gsplat_peeling"),
            gsplat_peel_transmittance_min=raw.get("gsplat_peel_transmittance_min"),
            device=None if device is None else str(device).strip().upper(),
            device_id=raw.get("device_id"),
            render_settings_prim_path=raw.get(
                "render_settings_prim_path", FALLBACK_SETTINGS_PRIM_PATH
            ),
            camera_prim_path=raw.get("camera_prim_path"),
            use_environment_override=raw.get("use_environment_override"),
            environment_prim_path=raw.get("environment_prim_path"),
            environment_texture=raw.get("environment_texture"),
            environment_color=(
                tuple(raw["environment_color"])
                if raw.get("environment_color") is not None
                else None
            ),
            environment_intensity=raw.get("environment_intensity"),
            environment_exposure=raw.get("environment_exposure"),
            film_exposure=raw.get("film_exposure"),
            film_mist_start=raw.get("film_mist_start"),
            film_mist_depth=raw.get("film_mist_depth"),
            film_mist_falloff=raw.get("film_mist_falloff"),
            enabled_aovs=raw.get("enabled_aovs"),
            aov_prim_paths=raw.get("aov_prim_paths"),
            ipr_display_aov=raw.get("ipr_display_aov"),
        )

    def validate(self) -> "RenderSettings":
        validate_kernel_quality_values(
            sample_count=self.sample_count,
            time_limit=self.time_limit,
            sample_offset=self.sample_offset,
            max_bounces=self.max_bounces,
            max_diffuse_bounces=self.max_diffuse_bounces,
            max_glossy_bounces=self.max_glossy_bounces,
            max_transmission_bounces=self.max_transmission_bounces,
            max_volume_bounces=self.max_volume_bounces,
            transparent_max_bounces=self.transparent_max_bounces,
            use_direct_light=self.use_direct_light,
            denoise=self.denoise,
            denoise_start_sample=self.denoise_start_sample,
            adaptive_sampling=self.adaptive_sampling,
            deterministic_gpu=self.deterministic_gpu,
            adaptive_threshold=self.adaptive_threshold,
            adaptive_min_samples=self.adaptive_min_samples,
            denoising_history_id=self.denoising_history_id,
            denoise_aovs=self.denoise_aovs,
            denoising_temporal=self.denoising_temporal,
            guiding_training_samples=self.guiding_training_samples,
            use_guiding=self.use_guiding,
            use_gsplat_peeling=self.use_gsplat_peeling,
            gsplat_peel_transmittance_min=self.gsplat_peel_transmittance_min,
            device=self.device,
            device_id=self.device_id,
        )
        return self

    def to_mapping(self, *, include_unset: bool = True) -> dict[str, Any]:
        """Return the canonical payload shape consumed by all UI adapters."""
        values = {
            "renderer": self.renderer,
            "output_path": self.output_path,
            "resolution": self.resolution,
            "frame_range": self.frame_range,
            "frame_increment": self.frame_increment,
            "sample_count": self.sample_count,
            "time_limit": self.time_limit,
            "sample_offset": self.sample_offset,
            "max_bounces": self.max_bounces,
            "max_diffuse_bounces": self.max_diffuse_bounces,
            "max_glossy_bounces": self.max_glossy_bounces,
            "max_transmission_bounces": self.max_transmission_bounces,
            "max_volume_bounces": self.max_volume_bounces,
            "transparent_max_bounces": self.transparent_max_bounces,
            "use_direct_light": self.use_direct_light,
            "denoise": self.denoise,
            "denoise_start_sample": self.denoise_start_sample,
            "adaptive_sampling": self.adaptive_sampling,
            "deterministic_gpu": self.deterministic_gpu,
            "adaptive_threshold": self.adaptive_threshold,
            "adaptive_min_samples": self.adaptive_min_samples,
            "denoising_history_id": self.denoising_history_id,
            "denoise_aovs": self.denoise_aovs,
            "denoising_temporal": self.denoising_temporal,
            "guiding_training_samples": self.guiding_training_samples,
            "use_guiding": self.use_guiding,
            "use_gsplat_peeling": self.use_gsplat_peeling,
            "gsplat_peel_transmittance_min": self.gsplat_peel_transmittance_min,
            "device": self.device,
            "device_id": self.device_id,
            "render_settings_prim_path": self.render_settings_prim_path,
            "camera_prim_path": self.camera_prim_path,
            "use_environment_override": self.use_environment_override,
            "environment_prim_path": self.environment_prim_path,
            "environment_texture": self.environment_texture,
            "environment_color": self.environment_color,
            "environment_intensity": self.environment_intensity,
            "environment_exposure": self.environment_exposure,
            "film_exposure": self.film_exposure,
            "film_mist_start": self.film_mist_start,
            "film_mist_depth": self.film_mist_depth,
            "film_mist_falloff": self.film_mist_falloff,
            "enabled_aovs": self.enabled_aovs,
            "aov_prim_paths": self.aov_prim_paths,
            "ipr_display_aov": self.ipr_display_aov,
        }
        if include_unset:
            return values
        return {
            key: value
            for key, value in values.items()
            if value is not None and not (key == "device" and value == "")
        }


# Existing scripts and saved callbacks import this name. Keep identity, not a
# subclass, so constructor and isinstance behavior remain unchanged.
ArtistRenderSettings = RenderSettings


@dataclass
class ArtistRenderSettingsEntry:
    control: str
    target: str
    parameter: str | None = None
    value: Any | None = None
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        data = {
            "control": self.control,
            "target": self.target,
            "parameter": self.parameter,
            "value": self.value,
            "reason": self.reason,
        }
        return {key: value for key, value in data.items() if value is not None}


@dataclass
class ArtistRenderSettingsResult:
    applied: list[ArtistRenderSettingsEntry] = field(default_factory=list)
    missing: list[ArtistRenderSettingsEntry] = field(default_factory=list)
    unsupported: list[ArtistRenderSettingsEntry] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.applied:
            return "partial" if self.missing or self.unsupported else "applied"
        return "no_supported_controls"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "applied": [entry.as_dict() for entry in self.applied],
            "missing": [entry.as_dict() for entry in self.missing],
            "unsupported": [entry.as_dict() for entry in self.unsupported],
        }


def _node_type_name(node: Any) -> str:
    try:
        return str(node.type().name()).lower()
    except Exception:
        return ""


def _is_usd_render_rop(node: Any) -> bool:
    name = _node_type_name(node)
    return "usdrender_rop" in name or "usd_render_rop" in name


def _is_render_settings_node(node: Any) -> bool:
    return _node_type_name(node).split("::", 1)[0] == "rendersettings"


def _parm(node: Any, names: Iterable[str]) -> tuple[str, Any] | tuple[None, None]:
    if node is None:
        return None, None
    for name in names:
        parm = node.parm(name)
        if parm is not None:
            return name, parm
    return None, None


def _node_path(node: Any) -> str:
    if node is None:
        return "<missing>"
    path = getattr(node, "path", None)
    if callable(path):
        return str(path())
    return str(node)


def _eval_parm(node: Any, name: str) -> Any:
    if node is None:
        return None
    parm = node.parm(name)
    if parm is None:
        return None
    try:
        return parm.eval()
    except Exception:
        return getattr(parm, "value", None)


def _eval_first(node: Any, names: Iterable[str], default: Any = None) -> Any:
    for name in names:
        value = _eval_parm(node, name)
        if value is not None:
            return value
    return default


def _eval_toggle(node: Any, names: Iterable[str]) -> Any:
    """Normalize Houdini toggle 0/1 values without accepting other truthy data."""

    value = _eval_first(node, names)
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    return value


def _set_first(
    node: Any,
    names: Iterable[str],
    value: Any,
    label: str,
    result: RenderSettingsBridgeResult,
) -> bool:
    name, parm = _parm(node, names)
    if parm is None:
        result.missing_controls.append(label)
        return False
    if hasattr(parm, "deleteAllKeyframes"):
        parm.deleteAllKeyframes()
    parm.set(value)
    result.set_controls.append(f"{label}:{name}")
    return True


def _set_first_artist(
    node: Any,
    names: Iterable[str],
    value: Any,
    control: str,
    result: ArtistRenderSettingsResult,
) -> bool:
    name, parm = _parm(node, names)
    if parm is None:
        result.missing.append(
            ArtistRenderSettingsEntry(
                control=control,
                target=_node_path(node),
                reason=f"none of {', '.join(names)} exists",
            )
        )
        return False
    if hasattr(parm, "deleteAllKeyframes"):
        parm.deleteAllKeyframes()
    parm.set(value)
    result.applied.append(
        ArtistRenderSettingsEntry(control=control, target=_node_path(node), parameter=name, value=value)
    )
    return True


def _set_artist_property_pair(
    node: Any,
    parm_name: str,
    value: Any,
    control: str,
    result: ArtistRenderSettingsResult,
) -> bool:
    """Set one generated USD-property control/value pair atomically."""
    control_name = f"{parm_name}_control"
    control_parm = node.parm(control_name) if node is not None else None
    value_parm = node.parm(parm_name) if node is not None else None
    if control_parm is None or value_parm is None:
        missing = [
            name
            for name, parm in ((control_name, control_parm), (parm_name, value_parm))
            if parm is None
        ]
        result.missing.append(
            ArtistRenderSettingsEntry(
                control=control,
                target=_node_path(node),
                value=value,
                reason=f"generated USD property controls missing: {', '.join(missing)}",
            )
        )
        return False
    for parm in (control_parm, value_parm):
        if hasattr(parm, "deleteAllKeyframes"):
            parm.deleteAllKeyframes()
    control_parm.set("set")
    value_parm.set(value)
    result.applied.append(
        ArtistRenderSettingsEntry(
            control=control,
            target=_node_path(node),
            parameter=parm_name,
            value=value,
        )
    )
    return True


def _coerce_payload(payload: ArtistRenderSettings | Mapping[str, Any]) -> tuple[ArtistRenderSettings, dict[str, Any]]:
    if isinstance(payload, ArtistRenderSettings):
        return payload, payload.to_mapping()

    raw = dict(payload)
    return RenderSettings.from_mapping(raw), raw


def read_render_settings(
    render_rop: Any,
    render_settings_node: Any | None = None,
) -> RenderSettings:
    """Read the canonical settings state from standard Solaris nodes."""
    resolution = None
    width = _eval_first(render_rop, ("res_user1", "resx", "resolutionx", "xres"))
    height = _eval_first(render_rop, ("res_user2", "resy", "resolutiony", "yres"))
    if width is not None or height is not None:
        resolution = (width, height)

    frame_range = None
    start = _eval_first(render_rop, ("f1", "startframe"))
    end = _eval_first(render_rop, ("f2", "endframe"))
    if start is not None or end is not None:
        frame_range = (start, end)

    device = _eval_first(render_settings_node, ("cycles_device",))
    return RenderSettings(
        renderer=_eval_first(
            render_rop,
            ("renderer", "renderdelegate", "render_delegate", "hydra_renderer", "delegate"),
        ),
        output_path=_eval_first(
            render_rop, ("outputimage", "picture", "output", "vm_picture", "lopoutput")
        ),
        resolution=resolution,
        frame_range=frame_range,
        frame_increment=_eval_first(render_rop, ("f3", "frameinc"), 1),
        sample_count=_eval_first(render_settings_node, ("cycles_samples", "sample_count")),
        time_limit=_eval_first(render_settings_node, ("cycles_time_limit",)),
        sample_offset=_eval_first(render_settings_node, ("cycles_sample_offset",)),
        max_bounces=_eval_first(render_settings_node, ("cycles_max_bounce",)),
        max_diffuse_bounces=_eval_first(render_settings_node, ("cycles_max_diffuse_bounce",)),
        max_glossy_bounces=_eval_first(render_settings_node, ("cycles_max_glossy_bounce",)),
        max_transmission_bounces=_eval_first(
            render_settings_node, ("cycles_max_transmission_bounce",)
        ),
        max_volume_bounces=_eval_first(render_settings_node, ("cycles_max_volume_bounce",)),
        transparent_max_bounces=_eval_first(
            render_settings_node, ("cycles_transparent_max_bounce",)
        ),
        use_direct_light=_eval_toggle(render_settings_node, ("cycles_use_direct_light",)),
        denoise=_eval_toggle(render_settings_node, ("cycles_use_denoise",)),
        denoise_start_sample=_eval_first(
            render_settings_node, ("cycles_denoise_start_sample",)
        ),
        adaptive_sampling=_eval_toggle(
            render_settings_node, ("cycles_use_adaptive_sampling",)
        ),
        deterministic_gpu=_eval_toggle(
            render_settings_node, ("cycles_use_deterministic_gpu",)
        ),
        adaptive_threshold=_eval_first(render_settings_node, ("cycles_adaptive_threshold",)),
        adaptive_min_samples=_eval_first(
            render_settings_node, ("cycles_adaptive_min_samples",)
        ),
        use_guiding=_eval_toggle(render_settings_node, ("cycles_use_guiding",)),
        use_gsplat_peeling=_eval_toggle(render_settings_node, ("cycles_use_gsplat_peeling",)),
        gsplat_peel_transmittance_min=_eval_first(render_settings_node, ("cycles_gsplat_peel_transmittance_min",)),
        guiding_training_samples=_eval_first(render_settings_node, ("cycles_guiding_training_samples",)),
        denoising_temporal=_eval_toggle(render_settings_node, ("cycles_denoising_temporal",)),
        denoising_history_id=_eval_first(render_settings_node, ("cycles_denoising_history_id",)),
        denoise_aovs=_eval_first(render_settings_node, ("cycles_denoise_aovs",)),
        device=None if device is None else str(device).strip().upper(),
        device_id=_eval_first(render_settings_node, ("cycles_device_id",)),
        render_settings_prim_path=_eval_first(
            render_settings_node, ("primpath",), FALLBACK_SETTINGS_PRIM_PATH
        ),
    )


def apply_artist_render_settings(
    render_rop: Any,
    payload: ArtistRenderSettings | Mapping[str, Any],
    *,
    render_settings_node: Any | None = None,
    stage_node: Any | None = None,
) -> ArtistRenderSettingsResult:
    """Apply supported artist render controls to ROP / Render Settings nodes."""
    settings, raw_payload = _coerce_payload(payload)
    settings.validate()
    result = ArtistRenderSettingsResult()

    for control in sorted(set(raw_payload) - SUPPORTED_PAYLOAD_CONTROLS):
        result.unsupported.append(
            ArtistRenderSettingsEntry(
                control=control,
                target="artist_payload",
                value=raw_payload[control],
                reason="no confirmed standard Solaris Render Settings/ROP parameter",
            )
        )

    if settings.renderer is not None:
        _set_first_artist(
            render_rop,
            ("renderer", "renderdelegate", "render_delegate", "hydra_renderer", "delegate"),
            settings.renderer,
            "renderer",
            result,
        )

    if settings.output_path:
        _set_first_artist(
            render_rop,
            ("outputimage", "picture", "output", "vm_picture", "lopoutput"),
            settings.output_path,
            "output_path",
            result,
        )

    if settings.resolution is not None:
        width, height = settings.resolution
        if width is not None:
            _set_first_artist(render_rop, ("res_user1", "resx", "resolutionx", "xres"), int(width), "resolution_x", result)
        if height is not None:
            _set_first_artist(render_rop, ("res_user2", "resy", "resolutiony", "yres"), int(height), "resolution_y", result)

    if settings.frame_range is not None:
        start, end = settings.frame_range
        _set_first_artist(render_rop, ("trange",), 1, "frame_range_mode", result)
        if start is not None:
            _set_first_artist(render_rop, ("f1", "startframe"), int(start), "frame_start", result)
        if end is not None:
            _set_first_artist(render_rop, ("f2", "endframe"), int(end), "frame_end", result)
        if settings.frame_increment is not None:
            _set_first_artist(render_rop, ("f3", "frameinc"), int(settings.frame_increment), "frame_increment", result)

    quality_values = (
        settings.sample_count,
        settings.time_limit,
        settings.sample_offset,
        settings.max_bounces,
        settings.max_diffuse_bounces,
        settings.max_glossy_bounces,
        settings.max_transmission_bounces,
        settings.max_volume_bounces,
        settings.transparent_max_bounces,
        settings.use_direct_light,
        settings.denoise,
        settings.denoise_start_sample,
        settings.adaptive_sampling,
        settings.deterministic_gpu,
        settings.adaptive_threshold,
        settings.adaptive_min_samples,
        settings.denoising_history_id,
        settings.denoise_aovs,
        settings.denoising_temporal,
        settings.guiding_training_samples,
        settings.use_guiding,
        settings.use_gsplat_peeling,
        settings.gsplat_peel_transmittance_min,
        settings.device,
        settings.device_id,
    )
    if any(value is not None for value in quality_values):
        if render_settings_node is None:
            for control, value in (
                ("sample_count", settings.sample_count),
                ("time_limit", settings.time_limit),
                ("sample_offset", settings.sample_offset),
                ("max_bounces", settings.max_bounces),
                ("max_diffuse_bounces", settings.max_diffuse_bounces),
                ("max_glossy_bounces", settings.max_glossy_bounces),
                ("max_transmission_bounces", settings.max_transmission_bounces),
                ("max_volume_bounces", settings.max_volume_bounces),
                ("transparent_max_bounces", settings.transparent_max_bounces),
                ("use_direct_light", settings.use_direct_light),
                ("denoise", settings.denoise),
                ("denoise_start_sample", settings.denoise_start_sample),
                ("adaptive_sampling", settings.adaptive_sampling),
                ("deterministic_gpu", settings.deterministic_gpu),
                ("adaptive_threshold", settings.adaptive_threshold),
                ("adaptive_min_samples", settings.adaptive_min_samples),
                ("denoising_history_id", settings.denoising_history_id),
                ("denoise_aovs", settings.denoise_aovs),
                ("denoising_temporal", settings.denoising_temporal),
                ("guiding_training_samples", settings.guiding_training_samples),
                ("use_guiding", settings.use_guiding),
                ("use_gsplat_peeling", settings.use_gsplat_peeling),
                ("gsplat_peel_transmittance_min", settings.gsplat_peel_transmittance_min),
                ("device", settings.device),
                ("device_id", settings.device_id),
            ):
                if value is not None:
                    result.missing.append(
                        ArtistRenderSettingsEntry(
                            control=control,
                            target="render_settings_node",
                            value=value,
                            reason="standard Render Settings node was not provided",
                        )
                    )
        else:
            _set_first_artist(
                render_settings_node,
                ("primpath",),
                settings.render_settings_prim_path,
                "render_settings_prim_path",
                result,
            )
            property_applied = False
            if settings.sample_count is not None:
                sample_count = int(settings.sample_count)
                if _set_first_artist(
                    render_settings_node,
                    ("sample_count",),
                    sample_count,
                    "sample_count",
                    result,
                ):
                    property_applied = True
                # Preserve the legacy sample-only bridge when the generated
                # Cycles property interface has not been installed yet.
                if render_settings_node.parm("cycles_samples") is not None:
                    property_applied = _set_artist_property_pair(
                        render_settings_node,
                        "cycles_samples",
                        sample_count,
                        "cycles_samples",
                        result,
                    ) or property_applied
            for value, parm_name, control, cast in (
                (settings.time_limit, "cycles_time_limit", "time_limit", float),
                (settings.sample_offset, "cycles_sample_offset", "sample_offset", int),
                (settings.max_bounces, "cycles_max_bounce", "max_bounces", int),
                (
                    settings.max_diffuse_bounces,
                    "cycles_max_diffuse_bounce",
                    "max_diffuse_bounces",
                    int,
                ),
                (
                    settings.max_glossy_bounces,
                    "cycles_max_glossy_bounce",
                    "max_glossy_bounces",
                    int,
                ),
                (
                    settings.max_transmission_bounces,
                    "cycles_max_transmission_bounce",
                    "max_transmission_bounces",
                    int,
                ),
                (
                    settings.max_volume_bounces,
                    "cycles_max_volume_bounce",
                    "max_volume_bounces",
                    int,
                ),
                (
                    settings.transparent_max_bounces,
                    "cycles_transparent_max_bounce",
                    "transparent_max_bounces",
                    int,
                ),
                (settings.use_direct_light, "cycles_use_direct_light", "use_direct_light", bool),
                (settings.denoise, "cycles_use_denoise", "denoise", bool),
                (
                    settings.denoise_start_sample,
                    "cycles_denoise_start_sample",
                    "denoise_start_sample",
                    int,
                ),
                (
                    settings.adaptive_sampling,
                    "cycles_use_adaptive_sampling",
                    "adaptive_sampling",
                    bool,
                ),
                (
                    settings.deterministic_gpu,
                    "cycles_use_deterministic_gpu",
                    "deterministic_gpu",
                    bool,
                ),
                (
                    settings.adaptive_threshold,
                    "cycles_adaptive_threshold",
                    "adaptive_threshold",
                    float,
                ),
                (
                    settings.adaptive_min_samples,
                    "cycles_adaptive_min_samples",
                    "adaptive_min_samples",
                    int,
                ),
                (settings.use_guiding, "cycles_use_guiding", "use_guiding", bool),
                (settings.use_gsplat_peeling, "cycles_use_gsplat_peeling", "use_gsplat_peeling", bool),
                (settings.gsplat_peel_transmittance_min, "cycles_gsplat_peel_transmittance_min", "gsplat_peel_transmittance_min", float),
                (settings.guiding_training_samples, "cycles_guiding_training_samples", "guiding_training_samples", int),
                (settings.denoising_temporal, "cycles_denoising_temporal", "denoising_temporal", bool),
                (settings.denoising_history_id, "cycles_denoising_history_id", "denoising_history_id", int),
                (settings.denoise_aovs, "cycles_denoise_aovs", "denoise_aovs", str),
                (
                    settings.device,
                    "cycles_device",
                    "device",
                    lambda value: str(value).strip().upper(),
                ),
                (
                    settings.device_id,
                    "cycles_device_id",
                    "device_id",
                    lambda value: str(value).strip(),
                ),
            ):
                if value is not None:
                    property_applied = _set_artist_property_pair(
                        render_settings_node,
                        parm_name,
                        cast(value),
                        control,
                        result,
                    ) or property_applied
            if property_applied:
                _set_first_artist(
                    render_rop,
                    ("rendersettings",),
                    settings.render_settings_prim_path,
                    "render_settings_path",
                    result,
                )
                if stage_node is not None:
                    _set_first_artist(render_rop, ("loppath",), _node_path(stage_node), "lop_path", result)

    return result


def apply_render_settings(
    render_rop: Any,
    values: RenderSettings | Mapping[str, Any],
    *,
    render_settings_node: Any | None = None,
    stage_node: Any | None = None,
) -> ArtistRenderSettingsResult:
    """Apply canonical settings while preserving the legacy result contract."""
    return apply_artist_render_settings(
        render_rop,
        values,
        render_settings_node=render_settings_node,
        stage_node=stage_node,
    )


def _snapshot_rop(node: Any) -> dict[str, Any]:
    return {
        "path": node.path(),
        "type": _node_type_name(node),
        "renderer": _eval_parm(node, "renderer"),
        "loppath": _eval_parm(node, "loppath"),
        "rendersettings": _eval_parm(node, "rendersettings"),
        "outputimage": _eval_parm(node, "outputimage"),
        "res_user1": _eval_parm(node, "res_user1"),
        "res_user2": _eval_parm(node, "res_user2"),
    }


def _snapshot_settings(node: Any) -> dict[str, Any]:
    return {
        "path": node.path(),
        "type": _node_type_name(node),
        "primpath": _eval_parm(node, "primpath"),
        "sample_count": _eval_parm(node, "sample_count"),
        "camera": _eval_parm(node, "camera"),
        "products": _eval_parm(node, "products"),
        "resolution1": _eval_parm(node, "resolution1"),
        "resolution2": _eval_parm(node, "resolution2"),
    }


def _children(node: Any) -> list[Any]:
    if not hasattr(node, "children"):
        return []
    try:
        return list(node.children())
    except Exception:
        return []


def _find_stage(hou: Any) -> Any:
    stage = hou.node("/stage")
    if stage is None:
        raise RuntimeError("Could not find /stage; run the Cycles Solaris setup tool first.")
    return stage


def _node_or_none(hou: Any, path: str | None) -> Any | None:
    if not path:
        return None
    try:
        return hou.node(path)
    except Exception:
        return None


def _selected_render_rop(hou: Any) -> Any | None:
    try:
        selected = list(hou.selectedNodes())
    except Exception:
        return None
    for node in selected:
        if _is_usd_render_rop(node):
            return node
    return None


def _find_target_rop(hou: Any, stage: Any, rop_path: str | None) -> Any:
    requested = _node_or_none(hou, rop_path)
    if requested is not None:
        if not _is_usd_render_rop(requested):
            raise RuntimeError(f"Requested target is not a USD Render ROP: {requested.path()}")
        return requested

    selected = _selected_render_rop(hou)
    if selected is not None:
        return selected

    ux_rop = _node_or_none(hou, DEFAULT_UX004_ROP_PATH)
    if ux_rop is not None:
        return ux_rop

    for child in _children(stage):
        if _is_usd_render_rop(child):
            return child

    raise RuntimeError("Could not find a USD Render ROP to wire to Render Settings.")


def _settings_by_prim_path(stage: Any, prim_path: str | None) -> Any | None:
    if not prim_path:
        return None
    for child in _children(stage):
        if _is_render_settings_node(child) and _eval_parm(child, "primpath") == prim_path:
            return child
    return None


def _find_or_create_settings(
    hou: Any,
    stage: Any,
    rop: Any,
    settings_path: str | None,
) -> tuple[Any, str]:
    requested = _node_or_none(hou, settings_path)
    if requested is not None:
        if not _is_render_settings_node(requested):
            raise RuntimeError(f"Requested target is not a Render Settings LOP: {requested.path()}")
        prim_path = _eval_parm(requested, "primpath") or DEFAULT_SETTINGS_PRIM_PATH
        return requested, str(prim_path)

    existing_rop_prim = _eval_parm(rop, "rendersettings")
    by_prim = _settings_by_prim_path(stage, existing_rop_prim)
    if by_prim is not None:
        return by_prim, str(existing_rop_prim)

    ux_settings = _node_or_none(hou, DEFAULT_UX004_SETTINGS_PATH)
    if ux_settings is not None:
        prim_path = _eval_parm(ux_settings, "primpath") or DEFAULT_SETTINGS_PRIM_PATH
        return ux_settings, str(prim_path)

    existing = stage.node(DEFAULT_SETTINGS_NODE_NAME) if hasattr(stage, "node") else None
    if existing is not None:
        prim_path = _eval_parm(existing, "primpath") or FALLBACK_SETTINGS_PRIM_PATH
        return existing, str(prim_path)

    try:
        created = stage.createNode("rendersettings", DEFAULT_SETTINGS_NODE_NAME)
    except Exception as exc:
        raise RuntimeError("Could not create a Render Settings LOP for sample_count.") from exc
    return created, FALLBACK_SETTINGS_PRIM_PATH


def apply_sample_count(
    sample_count: int,
    *,
    hou_module: Any | None = None,
    rop_path: str | None = None,
    settings_path: str | None = None,
) -> RenderSettingsBridgeResult:
    """Set one supported Solaris render setting and wire the target ROP to it."""
    if sample_count <= 0:
        raise ValueError("sample_count must be a positive integer")

    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    stage = _find_stage(hou)
    rop = _find_target_rop(hou, stage, rop_path)
    settings, prim_path = _find_or_create_settings(hou, stage, rop, settings_path)

    result = RenderSettingsBridgeResult(
        task_id=TASK_ID,
        supported_setting=SUPPORTED_SETTING,
        sample_count=int(sample_count),
        rop_path=rop.path(),
        render_settings_node_path=settings.path(),
        render_settings_prim_path=prim_path,
        before={
            "rop": _snapshot_rop(rop),
            "render_settings": _snapshot_settings(settings),
        },
    )

    _set_first(settings, ("primpath",), prim_path, "render_settings_prim_path", result)
    _set_first(settings, ("sample_count",), int(sample_count), "render_settings_sample_count", result)
    _set_first(rop, ("renderer",), RENDERER_NAME, "renderer", result)
    _set_first(rop, ("rendersettings",), prim_path, "render_settings_path", result)
    _set_first(rop, ("loppath",), settings.path(), "render_settings_lop_path", result)

    if hasattr(settings, "setDisplayFlag"):
        try:
            settings.setDisplayFlag(True)
        except Exception:
            pass
    if hasattr(settings, "setRenderFlag"):
        try:
            settings.setRenderFlag(True)
        except Exception:
            pass
    if hasattr(settings, "moveToGoodPosition"):
        settings.moveToGoodPosition()

    result.after = {
        "rop": _snapshot_rop(rop),
        "render_settings": _snapshot_settings(settings),
    }
    return result


def _parse_positive_int(text: str) -> int:
    try:
        value = int(text.strip())
    except ValueError as exc:
        raise ValueError("sample_count must be a positive integer") from exc
    if value <= 0:
        raise ValueError("sample_count must be a positive integer")
    return value


def prompt_and_apply_sample_count(default_sample_count: int = DEFAULT_SAMPLE_COUNT) -> RenderSettingsBridgeResult | None:
    import hou  # type: ignore

    button, value = hou.ui.readInput(
        "Cycles Render Settings Sample Count",
        buttons=("Apply", "Cancel"),
        default_choice=0,
        close_choice=1,
        initial_contents=str(default_sample_count),
        help=(
            "Supported slice: standard Solaris Render Settings sample_count. "
            "Other Cycles render settings remain outside this bridge."
        ),
    )
    if button != 0:
        return None

    try:
        result = apply_sample_count(_parse_positive_int(value), hou_module=hou)
    except Exception as exc:
        hou.ui.displayMessage(str(exc), severity=hou.severityType.Error)
        return None

    missing = ", ".join(result.missing_controls) if result.missing_controls else "none"
    hou.ui.displayMessage(
        "\n".join(
            [
                f"Cycles sample_count: {result.sample_count}",
                f"Render Settings LOP: {result.render_settings_node_path}",
                f"Render Settings prim: {result.render_settings_prim_path}",
                f"USD Render ROP: {result.rop_path}",
                f"Missing optional controls: {missing}",
                "Supported: sample_count only.",
            ]
        )
    )
    return result
