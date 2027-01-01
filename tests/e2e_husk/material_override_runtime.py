#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Actual Render Settings/CameraGlass HDA cooks and native material override images.

Separate husk processes prove the physical output. This does not prove an IPR
edit lifecycle; live same-session override/edit/clear remains a viewport gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render
from lookdev_presets_runtime import ROOT, SOURCE


EXTRA = '''
environment.GetPrim().CreateAttribute("inputs:visibleInPrimaryRay", Sdf.ValueTypeNames.Bool).Set(True)
replacement = UsdShade.Material.Define(stage, "/Looks/Replacement")
surface = UsdShade.Shader.Define(stage, "/Looks/Replacement/Diffuse")
surface.CreateIdAttr("cycles_diffuse_bsdf")
surface.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set(REPLACEMENT_COLOR)
replacement.CreateSurfaceOutput("cycles").ConnectToSource(surface.CreateOutput("BSDF", Sdf.ValueTypeNames.Token))
# Bind the replacement to a witness outside the camera frustum too, ensuring
# Hydra populates the referenced material without changing the visible target.
witness = UsdGeom.Sphere.Define(stage, "/World/OverrideWitness")
witness.AddTranslateOp().Set(Gf.Vec3d(100, 0, 0))
UsdShade.MaterialBindingAPI.Apply(witness.GetPrim()).Bind(replacement)
'''


VOLUME = '''
stage.RemovePrim("/World/Backdrop")
material = UsdShade.Material.Define(stage, "/Looks/VolumeOnly")
volume = UsdShade.Shader.Define(stage, "/Looks/VolumeOnly/Scatter")
volume.CreateIdAttr("cycles_scatter_volume")
volume.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((.3, .7, .9))
volume.CreateInput("density", Sdf.ValueTypeNames.Float).Set(.7)
material.CreateVolumeOutput("cycles").ConnectToSource(volume.CreateOutput("Volume", Sdf.ValueTypeNames.Token))
UsdShade.MaterialBindingAPI.Apply(ball.GetPrim()).Bind(material)
'''


DISPLACEMENT = '''
material = UsdShade.Material.Get(stage, "/Looks/Original")
displace = UsdShade.Shader.Define(stage, "/Looks/Original/Displace")
displace.CreateIdAttr("cycles_displacement")
displace.CreateInput("height", Sdf.ValueTypeNames.Float).Set(.5)
displace.CreateInput("midlevel", Sdf.ValueTypeNames.Float).Set(0)
displace.CreateInput("scale", Sdf.ValueTypeNames.Float).Set(.8)
material.CreateDisplacementOutput().ConnectToSource(displace.CreateOutput("displacement", Sdf.ValueTypeNames.Token))
'''


