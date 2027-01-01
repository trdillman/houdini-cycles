#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Measure fractional dome weights independently of primary world visibility."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from gate2_causal_ablations import make_env, oiio_stats
from geometry_emitter_weights_runtime import make_scene as make_receiver_scene, render_attested
from native_gate_artifacts import renderer_binary_hashes


def make_scene(path: Path, lobe: str, use_mis: bool, weight: float,
               other_weight: float = 1, world_material: bool = False,
               device: str = "CPU") -> dict[str, bool]:
    from pxr import Sdf, Usd, UsdLux, UsdShade
    receiver_authoring = make_receiver_scene(path, lobe, use_mis, weight, other_weight, device=device)
    stage = Usd.Stage.Open(str(path))
    stage.RemovePrim("/World/Emitter")
    stage.RemovePrim("/World/Black")
    dome = UsdLux.DomeLight.Define(stage, "/World/Dome")
    dome.CreateIntensityAttr(1.25)
    dome.CreateColorAttr((.7, .8, .9))
    dome.CreateDiffuseAttr(weight if lobe == "diffuse" else other_weight)
    dome.CreateSpecularAttr(weight if lobe == "glossy" else other_weight)
    dome.GetPrim().CreateAttribute("inputs:cycles:light:use_mis", Sdf.ValueTypeNames.Bool).Set(use_mis)
    dome.GetPrim().CreateAttribute("inputs:visibleInPrimaryRay", Sdf.ValueTypeNames.Bool).Set(True)
    if world_material:
        material = UsdShade.Material.Define(stage, "/Looks/World")
        background = UsdShade.Shader.Define(stage, "/Looks/World/Background")
        background.CreateIdAttr("cycles_background")
        background.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((.2, .6, .9))
        background.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(1)
        material.CreateSurfaceOutput("cycles").ConnectToSource(
            background.CreateOutput("Background", Sdf.ValueTypeNames.Token))
        UsdShade.MaterialBindingAPI.Apply(dome.GetPrim()).Bind(material)
    stage.GetRootLayer().Save()
    reopened = Usd.Stage.Open(str(path))
    light = UsdLux.DomeLight(reopened.GetPrimAtPath("/World/Dome"))
    return dict(actual_dome=bool(light),
                device=receiver_authoring["device"],
                diffuse=light.GetDiffuseAttr().Get() == (weight if lobe == "diffuse" else other_weight),
                specular=light.GetSpecularAttr().Get() == (weight if lobe == "glossy" else other_weight),
                world_material=bool(UsdShade.MaterialBindingAPI(light.GetPrim()).GetDirectBindingRel().GetTargets())
                               == world_material,
                primary_visible=light.GetPrim().GetAttribute("inputs:visibleInPrimaryRay").Get() is True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--device", choices=("CPU", "CUDA", "OPTIX", "HIP", "METAL"), default="CPU")
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--group", action="append", choices=("diffuse_nee", "diffuse_path", "glossy_nee", "glossy_path"))
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    env = make_env(args.package_dir.resolve(), out / "prefs", device=args.device)
    binary_hashes = renderer_binary_hashes(args.package_dir)
    groups = args.group or ["diffuse_nee", "diffuse_path", "glossy_nee", "glossy_path"]
    jobs = []
    for group in groups:
        lobe, strategy = group.split("_")
        for suffix, weight, other in (("base", 1, 1), ("quarter", .25, 1),
                                      ("twice", 2, 1), ("zero", 0, 1), ("orthogonal", 1, .25)):
            jobs.append((group + "_" + suffix, lobe, strategy == "nee", weight, other, False))
        for suffix, weight in (("base", 1), ("quarter", .25)):
            jobs.append((group + "_bound_" + suffix, lobe, strategy == "nee", weight, 1, True))
    images, stats, surface, camera, errors, checks, authoring, metrics = {}, {}, {}, {}, {}, {}, {}, {}
    runs = {}
    for case, lobe, mis, weight, other, bound in jobs:
        scene, image, log = (out / (case + suffix) for suffix in (".usda", ".exr", ".log"))
        authoring[case] = make_scene(scene, lobe, mis, weight, other, bound, args.device)
        if args.generate_only:
            continue
        ok, elapsed, error, runs[case] = render_attested(scene, image, log, env, args.device)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        if not ok or any(text in diagnostics for text in (
                "HDCYCLES_MATERIAL_REJECTED", "HDCYCLES_SHADER_FALLBACK", "could not be translated")):
            errors[case] = error or "Renderer rejected world graph"
        else:
            images[case], stats[case] = image, oiio_stats(image)
            surface[case] = oiio_stats(image, "32x24+16+12")
            camera[case] = oiio_stats(image, "1x1+0+0")["mean"][:3]
        print(f"{case}: {'rendered' if case in images else 'FAILED'} ({elapsed}ms)", flush=True)
    if not args.generate_only and not errors:
        checks["every_native_backend_attested"] = len(runs) == len(jobs) and all(
            value["backend_verified"] for value in runs.values())
        checks["authoring_survives_reopen"] = all(all(value.values()) for value in authoring.values())
        checks["every_component_finite"] = all(value["raw_rc"] == 0 and value["mean"] and
                                                value["finite"] == 64 * 48 * len(value["mean"])
                                                for value in stats.values())
        for group in groups:
            base = sum(surface[group + "_base"]["mean"][:3])
            background = camera[group + "_base"]
            checks[group + ":observable_surface_and_world"] = base > .01 and max(background) > .01
            for suffix, target in (("quarter", .25), ("twice", 2), ("orthogonal", 1), ("zero", 0)):
                case = group + "_" + suffix
                ratio = sum(surface[case]["mean"][:3]) / max(base, 1e-12)
                metrics[case] = dict(surface_mean_ratio=ratio, target=target,
                                     primary_delta=max(abs(a - b) for a, b in zip(camera[case], background)))
                checks[case + ":energy_ratio"] = abs(ratio - target) < .03 * max(1, target)
                checks[case + ":primary_world_unchanged"] = metrics[case]["primary_delta"] < .002
            bound_base = sum(surface[group + "_bound_base"]["mean"][:3])
            ratio = sum(surface[group + "_bound_quarter"]["mean"][:3]) / max(bound_base, 1e-12)
            metrics[group + "_bound"] = dict(surface_mean_ratio=ratio, target=.25)
            checks[group + ":bound_world_observable"] = bound_base > .01
            checks[group + ":bound_world_scales"] = abs(ratio - .25) < .03
            checks[group + ":bound_primary_unchanged"] = max(abs(a - b) for a, b in zip(
                camera[group + "_bound_base"], camera[group + "_bound_quarter"])) < .002
    receipt = dict(source_sha=args.source_sha, binary_sha256=binary_hashes, device=args.device, groups=groups,
                   fixture_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   authoring=authoring, checks=checks, metrics=metrics, stats=stats,
                   surface_stats=surface, primary_pixels=camera, errors=errors, runs=runs,
                   generated_only=args.generate_only,
                   limits="Single dome, one-bounce pure diffuse/glossy; mixed-closure LPE and same-session edits need separate qualification",
                   passed=not args.generate_only and not errors and bool(checks) and all(checks.values()))
    (out / "dome_weights_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
