#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Render the actual packaged Water, Brushed Metal and Camera Glass LOP outputs.

Run with hython. CPU is the default; OPTIX must use the shared GPU reservation.
Each fixture is authored by an HDA instance and exported through its cooked stage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import cycles_houdini
cycles_houdini.__path__.insert(0, str(ROOT / "houdini/python3.11libs/cycles_houdini"))
for _module in ("water_lookdev", "brushedmetal_lookdev", "cameraglass_lookdev", "lookdev_lops"):
    sys.modules.pop("cycles_houdini." + _module, None)
from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render

SOURCE = '''from pxr import Gf, Sdf, UsdGeom, UsdLux, UsdShade
import math
stage = hou.pwd().editableStage()
camera = UsdGeom.Camera.Define(stage, "/World/Camera")
camera.CreateFocalLengthAttr(24)
camera.CreateHorizontalApertureAttr(24)
camera.CreateVerticalApertureAttr(18)
camera.CreateClippingRangeAttr((.01, 1000))
camera.AddTranslateOp().Set(Gf.Vec3d(0, 1, 6))

def preview(path, color):
    material = UsdShade.Material.Define(stage, path)
    shader = UsdShade.Shader.Define(stage, path + "/Surface")
    shader.CreateIdAttr("UsdPreviewSurface")
    shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(color)
    shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.25)
    material.CreateSurfaceOutput().ConnectToSource(shader.CreateOutput("surface", Sdf.ValueTypeNames.Token))
    return material

# The brushed-metal graph requires an actual UV field. An analytic USD Sphere
# supplies no st primvar: noise at UV=0 is .5, making its symmetric roughness
# range identical at every line strength. Use a smooth mesh with authored st.
ball = UsdGeom.Mesh.Define(stage, "/World/geo")
rows, columns = 32, 64
points, normals = [], []
for row in range(rows + 1):
    phi = math.pi * row / rows
    for column in range(columns + 1):
        theta = 2 * math.pi * column / columns
        point = Gf.Vec3f(math.sin(phi)*math.cos(theta), math.cos(phi), math.sin(phi)*math.sin(theta))
        points.append(point)
        normals.append(point)
indices, uv = [], []
for row in range(rows):
    for column in range(columns):
        a = row * (columns + 1) + column
        b = a + columns + 1
        triangles = [(a, b+1, b)] if row == 0 else ([(a, a+1, b)] if row == rows-1 else
                     [(a, a+1, b+1), (a, b+1, b)])
        for triangle in triangles:
            indices.extend(triangle)
            uv.extend((float(index % (columns+1))/columns,
                       float(index // (columns+1))/rows) for index in triangle)
ball.CreatePointsAttr(points)
ball.CreateFaceVertexCountsAttr([3] * (len(indices)//3))
ball.CreateFaceVertexIndicesAttr(indices)
ball.CreateNormalsAttr(normals)
ball.SetNormalsInterpolation("vertex")
ball.CreateSubdivisionSchemeAttr("none")
UsdGeom.PrimvarsAPI(ball).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, "faceVarying").Set(uv)
ball.AddTranslateOp().Set(Gf.Vec3d(0, 1, 0))
UsdShade.MaterialBindingAPI.Apply(ball.GetPrim()).Bind(preview("/Looks/Original", (.25, .5, .1)))
UsdGeom.PrimvarsAPI(ball).CreatePrimvar("cusp", Sdf.ValueTypeNames.Float, "constant").Set(1)

backdrop = UsdGeom.Mesh.Define(stage, "/World/Backdrop")
backdrop.CreatePointsAttr([(-6, -4, -3), (6, -4, -3), (6, 6, -3), (-6, 6, -3)])
backdrop.CreateFaceVertexCountsAttr([4])
backdrop.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
backdrop.CreateSubdivisionSchemeAttr("none")
UsdGeom.PrimvarsAPI(backdrop).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, "vertex").Set([(0,0),(1,0),(1,1),(0,1)])
material = UsdShade.Material.Define(stage, "/Looks/Chart")
uv = UsdShade.Shader.Define(stage, "/Looks/Chart/UV")
uv.CreateIdAttr("cycles_texture_coordinate")
uv.CreateOutput("UV", Sdf.ValueTypeNames.Point3f)
checker = UsdShade.Shader.Define(stage, "/Looks/Chart/Checker")
checker.CreateIdAttr("cycles_checker_texture")
checker.CreateInput("vector", Sdf.ValueTypeNames.Point3f).ConnectToSource(uv.ConnectableAPI(), "UV")
checker.CreateInput("scale", Sdf.ValueTypeNames.Float).Set(12)
checker.CreateInput("color1", Sdf.ValueTypeNames.Color3f).Set((.9, .15, .05))
checker.CreateInput("color2", Sdf.ValueTypeNames.Color3f).Set((.05, .2, .9))
checker.CreateOutput("color", Sdf.ValueTypeNames.Color3f)
emit = UsdShade.Shader.Define(stage, "/Looks/Chart/Emission")
emit.CreateIdAttr("cycles_emission")
emit.CreateInput("color", Sdf.ValueTypeNames.Color3f).ConnectToSource(checker.ConnectableAPI(), "color")
emit.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(1)
material.CreateSurfaceOutput("cycles").ConnectToSource(emit.CreateOutput("emission", Sdf.ValueTypeNames.Token))
UsdShade.MaterialBindingAPI.Apply(backdrop.GetPrim()).Bind(material)
for name, position, rotation, power in (("Key", (-3, 4, 4), (-30, -35, 0), 40), ("Rim", (3, 2, 1), (-10, 60, 0), 15)):
    light = UsdLux.RectLight.Define(stage, "/World/" + name)
    light.CreateIntensityAttr(power)
    light.CreateWidthAttr(.4)
    light.CreateHeightAttr(3)
    light.AddTranslateOp().Set(Gf.Vec3d(*position))
    light.AddRotateXYZOp().Set(Gf.Vec3f(*rotation))
environment = UsdLux.DomeLight.Define(stage, "/World/Environment")
environment.CreateIntensityAttr(.2)
settings = stage.DefinePrim("/Render/Settings", "RenderSettings")
settings.CreateRelationship("camera").SetTargets([camera.GetPath()])
settings.CreateAttribute("cycles:samples", Sdf.ValueTypeNames.Int).Set(64)
settings.CreateAttribute("cycles:use_denoising", Sdf.ValueTypeNames.Bool).Set(False)
settings.CreateAttribute("cycles:volume_bounces", Sdf.ValueTypeNames.Int).Set(4)
settings.CreateAttribute("cycles:transparent_max_bounces", Sdf.ValueTypeNames.Int).Set(32)
'''