def generate(out):
    import hou
    from pxr import Usd
    hou.hipFile.clear(suppress_save_prompt=True)
    network = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    hashes = {}
    for kind in ("rendersettings", "cameraglass"):
        asset = ROOT / f"houdini/otls/lop_cycles_{kind}.hda"
        hou.hda.installFile(str(asset), change_oplibraries_file=False, force_use_assets=True)
        hashes[kind] = hashlib.sha256(asset.read_bytes()).hexdigest()
    cases = {
        "original": ("", False, "", (.05, .1, .9)),
        "clay": ("clay", False, "", (.05, .1, .9)),
        "replacement_blue": ("/Looks/Replacement", False, "", (.05, .1, .9)),
        "replacement_red": ("/Looks/Replacement", False, "", (.9, .05, .02)),
        "replacement_unbound": ("/Looks/Replacement", False,
                                'stage.RemovePrim("/World/OverrideWitness")\n', (.05, .1, .9)),
        "glass_rain": ("", True, "", (.05, .1, .9)),
        "clay_glass_rain": ("clay", True, "", (.05, .1, .9)),
        "volume_original": ("", False, VOLUME, (.05, .1, .9)),
        "volume_clay": ("clay", False, VOLUME, (.05, .1, .9)),
        "clay_displaced": ("clay", False, DISPLACEMENT, (.05, .1, .9)),
        "replacement_displaced": ("/Looks/Replacement", False, DISPLACEMENT, (.05, .1, .9)),
    }
    scenes, checks = {}, {}
    for name, (override, rain, additional, color) in cases.items():
        source = network.createNode("pythonscript", name + "_source")
        source.parm("python").set(SOURCE + EXTRA.replace("REPLACEMENT_COLOR", repr(color)) + additional)
        upstream = source
        if rain:
            pane = network.createNode("cycles::cameraglass::1.0", name + "_pane")
            pane.setInput(0, source)
            pane.parm("camera").set("/World/Camera")
            pane.parm("rain").set(1)
            pane.parm("rainsize").set(.12)
            upstream = pane
        settings = network.createNode("cycles::rendersettings::1.0", name)
        settings.setInput(0, upstream)
        settings.parm("primpath").set("/Render/Settings")
        settings.parm("camera").set("/World/Camera")
        settings.parm("cycles_samples").set(64)
        settings.parm("cycles_use_denoising").set(False)
        settings.parm("cycles_material_override").set(override)
        usd = settings.stage()
        assert usd and not settings.errors() and not settings.warnings(), (
            name, settings.errors(), settings.warnings())
        assert usd.GetPrimAtPath("/Render/Settings").GetAttribute("cycles:material_override").Get() == override
        scene = out / f"{name}.usda"
        usd.Export(str(scene))
        reopened = Usd.Stage.Open(str(scene))
        reopened.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
        reopened.GetRootLayer().Save()
        scenes[name] = scene
    # Exercise the same artist node's cook/edit/clear behavior before saving.
    settings = network.node("clay")
    for value in ("/Looks/Replacement", "", "clay"):
        settings.parm("cycles_material_override").set(value)
        assert settings.stage().GetPrimAtPath("/Render/Settings").GetAttribute("cycles:material_override").Get() == value
    checks["hda_create_cook_edit_clear"] = True
    for kind in ("rendersettings", "cameraglass"):
        hou.nodeType(hou.lopNodeTypeCategory(), f"cycles::{kind}::1.0").definition().copyToHDAFile("Embedded")
    hip = out / "material_override_artist_journey.hip"
    hou.hipFile.save(str(hip))
    hou.hipFile.clear(suppress_save_prompt=True)
    hou.hipFile.load(str(hip), suppress_save_prompt=True)
    for name, (expected, _, _, _) in cases.items():
        node = hou.node("/stage/" + name)
        assert node.evalParm("cycles_material_override") == expected
        assert node.stage() and not node.errors() and not node.warnings()
    checks["hda_save_reopen_cook"] = True
    return scenes, hashes, checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    scenes, hashes, checks = generate(out)
    errors, stats, metrics, images = {}, {}, {}, {}
    if not args.generate_only:
        env = make_env(args.package_dir, out / "prefs")
        env["CYCLES_DEVICE"] = "CPU"
        for name, scene in scenes.items():
            image, log = out / f"{name}.exr", out / f"{name}.log"
            ok, elapsed, error = render(scene, image, env, res=(96,72), use_gpu=False, log_path=log)
            diagnostics = log.read_text(encoding="utf-8", errors="replace")
            if not ok or any(x in diagnostics for x in ("HDCYCLES_MATERIAL_REJECTED", "HDCYCLES_MATERIAL_OVERRIDE_REJECTED")):
                errors[name] = error or "Renderer rejected material or override; inspect log"
            else:
                images[name], stats[name] = image, oiio_stats(image)
            print(f"{name}: {'rendered' if name in images else 'FAILED'} ({elapsed} ms)", flush=True)
        for name, a, b, different in (
            ("clay_changes_surface", "original", "clay", True),
            ("path_replaces_material", "original", "replacement_blue", True),
            ("path_material_edit_changes_output", "replacement_blue", "replacement_red", True),
            ("unbound_material_path_supported", "replacement_blue", "replacement_unbound", False),
            ("camera_glass_visible_without_override", "original", "glass_rain", True),
            ("camera_glass_hidden_under_clay", "clay", "clay_glass_rain", False),
            ("pure_volume_exempt", "volume_original", "volume_clay", False),
            ("clay_retains_displacement", "clay", "clay_displaced", True),
            ("path_replaces_source_displacement", "replacement_blue", "replacement_displaced", False),
        ):
            if a in images and b in images:
                metrics[name] = oiio_diff_metrics(images[a], images[b])
                rms = metrics[name]["rms_error"]
                checks[name] = metrics[name]["rms_reported"] and (rms > .005 if different else rms < .00001)
        checks["all_images_rendered"] = len(images) == len(scenes)
        checks["finite_nonblack"] = all(s["finite"] and max(s["mean"][:3]) > .005 for s in stats.values())
    binaries = {str(p.relative_to(args.package_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in args.package_dir.rglob("hdCycles.dll")}
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, hda_sha256=hashes,
                   checks=checks, errors=errors, stats=stats, metrics=metrics,
                   generated_only=args.generate_only,
                   limits="Separate husk processes; same-session renderer edit/clear requires live IPR acceptance",
                   passed=not args.generate_only and not errors and all(checks.values()))
    (out / "material_override_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
