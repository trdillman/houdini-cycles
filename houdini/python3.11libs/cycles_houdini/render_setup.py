"""Graph-visible Cycles Render Setup HDA built from standard Solaris nodes."""

from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any

from cycles_houdini import (
    artist_tools,
    hda_registry,
    render_preferences,
    render_presets,
    render_settings_bridge,
    solaris_authoring,
)
from cycles_houdini.qt_compat import qt_core as _qt_core
from cycles_houdini.qt_compat import qt_widgets as _qt_widgets
from cycles_houdini.device_selection import normalize_device_spec


HDA_TYPE_NAME = "cycles::render_setup::1.0"
HDA_LABEL = "Legacy Solaris Cycles Render Setup"
HDA_FILE_NAME = "cycles_render_setup.hda"
HDA_ICON = "Cycles_RenderSetup.svg"
HDA_NODE_NAME = "cycles_render_setup"
RENDER_ROP_NODE_NAME = "cycles_usd_render"
OUTPUT_NODE_NAME = "output0"
ENVIRONMENT_NODE_NAME = "cycles_environment_dome_light"
LEGACY_RENDER_TARGET_TAB_COUNT = 10
DEFAULT_CAMERA_PRIM_PATH = "/cameras/camera1"
DEFAULT_ENVIRONMENT_PRIM_PATH = "/World/Lights/CyclesEnvironment"
AOV_PRESETS = {
    "beauty": ("beauty", "alpha"),
    "lookdev": (
        "beauty",
        "alpha",
        "depth",
        "normal",
        "position",
        "motion",
        "mist",
        "uv",
    ),
    "transport": (
        "beauty",
        "emission",
        "diffuse_color",
        "glossy_color",
        "diffuse_direct",
        "diffuse_indirect",
        "glossy_direct",
        "glossy_indirect",
    ),
    "cryptomatte": (
        "beauty",
        "cryptomatte_object",
        "cryptomatte_object01",
        "cryptomatte_material",
        "cryptomatte_material01",
        "cryptomatte_asset",
        "cryptomatte_asset01",
    ),
    "production": tuple(artist_tools.RENDER_VAR_SPECS),
}
AOV_PRESET_LABELS = {
    "beauty": "Beauty + Alpha",
    "lookdev": "Lookdev Utilities",
    "transport": "Light Transport",
    "cryptomatte": "Cryptomatte",
    "production": "All Supported Alpha AOVs",
}
DEFAULT_AOV_PRESET = "lookdev"
DEFAULT_AOVS = AOV_PRESETS[DEFAULT_AOV_PRESET]
ALL_ALPHA_AOVS = AOV_PRESETS["production"]


def package_hda_path() -> Path:
    """Return the package-local Render Setup HDA path."""
    return houdini_root() / "otls" / HDA_FILE_NAME


def _button(
    hou: Any,
    name: str,
    label: str,
    callback: str,
    help_text: str,
    *,
    join_with_next: bool = False,
) -> Any:
    button = hou.ButtonParmTemplate(
        name,
        label,
        script_callback=callback,
        script_callback_language=hou.scriptLanguage.Python,
        help=help_text,
    )
    button.setJoinWithNext(join_with_next)
    return button


def _setting_template(hou: Any, spec: Any) -> Any:
    common = {
        "default_value": (spec.default,),
        "help": spec.help or f"Authors {spec.usd_name} on the internal standard Render Settings LOP.",
    }
    if spec.kind == "int":
        return hou.IntParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            min=int(spec.minimum or 0),
            min_is_strict=True,
            **common,
        )
    if spec.kind == "float":
        return hou.FloatParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            min=float(spec.minimum or 0.0),
            min_is_strict=True,
            **common,
        )
    if spec.kind == "toggle":
        return hou.ToggleParmTemplate(
            spec.parm_name,
            spec.label,
            default_value=bool(spec.default),
            help=common["help"],
        )
    if spec.kind == "string_menu":
        return hou.StringParmTemplate(
            spec.parm_name,
            spec.label,
            1,
            menu_items=spec.menu_items,
            menu_labels=spec.menu_labels,
            **common,
        )
    return hou.StringParmTemplate(spec.parm_name, spec.label, 1, **common)


def _controls_folder(hou: Any, name: str, label: str, specs: tuple[Any, ...]) -> Any:
    return hou.FolderParmTemplate(
        name,
        label,
        tuple(_setting_template(hou, spec) for spec in specs),
    )


def _hidden_legacy_render_target_templates(hou: Any) -> tuple[Any, ...]:
    """Keep pre-tab Render Target scenes loadable without restoring old UI."""
    legacy_root = hou.FolderParmTemplate(
        "cycles_render_target",
        "Legacy Render Target Folder",
        (
            hou.LabelParmTemplate(
                "cycles_render_target_intro", "Legacy Render Target Intro"
            ),
            hou.FolderParmTemplate(
                "cycles_device_controls",
                "Legacy Device Controls Folder",
                (),
                folder_type=hou.folderType.Simple,
            ),
            hou.FolderParmTemplate(
                "cycles_workflow_actions",
                "Legacy Workflow Actions Folder",
                (
                    _button(
                        hou,
                        "create_pbr_material",
                        "Legacy Create Cycles Material Builder",
                        "from cycles_houdini import pbr_builder; pbr_builder.create_cycles_native_material()",
                        "Compatibility alias for scenes saved before the renderer-familiar tab layout.",
                    ),
                ),
                folder_type=hou.folderType.Simple,
            ),
        ),
        folder_type=hou.folderType.Tabs,
    )
    legacy_tabs = tuple(
        hou.FolderParmTemplate(
            f"cycles_render_target_legacy_{index}",
            f"Legacy Render Target Tab {index + 1}",
            (),
            folder_type=hou.folderType.Tabs,
        )
        for index in range(1, LEGACY_RENDER_TARGET_TAB_COUNT)
    )
    templates = (legacy_root, *legacy_tabs)
    for template in templates:
        template.hide(True)
    return templates


def _aov_prim_paths(aov_names: tuple[str, ...]) -> str:
    return " ".join(
        artist_tools.render_var_prim_path("color" if name == "beauty" else name)
        for name in aov_names
    )


