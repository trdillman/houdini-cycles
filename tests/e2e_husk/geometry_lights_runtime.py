#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Render USD geometry-light emission, material modes, links and API removal."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render
from instanced_lights_runtime import make_scene


def make_geometry_scene(path: Path, case: str) -> dict[str, bool]:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade

    make_scene(path, "sphere", False, count=1)
    stage = Usd.Stage.Open(str(path))
    stage.RemovePrim("/World/Light0")
    mesh = UsdGeom.Mesh.Define(stage, "/World/Emitter")
    mesh.CreatePointsAttr([(-1, 3.5, -1), (1, 3.5, -1), (1, 3.5, 1), (-1, 3.5, 1)])
    mesh.CreateFaceVertexCountsAttr([4])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
    mesh.CreateSubdivisionSchemeAttr("none")
    prim = mesh.GetPrim()
    light = UsdLux.LightAPI.Apply(prim)
    UsdLux.MeshLightAPI.Apply(prim)
    light.CreateIntensityAttr(20 if case != "quarter" else 5)
    light.CreateColorAttr((1, 0, 0) if case == "red" else (1, 1, 1))
    light.CreateNormalizeAttr(False)
    light.CreateMaterialSyncModeAttr("noMaterialResponse")
    if case.startswith("material"):
        material = UsdShade.Material.Define(stage, "/Looks/Emitter")
        emission = UsdShade.Shader.Define(stage, "/Looks/Emitter/Emission")
        emission.CreateIdAttr("cycles_emission")
        emission.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((0, 0, 1))
        emission.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(2)
        material.CreateSurfaceOutput("cycles").ConnectToSource(
            emission.CreateOutput("Emission", Sdf.ValueTypeNames.Token))
        UsdShade.MaterialBindingAPI.Apply(prim).Bind(material)
        if case != "material_replace":
            light.CreateMaterialSyncModeAttr("materialGlowTintsLight")
    if case in ("off", "removed", "material_without_api"):
        prim.RemoveAPI(UsdLux.MeshLightAPI)
        prim.RemoveAPI(UsdLux.LightAPI)
    if case.startswith("linked"):
        collection = light.GetLightLinkCollectionAPI()
        collection.CreateIncludeRootAttr(False)
        collection.CreateIncludesRel().SetTargets(
            [Sdf.Path("/World/Target"), Sdf.Path("/World/Floor")] if case == "linked_all" else [])
    if case == "normalized":
        light.CreateNormalizeAttr(True)
    stage.GetRootLayer().Save()
    stage = Usd.Stage.Open(str(path))
    result = stage.GetPrimAtPath("/World/Emitter")
    return {
        "real_mesh": result.IsA(UsdGeom.Mesh),
        "api_lifecycle": result.HasAPI(UsdLux.LightAPI) == (case not in (
            "off", "removed", "material_without_api")),
        "topology_survives_reopen": len(UsdGeom.Mesh(result).GetPointsAttr().Get()) == 4,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cases = ("off", "on", "quarter", "red", "normalized", "removed", "material_without_api",
             "material_keep", "material_replace", "linked_all", "linked_none")
    env = make_env(args.package_dir.resolve(), out / "prefs")
    env["CYCLES_DEVICE"] = "CPU"
    authoring, checks, metrics, stats, images, errors = {}, {}, {}, {}, {}, {}
    for case in cases:
        scene, image, log = (out / (case + suffix) for suffix in (".usda", ".exr", ".log"))
        authoring[case] = make_geometry_scene(scene, case)
        if args.generate_only:
            continue
        ok, elapsed, error = render(scene, image, env, res=(96, 72), use_gpu=False, log_path=log)
        if not ok:
            errors[case] = error
        else:
            images[case], stats[case] = image, oiio_stats(image)
        print(f"{case}: {'rendered' if ok else 'FAILED'} ({elapsed} ms)", flush=True)
    if not args.generate_only and not errors:
        baseline = sum(stats["on"]["mean"][:3])
        checks["emitter_lights_scene"] = baseline > .005
        checks["api_removed_restores_dark_scene"] = max(stats["removed"]["max"][:3]) < .00001
        checks["no_api_emits_nothing"] = max(stats["off"]["max"][:3]) < .00001
        for name, factor in (("quarter", .25), ("normalized", .25)):
            ratio = sum(stats[name]["mean"][:3]) / max(baseline, 1e-12)
            metrics[name + ":energy_ratio"] = ratio
            checks[name + ":energy"] = abs(ratio - factor) < .05 * factor
        red = stats["red"]["mean"][:3]
        checks["color_tints_emission"] = red[0] > .001 and red[1] < .00001 and red[2] < .00001
        for a, b, same in (("material_without_api", "material_keep", True),
                           ("material_keep", "material_replace", False),
                           ("on", "linked_all", True), ("on", "linked_none", False)):
            metric = oiio_diff_metrics(images[a], images[b])
            metrics[a + ":" + b] = metric
            checks[a + ":" + b] = metric["rms_reported"] and (
                metric["rms_error"] < .0001 if same else metric["rms_error"] > .005)
        checks["finite_images"] = all(data["raw_rc"] == 0 and data["mean"] and
                                      data["finite"] == 96 * 72 * len(data["mean"])
                                      for data in stats.values())
    binaries = {str(path.relative_to(args.package_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in args.package_dir.rglob("hdCycles.dll")}
    authoring_passed = all(all(data.values()) for data in authoring.values())
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, device="CPU", authoring=authoring,
                   authoring_passed=authoring_passed, checks=checks, metrics=metrics, stats=stats,
                   errors=errors, generated_only=args.generate_only,
                   limits="Separate husk processes; same-session geometry LightAPI edits remain unqualified",
                   passed=not args.generate_only and authoring_passed and not errors and bool(checks)
                          and all(checks.values()))
    (out / "geometry_lights_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only and authoring_passed or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
