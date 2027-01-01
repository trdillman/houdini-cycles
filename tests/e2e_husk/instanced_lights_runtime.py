#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Compare real USD PointInstancer light prototypes to explicit USD lights."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render


def make_scene(path, kind, instanced, count=2, shifted=False, scaled=False):
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade
    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, "Y")
    camera = UsdGeom.Camera.Define(stage, "/World/Camera")
    camera.CreateFocalLengthAttr(24)
    camera.CreateHorizontalApertureAttr(24)
    camera.CreateVerticalApertureAttr(18)
    camera.AddTranslateOp().Set(Gf.Vec3d(0, 1, 7))
    sphere = UsdGeom.Sphere.Define(stage, "/World/Target")
    sphere.AddTranslateOp().Set(Gf.Vec3d(0, 1, 0))
    floor = UsdGeom.Mesh.Define(stage, "/World/Floor")
    floor.CreatePointsAttr([(-5,0,-4),(-5,0,5),(5,0,5),(5,0,-4)])
    floor.CreateFaceVertexCountsAttr([4])
    floor.CreateFaceVertexIndicesAttr([0,1,2,3])
    floor.CreateSubdivisionSchemeAttr("none")
    material = UsdShade.Material.Define(stage, "/Looks/Target")
    surface = UsdShade.Shader.Define(stage, "/Looks/Target/Diffuse")
    surface.CreateIdAttr("cycles_diffuse_bsdf")
    surface.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((.6,.6,.6))
    material.CreateSurfaceOutput("cycles").ConnectToSource(surface.CreateOutput("BSDF", Sdf.ValueTypeNames.Token))
    for target in (sphere, floor): UsdShade.MaterialBindingAPI.Apply(target.GetPrim()).Bind(material)
    environment = UsdLux.DomeLight.Define(stage, "/World/BlackWorld")
    environment.CreateIntensityAttr(0)
    positions = [(-3,3,3), (3,3,3)][:count]
    if shifted: positions = [(x,y,z-3) for x,y,z in positions]
    scales = [(1,1,1), (2,1,.5)][:count] if scaled else [(1,1,1)]*count

    def light_at(light_path):
        light_type = {"sphere": UsdLux.SphereLight, "rect": UsdLux.RectLight,
                      "cylinder": UsdLux.CylinderLight}[kind]
        light = light_type.Define(stage, light_path)
        light.CreateIntensityAttr(50)
        light.CreateNormalizeAttr(True)
        light.CreateColorAttr((.7,.85,1))
        if kind == "sphere": light.CreateRadiusAttr(.15)
        elif kind == "cylinder":
            light.CreateRadiusAttr(.15)
            light.CreateLengthAttr(2)
        else:
            light.CreateWidthAttr(1)
            light.CreateHeightAttr(.5)
        return light

    if instanced:
        instancer = UsdGeom.PointInstancer.Define(stage, "/World/Lights")
        prototype = light_at("/World/Lights/Prototype")
        instancer.CreatePrototypesRel().SetTargets([prototype.GetPath()])
        instancer.CreateProtoIndicesAttr([0]*count)
        instancer.CreatePositionsAttr(positions)
        instancer.CreateScalesAttr(scales)
    else:
        for i, position in enumerate(positions):
            light = light_at(f"/World/Light{i}")
            light.AddTranslateOp().Set(Gf.Vec3d(*position))
            light.AddScaleOp().Set(Gf.Vec3f(*scales[i]))
    settings = stage.DefinePrim("/Render/Settings", "RenderSettings")
    settings.CreateRelationship("camera").SetTargets([camera.GetPath()])
    settings.CreateAttribute("cycles:samples", Sdf.ValueTypeNames.Int).Set(128)
    settings.CreateAttribute("cycles:use_denoising", Sdf.ValueTypeNames.Bool).Set(False)
    stage.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
    stage.GetRootLayer().Save()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cases = {
        "sphere_explicit": ("sphere",False,2,False,False),
        "sphere_instanced": ("sphere",True,2,False,False),
        "sphere_single": ("sphere",True,1,False,False),
        "sphere_empty": ("sphere",True,0,False,False),
        "sphere_shifted": ("sphere",True,2,True,False),
        "rect_explicit": ("rect",False,2,False,False),
        "rect_instanced": ("rect",True,2,False,False),
        "rect_scaled_explicit": ("rect",False,2,False,True),
        "rect_scaled_instanced": ("rect",True,2,False,True),
        "cylinder_explicit": ("cylinder",False,2,False,False),
        "cylinder_instanced": ("cylinder",True,2,False,False),
        "cylinder_single": ("cylinder",True,1,False,False),
    }
    errors, checks, metrics, stats, images = {}, {}, {}, {}, {}
    env = make_env(args.package_dir, out / "prefs")
    env["CYCLES_DEVICE"] = "CPU"
    for name, values in cases.items():
        scene, image, log = (out / f"{name}{suffix}" for suffix in (".usda", ".exr", ".log"))
        make_scene(scene, *values)
        if args.generate_only: continue
        ok, elapsed, error = render(scene, image, env, res=(96,72), use_gpu=False, log_path=log)
        if not ok: errors[name] = error
        else: images[name], stats[name] = image, oiio_stats(image)
        print(f"{name}: {'rendered' if ok else 'FAILED'} ({elapsed} ms)", flush=True)
    if not args.generate_only and not errors:
        for kind in ("sphere", "rect", "rect_scaled", "cylinder"):
            a,b = kind+"_explicit", kind+"_instanced"
            metrics[kind] = oiio_diff_metrics(images[a], images[b])
            mean_a,mean_b = sum(stats[a]["mean"][:3]),sum(stats[b]["mean"][:3])
            checks[kind+":explicit_equivalence"] = abs(mean_a-mean_b) < .08*max(mean_a,mean_b) and metrics[kind]["rms_error"] < .08
        for b in ("sphere_single", "sphere_shifted"):
            metrics[b] = oiio_diff_metrics(images["sphere_instanced"], images[b])
            checks[b+":causal_change"] = metrics[b]["rms_reported"] and metrics[b]["rms_error"] > .005
        checks["zero_instances_emit_nothing"] = max(stats["sphere_empty"]["max"][:3]) < .00001
        metrics["cylinder_count"] = oiio_diff_metrics(images["cylinder_instanced"], images["cylinder_single"])
        checks["cylinder_count_changes_illumination"] = metrics["cylinder_count"]["rms_reported"] and metrics["cylinder_count"]["rms_error"] > .005
        checks["lit_images_finite_nonblack"] = all(s["finite"] and max(s["mean"][:3]) > .005 for k,s in stats.items() if k != "sphere_empty")
    binaries = {str(p.relative_to(args.package_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in args.package_dir.rglob("hdCycles.dll")}
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, checks=checks, metrics=metrics,
                   stats=stats, errors=errors, generated_only=args.generate_only,
                   limits="PointInstancer images; no native-instance, motion blur or same-session count-edit proof",
                   passed=not args.generate_only and not errors and bool(checks) and all(checks.values()))
    (out / "instanced_lights_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__": raise SystemExit(main())