def generate(out: Path, selected=None):
    import hou
    from pxr import Usd
    hou.hipFile.clear(suppress_save_prompt=True)
    network = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    source = network.createNode("pythonscript", "original_artist_scene")
    source.parm("python").set(SOURCE)
    cases = {
        "water_deep": ("water", dict(preset="sea", body="deep", rippleheight=0, foam=0)),
        "water_volume": ("water", dict(preset="pool", body="volume", rippleheight=0, foam=0, murkiness=0)),
        "water_ripples": ("water", dict(body="deep", rippleheight=.2, ripplesize=.3, foam=0)),
        "water_foam": ("water", dict(body="deep", rippleheight=0, foam=1, foamprimvar="cusp")),
        "metal_linear": ("brushedmetal", dict(pattern="linear", linestrength=.7, linescale=50)),
        "metal_radial": ("brushedmetal", dict(pattern="radial", linestrength=.7, linescale=50)),
        "metal_no_lines": ("brushedmetal", dict(pattern="linear", linestrength=0, linescale=50)),
        "glass_off": ("cameraglass", dict(rain=0, frost=0, dirt=0)),
        "glass_rain": ("cameraglass", dict(rain=1, frost=0, dirt=0, rainsize=.12)),
        "glass_seed": ("cameraglass", dict(rain=1, frost=0, dirt=0, rainsize=.12, seed=7)),
        "glass_frost": ("cameraglass", dict(rain=0, frost=1, dirt=0, frostsize=.1)),
        "glass_dirt": ("cameraglass", dict(rain=0, frost=0, dirt=1, dirtsize=.1)),
    }
    if selected and set(selected).difference(cases):
        raise ValueError("Unknown cases: " + ", ".join(sorted(set(selected).difference(cases))))
    scenes, hashes = {}, {}
    for name, (kind, values) in cases.items():
        if selected and name not in selected:
            continue
        asset = ROOT / f"houdini/otls/lop_cycles_{kind}.hda"
        if kind not in hashes:
            hou.hda.installFile(str(asset), change_oplibraries_file=False, force_use_assets=True)
            hashes[kind] = hashlib.sha256(asset.read_bytes()).hexdigest()
        node = network.createNode(f"cycles::{kind}::1.0", name)
        node.setInput(0, source)
        if kind == "cameraglass":
            node.parm("camera").set("/World/Camera")
        else:
            node.parm("primpattern").set("/World/geo")
        for key, value in values.items():
            node.parm(key).set(value)
        usd = node.stage()
        if usd is None or node.errors() or node.warnings():
            raise RuntimeError((name, node.errors(), node.warnings()))
        scene = out / f"{name}.usda"
        usd.Export(str(scene))
        reopened = Usd.Stage.Open(str(scene))
        reopened.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
        reopened.GetRootLayer().Save()
        scenes[name] = scene
    return scenes, hashes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--device", choices=("CPU", "OPTIX"), default="CPU")
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--case", action="append", help="Render only named cases; receipt records the subset.")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    scenes, hashes = generate(out, args.case)
    if args.generate_only:
        print(json.dumps({"scenes": {k: str(v) for k,v in scenes.items()}, "hda_sha256": hashes}, indent=2))
        return 0
    env = make_env(args.package_dir, out / "prefs", device=args.device)
    images, errors, stats = {}, {}, {}
    for name, scene in scenes.items():
        image, log = out / f"{name}.exr", out / f"{name}.log"
        ok, elapsed, error = render(scene, image, env, res=(96, 72), use_gpu=args.device != "CPU", log_path=log)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        if not ok or "HDCYCLES_MATERIAL_REJECTED" in diagnostics:
            errors[name] = error or "Native material graph rejected; inspect log"
        else:
            images[name] = image
            stats[name] = oiio_stats(image)
        print(f"{name}: {'rendered' if name in images else 'FAILED'} ({elapsed} ms)", flush=True)
    checks, metrics = {}, {}
    if not errors:
        pairs = (("water_deep", "water_volume"), ("water_deep", "water_ripples"),
                 ("water_deep", "water_foam"), ("metal_linear", "metal_radial"),
                 ("metal_linear", "metal_no_lines"), ("glass_off", "glass_rain"),
                 ("glass_rain", "glass_seed"), ("glass_off", "glass_frost"),
                 ("glass_off", "glass_dirt"))
        for a, b in pairs:
            if a not in images or b not in images:
                continue
            key = f"{a}:{b}"
            metrics[key] = oiio_diff_metrics(images[a], images[b])
            checks[key] = metrics[key]["rms_reported"] and metrics[key]["rms_error"] > .005
        checks["images_finite_nonblack"] = bool(stats) and all(
            s["raw_rc"] == 0 and s["mean"] and s["finite"] == 96 * 72 * len(s["mean"]) and
            max(s["mean"][:3]) > .01 for s in stats.values())
    binaries = {str(p.relative_to(args.package_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in args.package_dir.rglob("hdCycles.dll")}
    receipt = dict(source_sha=args.source_sha, package=str(args.package_dir.resolve()), device=args.device,
                   cases=list(scenes),
                   binary_sha256=binaries, hda_sha256=hashes, checks=checks, metrics=metrics,
                   stats=stats, errors=errors, passed=bool(checks) and all(checks.values()) and not errors)
    (out / "lookdev_presets_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps({"checks": checks, "errors": errors, "passed": receipt["passed"]}, indent=2))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