def _render_setup_parm_group(hou: Any) -> Any:
    group = hou.ParmTemplateGroup()
    for template in _hidden_legacy_render_target_templates(hou):
        group.append(template)

    group.append(
        hou.LabelParmTemplate(
            "cycles_status_header",
            "Cycles Renderer — viewport IPR and final output share this Render Setup.",
        )
    )
    group.append(
        hou.StringParmTemplate(
            "active_device_proof",
            "Active Renderer Device",
            1,
            default_value=("Not verified",),
            help=(
                "Renderer-written selected_requested_device evidence. "
                "This is active-device proof, not the requested menu value."
            ),
        )
    )
    group.append(
        hou.StringParmTemplate(
            "render_status",
            "Render Status",
            1,
            default_value=("Ready",),
        )
    )
    group.append(
        _button(
            hou,
            "start_ipr",
            "Start IPR",
            "from cycles_houdini import render_setup; render_setup.start_ipr(hou.pwd(), restart=False)",
            "Open or reuse a Solaris Scene Viewer and select HdCyclesPlugin.",
            join_with_next=True,
        )
    )
    group.append(
        _button(
            hou,
            "pause_ipr",
            "Pause",
            "from cycles_houdini import render_setup; render_setup.set_ipr_paused(hou.pwd(), paused=True)",
            "Pause the active Cycles Scene Viewer renderer without changing scene settings.",
            join_with_next=True,
        )
    )
    group.append(
        _button(
            hou,
            "resume_ipr",
            "Resume",
            "from cycles_houdini import render_setup; render_setup.set_ipr_paused(hou.pwd(), paused=False)",
            "Resume the paused Cycles Scene Viewer renderer.",
            join_with_next=True,
        )
    )
    group.append(
        _button(
            hou,
            "restart_ipr",
            "Restart",
            "from cycles_houdini import render_setup; render_setup.start_ipr(hou.pwd(), restart=True)",
            "Replace the active Cycles delegate after a device or lifecycle change.",
            join_with_next=True,
        )
    )
    group.append(
        _button(
            hou,
            "cancel_ipr",
            "Stop",
            "from cycles_houdini import render_setup; render_setup.cancel_ipr(hou.pwd())",
            "End the active Cycles IPR by returning the Scene Viewer to Houdini GL.",
            join_with_next=True,
        )
    )
    group.append(
        _button(
            hou,
            "render_to_disk",
            "Render to Disk",
            "from cycles_houdini import render_setup; render_setup.render_to_disk(hou.pwd())",
            "Render through the internal standard USD Render ROP using HdCyclesPlugin.",
        )
    )
    render_folder = hou.FolderParmTemplate(
        "cycles_render",
        "Render",
        (
            hou.LabelParmTemplate(
                "cycles_render_intro",
                "Final output and local render presets. IPR uses the same authored scene settings.",
            ),
            hou.StringParmTemplate(
                "output_path",
                "Output EXR",
                1,
                default_value=(artist_tools.DEFAULT_OUTPUT,),
                string_type=hou.stringParmType.FileReference,
                file_type=hou.fileType.Image,
            ),
            hou.IntParmTemplate(
                "resolution",
                "Resolution",
                2,
                default_value=artist_tools.DEFAULT_RESOLUTION,
            ),
            hou.IntParmTemplate("frame_range", "Frame Range", 2, default_value=(1, 1)),
            hou.FolderParmTemplate(
                "cycles_render_presets",
                "Presets",
                (
                    hou.StringParmTemplate(
                        "local_preset_name",
                        "Local Preset",
                        1,
                        default_value=("studio-lookdev",),
                        item_generator_script=(
                            "from cycles_houdini import render_setup\n"
                            "return render_setup.local_preset_menu_items()"
                        ),
                        item_generator_script_language=hou.scriptLanguage.Python,
                        menu_type=hou.menuType.Normal,
                    ),
                    _button(
                        hou,
                        "save_local_render_preset",
                        "Save Local Preset",
                        "from cycles_houdini import render_setup; render_setup.save_local_render_preset(hou.pwd())",
                        "Save supported scene-authored Render Target values in the local versioned preset library.",
                        join_with_next=True,
                    ),
                    _button(
                        hou,
                        "apply_local_render_preset",
                        "Apply Local Preset",
                        "from cycles_houdini import render_setup; render_setup.apply_local_render_preset(hou.pwd())",
                        "Apply a local preset to this scene's authoritative Render Target parameters.",
                    ),
                ),
                folder_type=hou.folderType.Simple,
            ),
        ),
    )
    device_template = _setting_template(
        hou,
        render_settings_bridge.CYCLES_DEVICE_CONTROL_SPECS[0],
    )
    device_template.setScriptCallback(
        "from cycles_houdini import render_setup; "
        "render_setup.sync_device_id_for_backend(kwargs['node'])"
    )
    device_template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    gpu_disable_when = "{ cycles_device == CPU }"
    device_id_template = hou.StringParmTemplate(
        "cycles_device_id",
        "GPU",
        1,
        default_value=("",),
        item_generator_script=(
            "from cycles_houdini import render_setup\n"
            "return render_setup.device_menu_items(kwargs['node'])"
        ),
        item_generator_script_language=hou.scriptLanguage.Python,
        menu_type=hou.menuType.Normal,
        help="Exact device IDs discovered by the loaded Cycles renderer for the selected backend.",
    )
    device_id_template.setConditional(hou.parmCondType.DisableWhen, gpu_disable_when)
    use_best_gpu_template = _button(
        hou,
        "use_best_gpu",
        "Use Best GPU",
        "from cycles_houdini import render_setup; render_setup.use_best_gpu(hou.pwd())",
        "Choose a GPU reported by the loaded renderer; unavailable GPUs never become CPU silently.",
    )
    use_best_gpu_template.setConditional(hou.parmCondType.DisableWhen, gpu_disable_when)
    group.append(
        render_folder
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_kernel",
            "Kernel",
            (
                hou.LabelParmTemplate(
                    "cycles_kernel_intro",
                    "Cycles device, sampling, denoising, and light-path controls author the internal USD Render Settings prim.",
                ),
                hou.FolderParmTemplate(
                    "cycles_kernel_device",
                    "Device",
                    (
                        device_template,
                        device_id_template,
                        use_best_gpu_template,
                        _button(
                            hou,
                            "apply_device_restart_ipr",
                            "Apply Device + Restart IPR",
                            "from cycles_houdini import render_setup; render_setup.start_ipr(hou.pwd(), restart=True)",
                            "Validate the selected device, cook the authored USD settings, and replace the Cycles delegate.",
                        ),
                    ),
                    folder_type=hou.folderType.Simple,
                ),
                hou.FolderParmTemplate(
                    "cycles_kernel_sampling",
                    "Sampling",
                    (
                        _setting_template(
                            hou,
                            render_settings_bridge.CYCLES_KERNEL_QUALITY_CONTROL_SPECS[
                                0
                            ],
                        ),
                        _setting_template(
                            hou,
                            render_settings_bridge.CYCLES_ADAPTIVE_CONTROL_SPECS[0],
                        ),
                        *tuple(
                            _setting_template(hou, spec)
                            for spec in render_settings_bridge.CYCLES_KERNEL_QUALITY_CONTROL_SPECS[1:3]
                        ),
                        *tuple(
                            _setting_template(hou, spec)
                            for spec in (render_settings_bridge.CYCLES_ADAPTIVE_CONTROL_SPECS[1:]
                                         + render_settings_bridge.CYCLES_GUIDING_CONTROL_SPECS
                                         + render_settings_bridge.CYCLES_GSPLAT_CONTROL_SPECS)
                        ),
                    ),
                    folder_type=hou.folderType.Simple,
                ),
                hou.FolderParmTemplate(
                    "cycles_kernel_repeatability",
                    "Final Output Repeatability",
                    tuple(
                        _setting_template(hou, spec)
                        for spec in render_settings_bridge.CYCLES_DETERMINISTIC_CONTROL_SPECS
                    ),
                    folder_type=hou.folderType.Simple,
                ),
                hou.FolderParmTemplate(
                    "cycles_kernel_denoising",
                    "Denoising",
                    tuple(
                        _setting_template(hou, spec)
                        for spec in (render_settings_bridge.CYCLES_NOISE_CONTROL_SPECS
                                     + render_settings_bridge.CYCLES_TEMPORAL_CONTROL_SPECS)
                    ),
                    folder_type=hou.folderType.Simple,
                ),
                hou.FolderParmTemplate(
                    "cycles_kernel_light_paths",
                    "Light Paths",
                    (
                        *tuple(
                            _setting_template(hou, spec)
                            for spec in render_settings_bridge.CYCLES_KERNEL_QUALITY_CONTROL_SPECS[3:]
                        ),
                        *tuple(
                            _setting_template(hou, spec)
                            for spec in render_settings_bridge.CYCLES_RAY_DEPTH_CONTROL_SPECS
                        ),
                    ),
                    folder_type=hou.folderType.Simple,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_camera",
            "Camera",
            (
                hou.StringParmTemplate(
                    "camera_prim_path",
                    "Camera",
                    1,
                    default_value=(DEFAULT_CAMERA_PRIM_PATH,),
                    string_type=hou.stringParmType.NodeReference,
                    help="Standard USD camera prim used by Render Settings, Render Product, and USD Render.",
                ),
                _button(
                    hou,
                    "select_bound_camera_lop",
                    "Select Camera LOP",
                    "from cycles_houdini import render_setup; render_setup.select_bound_camera_lop(kwargs['node'])",
                    "Select the upstream standard Camera LOP that authors the bound USD camera prim.",
                    join_with_next=True,
                ),
                _button(
                    hou,
                    "create_bound_camera_lop",
                    "Create / Bind Camera",
                    "from cycles_houdini import render_setup; render_setup.create_bound_camera_lop(kwargs['node'])",
                    "Create a standard Camera LOP immediately upstream, preserve the existing input, and bind its USD prim.",
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_environment_camera",
            "Environment",
            (
                hou.LabelParmTemplate(
                    "cycles_environment_note",
                    "Create a standard graph-visible Solaris Dome Light, then edit its texture, color, intensity, and exposure directly.",
                ),
                _button(
                    hou,
                    "create_bound_environment_lop",
                    "Create / Edit Environment Dome",
                    "from cycles_houdini import render_setup; render_setup.create_bound_environment_lop(kwargs['node'])",
                    "Create or select the standard upstream Dome Light used by this Render Target.",
                ),
                _button(
                    hou,
                    "select_bound_environment_lop",
                    "Select Environment Dome",
                    "from cycles_houdini import render_setup; render_setup.select_bound_environment_lop(kwargs['node'])",
                    "Select the standard upstream Dome Light without creating a duplicate.",
                    join_with_next=False,
                ),
                hou.StringParmTemplate(
                    "environment_prim_path",
                    "Environment Prim",
                    1,
                    default_value=(DEFAULT_ENVIRONMENT_PRIM_PATH,),
                    help="USD prim path for the optional standard Dome Light.",
                ),
                hou.FolderParmTemplate(
                    "cycles_legacy_environment",
                    "Legacy Internal Override",
                    (
                        hou.ToggleParmTemplate(
                            "use_environment_override",
                            "Enable Legacy Internal Dome",
                            default_value=False,
                            help="Compatibility control for existing scenes. New scenes should use the graph-visible standard Dome Light above.",
                        ),
                        hou.StringParmTemplate(
                            "environment_texture",
                            "Environment Texture",
                            1,
                            default_value=("",),
                            string_type=hou.stringParmType.FileReference,
                            file_type=hou.fileType.Image,
                        ),
                        hou.FloatParmTemplate(
                            "environment_color",
                            "Environment Color",
                            3,
                            default_value=(1.0, 1.0, 1.0),
                            min=0.0,
                            naming_scheme=hou.parmNamingScheme.RGBA,
                        ),
                        hou.FloatParmTemplate(
                            "environment_intensity",
                            "Environment Intensity",
                            1,
                            default_value=(1.0,),
                            min=0.0,
                        ),
                        hou.FloatParmTemplate(
                            "environment_exposure",
                            "Environment Exposure",
                            1,
                            default_value=(0.0,),
                        ),
                    ),
                    folder_type=hou.folderType.Simple,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_imager",
            "Imager",
            (
                *tuple(
                    _setting_template(hou, spec)
                    for spec in render_settings_bridge.CYCLES_FILM_CONTROL_SPECS
                ),
                hou.LabelParmTemplate(
                    "cycles_color_management_note",
                    "Display and output color management use Houdini's standard OCIO/view controls; Cycles does not keep a duplicate scene-state copy.",
                ),
                hou.LabelParmTemplate(
                    "cycles_transparency_note",
                    "Without an enabled Dome Light, Cycles renders a transparent background. Create or enable the graph-visible Environment Dome to light the scene.",
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_aovs",
            "AOVs",
            (
                hou.StringParmTemplate(
                    "aov_preset",
                    "AOV Preset",
                    1,
                    default_value=(DEFAULT_AOV_PRESET,),
                    menu_items=tuple(AOV_PRESETS),
                    menu_labels=tuple(AOV_PRESET_LABELS[key] for key in AOV_PRESETS),
                    menu_type=hou.menuType.Normal,
                ),
                _button(
                    hou,
                    "apply_aov_preset",
                    "Apply AOV Preset",
                    "from cycles_houdini import render_setup; render_setup.apply_aov_preset(hou.pwd())",
                    "Update the standard Render Product orderedVars relationship from this preset.",
                ),
                hou.StringParmTemplate(
                    "enabled_aovs",
                    "Enabled Passes",
                    1,
                    default_value=(", ".join(DEFAULT_AOVS),),
                ),
                hou.StringParmTemplate(
                    "aov_prim_paths",
                    "Ordered Render Vars",
                    1,
                    default_value=(_aov_prim_paths(DEFAULT_AOVS),),
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_materials",
            "Materials",
            (
                hou.LabelParmTemplate(
                    "cycles_native_material_note",
                    "Native Cycles Materials use the dedicated, filtered Cycles shader node family.",
                ),
                _button(
                    hou,
                    "open_native_material_builder",
                    "Create Cycles Material Builder",
                    "from cycles_houdini import pbr_builder; pbr_builder.create_cycles_native_material()",
                    "Create or reuse the native Cycles Material Builder and enter it in the active Network Editor.",
                ),
                hou.LabelParmTemplate(
                    "cycles_native_material_nodes",
                    "Principled Surface, Image Texture, Normal Map, Bump, Emission, Mix Shader, Displacement, Material Output, and Principled Volume.",
                ),
                hou.FolderParmTemplate(
                    "cycles_portable_material_compatibility",
                    "Portable USD Compatibility",
                    (
                        hou.LabelParmTemplate(
                            "cycles_portable_material_note",
                            "Use this only when a portable USD Preview Surface graph is preferred over native Cycles nodes.",
                        ),
                        _button(
                            hou,
                            "create_portable_pbr_material",
                            "Create Portable USD Material",
                            "from cycles_houdini import pbr_builder; pbr_builder.create_cycles_pbr_material()",
                            "Create the supported portable USD material starter and enter its builder.",
                        ),
                    ),
                    folder_type=hou.folderType.Simple,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_ipr",
            "IPR",
            (
                hou.LabelParmTemplate(
                    "cycles_ipr_intro",
                    "Start, pause, resume, restart, stop, and render from the always-visible toolbar above. This tab controls viewport presentation and telemetry.",
                ),
                _button(
                    hou,
                    "render_region",
                    "Render Region Tool",
                    "from cycles_houdini import render_setup; render_setup.activate_render_region(hou.pwd())",
                    "Activate Houdini's standard Scene Viewer Render Region tool for the Cycles delegate.",
                ),
                hou.StringParmTemplate(
                    "runtime_telemetry",
                    "Live GPU / Render Activity",
                    1,
                    default_value=("Not sampled",),
                    help="Current renderer sample activity and bounded NVIDIA utilization/VRAM telemetry.",
                ),
                hou.StringParmTemplate(
                    "ipr_display_aov",
                    "Display AOV",
                    1,
                    default_value=("beauty",),
                    menu_items=render_settings_bridge.CYCLES_DISPLAY_CONTROL_SPECS[0].menu_items,
                    menu_labels=render_settings_bridge.CYCLES_DISPLAY_CONTROL_SPECS[0].menu_labels,
                    menu_type=hou.menuType.Normal,
                    help="Make this supported AOV the first viewport render binding and restart Cycles IPR.",
                ),
                _button(
                    hou,
                    "apply_ipr_display_aov",
                    "Show Selected AOV",
                    "from cycles_houdini import render_setup; render_setup.select_ipr_aov(hou.pwd())",
                    "Reorder the standard Render Vars so Houdini selects this AOV for the Cycles viewport, then restart IPR.",
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_system",
            "System",
            (
                hou.LabelParmTemplate(
                    "cycles_system_note",
                    "Machine preferences and renderer diagnostics. Scene-authored settings remain authoritative on this Render Target.",
                ),
                hou.FolderParmTemplate(
                    "cycles_global_options",
                    "Global Options",
                    (
                        hou.LabelParmTemplate(
                            "cycles_global_options_note",
                            "Machine preferences affect future interactive sessions only. Scene device and render settings remain authoritative on this node.",
                        ),
                        hou.StringParmTemplate(
                            "global_device",
                            "Default Device",
                            1,
                            default_value=("CPU",),
                            menu_items=render_preferences.SUPPORTED_DEVICES,
                            menu_labels=render_preferences.SUPPORTED_DEVICES,
                            menu_type=hou.menuType.Normal,
                        ),
                        hou.StringParmTemplate("global_device_id", "Default GPU ID", 1, default_value=("",)),
                        hou.IntParmTemplate(
                            "global_ipr_samples_per_update",
                            "IPR Samples Per Update",
                            1,
                            default_value=(4,),
                            min=1,
                            max=64,
                            min_is_strict=True,
                            max_is_strict=True,
                        ),
                        hou.ToggleParmTemplate(
                            "global_diagnostic_logging",
                            "Renderer Diagnostic Logging",
                            default_value=False,
                        ),
                        hou.StringParmTemplate(
                            "global_cache_path",
                            "Kernel / Runtime Cache",
                            1,
                            default_value=("",),
                            string_type=hou.stringParmType.FileReference,
                            file_type=hou.fileType.Directory,
                        ),
                        _button(
                            hou,
                            "load_global_preferences",
                            "Load Preferences",
                            "from cycles_houdini import render_setup; render_setup.load_global_preferences(hou.pwd())",
                            "Load versioned Cycles machine preferences without changing scene-authored settings.",
                            join_with_next=True,
                        ),
                        _button(
                            hou,
                            "save_global_preferences",
                            "Save Preferences",
                            "from cycles_houdini import render_setup; render_setup.save_global_preferences(hou.pwd())",
                            "Persist and apply local IPR/log/cache policy without overriding this scene's device.",
                        ),
                    ),
                    folder_type=hou.folderType.Simple,
                ),
                hou.FolderParmTemplate(
                    "cycles_diagnostics",
                    "Diagnostics",
                    (
                        hou.StringParmTemplate(
                            "requested_delegate",
                            "Requested Delegate",
                            1,
                            default_value=(artist_tools.RENDERER_NAME,),
                        ),
                        hou.StringParmTemplate(
                            "gpu_diagnostics_file",
                            "GPU Diagnostics File",
                            1,
                            default_value=("",),
                            string_type=hou.stringParmType.FileReference,
                        ),
                        hou.StringParmTemplate(
                            "runtime_health",
                            "Runtime Health",
                            1,
                            default_value=("Not checked",),
                            help="Renderer error/OOM diagnosis with an actionable recovery message.",
                        ),
                        _button(
                            hou,
                            "refresh_device_proof",
                            "Refresh Active Device Proof",
                            "from cycles_houdini import render_setup; render_setup.refresh_active_device_proof(hou.pwd())",
                            "Read renderer-originated device selection and fail on CPU fallback.",
                        ),
                        _button(
                            hou,
                            "refresh_runtime_diagnostics",
                            "Refresh Runtime Diagnostics",
                            "from cycles_houdini import render_setup; render_setup.refresh_runtime_diagnostics(hou.pwd())",
                            "Sample current GPU/VRAM use and translate renderer OOM/device errors.",
                        ),
                    ),
                    folder_type=hou.folderType.Simple,
                ),
            ),
        )
    )
    return group


def _set_expression(node: Any, parm_name: str, expression: str, hou: Any) -> None:
    parm = node.parm(parm_name) if node is not None else None
    if parm is None:
        raise RuntimeError(
            f"Cycles Render Setup internal parameter is missing: {node.path()}/{parm_name}"
        )
    parm.deleteAllKeyframes()
    parm.setExpression(expression, language=hou.exprLanguage.Hscript)


def _set_tuple_expressions(
    node: Any,
    parm_name: str,
    expressions: tuple[str, ...],
    hou: Any,
) -> None:
    parm_tuple = node.parmTuple(parm_name) if node is not None else None
    if parm_tuple is None or len(parm_tuple) != len(expressions):
        raise RuntimeError(
            f"Cycles Render Setup internal tuple is missing: {node.path()}/{parm_name}"
        )
    for parm, expression in zip(parm_tuple, expressions):
        parm.deleteAllKeyframes()
        parm.setExpression(expression, language=hou.exprLanguage.Hscript)


def _install_internal_render_setting_specs(
    render_settings: Any,
    specs: tuple[Any, ...],
    hou: Any,
) -> None:
    parm_group = render_settings.parmTemplateGroup()
    folder = hou.FolderParmTemplate(
        "cycles_render_setup_film_properties", "Cycles Film"
    )
    for spec in specs:
        source = render_settings_bridge.render_setting_source_template(
            hou, spec
        )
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
    render_settings.setParmTemplateGroup(parm_group)


def _create_environment_stage(source: Any, upstream: Any | None) -> Any:
    """Create one pass-through Dome Light LOP without swapping the whole stage."""
    environment_light = source.createNode("domelight::2.0", ENVIRONMENT_NODE_NAME)
    if upstream is not None:
        environment_light.setInput(0, upstream)
    return environment_light


def _gate_legacy_environment_controls(
    environment_light: Any, hou: Any
) -> tuple[str, ...]:
    """Keep the legacy dome from overriding a graph-visible upstream dome."""
    gated: list[str] = []
    for parm in environment_light.parms():
        name = parm.name()
        if "_control_" not in name or parm.evalAsString() != "set":
            continue
        _set_expression(
            environment_light,
            name,
            'ifs(ch("../use_environment_override"), "set", "none")',
            hou,
        )
        gated.append(name)

    if not any(name.startswith("xn__inputsintensity_control_") for name in gated):
        raise RuntimeError(
            "Cycles Render Setup could not gate the legacy Dome Light controls"
        )
    return tuple(gated)


def _bind_internal_controls(source: Any, result: Any, hou: Any) -> None:
    render_rop = source.node(Path(result.node_path).name)
    render_product = source.node(Path(result.render_product_node_path).name)
    render_settings = source.node(Path(result.render_settings_node_path).name)
    environment_light = source.node(ENVIRONMENT_NODE_NAME)
    if (
        render_rop is None
        or render_product is None
        or render_settings is None
        or environment_light is None
    ):
        raise RuntimeError(
            "Cycles Render Setup could not create its standard Solaris nodes"
        )

    render_settings_bridge.install_cycles_render_settings_controls(
        render_settings, hou_module=hou
    )
    _install_internal_render_setting_specs(
        render_settings,
        render_settings_bridge.CYCLES_FILM_CONTROL_SPECS,
        hou,
    )
    for spec in (
        *render_settings_bridge.render_setting_specs(),
        *render_settings_bridge.CYCLES_FILM_CONTROL_SPECS,
    ):
        control = render_settings.parm(f"{spec.parm_name}_control")
        if control is None:
            raise RuntimeError(
                f"Cycles Render Settings control is missing: {spec.parm_name}_control"
            )
        control.set("set")
        expression = (
            f'chs("../{spec.parm_name}")'
            if spec.kind in {"string", "string_menu"}
            else f'ch("../{spec.parm_name}")'
        )
        _set_expression(render_settings, spec.parm_name, expression, hou)

    _set_expression(render_product, "productName", 'chs("../output_path")', hou)
    _set_expression(render_product, "camera", 'chs("../camera_prim_path")', hou)
    _set_expression(render_product, "resolution1", 'ch("../resolutionx")', hou)
    _set_expression(render_product, "resolution2", 'ch("../resolutiony")', hou)
    ordered_vars_control = render_product.parm("orderedVars_control")
    if ordered_vars_control is not None:
        ordered_vars_control.set("set")
    _set_expression(render_product, "orderedVars", 'chs("../aov_prim_paths")', hou)
    _set_expression(render_settings, "camera", 'chs("../camera_prim_path")', hou)
    _set_expression(render_settings, "resolution1", 'ch("../resolutionx")', hou)
    _set_expression(render_settings, "resolution2", 'ch("../resolutiony")', hou)
    _set_expression(render_rop, "outputimage", 'chs("../output_path")', hou)
    _set_expression(render_rop, "override_camera", 'chs("../camera_prim_path")', hou)
    _set_expression(render_rop, "res_user1", 'ch("../resolutionx")', hou)
    _set_expression(render_rop, "res_user2", 'ch("../resolutiony")', hou)
    _set_expression(render_rop, "f1", 'ch("../frame_rangex")', hou)
    _set_expression(render_rop, "f2", 'ch("../frame_rangey")', hou)
    _set_expression(
        environment_light, "createprims", 'ch("../use_environment_override")', hou
    )
    _set_expression(
        environment_light, "primpath", 'chs("../environment_prim_path")', hou
    )
    _set_expression(
        environment_light,
        "xn__inputstexturefile_r3ah",
        'chs("../environment_texture")',
        hou,
    )
    _set_expression(
        environment_light,
        "xn__inputsintensity_i0a",
        'ch("../environment_intensity")',
        hou,
    )
    _set_expression(
        environment_light,
        "xn__inputsexposure_vya",
        'ch("../environment_exposure")',
        hou,
    )
    _set_tuple_expressions(
        environment_light,
        "xn__inputscolor_zta",
        (
            'ch("../environment_colorr")',
            'ch("../environment_colorg")',
            'ch("../environment_colorb")',
        ),
        hou,
    )
    _gate_legacy_environment_controls(environment_light, hou)


def build_cycles_render_setup_hda(
    output_path: str | Path,
    *,
    hou_module: Any | None = None,
) -> dict[str, str]:
    """Build the package-owned Cycles Render Setup from standard Solaris nodes."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    stage = solaris_authoring.ensure_stage(hou)
    source = stage.node("cycles_render_setup_source")
    if source is not None:
        source.destroy()
    source = stage.createNode("subnet", "cycles_render_setup_source")
    source.setParmTemplateGroup(_render_setup_parm_group(hou))
    indirect_inputs = (
        tuple(source.indirectInputs()) if hasattr(source, "indirectInputs") else ()
    )
    upstream = indirect_inputs[0] if indirect_inputs else None
    environment_light = _create_environment_stage(source, upstream)
    result = artist_tools.create_cycles_usd_render_rop(
        hou_module=hou,
        lop_parent=source,
        node_name=RENDER_ROP_NODE_NAME,
        output_path=artist_tools.DEFAULT_OUTPUT,
        resolution=artist_tools.DEFAULT_RESOLUTION,
        frame_range=(1, 1),
        samples=64,
        camera_prim_path=DEFAULT_CAMERA_PRIM_PATH,
        upstream_lop_node=environment_light,
        aov_names=ALL_ALPHA_AOVS,
    )
    _bind_internal_controls(source, result, hou)

    terminal_path = result.configure_layer_node_path or result.render_settings_node_path
    terminal = source.node(Path(terminal_path).name) if terminal_path else None
    if terminal is None:
        raise RuntimeError("Cycles Render Setup has no standard Render Settings output")
    output_node = source.node(OUTPUT_NODE_NAME)
    if output_node is None:
        output_node = source.createNode("output", OUTPUT_NODE_NAME)
    output_node.setInput(0, terminal)
    source.layoutChildren()

    parm_group = source.parmTemplateGroup()
    hda_node = source.createDigitalAsset(
        name=HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=HDA_LABEL,
        min_num_inputs=0,
        max_num_inputs=1,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = hda_node.type().definition()
    if definition is not None:
        definition.setParmTemplateGroup(parm_group)
        definition.setIcon(HDA_ICON)
    return {
        "hda_path": str(output),
        "node_path": hda_node.path(),
        "type_name": hda_node.type().name(),
        "definition_path": definition.libraryFilePath()
        if definition is not None
        else "",
        "render_settings_path": f"{hda_node.path()}/{artist_tools.DEFAULT_RENDER_SETTINGS_NODE_NAME}",
        "render_product_path": f"{hda_node.path()}/{artist_tools.DEFAULT_RENDER_PRODUCT_NODE_NAME}",
        "render_rop_path": f"{hda_node.path()}/{RENDER_ROP_NODE_NAME}",
        "environment_node_path": f"{hda_node.path()}/{ENVIRONMENT_NODE_NAME}",
    }


def _install_hda(hou: Any, hda_path: Path, *, force: bool = False) -> None:
    hda_registry.ensure_node_type_available(
        hou,
        HDA_TYPE_NAME,
        hda_path,
        force=force,
    )


def _ensure_current_render_setup_definition(
    node: Any,
    *,
    hou_module: Any | None = None,
) -> bool:
    """Upgrade a legacy Render Setup instance to the installed package definition."""
    if (
        node.parm("runtime_telemetry") is not None
        and node.parm("runtime_health") is not None
    ):
        return False
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    _install_hda(hou, package_hda_path(), force=True)
    node.matchCurrentDefinition()
    if node.parm("runtime_telemetry") is None or node.parm("runtime_health") is None:
        raise RuntimeError(
            "Cycles Render Setup could not upgrade its legacy HDA definition. "
            "Create Render Nodes > Cycles to adopt the current package definition."
        )
    return True


def create_cycles_render_setup_node(
    *,
    hda_path: str | Path | None = None,
    hou_module: Any | None = None,
    node_name: str = HDA_NODE_NAME,
    show_message: bool = True,
) -> Any:
    """Install, create/reuse, select, and expose the graph-visible Render Setup."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    explicit_hda = Path(hda_path) if hda_path is not None else None
    _install_hda(
        hou,
        explicit_hda if explicit_hda is not None else package_hda_path(),
        force=explicit_hda is not None,
    )
    stage = solaris_authoring.ensure_stage(hou)
    node = stage.node(node_name)
    if node is None:
        node = stage.createNode(HDA_TYPE_NAME, node_name)
    node.setSelected(True, clear_all_selected=True)
    node.setCurrent(True)
    if hasattr(node, "moveToGoodPosition"):
        node.moveToGoodPosition()
    artist_tools.focus_network_editor(hou, stage, node)
    if show_message and hasattr(hou, "ui"):
        hou.ui.displayMessage(f"Cycles Render Setup: {node.path()}")
    return node


def device_menu_items(node: Any) -> list[str]:
    """Return live token/label pairs for the selected renderer backend."""
    device_parm = node.parm("cycles_device") if node is not None else None
    device = (
        str(device_parm.evalAsString()).strip().upper()
        if device_parm is not None
        else "CPU"
    )
    items = ["", "All compatible devices"]
    for label, device_id in render_settings_bridge_device_affinities(device):
        items.extend((device_id, label))
    return items


def render_settings_bridge_device_affinities(
    device: str,
) -> tuple[tuple[str, str], ...]:
    """Reuse the renderer's live backend catalog without importing Qt."""
    from cycles_houdini import render_controls_panel

    return render_controls_panel.discover_device_affinities(device)


def sync_device_id_for_backend(node: Any) -> tuple[str, str]:
    """Keep an exact discovered GPU ID, including CUDA/OptiX physical remapping."""
    device = normalize_device_spec(node.parm("cycles_device").evalAsString())
    device_id_parm = node.parm("cycles_device_id")
    current_id = device_id_parm.evalAsString().strip()
    if device == "CPU":
        device_id_parm.set("")
        _set_status(node, "Requested CPU")
        return device, ""
    if not current_id:
        _set_status(node, f"Requested {device}: all compatible devices")
        return device, ""

    affinities = render_settings_bridge_device_affinities(device)
    available_ids = {candidate_id for _, candidate_id in affinities}
    if current_id in available_ids:
        return device, current_id

    physical_id = re.sub(r"_OptiX$", "", current_id, flags=re.IGNORECASE)
    for _, candidate_id in affinities:
        if re.sub(r"_OptiX$", "", candidate_id, flags=re.IGNORECASE) == physical_id:
            device_id_parm.set(candidate_id)
            _set_status(node, f"Requested {device}: {candidate_id}")
            return device, candidate_id

    _set_status(node, f"Requested {device}; select a compatible GPU")
    return device, current_id


_DEVICE_DIAGNOSTIC_RE = re.compile(
    r"HDCYCLES_GPU_DIAGNOSTICS "
    r"(?P<label>selected_requested_device|selected_multi_subdevice) "
    r"type=(?P<type>\S+) id=(?P<id>.*?) description=(?P<description>.*?) "
    r"num=(?P<num>\d+)",
)
_RENDER_SAMPLE_RE = re.compile(
    r"HDCYCLES_IPR_DISPLAY_DIAG event=session_render_work_ready "
    r"work=1 samples=(?P<samples>\d+)"
)
_OOM_RE = re.compile(
    r"out of memory|CUDA_ERROR_OUT_OF_MEMORY|failed to allocate[^\n]*(?:memory|buffer)",
    re.IGNORECASE,
)


def _parse_active_device_proof(
    diagnostics: str,
    requested_device: str,
    requested_device_id: str,
) -> str:
    """Return renderer-originated active-device proof or fail closed."""
    if "fallback=CPU" in diagnostics or "selected_fallback_device" in diagnostics:
        raise RuntimeError("Cycles fell back to CPU; GPU execution is not verified")

    requested_device = normalize_device_spec(requested_device)
    requested_device_id = requested_device_id.strip()
    # A restart can append another device request. Never combine proofs from
    # different sessions to satisfy a hybrid/multi-GPU mask.
    request_start = diagnostics.rfind("HDCYCLES_GPU_DIAGNOSTICS device_request ")
    if request_start >= 0:
        diagnostics = diagnostics[request_start:]
    selections = list(_DEVICE_DIAGNOSTIC_RE.finditer(diagnostics))
    requirements = [] if requested_device == "AUTO" else [
        token.partition(":") for token in requested_device.split("+")]
    matches = []
    for backend, separator, index in requirements:
        candidates = [match for match in selections
                      if match.group("type").upper() == backend
                      and (not separator or int(match.group("num")) == int(index))
                      and (not requested_device_id or match.group("id").strip() == requested_device_id)]
        if not candidates:
            raise RuntimeError(f"No renderer-originated {backend}{separator}{index} device selection was found; "
                               "no CPU fallback was accepted")
        matches.append(candidates[-1])
    if requested_device == "AUTO":
        matches = [match for match in selections
                   if not requested_device_id or match.group("id").strip() == requested_device_id]
    if not matches:
        raise RuntimeError(f"No renderer-originated {requested_device} device selection was found")
    selected = max(matches, key=lambda match: match.start())
    next_selection = next(
        (match for match in selections if match.start() > selected.start()),
        None,
    )
    activation_window = diagnostics[
        selected.end() : next_selection.start() if next_selection else None
    ]
    device_id = selected.group("id").strip()
    description = selected.group("description").strip()
    active_session_markers = (
        f"lifecycle event=session_replace_complete "
        f"selected_type={selected.group('type')} selected_id={device_id}",
        f"lifecycle event=session_replace_not_needed "
        f"selected_type={selected.group('type')} selected_id={device_id}",
        "lifecycle event=session_replace_complete selected_type=MULTI ",
        "lifecycle event=session_replace_not_needed selected_type=MULTI ",
    )
    if "after_hdcycles_session external=false" not in activation_window and not any(
        marker in activation_window for marker in active_session_markers
    ):
        raise RuntimeError(
            f"Cycles resolved {requested_device} but did not activate it"
        )
    if len(matches) > 1:
        return f"VERIFIED {requested_device}: " + ", ".join(dict.fromkeys(
            f"{match.group('type')}={match.group('id').strip()}" for match in matches))
    return f"VERIFIED {requested_device}: {device_id}" + (
        f" ({description})" if description else ""
    )


def _gpu_diagnostics_path() -> Path:
    return Path(tempfile.gettempdir()) / f"hdcycles_gpu_diagnostics_{os.getpid()}.log"


def _prepare_gpu_diagnostics(node: Any) -> Path:
    """Enable lightweight renderer device proof without tracing the IPR hot loop."""
    path = _gpu_diagnostics_path()
    path.write_text("", encoding="utf-8")
    values = {
        "HDCYCLES_GPU_DIAGNOSTICS": "1",
        "HDCYCLES_GPU_DIAGNOSTICS_FILE": str(path),
    }
    os.environ.update(values)
    try:
        import hou  # type: ignore

        for name, value in values.items():
            hou.putenv(name, value)
    except ImportError:
        pass
    node.parm("gpu_diagnostics_file").set(str(path))
    node.parm("active_device_proof").set("Waiting for renderer device selection")
    return path


def _disable_gpu_diagnostics() -> None:
    """Stop renderer device tracing after the active device is proven."""
    names = (
        "HDCYCLES_GPU_DIAGNOSTICS",
        "HDCYCLES_GPU_DIAGNOSTICS_FILE",
    )
    for name in names:
        os.environ.pop(name, None)
    try:
        import hou  # type: ignore

        unsetenv = getattr(hou, "unsetenv", None)
        if unsetenv is not None:
            for name in names:
                unsetenv(name)
    except ImportError:
        pass


def _runtime_health(diagnostics: str) -> str:
    if _OOM_RE.search(diagnostics):
        return (
            "GPU OUT OF MEMORY: reduce texture resolution, subdivision/displacement, "
            "or volume bounds; then Restart IPR. Switch to CPU if it persists."
        )
    if "session_render_device_error" in diagnostics or "device_error=1" in diagnostics:
        return (
            "GPU DEVICE ERROR: inspect the diagnostics file, then Restart IPR or switch "
            "to CPU. Reduce scene memory if allocation failed."
        )
    return "OK: no renderer OOM or device error detected."


def refresh_runtime_diagnostics(node: Any, diagnostics: str | None = None) -> str:
    """Update graph-visible render activity, NVIDIA usage, VRAM, and OOM guidance."""
    device, device_id = _validated_device(node)
    if diagnostics is None:
        path_value = node.parm("gpu_diagnostics_file").evalAsString().strip()
        if not path_value or not Path(path_value).is_file():
            raise RuntimeError(
                "Runtime diagnostics are unavailable; start Cycles IPR first"
            )
        diagnostics = Path(path_value).read_text(encoding="utf-8", errors="replace")

    samples = list(_RENDER_SAMPLE_RE.finditer(diagnostics))
    sample_text = (
        f"latest batch {samples[-1].group('samples')} samples"
        if samples
        else "samples pending"
    )
    health = _runtime_health(diagnostics)
    telemetry = f"{device} | {sample_text}"
    if device != "CPU":
        if not device_id:
            selections = [
                match
                for match in _DEVICE_DIAGNOSTIC_RE.finditer(diagnostics)
                if match.group("type").upper() == device
            ]
            device_id = selections[-1].group("id").strip() if selections else ""
        from cycles_houdini import render_controls_panel

        sample = (render_controls_panel.query_nvidia_device_telemetry(device_id)
                  if device in {"CUDA", "OPTIX"} else None)
        if sample is None:
            telemetry += " | per-device telemetry unavailable"
        else:
            free_mib = sample["memory_total_mib"] - sample["memory_used_mib"]
            telemetry = (
                f"{device} GPU {sample['index']}: {sample['name']} | "
                f"util {sample['utilization_percent']}% | "
                f"VRAM {sample['memory_used_mib']}/{sample['memory_total_mib']} MiB "
                f"({free_mib} MiB free) | {sample['temperature_c']} C | "
                f"{sample['power_w']:.1f} W | {sample_text}"
            )
            if free_mib < 1024 and health.startswith("OK:"):
                health = (
                    f"LOW VRAM: {free_mib} MiB free. Reduce textures, subdivision, "
                    "displacement, or volume bounds before restarting IPR."
                )

    node.parm("runtime_telemetry").set(telemetry)
    node.parm("runtime_health").set(health)
    _set_status(node, health if not health.startswith("OK:") else telemetry)
    return telemetry


def refresh_active_device_proof(node: Any) -> str:
    """Read and validate the active renderer device selected by HdCycles."""
    device, device_id = _validated_device(node)
    path_value = node.parm("gpu_diagnostics_file").evalAsString().strip()
    if not path_value:
        raise RuntimeError("No GPU diagnostics file is configured; restart Cycles IPR")
    path = Path(path_value)
    if not path.is_file():
        raise RuntimeError(f"GPU diagnostics file is unavailable: {path}")
    diagnostics = path.read_text(encoding="utf-8", errors="replace")
    proof = _parse_active_device_proof(
        diagnostics,
        device,
        device_id,
    )
    node.parm("active_device_proof").set(proof)
    refresh_runtime_diagnostics(node, diagnostics)
    _set_status(node, f"IPR active: {device}")
    return proof


def _wait_for_active_device_proof(
    node: Any,
    *,
    attempts: int = 50,
    delay_seconds: float = 0.1,
) -> str:
    """Wait for the restarted delegate to emit activation proof."""
    last_error: RuntimeError | None = None
    for attempt in range(attempts):
        try:
            import hou  # type: ignore

            if hou.isUIAvailable():
                hou.ui.triggerUpdate()
                QtWidgets = _qt_widgets()

                QtWidgets.QApplication.processEvents()
        except (ImportError, AttributeError):
            pass
        try:
            return refresh_active_device_proof(node)
        except RuntimeError as exc:
            last_error = exc
            message = str(exc)
            if (
                "No renderer-originated" not in message
                and "did not activate" not in message
            ):
                raise
            if attempt + 1 < attempts:
                time.sleep(delay_seconds)
    if last_error is not None:
        raise RuntimeError(
            f"Cycles renderer device proof timed out: {last_error}"
        ) from last_error
    raise RuntimeError("Cycles renderer device proof was not attempted")


def _poll_active_device_proof(node: Any, attempt: int = 0) -> None:
    """Update GUI device proof after Houdini returns to its event loop."""
    try:
        refresh_active_device_proof(node)
        _disable_gpu_diagnostics()
        return
    except RuntimeError as exc:
        message = str(exc)
        transient = "No renderer-originated" in message or "did not activate" in message
        if not transient or attempt >= 299:
            failure = f"IPR device verification failed: {message}"
            node.parm("active_device_proof").set(failure)
            _set_status(node, failure)
            _disable_gpu_diagnostics()
            return

    QtCore = _qt_core()

    QtCore.QTimer.singleShot(
        100,
        lambda: _poll_active_device_proof(node, attempt + 1),
    )


def _set_status(node: Any, message: str) -> None:
    parm = node.parm("render_status") if node is not None else None
    if parm is not None:
        parm.set(message)


def apply_aov_preset(node: Any) -> tuple[str, ...]:
    """Apply one supported AOV preset to the standard Render Product relationship."""
    preset_parm = node.parm("aov_preset") if node is not None else None
    preset = (
        str(preset_parm.evalAsString()).strip().lower()
        if preset_parm is not None
        else DEFAULT_AOV_PRESET
    )
    if preset not in AOV_PRESETS:
        raise RuntimeError(f"Unknown Cycles AOV preset: {preset}")
    aov_names = AOV_PRESETS[preset]
    node.parm("enabled_aovs").set(", ".join(aov_names))
    node.parm("aov_prim_paths").set(_aov_prim_paths(aov_names))
    _set_status(node, f"AOV preset: {AOV_PRESET_LABELS[preset]}")
    return aov_names


def local_preset_menu_items() -> list[str]:
    names = render_presets.list_presets()
    return [item for name in names for item in (name, name)]


def _preset_value(node: Any, parm_name: str) -> Any:
    parm_tuple = node.parmTuple(parm_name) if hasattr(node, "parmTuple") else None
    if parm_tuple is not None and len(parm_tuple) > 1:
        return [parm.eval() for parm in parm_tuple]
    parm = node.parm(parm_name)
    if parm is None:
        raise RuntimeError(f"Cycles Render Target parameter is missing: {parm_name}")
    if hasattr(parm, "eval"):
        return parm.eval()
    if hasattr(parm, "value"):
        return parm.value
    return parm.evalAsString()


def save_local_render_preset(node: Any) -> dict[str, Any]:
    name = node.parm("local_preset_name").evalAsString().strip()
    values = {
        parm_name: _preset_value(node, parm_name)
        for parm_name in sorted(render_presets.SUPPORTED_PARMS)
        if node.parm(parm_name) is not None
        or (hasattr(node, "parmTuple") and node.parmTuple(parm_name) is not None)
    }
    preset = render_presets.save_preset(name, values)
    _set_status(node, f"Saved local render preset: {name}")
    return preset


def apply_local_render_preset(node: Any) -> dict[str, Any]:
    name = node.parm("local_preset_name").evalAsString().strip()
    values = render_presets.load_preset(name)
    for parm_name, value in values.items():
        if isinstance(value, list) and hasattr(node, "parmTuple"):
            parm_tuple = node.parmTuple(parm_name)
            if parm_tuple is not None:
                parm_tuple.set(tuple(value))
                continue
        parm = node.parm(parm_name)
        if parm is None:
            raise RuntimeError(f"Preset parameter is absent from this Render Target: {parm_name}")
        parm.set(value)
    _set_status(node, f"Applied local render preset: {name}")
    return values


def select_ipr_aov(node: Any) -> str:
    """Prioritize one supported RenderVar for the Houdini viewport and restart IPR."""
    selected = node.parm("ipr_display_aov").evalAsString().strip()
    supported = render_settings_bridge.CYCLES_DISPLAY_CONTROL_SPECS[0].menu_items
    if selected not in supported:
        raise RuntimeError(f"Unsupported Cycles IPR AOV: {selected}")
    current = [
        name.strip()
        for name in node.parm("enabled_aovs").evalAsString().split(",")
        if name.strip()
    ]
    ordered = [selected, *(name for name in current if name != selected)]
    if selected not in current:
        ordered.extend(name for name in DEFAULT_AOVS if name not in ordered)
    node.parm("enabled_aovs").set(", ".join(ordered))
    node.parm("aov_prim_paths").set(_aov_prim_paths(tuple(ordered)))
    _set_status(node, f"IPR display AOV: {selected}; restarting")
    start_ipr(node, restart=True)
    return selected


def _global_preferences_from_node(node: Any) -> dict[str, Any]:
    return {
        "device": node.parm("global_device").evalAsString(),
        "device_id": node.parm("global_device_id").evalAsString(),
        "ipr_samples_per_update": int(
            node.parm("global_ipr_samples_per_update").evalAsString()
        ),
        "diagnostic_logging": node.parm(
            "global_diagnostic_logging"
        ).evalAsString().strip().lower()
        in {"1", "true", "on", "yes"},
        "cache_path": node.parm("global_cache_path").evalAsString(),
    }


def _apply_global_preferences_to_node(node: Any, values: dict[str, Any]) -> None:
    for parm_name, key in (
        ("global_device", "device"),
        ("global_device_id", "device_id"),
        ("global_ipr_samples_per_update", "ipr_samples_per_update"),
        ("global_diagnostic_logging", "diagnostic_logging"),
        ("global_cache_path", "cache_path"),
    ):
        node.parm(parm_name).set(values[key])


def load_global_preferences(node: Any) -> dict[str, Any]:
    values = render_preferences.load_preferences()
    _apply_global_preferences_to_node(node, values)
    _set_status(node, f"Loaded global preferences: {values['device']}")
    return values


def save_global_preferences(node: Any) -> dict[str, Any]:
    values = render_preferences.save_preferences(_global_preferences_from_node(node))
    render_preferences.apply_runtime_environment(values)
    _set_status(node, "Saved global preferences; scene settings unchanged")
    return values


def _validated_device(node: Any) -> tuple[str, str]:
    device = normalize_device_spec(node.parm("cycles_device").evalAsString())
    device_id = node.parm("cycles_device_id").evalAsString().strip()
    if device == "CPU":
        node.parm("cycles_device_id").set("")
        return device, ""
    if device == "AUTO" and not device_id:
        return device, device_id
    # Indexed and hybrid masks are validated by the native delegate. A single
    # device_id is not applied by its mask path, so never claim that affinity.
    if ":" in device or "+" in device:
        if device_id:
            raise RuntimeError("An indexed or hybrid device mask cannot also use one GPU affinity; clear GPU.")
        return device, device_id
    affinities = render_settings_bridge_device_affinities(device)
    available_ids = {candidate_id for _, candidate_id in affinities}
    if not available_ids:
        raise RuntimeError(
            f"{device} was selected, but the loaded Cycles renderer reported no compatible GPU. "
            "Check the matching package, backend runtime and device driver, or select CPU explicitly."
        )
    if device_id and device_id not in available_ids:
        raise RuntimeError(
            f"The selected {device} GPU is unavailable: {device_id}. "
            "Choose a live GPU from the menu or use Use Best GPU."
        )
    return device, device_id


def use_best_gpu(node: Any) -> tuple[str, str]:
    """Choose a renderer-discovered GPU and never silently fall back to CPU."""
    from cycles_houdini import render_controls_panel

    for device in render_controls_panel.preferred_gpu_backends():
        affinities = render_settings_bridge_device_affinities(device)
        if affinities:
            device_id = affinities[0][1]
            node.parm("cycles_device").set(device)
            node.parm("cycles_device_id").set(device_id)
            _set_status(node, f"Requested {device}: {device_id}")
            return device, device_id
    raise RuntimeError(
        "The loaded Cycles renderer reported no compatible GPU. Select CPU explicitly or check the package and driver."
    )


def _activate_render_setup_output(node: Any) -> None:
    """Make the setup's stage, including its Render Settings prim, visible to IPR."""
    node.setDisplayFlag(True)


def _apply_ipr_scene_device(
    node: Any,
    requested_device: str,
    requested_device_id: str,
    _hou: Any,
) -> None:
    """Author and cook the Render Target device before delegate construction."""
    node_device = normalize_device_spec(node.parm("cycles_device").evalAsString())
    node_device_id = node.parm("cycles_device_id").evalAsString().strip()
    if (node_device, node_device_id) != (requested_device, requested_device_id):
        raise RuntimeError(
            "Cycles Render Target device changed before IPR application: "
            f"requested {requested_device} {requested_device_id!r}, "
            f"scene {node_device} {node_device_id!r}"
        )
    _set_ipr_device_environment(requested_device, requested_device_id)
    _activate_render_setup_output(node)
    node.cook(force=True)


def _read_ipr_scene_device(node: Any, _hou: Any) -> tuple[str, str]:
    """Read device settings from the Render Target's authored settings node."""
    settings = node.node(artist_tools.DEFAULT_RENDER_SETTINGS_NODE_NAME)
    if settings is None:
        raise RuntimeError(
            "Cycles Render Target has no internal Render Settings node for device readback"
        )
    device_parm = settings.parm("cycles_device")
    device_id_parm = settings.parm("cycles_device_id")
    if device_parm is None or device_id_parm is None:
        raise RuntimeError(
            "Cycles Render Target internal device controls are unavailable for readback"
        )
    return (
        normalize_device_spec(device_parm.evalAsString()),
        device_id_parm.evalAsString().strip(),
    )


def _set_ipr_device_environment(device: str, device_id: str) -> None:
    """Mirror authored device settings into the next delegate construction."""
    values = {
        "CYCLES_DEVICE": device,
        "CYCLES_DEVICE_ID": device_id,
        # The renderer-side cap is ignored by headless/final renders. Keep it
        # separate from display diagnostics so production IPR remains
        # responsive without synchronous per-update file writes.
        "HDCYCLES_IPR_MAX_SAMPLES_PER_UPDATE": "4",
    }
    os.environ.update(values)
    try:
        import hou  # type: ignore

        for name, value in values.items():
            hou.putenv(name, value)
    except ImportError:
        pass


def _existing_active_device_proof(
    node: Any,
    device: str,
    device_id: str,
) -> str | None:
    """Reuse renderer-written proof when the selected delegate already matches."""
    path_value = node.parm("gpu_diagnostics_file").evalAsString().strip()
    if not path_value:
        return None
    path = Path(path_value)
    if path.resolve() != _gpu_diagnostics_path().resolve() or not path.is_file():
        return None
    try:
        diagnostics = path.read_text(encoding="utf-8", errors="replace")
        return _parse_active_device_proof(diagnostics, device, device_id)
    except (OSError, RuntimeError):
        return None


def _finish_deferred_ipr_camera(
    node: Any,
    result: Any,
    camera_path: str,
) -> None:
    """Bind the USD camera after Houdini commits the selected Hydra delegate."""
    try:
        pane = getattr(result, "scene_viewer", None)
        if pane is None:
            raise RuntimeError("the selected Cycles Scene Viewer is unavailable")
        artist_tools.bind_cycles_scene_viewer_camera(pane, camera_path)
        result.set_controls.append("scene_viewer_camera:setCamera")
    except Exception as exc:
        failure = f"IPR camera binding failed after renderer activation: {exc}"
        try:
            proof = node.parm("active_device_proof")
            if proof is not None:
                proof.set(failure)
            _set_status(node, failure)
        except Exception:
            pass
        print(f"Cycles: {failure}")


def _finish_deferred_ipr_start(
    node: Any,
    restart: bool,
    pane: Any | None = None,
    stage_attempt: int = 0,
) -> None:
    try:
        import hou  # type: ignore

        if pane is None:
            pane = artist_tools.current_scene_viewer_pane(hou)
        if pane is not None and pane.isViewingSceneGraph() is not True:
            if stage_attempt >= 20:
                raise RuntimeError(
                    "Solaris Scene Viewer did not enter /stage after two seconds"
                )
            stage = hou.node("/stage")
            if stage is None:
                raise RuntimeError("Houdini has no canonical /stage network")

            # Retain this exact pane across desktop/startup focus changes. A
            # short non-blocking timer gives Houdini time to commit setPwd().
            QtCore = _qt_core()

            QtCore.QTimer.singleShot(
                100,
                lambda: _finish_deferred_ipr_start(
                    node,
                    restart,
                    pane,
                    stage_attempt + 1,
                ),
            )
            set_pin = getattr(pane, "setPin", None)
            if callable(set_pin):
                set_pin(False)
            display_node = stage.displayNode()
            if display_node is not None:
                display_node.setSelected(True, clear_all_selected=True)
            pane.setPwd(stage)
            return

        if pane is not None:
            set_pin = getattr(pane, "setPin", None)
            if callable(set_pin):
                set_pin(True)
        start_ipr(node, restart=restart, _desktop_ready=True)
    except Exception as exc:
        failure = f"IPR start failed after Solaris activation: {exc}"
        try:
            proof = node.parm("active_device_proof")
            if proof is not None:
                proof.set(failure)
            _set_status(node, failure)
        except Exception:
            pass
        print(f"Cycles: {failure}")


def _defer_ipr_until_solaris_is_active(
    node: Any,
    *,
    restart: bool,
) -> Any | None:
    try:
        import hou  # type: ignore

        if not hou.isUIAvailable():
            return None
    except (ImportError, AttributeError):
        return None

    try:
        transition_requested = artist_tools.prepare_cycles_scene_viewer_desktop(
            hou_module=hou
        )
    except Exception as exc:
        raise RuntimeError(f"Could not activate the Solaris desktop: {exc}") from exc
    if not transition_requested:
        return None

    pane = artist_tools.current_scene_viewer_pane(hou)

    import hdefereval  # type: ignore

    _set_status(node, "IPR starting: activating Solaris Scene Viewer")
    hdefereval.executeDeferred(
        lambda: _finish_deferred_ipr_start(node, restart, pane)
    )
    return artist_tools.ViewportIprResult(
        renderer=artist_tools.RENDERER_NAME,
        selected_renderer=None,
        pane_count=1,
        opened_new_pane=False,
        restart_requested=restart,
        restarted_panes=0,
        set_controls=["scene_viewer_desktop:deferred"],
        missing_controls=[],
        messages=["Cycles IPR start scheduled after Solaris desktop activation."],
    )


def start_ipr(
    node: Any,
    *,
    restart: bool,
    _desktop_ready: bool = False,
) -> Any:
    """Cook the shared settings and start or restart Scene Viewer Cycles IPR."""
    _ensure_current_render_setup_definition(node)
    device, device_id = _validated_device(node)
    if not _desktop_ready:
        pending = _defer_ipr_until_solaris_is_active(node, restart=restart)
        if pending is not None:
            return pending
    try:
        scene_viewer = _active_scene_viewer()
        selected = artist_tools.selected_scene_viewer_renderer(scene_viewer)
    except RuntimeError:
        scene_viewer = None
        selected = ""
    renderer_was_selected = artist_tools.scene_viewer_renderer_matches(
        selected,
        artist_tools.RENDERER_NAME,
    )
    existing_proof = (
        _existing_active_device_proof(node, device, device_id)
        if renderer_was_selected
        else None
    )
    effective_restart = bool(restart or not renderer_was_selected or not existing_proof)
    if effective_restart or not renderer_was_selected:
        _prepare_gpu_diagnostics(node)
    elif existing_proof:
        node.parm("active_device_proof").set(existing_proof)
    pause_setter = (
        getattr(scene_viewer, "setRendererPaused", None)
        if effective_restart and renderer_was_selected and scene_viewer is not None
        else None
    )
    if callable(pause_setter):
        # Quiesce the active delegate before Houdini replaces it. Restarting
        # while a CPU/GPU sample is in flight makes restartRenderer() wait for
        # that sample on the UI thread. Resume before replacement so Houdini
        # performs the requested restart instead of deferring it as paused.
        pause_setter(True)
        pause_setter(False)
    camera_path = node.parm("camera_prim_path").evalAsString().strip()
    try:
        import hou  # type: ignore

        ui_available = hou.isUIAvailable()
    except (ImportError, AttributeError):
        ui_available = False
    result = artist_tools.open_cycles_scene_viewer_ipr(
        renderer_name=artist_tools.RENDERER_NAME,
        restart_renderer=effective_restart,
        stage_path="/stage",
        device=device,
        device_id=device_id,
        # A new Hydra delegate and a USD camera cannot be bound reliably in
        # the same Houdini UI callback. The exact returned pane is bound on
        # the next event-loop turn below.
        camera_path="" if ui_available else camera_path,
        device_applier=lambda requested_device, requested_device_id, hou: (
            _apply_ipr_scene_device(
                node,
                requested_device,
                requested_device_id,
                hou,
            )
        ),
        device_reader=lambda hou: _read_ipr_scene_device(node, hou),
    )
    if result.missing_controls:
        details = "; ".join(
            str(message).strip()
            for message in getattr(result, "messages", ())
            if str(message).strip()
        )
        raise RuntimeError(
            "Cycles Scene Viewer IPR could not start: "
            + ", ".join(result.missing_controls)
            + (f" ({details})" if details else "")
        )
    if ui_available and camera_path:
        if getattr(result, "scene_viewer", None) is None:
            raise RuntimeError(
                "Cycles Scene Viewer IPR did not return the pane selected for camera binding"
            )
        import hdefereval  # type: ignore

        result.set_controls.append("scene_viewer_camera:deferred")
        hdefereval.executeDeferred(
            lambda: _finish_deferred_ipr_camera(node, result, camera_path)
        )
    action = "restarted" if effective_restart else "selected"
    if existing_proof and not effective_restart:
        proof = existing_proof
    elif ui_available:
        proof = "renderer device verification pending"
        QtCore = _qt_core()

        # Let the button callback return before polling renderer output. A
        # zero-delay timer can run inside Houdini's pressButton event dispatch
        # and make a device switch appear to block until the first GPU sample.
        QtCore.QTimer.singleShot(100, lambda: _poll_active_device_proof(node))
    else:
        proof = _wait_for_active_device_proof(node)
    _set_status(
        node,
        f"IPR {action}: {result.selected_renderer or result.renderer}; requested {device}"
        + (f" / {device_id}" if device_id else "")
        + f"; {proof}",
    )
    return result


def _active_scene_viewer() -> Any:
    import hou  # type: ignore

    panes = artist_tools.existing_scene_viewer_panes(hou)
    if not panes:
        raise RuntimeError(
            "No Scene Viewer is available. Press Start Scene Viewer IPR first."
        )
    return panes[0]


def _bound_camera_prim_path(node: Any) -> str:
    parm = node.parm("camera_prim_path")
    camera_path = parm.evalAsString().strip() if parm is not None else ""
    if not camera_path:
        camera_path = DEFAULT_CAMERA_PRIM_PATH
        if parm is not None:
            parm.set(camera_path)
    if not camera_path.startswith("/"):
        raise RuntimeError(
            f"Bound camera must be an absolute USD prim path, got {camera_path!r}."
        )
    return camera_path


def _find_bound_camera_lop(node: Any) -> Any | None:
    parent = node.parent()
    if parent is None:
        return None
    camera_path = _bound_camera_prim_path(node)
    for candidate in parent.children():
        try:
            type_name = candidate.type().name().split("::", 1)[0]
        except (AttributeError, TypeError):
            continue
        if type_name != "camera":
            continue
        prim_path_parm = candidate.parm("primpath")
        if (
            prim_path_parm is not None
            and prim_path_parm.evalAsString().strip() == camera_path
        ):
            return candidate
    return None


def _select_lop_node(node: Any) -> Any:
    node.setSelected(True, clear_all_selected=True)
    node.setCurrent(True, clear_all_selected=True)
    try:
        import hou  # type: ignore

        for pane in hou.ui.paneTabs():
            if pane.type() == hou.paneTabType.NetworkEditor:
                pane.cd(node.parent().path())
                pane.setCurrentNode(node)
    except (ImportError, AttributeError, RuntimeError):
        pass
    return node


def select_bound_camera_lop(node: Any) -> Any:
    """Select the standard Camera LOP authoring this setup's bound USD camera."""
    camera = _find_bound_camera_lop(node)
    if camera is None:
        raise RuntimeError(
            f"No standard Camera LOP in this network authors {_bound_camera_prim_path(node)}. "
            "Press Create / Bind Standard Camera LOP first."
        )
    return _select_lop_node(camera)


def create_bound_camera_lop(node: Any) -> Any:
    """Create or reuse one upstream standard Camera LOP for the bound USD prim."""
    existing = _find_bound_camera_lop(node)
    if existing is not None:
        return _select_lop_node(existing)
    parent = node.parent()
    if parent is None:
        raise RuntimeError("Cycles Render Setup must live in a Solaris network.")
    camera_path = _bound_camera_prim_path(node)
    camera = parent.createNode("camera", "cycles_camera")
    prim_path_parm = camera.parm("primpath")
    if prim_path_parm is None:
        raise RuntimeError("The standard Camera LOP has no primpath parameter.")
    prim_path_parm.set(camera_path)
    inputs = node.inputs()
    upstream = inputs[0] if inputs else None
    if upstream is not None:
        camera.setInput(0, upstream)
    node.setInput(0, camera)
    camera.moveToGoodPosition()
    return _select_lop_node(camera)


def _bound_environment_prim_path(node: Any) -> str:
    parm = node.parm("environment_prim_path")
    prim_path = parm.evalAsString().strip() if parm is not None else ""
    if not prim_path:
        prim_path = DEFAULT_ENVIRONMENT_PRIM_PATH
        if parm is not None:
            parm.set(prim_path)
    if not prim_path.startswith("/"):
        raise RuntimeError(
            f"Environment dome must use an absolute USD prim path, got {prim_path!r}."
        )
    return prim_path


def _find_bound_environment_lop(node: Any) -> Any | None:
    parent = node.parent()
    if parent is None:
        return None
    prim_path = _bound_environment_prim_path(node)
    for candidate in parent.children():
        try:
            type_name = candidate.type().name().split("::", 1)[0]
        except (AttributeError, TypeError):
            continue
        if type_name != "domelight":
            continue
        prim_path_parm = candidate.parm("primpath")
        if (
            prim_path_parm is not None
            and prim_path_parm.evalAsString().strip() == prim_path
        ):
            return candidate
    return None


def select_bound_environment_lop(node: Any) -> Any:
    """Select the standard upstream Dome Light owned by this Render Target."""
    environment = _find_bound_environment_lop(node)
    if environment is None:
        raise RuntimeError(
            f"No standard Dome Light in this network authors {_bound_environment_prim_path(node)}. "
            "Press Create / Edit Environment Dome first."
        )
    return _select_lop_node(environment)


def create_bound_environment_lop(node: Any) -> Any:
    """Create or reuse one graph-visible standard Dome Light upstream."""
    existing = _find_bound_environment_lop(node)
    if existing is not None:
        return _select_lop_node(existing)
    parent = node.parent()
    if parent is None:
        raise RuntimeError("Cycles Render Setup must live in a Solaris network.")
    environment = parent.createNode("domelight::2.0", "cycles_environment_dome")
    prim_path_parm = environment.parm("primpath")
    if prim_path_parm is None:
        raise RuntimeError("The standard Dome Light LOP has no primpath parameter.")
    prim_path_parm.set(_bound_environment_prim_path(node))
    legacy_toggle = node.parm("use_environment_override")
    if legacy_toggle is not None:
        legacy_toggle.set(False)
    inputs = node.inputs()
    upstream = inputs[0] if inputs else None
    if upstream is not None:
        environment.setInput(0, upstream)
    node.setInput(0, environment)
    environment.moveToGoodPosition()
    return _select_lop_node(environment)


def _require_cycles_scene_viewer(pane: Any) -> None:
    selected = artist_tools.selected_scene_viewer_renderer(pane)
    if not artist_tools.scene_viewer_renderer_matches(
        selected,
        artist_tools.RENDERER_NAME,
    ):
        raise RuntimeError(
            "The active Scene Viewer is not using Cycles. "
            "Press Start Scene Viewer IPR first."
        )


def _schedule_ipr_pause_poll(node: Any, pane: Any, paused: bool) -> None:
    """Confirm Houdini's asynchronous pause transition on its event loop."""
    import hou  # type: ignore

    add_callback = getattr(hou.ui, "addEventLoopCallback", None)
    remove_callback = getattr(hou.ui, "removeEventLoopCallback", None)
    if not callable(add_callback) or not callable(remove_callback):
        raise RuntimeError("Houdini event-loop callbacks are unavailable")

    deadline = time.monotonic() + 3.0

    def poll() -> None:
        reader = getattr(pane, "isRendererPaused", None)
        actual = bool(reader()) if reader is not None else paused
        if actual == paused:
            _set_status(node, "IPR paused" if paused else "IPR resumed")
            remove_callback(poll)
            return
        if time.monotonic() >= deadline:
            _set_status(
                node,
                f"IPR {'pause' if paused else 'resume'} failed: Scene Viewer state did not change",
            )
            remove_callback(poll)

    add_callback(poll)


def set_ipr_paused(node: Any, *, paused: bool) -> bool:
    """Pause or resume Houdini's active Cycles Scene Viewer renderer."""
    pane = _active_scene_viewer()
    _require_cycles_scene_viewer(pane)
    setter = getattr(pane, "setRendererPaused", None)
    if setter is None:
        raise RuntimeError(
            "This Houdini Scene Viewer does not expose IPR pause/resume."
        )
    setter(bool(paused))
    reader = getattr(pane, "isRendererPaused", None)
    actual = bool(reader()) if reader is not None else bool(paused)
    if actual != bool(paused):
        try:
            import hou  # type: ignore

            if not hou.isUIAvailable():
                raise RuntimeError
            _set_status(
                node, "IPR pause requested" if paused else "IPR resume requested"
            )
            _schedule_ipr_pause_poll(node, pane, bool(paused))
            return bool(paused)
        except (ImportError, AttributeError, RuntimeError):
            raise RuntimeError(
                f"Scene Viewer did not {'pause' if paused else 'resume'} the Cycles renderer."
            )
    _set_status(node, "IPR paused" if paused else "IPR resumed")
    return actual


def cancel_ipr(node: Any) -> str:
    """End Cycles IPR by returning the active Scene Viewer to Houdini GL."""
    pane = _active_scene_viewer()
    _require_cycles_scene_viewer(pane)
    pause_setter = getattr(pane, "setRendererPaused", None)
    if pause_setter is not None:
        pause_setter(False)
    setter = getattr(pane, "setHydraRenderer", None) or getattr(
        pane, "setRenderer", None
    )
    if setter is None:
        raise RuntimeError("This Houdini Scene Viewer cannot change render delegates.")
    errors: list[str] = []
    for candidate in ("Houdini GL", "HD_HoudiniRendererPlugin"):
        try:
            setter(candidate)
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        selected = artist_tools.selected_scene_viewer_renderer(pane)
        if not artist_tools.scene_viewer_renderer_matches(
            selected,
            artist_tools.RENDERER_NAME,
        ):
            _set_status(node, f"IPR cancelled; Scene Viewer: {selected or candidate}")
            return selected or candidate
    raise RuntimeError(
        "Could not leave the Cycles Scene Viewer delegate: "
        + ("; ".join(errors) if errors else "renderer selection did not change")
    )


def activate_render_region(node: Any) -> str:
    """Activate Houdini's standard Render Region viewer state for Cycles IPR."""
    pane = _active_scene_viewer()
    _require_cycles_scene_viewer(pane)
    setter = getattr(pane, "setCurrentState", None)
    reader = getattr(pane, "currentState", None)
    if setter is None:
        raise RuntimeError(
            "This Houdini Scene Viewer does not expose viewer-state selection."
        )
    errors: list[str] = []
    for candidate in ("renderregion", "new_renderregion"):
        try:
            setter(candidate)
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        active = str(reader()) if reader is not None else candidate
        if "render" in active.lower() and "region" in active.lower():
            _set_status(node, f"Render Region tool: {active}")
            return active
    raise RuntimeError(
        "Houdini's Render Region viewer state was not available: "
        + ("; ".join(errors) if errors else "viewer state did not activate")
    )


def render_to_disk(node: Any) -> None:
    """Render through the HDA's standard USD Render ROP."""
    _validated_device(node)
    node.cook(force=True)
    render_rop = node.node(RENDER_ROP_NODE_NAME)
    execute = render_rop.parm("execute") if render_rop is not None else None
    if execute is None:
        raise RuntimeError("Cycles Render Setup internal USD Render ROP is unavailable")
    _set_status(node, "Rendering through HdCyclesPlugin")
    execute.pressButton()
    _set_status(node, "Render complete")
