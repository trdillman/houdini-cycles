#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Measure actual Karma subdivision hit domains using paired hitP/hituv renders.

This is an independent native CPU reference, not Cycles image qualification.
All render output, preferences and temporary files stay below --out-dir.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess


def make_scene(path: Path, points: list, query: str, depth: int) -> None:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade
    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, "Y")
    camera = UsdGeom.Camera.Define(stage, "/World/Camera")
    camera.CreateProjectionAttr("orthographic")
    camera.CreateHorizontalApertureAttr(30)
    camera.CreateVerticalApertureAttr(30)
    camera.AddTranslateOp().Set(Gf.Vec3d(0, 0, 5))
    mesh = UsdGeom.Mesh.Define(stage, "/World/Quad")
    mesh.CreatePointsAttr(points)
    mesh.CreateFaceVertexCountsAttr([len(points)])
    mesh.CreateFaceVertexIndicesAttr(list(range(len(points))))
    mesh.CreateSubdivisionSchemeAttr("catmullClark")
    mesh.CreateInterpolateBoundaryAttr("edgeAndCorner")
    mesh.CreateDoubleSidedAttr(True)
    for key in ("dicingdepthmin", "dicingdepthmax"):
        mesh.GetPrim().CreateAttribute("primvars:karma:object:" + key, Sdf.ValueTypeNames.Int).Set(depth)
    material = UsdShade.Material.Define(stage, "/Looks/UV")
    surface = UsdShade.Shader.Define(stage, "/Looks/UV/Surface")
    surface.CreateIdAttr("ND_standard_surface_surfaceshader")
    for key, value in (("base", 0), ("specular", 0), ("emission", 1)):
        surface.CreateInput(key, Sdf.ValueTypeNames.Float).Set(value)
    ray = UsdShade.Shader.Define(stage, "/Looks/UV/Query")
    ray.CreateIdAttr("kma_rayimport_vec3")
    ray.CreateInput("name", Sdf.ValueTypeNames.String).Set("ray:hitP" if query == "position" else "ray:hituv")
    output = ray.CreateOutput("out", Sdf.ValueTypeNames.Vector3f)
    if query == "position":
        add = UsdShade.Shader.Define(stage, "/Looks/UV/Add")
        add.CreateIdAttr("ND_add_vector3")
        add.CreateInput("in1", Sdf.ValueTypeNames.Vector3f).ConnectToSource(output)
        add.CreateInput("in2", Sdf.ValueTypeNames.Vector3f).Set(Gf.Vec3f(1))
        scale = UsdShade.Shader.Define(stage, "/Looks/UV/Scale")
        scale.CreateIdAttr("ND_multiply_vector3")
        scale.CreateInput("in1", Sdf.ValueTypeNames.Vector3f).ConnectToSource(
            add.CreateOutput("out", Sdf.ValueTypeNames.Vector3f))
        scale.CreateInput("in2", Sdf.ValueTypeNames.Vector3f).Set(Gf.Vec3f(.5))
        output = scale.CreateOutput("out", Sdf.ValueTypeNames.Vector3f)
    surface.CreateInput("emission_color", Sdf.ValueTypeNames.Color3f).ConnectToSource(output)
    for context in ("", "mtlx"):
        material.CreateSurfaceOutput(context).ConnectToSource(
            surface.CreateOutput("out", Sdf.ValueTypeNames.Token))
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    UsdLux.DomeLight.Define(stage, "/World/Black").CreateIntensityAttr(0)
    settings = stage.DefinePrim("/Render/Settings", "RenderSettings")
    settings.CreateRelationship("camera").SetTargets([camera.GetPath()])
    settings.CreateAttribute("cycles:samples", Sdf.ValueTypeNames.Int).Set(128)
    settings.CreateAttribute("cycles:use_denoising", Sdf.ValueTypeNames.Bool).Set(False)
    stage.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
    stage.GetRootLayer().Save()


