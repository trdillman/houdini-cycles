#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Build the three spec-defined Solaris HDAs for Cycles for Houdini.

Generates:
  - houdini/otls/lop_cycles_rendersettings.hda   (Lop/cycles::rendersettings::1.0)
  - houdini/otls/lop_cycles_geomsettings.hda     (Lop/cycles::geomsettings::1.0)
  - houdini/otls/vop_cycles_materialbuilder.hda  (Vop/cycles::materialbuilder::1.0)
"""

from __future__ import annotations

from pathlib import Path
import sys
import hou  # type: ignore


RENDERSETTINGS_PY = r'''
node = hou.pwd().parent()
stage = hou.pwd().editableStage()
from pxr import Sdf, UsdGeom, UsdRender

prim_path = node.evalParm("primpath").strip() or "/Render/rendersettings"
prim = stage.GetPrimAtPath(prim_path)
if not prim.IsValid():
    prim = UsdRender.Settings.Define(stage, Sdf.Path(prim_path)).GetPrim()

def _set(name, type_name, value):
    attr = prim.CreateAttribute(name, type_name, custom=True)
    attr.Set(value)

# Sampling
_set("cycles:samples", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_samples")))
_set("cycles:use_adaptive_sampling", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_use_adaptive_sampling")))
_set("cycles:adaptive_threshold", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_adaptive_threshold")))
_set("cycles:min_samples", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_min_samples")))
_set("cycles:seed", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_seed")))
_set("cycles:integrator:use_gsplat_peeling", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_use_gsplat_peeling")))
_set("cycles:integrator:gsplat_peel_transmittance_min", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_gsplat_peel_transmittance_min")))
_set("cycles:use_guiding", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_use_guiding")))
_set("cycles:guiding_training_samples", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_guiding_training_samples")))

# Light Paths
_set("cycles:material_override", Sdf.ValueTypeNames.String, node.evalParm("cycles_material_override").strip())
_set("cycles:max_bounces", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_max_bounces")))
_set("cycles:diffuse_bounces", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_diffuse_bounces")))
_set("cycles:glossy_bounces", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_glossy_bounces")))
_set("cycles:transmission_bounces", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_transmission_bounces")))
_set("cycles:volume_bounces", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_volume_bounces")))
_set("cycles:sample_clamp_direct", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_sample_clamp_direct")))
_set("cycles:sample_clamp_indirect", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_sample_clamp_indirect")))
_set("cycles:caustics_reflective", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_caustics_reflective")))
_set("cycles:caustics_refractive", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_caustics_refractive")))

# Device & Memory
_set("cycles:device_type", Sdf.ValueTypeNames.Token, str(node.parm("cycles_device_type").evalAsString()))
_set("cycles:device_mask", Sdf.ValueTypeNames.String, str(node.evalParm("cycles_device_mask")))
_set("cycles:vram_limit_mb", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_vram_limit_mb")))
_set("cycles:out_of_core", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_out_of_core")))

# Denoising
_set("cycles:use_denoising", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_use_denoising")))
_set("cycles:denoiser", Sdf.ValueTypeNames.Token, str(node.parm("cycles_denoiser").evalAsString()))
_set("cycles:denoising_input_passes", Sdf.ValueTypeNames.Token, str(node.parm("cycles_denoising_input_passes").evalAsString()))
_set("cycles:denoising_start_sample", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_denoising_start_sample")))
_set("cycles:denoising_temporal", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_denoising_temporal")))
_set("cycles:denoising_history_id", Sdf.ValueTypeNames.Int, int(node.evalParm("cycles_denoising_history_id")))
_set("cycles:denoise_aovs", Sdf.ValueTypeNames.StringArray, str(node.evalParm("cycles_denoise_aovs")).split())

# HUD
_set("cycles:hud:enabled", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_hud_enabled")))

# Preserve a valid upstream choice unless the artist specifies a camera.
rel = UsdRender.Settings(prim).CreateCameraRel()
path = node.evalParm("camera").strip()
if path:
    if not Sdf.Path.IsValidPathString(path) or not path.startswith("/") or not Sdf.Path(path).IsPrimPath():
        raise hou.NodeError("Camera must be an absolute USD prim path.")
    rel.SetTargets([Sdf.Path(path)])
    if not UsdGeom.Camera.Get(stage, path):
        raise hou.NodeWarning("No USD camera found at " + path)
elif not any(UsdGeom.Camera.Get(stage, target) for target in rel.GetTargets()):
    from itertools import islice
    cameras = list(islice((p.GetPath() for p in stage.Traverse() if p.IsA(UsdGeom.Camera)), 2))
    rel.SetTargets(cameras if len(cameras) == 1 else [])
    if len(cameras) > 1:
        raise hou.NodeWarning("Multiple cameras found. Set Camera to the desired USD prim path.")
'''


CAMERASETTINGS_PY = r'''
node = hou.pwd().parent()
stage = hou.pwd().editableStage()
from pxr import Sdf
import fnmatch

pattern = node.evalParm("primpattern").strip() or "/cameras/*"
targets = []
for prim in stage.Traverse():
    path_str = str(prim.GetPath())
    if path_str == pattern or fnmatch.fnmatch(path_str, pattern):
        targets.append(prim)

def _set(prim, name, type_name, value):
    attr = prim.CreateAttribute(name, type_name, custom=True)
    attr.Set(value)

for prim in targets:
    _set(prim, "cycles:camera:type", Sdf.ValueTypeNames.Token, str(node.parm("cycles_camera_type").evalAsString()))
    _set(prim, "cycles:camera:panorama_type", Sdf.ValueTypeNames.Token, str(node.parm("cycles_panorama_type").evalAsString()))
    _set(prim, "cycles:camera:fisheye_fov", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_fisheye_fov")))
    _set(prim, "cycles:camera:fisheye_lens", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_fisheye_lens")))
    _set(prim, "cycles:camera:fisheye_sensor_width", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_fisheye_sensor_width")))
    _set(prim, "cycles:camera:latitude_min", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_latitude_min")))
    _set(prim, "cycles:camera:latitude_max", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_latitude_max")))
    _set(prim, "cycles:camera:longitude_min", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_longitude_min")))
    _set(prim, "cycles:camera:longitude_max", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_longitude_max")))
    _set(prim, "cycles:camera:rolling_shutter_type", Sdf.ValueTypeNames.Token, str(node.parm("cycles_rolling_shutter_type").evalAsString()))
    _set(prim, "cycles:camera:rolling_shutter_duration", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_rolling_shutter_duration")))
'''


GEOMSETTINGS_PY = r'''
node = hou.pwd().parent()
stage = hou.pwd().editableStage()
from pxr import Sdf
import fnmatch

pattern = node.evalParm("primpattern").strip() or "/World/*"
targets = []
for prim in stage.Traverse():
    path_str = str(prim.GetPath())
    if path_str == pattern or fnmatch.fnmatch(path_str, pattern):
        targets.append(prim)

def _set(prim, name, type_name, value):
    attr = prim.CreateAttribute(name, type_name, custom=True)
    attr.Set(value)

for prim in targets:
    vals = [
        ("cycles:object:is_shadow_catcher", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_is_shadow_catcher"))),
        ("cycles:object:is_holdout", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_is_holdout"))),
        ("cycles:object:visibility:camera", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_vis_camera"))),
        ("cycles:object:visibility:diffuse", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_vis_diffuse"))),
        ("cycles:object:visibility:glossy", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_vis_glossy"))),
        ("cycles:object:visibility:transmission", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_vis_transmission"))),
        ("cycles:object:visibility:shadow", Sdf.ValueTypeNames.Bool, bool(node.evalParm("cycles_vis_shadow"))),
        ("cycles:object:subdivision_dicing_rate", Sdf.ValueTypeNames.Float, float(node.evalParm("cycles_dicing_rate"))),
    ]
    for name, tname, val in vals:
        _set(prim, name, tname, val)
        _set(prim, "primvars:" + name, tname, val)
'''


def _save_hda(node, type_name: str, label: str, hda_path: Path, ptg, max_inputs: int, min_inputs: int = 0) -> None:
    hda_path.parent.mkdir(parents=True, exist_ok=True)
    if hda_path.exists():
        hda_path.unlink()
    hda_node = node.createDigitalAsset(
        name=type_name,
        hda_file_name=str(hda_path),
        description=label,
        min_num_inputs=min_inputs,
        max_num_inputs=max_inputs,
    )
    definition = hda_node.type().definition()
    definition.setParmTemplateGroup(ptg)
    definition.save(str(hda_path), hda_node)
    hda_node.destroy()
    print(f"SAVED: {hda_path} ({type_name})")


def build_rendersettings_hda(otls_dir: Path) -> None:
    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    subnet = stage.createNode("subnet", "build_cycles_rs")
    subnet.setGenericFlag(hou.nodeFlag.Display, False)

    rs = subnet.createNode("rendersettings", "usd_rendersettings")
    rs.parm("camera_control").set("none")
    rs.parm("primpath").set('`chs("../primpath")`')
    py = subnet.createNode("pythonscript", "author_cycles_attrs")
    py.setInput(0, rs)
    py.parm("python").set(RENDERSETTINGS_PY)
    out = subnet.node("output0") or subnet.createNode("output", "OUT")
    out.setInput(0, py)

    # Wire subnet input 0 to rendersettings
    sub_in = subnet.indirectInputs()[0]
    rs.setInput(0, sub_in)

    ptg = hou.ParmTemplateGroup()
    ptg.append(hou.StringParmTemplate("primpath", "Render Settings Prim", 1, default_value=("/Render/rendersettings",)))

    ptg.append(hou.StringParmTemplate("camera", "Camera", 1, default_value=("",)))
    override = hou.StringParmTemplate("cycles_material_override", "Material Override", 1,
                                      default_value=("",))
    override.setHelp("Leave empty for original materials. Enter clay for gray diffuse surfaces "
                     "while retaining volume and displacement, or an absolute USD material prim "
                     "path to replace the whole material. Lights and volume-only materials remain "
                     "unchanged. CameraGlass panes are hidden while an override is active.")
    ptg.append(override)

    # Sampling folder
    f_samp = hou.FolderParmTemplate("sampling_tab", "Sampling", folder_type=hou.folderType.Tabs)
    f_samp.addParmTemplate(hou.IntParmTemplate("cycles_samples", "Samples", 1, default_value=(64,), min=1, max=65536))
    f_samp.addParmTemplate(hou.ToggleParmTemplate("cycles_use_adaptive_sampling", "Adaptive Sampling", default_value=True))
    t_thresh = hou.FloatParmTemplate("cycles_adaptive_threshold", "Adaptive Threshold", 1, default_value=(0.01,), min=0.0, max=1.0)
    t_thresh.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_adaptive_sampling == 0 }")
    f_samp.addParmTemplate(t_thresh)
    t_min = hou.IntParmTemplate("cycles_min_samples", "Min Samples", 1, default_value=(0,), min=0, max=65536)
    t_min.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_adaptive_sampling == 0 }")
    f_samp.addParmTemplate(t_min)
    f_samp.addParmTemplate(hou.IntParmTemplate("cycles_seed", "Seed", 1, default_value=(0,), min=0, max=999999))
    f_samp.addParmTemplate(hou.ToggleParmTemplate("cycles_use_guiding", "Path Guiding (CPU)", default_value=False))
    guiding = hou.IntParmTemplate("cycles_guiding_training_samples", "Guiding Training Samples", 1,
                                   default_value=(128,), min=1, max=65536, min_is_strict=True)
    guiding.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_guiding == 0 }")
    f_samp.addParmTemplate(guiding)
    f_samp.addParmTemplate(hou.ToggleParmTemplate("cycles_use_gsplat_peeling", "Gaussian Splat Depth Peeling", default_value=False,
        help="Composite unlit Gaussian splats in depth order."))
    cutoff = hou.FloatParmTemplate("cycles_gsplat_peel_transmittance_min", "Splat Transmittance Cutoff", 1,
        default_value=(0.0001,), min=0.0, max=1.0, min_is_strict=True, max_is_strict=True,
        help="Stop collecting splats when remaining transmittance falls below this value.")
    cutoff.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_gsplat_peeling == 0 }")
    f_samp.addParmTemplate(cutoff)
    ptg.append(f_samp)

    # Light Paths folder
    f_lp = hou.FolderParmTemplate("lightpaths_tab", "Light Paths", folder_type=hou.folderType.Tabs)
    f_lp.addParmTemplate(hou.IntParmTemplate("cycles_max_bounces", "Max Bounces", 1, default_value=(8,), min=0, max=64))
    f_lp.addParmTemplate(hou.IntParmTemplate("cycles_diffuse_bounces", "Diffuse Bounces", 1, default_value=(4,), min=0, max=64))
    f_lp.addParmTemplate(hou.IntParmTemplate("cycles_glossy_bounces", "Glossy Bounces", 1, default_value=(4,), min=0, max=64))
    f_lp.addParmTemplate(hou.IntParmTemplate("cycles_transmission_bounces", "Transmission Bounces", 1, default_value=(12,), min=0, max=64))
    f_lp.addParmTemplate(hou.IntParmTemplate("cycles_volume_bounces", "Volume Bounces", 1, default_value=(1,), min=0, max=64))
    f_lp.addParmTemplate(hou.FloatParmTemplate("cycles_sample_clamp_direct", "Clamp Direct", 1, default_value=(0.0,), min=0.0, max=100.0))
    f_lp.addParmTemplate(hou.FloatParmTemplate("cycles_sample_clamp_indirect", "Clamp Indirect", 1, default_value=(10.0,), min=0.0, max=100.0))
    f_lp.addParmTemplate(hou.ToggleParmTemplate("cycles_caustics_reflective", "Reflective Caustics", default_value=True))
    f_lp.addParmTemplate(hou.ToggleParmTemplate("cycles_caustics_refractive", "Refractive Caustics", default_value=True))
    ptg.append(f_lp)

    # Device & Memory folder
    f_dev = hou.FolderParmTemplate("device_tab", "Device & Memory", folder_type=hou.folderType.Tabs)
    f_dev.addParmTemplate(
        hou.MenuParmTemplate(
            "cycles_device_type",
            "Device Type",
            menu_items=("CPU", "CUDA", "OPTIX", "AUTO", "CUDA+CPU", "OPTIX+CPU", "HIP", "HIPRT", "METAL", "ONEAPI"),
            menu_labels=("CPU", "CUDA (GPU)", "OptiX (GPU)", "Automatic", "CUDA + CPU", "OptiX + CPU",
                         "HIP (AMD GPU)", "HIP RT (AMD GPU)", "Metal (Apple)", "oneAPI (Intel GPU)"),
            default_value=2,
            help="Request a Cycles backend or device combination. Availability depends on the renderer build and installed devices; an unavailable explicit request reports an error. Device Mask selects its device members.",
        )
    )
    f_dev.addParmTemplate(hou.StringParmTemplate("cycles_device_mask", "Device Mask", 1, default_value=("0",)))
    texture_target = hou.IntParmTemplate(
        "cycles_vram_limit_mb", "Texture Memory Target (MB)", 1,
        default_value=(0,), min=0, max=131072,
    )
    texture_target.setHelp(
        "Choose a resolution cap for new Cycles image loads. 0 keeps native resolution. "
        "Targets of 1–512, 513–4096, and above 4096 MB cap the longest side at 64, 2048, "
        "and 4096 pixels respectively. Restart the renderer to reload existing textures. "
        "The GPU device manages host-memory fallback."
    )
    f_dev.addParmTemplate(texture_target)
    legacy_ooc = hou.ToggleParmTemplate("cycles_out_of_core", "Out-of-Core Request (Legacy)", default_value=True)
    legacy_ooc.hide(True)
    f_dev.addParmTemplate(legacy_ooc)
    ptg.append(f_dev)

    # Denoising folder
    f_dn = hou.FolderParmTemplate("denoising_tab", "Denoising", folder_type=hou.folderType.Tabs)
    f_dn.addParmTemplate(hou.ToggleParmTemplate("cycles_use_denoising", "Use Denoising", default_value=True))
    temporal = hou.ToggleParmTemplate("cycles_denoising_temporal", "Temporal Denoising (OptiX)", default_value=False,
        help="Reuse denoising history for final renders with active OptiX denoising. Requires denoising enabled and no motion blur; does not enable temporal IPR.")
    temporal.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_denoising == 0 } { cycles_denoiser != OPTIX }")
    f_dn.addParmTemplate(temporal)
    history = hou.IntParmTemplate("cycles_denoising_history_id", "Denoising History ID", 1,
        default_value=(0,), min=0, min_is_strict=True,
        help="Change this ID at camera cuts or other discontinuities to discard temporal denoising history.")
    history.setConditional(hou.parmCondType.DisableWhen, "{ cycles_denoising_temporal == 0 }")
    f_dn.addParmTemplate(history)
    f_dn.addParmTemplate(hou.StringParmTemplate("cycles_denoise_aovs", "Denoise AOVs", 1, default_value=("",),
        help="Space-separated RenderVar or husk AOV names to denoise when Use Denoising is on. Beauty is denoised by default; light passes, light groups and arbitrary LPEs denoise only when requested. Explicit per-RenderVar driver:parameters:aov:cycles:denoise overrides this list."))

    t_dn = hou.MenuParmTemplate(
        "cycles_denoiser",
        "Denoiser",
        menu_items=("OPTIX", "OIDN"),
        menu_labels=("OptiX AI Denoiser", "OpenImageDenoise"),
        default_value=0,
    )
    t_dn.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_denoising == 0 }")
    f_dn.addParmTemplate(t_dn)
    t_ip = hou.MenuParmTemplate(
        "cycles_denoising_input_passes",
        "Input Passes",
        menu_items=("RGB", "RGB_ALBEDO", "RGB_ALBEDO_NORMAL"),
        menu_labels=("RGB", "RGB + Albedo", "RGB + Albedo + Normal"),
        default_value=2,
    )
    t_ip.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_denoising == 0 }")
    f_dn.addParmTemplate(t_ip)
    t_ss = hou.IntParmTemplate("cycles_denoising_start_sample", "Start Sample", 1, default_value=(1,), min=0, max=1024)
    t_ss.setConditional(hou.parmCondType.DisableWhen, "{ cycles_use_denoising == 0 }")
    f_dn.addParmTemplate(t_ss)
    ptg.append(f_dn)

    # HUD folder
    f_hud = hou.FolderParmTemplate("hud_tab", "Viewport HUD", folder_type=hou.folderType.Tabs)
    f_hud.addParmTemplate(hou.ToggleParmTemplate("cycles_hud_enabled", "Enable Viewport HUD", default_value=True))
    ptg.append(f_hud)

    help_text = {
        "primpath": "USD path for the RenderSettings prim. Select this prim for the final render.",
        "camera": "Enter a USD camera path such as /cameras/main. Leave blank to keep an upstream camera or use the only camera in the scene.",
        "samples": "Maximum samples per pixel. Higher values reduce noise and increase render time.",
        "use_adaptive_sampling": "Stop sampling individual pixels when their estimated noise is low enough.",
        "adaptive_threshold": "Lower values require cleaner pixels before sampling stops.",
        "min_samples": "Samples per pixel before testing for convergence. Zero lets Cycles choose.",
        "seed": "Change the random sampling pattern. Keep this fixed for comparisons.",
        "use_guiding": "Train directional light sampling on the CPU using OpenPGL. Requires an active CPU device with guiding support; unsupported devices report an error.",
        "guiding_training_samples": "Samples used to train the guiding field before the trained distribution is reused. Guiding state is not restored by render checkpoints.",
        "max_bounces": "Maximum light path depth across all types of bounce.",
        "sample_clamp_direct": "Limit bright direct samples to reduce fireflies. Zero disables clamping.",
        "sample_clamp_indirect": "Limit bright bounced samples. Zero disables clamping.",
        "caustics_reflective": "Include light focused by glossy reflections.",
        "caustics_refractive": "Include light focused by refraction through transparent surfaces.",
        "device_type": "Request a rendering backend. Availability depends on the build and hardware.",
        "device_mask": "Author the Cycles device mask. Check render diagnostics for the active device.",
        "use_denoising": "Filter sampling noise. Inspect fine detail before committing to a final render.",
        "denoiser": "Choose OptiX on compatible NVIDIA hardware or OpenImageDenoise.",
        "denoising_input_passes": "Select the auxiliary passes used to preserve surface detail.",
        "denoising_start_sample": "First sample at which to apply viewport denoising.",
        "hud_enabled": "Show device, samples, elapsed time and memory in the Cycles Solaris viewport.",
    }
    for kind in ("diffuse", "glossy", "transmission", "volume"):
        help_text[kind + "_bounces"] = f"Limit {kind} bounces within the overall Max Bounces limit."
    for key, text in help_text.items():
        name = key if key in ("primpath", "camera") else "cycles_" + key
        template = ptg.find(name)
        template.setHelp(text)
        ptg.replace(name, template)

    # Note: set ptg onto subnet BEFORE createDigitalAsset? updateFromNode copies it.
    subnet.setParmTemplateGroup(ptg)
    _save_hda(
        subnet,
        "cycles::rendersettings::1.0",
        "Cycles Render Settings",
        otls_dir / "lop_cycles_rendersettings.hda",
        ptg,
        max_inputs=1,
        min_inputs=0,
    )


def build_geomsettings_hda(otls_dir: Path) -> None:
    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    subnet = stage.createNode("subnet", "build_cycles_gs")
    py = subnet.createNode("pythonscript", "author_cycles_geom_attrs")
    py.setInput(0, subnet.indirectInputs()[0])
    py.parm("python").set(GEOMSETTINGS_PY)
    out = subnet.node("output0") or subnet.createNode("output", "OUT")
    out.setInput(0, py)

    ptg = hou.ParmTemplateGroup()
    ptg.append(hou.StringParmTemplate("primpattern", "Primitives", 1, default_value=("/World/*",)))
    f_obj = hou.FolderParmTemplate("cycles_object_folder", "Cycles Object", folder_type=hou.folderType.Tabs)
    f_obj.addParmTemplate(hou.ToggleParmTemplate("cycles_is_shadow_catcher", "Shadow Catcher", default_value=False))
    f_obj.addParmTemplate(hou.ToggleParmTemplate("cycles_is_holdout", "Holdout", default_value=False))
    f_obj.addParmTemplate(hou.ToggleParmTemplate("cycles_vis_camera", "Camera Visibility", default_value=True))
    f_obj.addParmTemplate(hou.ToggleParmTemplate("cycles_vis_diffuse", "Diffuse Visibility", default_value=True))
    f_obj.addParmTemplate(hou.ToggleParmTemplate("cycles_vis_glossy", "Glossy Visibility", default_value=True))
    f_obj.addParmTemplate(hou.ToggleParmTemplate("cycles_vis_transmission", "Transmission Visibility", default_value=True))
    f_obj.addParmTemplate(hou.ToggleParmTemplate("cycles_vis_shadow", "Shadow Visibility", default_value=True))
    f_obj.addParmTemplate(hou.FloatParmTemplate("cycles_dicing_rate", "Subdivision Dicing Rate", 1, default_value=(1.0,), min=0.1, max=32.0))
    ptg.append(f_obj)

    subnet.setParmTemplateGroup(ptg)
    _save_hda(
        subnet,
        "cycles::geomsettings::1.0",
        "Cycles Render Geometry Settings",
        otls_dir / "lop_cycles_geomsettings.hda",
        ptg,
        max_inputs=1,
        min_inputs=0,
    )


def build_materialbuilder_hda(otls_dir: Path) -> None:
    matnet = hou.node("/mat") or hou.node("/").createNode("matnet", "mat")
    subnet = matnet.createNode("subnet", "build_cycles_matbuilder")

    ptg = hou.ParmTemplateGroup()
    f_surf = hou.FolderParmTemplate("surface_tab", "Principled BSDF", folder_type=hou.folderType.Tabs)
    f_surf.addParmTemplate(hou.FloatParmTemplate("base_color", "Base Color", 3, default_value=(0.8, 0.8, 0.8), look=hou.parmLook.ColorSquare, naming_scheme=hou.parmNamingScheme.RGBA))
    f_surf.addParmTemplate(hou.FloatParmTemplate("metallic", "Metallic", 1, default_value=(0.0,), min=0.0, max=1.0))
    f_surf.addParmTemplate(hou.FloatParmTemplate("roughness", "Roughness", 1, default_value=(0.5,), min=0.0, max=1.0))
    f_surf.addParmTemplate(hou.FloatParmTemplate("ior", "IOR", 1, default_value=(1.45,), min=1.0, max=4.0))
    f_surf.addParmTemplate(hou.FloatParmTemplate("emission_strength", "Emission Strength", 1, default_value=(0.0,), min=0.0, max=100.0))
    ptg.append(f_surf)

    f_vol = hou.FolderParmTemplate("volume_tab", "Principled Volume", folder_type=hou.folderType.Tabs)
    f_vol.addParmTemplate(hou.FloatParmTemplate("volume_density", "Density", 1, default_value=(0.0,), min=0.0, max=100.0))
    f_vol.addParmTemplate(hou.FloatParmTemplate("volume_anisotropy", "Anisotropy", 1, default_value=(0.0,), min=-1.0, max=1.0))
    ptg.append(f_vol)

    subnet.setParmTemplateGroup(ptg)
    _save_hda(
        subnet,
        "cycles::materialbuilder::1.0",
        "Cycles Material Builder",
        otls_dir / "vop_cycles_materialbuilder.hda",
        ptg,
        max_inputs=0,
        min_inputs=0,
    )


def build_camerasettings_hda(otls_dir: Path) -> None:
    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    subnet = stage.createNode("subnet", "build_cycles_cs")
    py = subnet.createNode("pythonscript", "author_cycles_cam_attrs")
    py.setInput(0, subnet.indirectInputs()[0])
    py.parm("python").set(CAMERASETTINGS_PY)
    out = subnet.node("output0") or subnet.createNode("output", "OUT")
    out.setInput(0, py)

    ptg = hou.ParmTemplateGroup()
    ptg.append(hou.StringParmTemplate("primpattern", "Cameras", 1, default_value=("/cameras/*",)))
    f_cam = hou.FolderParmTemplate("cycles_camera_tab", "Cycles Camera", folder_type=hou.folderType.Tabs)
    f_cam.addParmTemplate(
        hou.MenuParmTemplate(
            "cycles_camera_type",
            "Camera Type",
            menu_items=("perspective", "orthographic", "panoramic"),
            menu_labels=("Perspective", "Orthographic", "Panoramic"),
            default_value=0,
        )
    )
    t_pt = hou.MenuParmTemplate(
        "cycles_panorama_type",
        "Panorama Type",
        menu_items=("equirectangular", "fisheye_equidistant", "fisheye_equisolid", "fisheye_lens_polynomial", "mirrorball"),
        menu_labels=("Equirectangular", "Fisheye Equidistant", "Fisheye Equisolid", "Fisheye Lens Polynomial", "Mirrorball"),
        default_value=0,
    )
    t_pt.setConditional(hou.parmCondType.DisableWhen, "{ cycles_camera_type != 2 }")
    f_cam.addParmTemplate(t_pt)
    for pname, plabel, dval, mn, mx in (
        ("cycles_fisheye_fov", "Fisheye FOV", 180.0, 1.0, 360.0),
        ("cycles_fisheye_lens", "Fisheye Lens (mm)", 10.5, 0.1, 100.0),
        ("cycles_fisheye_sensor_width", "Fisheye Sensor Width (mm)", 32.0, 1.0, 100.0),
        ("cycles_latitude_min", "Latitude Min", -90.0, -90.0, 90.0),
        ("cycles_latitude_max", "Latitude Max", 90.0, -90.0, 90.0),
        ("cycles_longitude_min", "Longitude Min", -180.0, -180.0, 180.0),
        ("cycles_longitude_max", "Longitude Max", 180.0, -180.0, 180.0),
    ):
        tp = hou.FloatParmTemplate(pname, plabel, 1, default_value=(dval,), min=mn, max=mx)
        tp.setConditional(hou.parmCondType.DisableWhen, "{ cycles_camera_type != 2 }")
        f_cam.addParmTemplate(tp)
    f_cam.addParmTemplate(
        hou.MenuParmTemplate(
            "cycles_rolling_shutter_type",
            "Rolling Shutter",
            menu_items=("none", "top"),
            menu_labels=("None", "Top"),
            default_value=0,
        )
    )
    t_rsd = hou.FloatParmTemplate("cycles_rolling_shutter_duration", "Rolling Shutter Duration", 1, default_value=(0.0,), min=0.0, max=1.0)
    t_rsd.setConditional(hou.parmCondType.DisableWhen, "{ cycles_rolling_shutter_type == 0 }")
    f_cam.addParmTemplate(t_rsd)
    ptg.append(f_cam)

    subnet.setParmTemplateGroup(ptg)
    _save_hda(
        subnet,
        "cycles::camerasettings::1.0",
        "Cycles Camera Settings",
        otls_dir / "lop_cycles_camerasettings.hda",
        ptg,
        max_inputs=1,
        min_inputs=0,
    )


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    otls_dir = repo_root / "houdini" / "otls"
    hou.hipFile.clear(suppress_save_prompt=True)
    build_rendersettings_hda(otls_dir)
    build_geomsettings_hda(otls_dir)
    build_camerasettings_hda(otls_dir)
    build_materialbuilder_hda(otls_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