def pixels(tool: Path, image: Path) -> dict:
    result = subprocess.run([str(tool), "--dumpdata", str(image)], capture_output=True, text=True, check=True)
    return {(int(x), int(y)): [float(v) for v in values.split()] for x, y, values in re.findall(
        r"Pixel \((\d+), (\d+)\): ([^\r\n]+)", result.stdout)}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--oiiotool", type=Path, required=True)
    parser.add_argument("--analyze-existing", action="store_true")
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "tmp"
    tmp.mkdir(exist_ok=True)
    env = os.environ.copy()
    env.pop("PXR_PLUGINPATH_NAME", None)
    env.update(TEMP=str(tmp), TMP=str(tmp), HOUDINI_TEMP_DIR=str(tmp),
               HOUDINI_USER_PREF_DIR=str(out / "prefs" / "houdini__HVER__"))
    shapes = {
        "square": [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)],
        "triangle": [(-1, -1, 0), (1, -1, 0), (0, 1, 0)],
        "pentagon": [(1.25 * math.cos(-3 * math.pi / 4 + i * 2 * math.pi / 5),
                      1.25 * math.sin(-3 * math.pi / 4 + i * 2 * math.pi / 5), 0) for i in range(5)]}
    runs = []
    if args.analyze_existing:
        for path in out.glob("*runs.json"):
            runs.extend(json.loads(path.read_text()))
    else:
        for shape, points in shapes.items():
            for depth in (0, 1, 2):
                for query in ("uv", "position"):
                    name = f"{shape}_d{depth}_{query}"
                    scene, image = out / (name + ".usda"), out / (name + ".exr")
                    make_scene(scene, points, query, depth)
                    command = [str(args.husk), "-R", "BRAY_HdKarma", "-j", "1", "-p", "1",
                               "--lock-random", "17", "-r", "96", "96", "-s", "/Render/Settings",
                               "-o", str(image), str(scene)]
                    process = subprocess.run(command, env=env, capture_output=True, text=True, timeout=150)
                    (out / (name + ".log")).write_text(process.stdout + "\n" + process.stderr)
                    runs.append(dict(name=name, cmd=command, returncode=process.returncode))
                    (out / "runs.json").write_text(json.dumps(runs, indent=2))
                    print(name, process.returncode, flush=True)
    run_map = {run["name"]: run for run in runs}
    witnesses, files, checks = {}, {}, {}
    points = [(30, 60), (35, 55), (40, 50), (48, 48), (48, 40), (55, 55), (60, 60), (40, 65)]
    for shape in shapes:
        for depth in (0, 1, 2):
            data = {}
            for query in ("uv", "position"):
                name = f"{shape}_d{depth}_{query}"
                if name not in run_map or run_map[name]["returncode"] != 0:
                    raise RuntimeError("Missing successful actual native render: " + name)
                image = out / (name + ".exr")
                data[query] = pixels(args.oiiotool, image)
                files[name] = {"scene_sha256": sha(out / (name + ".usda")), "image_sha256": sha(image),
                               "log_sha256": sha(out / (name + ".log"))}
            samples = []
            for xy in points:
                uv, position = data["uv"][xy], data["position"][xy]
                if min(uv[3], position[3]) < .999:
                    continue
                sample = dict(pixel=list(xy), uv=uv[:2], encoded_position=position[:2])
                if shape == "square":
                    expected = [(v * (1 << depth)) % 1 for v in position[:2]]
                    sample.update(expected=expected, error=max(abs(a - b) for a, b in zip(uv, expected)))
                if shape == "triangle":
                    x, y = (2 * v - 1 for v in position[:2])
                    coarse = [(x + 1 - (y + 1) / 2) / 2, (y + 1) / 2]
                    sample["coarse_barycentric_error"] = max(abs(a - b) for a, b in zip(uv, coarse))
                samples.append(sample)
            if len(samples) < 5:
                raise RuntimeError("Too few unfiltered interior witnesses")
            witnesses[f"{shape}_{depth}"] = samples
    for depth in (0, 1, 2):
        values = witnesses[f"square_{depth}"]
        checks[f"square_depth{depth}_native_local_domain"] = max(v["error"] for v in values) < .002
        if depth:
            checks[f"square_depth{depth}_rejects_global_chart"] = max(
                abs(a - b) for v in values for a, b in zip(v["uv"], v["encoded_position"])) > .1
    checks["triangle_rejects_coarse_barycentrics"] = max(
        v["coarse_barycentric_error"] for v in witnesses["triangle_0"]) > .1
    for shape in ("triangle", "pentagon"):
        first = {tuple(v["pixel"]): v for v in witnesses[f"{shape}_1"]}
        last = {tuple(v["pixel"]): v for v in witnesses[f"{shape}_2"]}
        checks[f"{shape}_depth_changes_actual_pixels"] = max(
            abs(a - b) for xy in first.keys() & last.keys() for a, b in zip(first[xy]["uv"], last[xy]["uv"])) > .1
    checks["all_18_native_render_jobs_succeeded"] = len(files) == 18
    receipt = dict(renderer="native Karma CPU", houdini="21.0.440", samples=1, random_seed=17,
                   resolution=[96, 96], source_sha256=sha(Path(__file__)), husk_sha256=sha(args.husk),
                   runs=runs, files=files, witnesses=witnesses, checks=checks, passed=all(checks.values()),
                   limits="Independent Karma domain reference only; no Cycles packaged image equivalence asserted")
    (out / "native_domain_receipt.json").write_text(json.dumps(receipt, indent=2))
    print(json.dumps({"passed": receipt["passed"], "checks": checks}))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
