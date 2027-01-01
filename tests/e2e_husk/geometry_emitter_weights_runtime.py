#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Measure geometry-emitter lobe weights through NEE and actual BSDF hits."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from gate2_causal_ablations import HUSK_EXE, make_env, oiio_diff_metrics, oiio_stats

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
from native_gate_artifacts import renderer_binary_hashes


def make_scene(path: Path, lobe: str, use_mis: bool, weight: float,
               other_weight: float = 1, bound_material: bool = False,
               device: str = "CPU") -> dict[str, bool]:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade

    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    UsdGeom.SetStageUpAxis(stage, "Y")
    camera = UsdGeom.Camera.Define(stage, "/World/Camera")
    camera.CreateProjectionAttr("orthographic")
    camera.CreateHorizontalApertureAttr(30)
    camera.CreateVerticalApertureAttr(22.5)
    camera.AddTranslateOp().Set(Gf.Vec3d(0, 0, 5))

    def quad(name: str, points: list) -> UsdGeom.Mesh:
        mesh = UsdGeom.Mesh.Define(stage, name)
        mesh.CreatePointsAttr(points)
        mesh.CreateFaceVertexCountsAttr([4])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
        mesh.CreateSubdivisionSchemeAttr("none")
        mesh.CreateDoubleSidedAttr(True)
        return mesh

    receiver = quad("/World/Receiver", [(-1.4, -1.05, 0), (1.4, -1.05, 0),
                                         (1.4, 1.05, 0), (-1.4, 1.05, 0)])
    material = UsdShade.Material.Define(stage, "/Looks/Receiver")
    bsdf = UsdShade.Shader.Define(stage, "/Looks/Receiver/BSDF")
    bsdf.CreateIdAttr("cycles_diffuse_bsdf" if lobe == "diffuse" else "cycles_glossy_bsdf")
    bsdf.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((.7, .7, .7))
    bsdf.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0 if lobe == "diffuse" else .35)
    material.CreateSurfaceOutput("cycles").ConnectToSource(bsdf.CreateOutput("BSDF", Sdf.ValueTypeNames.Token))
    UsdShade.MaterialBindingAPI.Apply(receiver.GetPrim()).Bind(material)

    # Outside the primary image. Its light can reach the receiver by either
    # light sampling or a sampled diffuse/glossy BSDF ray; no camera emission
    # or environment contribution can mask a missing multiplier.
    emitter = quad("/World/Emitter", [(-2, 1.6, 2), (-2, 3.6, 2),
                                      (2, 3.6, 2), (2, 1.6, 2)])
    light = UsdLux.LightAPI.Apply(emitter.GetPrim())
    UsdLux.MeshLightAPI.Apply(emitter.GetPrim())
    light.CreateIntensityAttr(10)
    light.CreateNormalizeAttr(False)
    light.CreateMaterialSyncModeAttr("materialGlowTintsLight" if bound_material else "noMaterialResponse")
    light.CreateDiffuseAttr(weight if lobe == "diffuse" else other_weight)
    light.CreateSpecularAttr(weight if lobe == "glossy" else other_weight)
    emitter.GetPrim().CreateAttribute("inputs:cycles:light:use_mis", Sdf.ValueTypeNames.Bool).Set(use_mis)
    if bound_material:
        emission_material = UsdShade.Material.Define(stage, "/Looks/Emitter")
        emission = UsdShade.Shader.Define(stage, "/Looks/Emitter/Emission")
        emission.CreateIdAttr("cycles_emission")
        emission.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((1, 1, 1))
        emission.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(10)
        emission_material.CreateSurfaceOutput("cycles").ConnectToSource(
            emission.CreateOutput("Emission", Sdf.ValueTypeNames.Token))
        UsdShade.MaterialBindingAPI.Apply(emitter.GetPrim()).Bind(emission_material)
    UsdLux.DomeLight.Define(stage, "/World/Black").CreateIntensityAttr(0)
    settings = stage.DefinePrim("/Render/Settings", "RenderSettings")
    settings.CreateRelationship("camera").SetTargets([camera.GetPath()])
    settings.CreateAttribute("cycles:device_type", Sdf.ValueTypeNames.Token).Set(device)
    settings.CreateAttribute("cycles:use_osl", Sdf.ValueTypeNames.Bool).Set(False)
    for name, value in (("samples", 1024), ("seed", 13), ("max_bounces", 1)):
        settings.CreateAttribute("cycles:" + name, Sdf.ValueTypeNames.Int).Set(value)
    for name, value in (("use_denoising", False), ("use_adaptive_sampling", False)):
        settings.CreateAttribute("cycles:" + name, Sdf.ValueTypeNames.Bool).Set(value)
    for name in ("sample_clamp_direct", "sample_clamp_indirect"):
        settings.CreateAttribute("cycles:" + name, Sdf.ValueTypeNames.Float).Set(0)
    stage.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
    stage.GetRootLayer().Save()
    reopened = Usd.Stage.Open(str(path))
    authored = UsdLux.LightAPI(reopened.GetPrimAtPath("/World/Emitter"))
    return dict(real_mesh_light=bool(authored) and reopened.GetPrimAtPath("/World/Emitter").IsA(UsdGeom.Mesh),
                diffuse=authored.GetDiffuseAttr().Get() == (weight if lobe == "diffuse" else other_weight),
                specular=authored.GetSpecularAttr().Get() == (weight if lobe == "glossy" else other_weight),
                device=reopened.GetPrimAtPath("/Render/Settings").GetAttribute("cycles:device_type").Get() == device,
                sampling_mode=reopened.GetPrimAtPath("/World/Emitter").GetAttribute(
                    "inputs:cycles:light:use_mis").Get() == use_mis)


def render_attested(scene: Path, image: Path, log: Path, env: dict[str, str],
                    device: str) -> tuple[bool, float, str, dict]:
    """Record actual process status and require every native active-render marker."""
    if image.exists():
        image.unlink()
    command = [HUSK_EXE, "-R", "HdCyclesPlugin", "-s", "/Render/Settings",
               "-r", "64", "48", "-o", str(image)]
    if device != "CPU":
        command.append("--gpu")
    command.append(str(scene))
    started = time.perf_counter()
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True,
                                timeout=120, check=False)
        diagnostics = result.stdout + "\n" + result.stderr
        returncode, timed_out = result.returncode, False
    except subprocess.TimeoutExpired as error:
        def decoded(value: str | bytes | None) -> str:
            return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value or ""
        diagnostics = decoded(error.stdout) + "\n" + decoded(error.stderr)
        returncode, timed_out = None, True
    log.write_text(diagnostics, encoding="utf-8")
    active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", diagnostics)
    verified = bool(active) and all(pair == (device, "SVM") for pair in active)
    run = dict(returncode=returncode, timed_out=timed_out, backend_verified=verified,
               active_backend=active[-1][0] if active else None, active_render=active,
               image_sha256=hashlib.sha256(image.read_bytes()).hexdigest() if image.is_file() else None)
    ok = returncode == 0 and not timed_out and image.is_file() and verified
    error = "" if ok else f"Renderer failed or backend was not attested: rc={returncode}, active={active}, timeout={timed_out}"
    return ok, round((time.perf_counter() - started) * 1000, 1), error, run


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
    binary_hashes = renderer_binary_hashes(args.package_dir)
    env = make_env(args.package_dir.resolve(), out / "prefs", device=args.device)
    images, stats, errors, checks, authoring, metrics = {}, {}, {}, {}, {}, {}
    runs = {}
    groups = args.group or ["diffuse_nee", "diffuse_path", "glossy_nee", "glossy_path"]
    jobs = []
    for group in groups:
        lobe, strategy = group.split("_")
        for suffix, weight, other in (("base", 1, 1), ("quarter", .25, 1),
                                      ("twice", 2, 1), ("zero", 0, 1), ("orthogonal", 1, .25)):
            jobs.append((group + "_" + suffix, lobe, strategy == "nee", weight, other, False))
        if strategy == "nee":
            for suffix, weight in (("base", 1), ("quarter", .25)):
                jobs.append((group + "_bound_" + suffix, lobe, True, weight, 1, True))
    for case, lobe, mis, weight, other, bound in jobs:
        scene, image, log = (out / (case + suffix) for suffix in (".usda", ".exr", ".log"))
        authoring[case] = make_scene(scene, lobe, mis, weight, other, bound, args.device)
        if args.generate_only:
            continue
        ok, elapsed, error, runs[case] = render_attested(scene, image, log, env, args.device)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        if not ok or any(text in diagnostics for text in (
                "HDCYCLES_MATERIAL_REJECTED", "HDCYCLES_SHADER_FALLBACK", "could not be translated")):
            errors[case] = error or "Renderer rejected emitter graph"
        else:
            images[case], stats[case] = image, oiio_stats(image)
        print(f"{case}: {'rendered' if case in images else 'FAILED'} ({elapsed}ms)", flush=True)
    if not args.generate_only and not errors:
        checks["every_native_backend_attested"] = len(runs) == len(jobs) and all(
            value["backend_verified"] for value in runs.values())
        checks["authoring_survives_reopen"] = all(all(value.values()) for value in authoring.values())
        checks["every_component_finite"] = all(value["raw_rc"] == 0 and value["mean"] and
                                                value["finite"] == 64 * 48 * len(value["mean"])
                                                for value in stats.values())
        for group in groups:
            base = sum(stats[group + "_base"]["mean"][:3])
            checks[group + ":observable"] = base > .0001
            for suffix, target in (("quarter", .25), ("twice", 2), ("orthogonal", 1)):
                case = group + "_" + suffix
                ratio = sum(stats[case]["mean"][:3]) / max(base, 1e-12)
                metrics[case] = dict(mean_ratio=ratio, target=target,
                                     image_difference=oiio_diff_metrics(images[group + "_base"], images[case]))
                checks[case + ":energy_ratio"] = abs(ratio - target) < .03 * max(1, target)
            checks[group + ":zero_blocks_selected_lobe"] = max(stats[group + "_zero"]["max"][:3]) < 1e-6
            if group.endswith("_nee"):
                bound_base = sum(stats[group + "_bound_base"]["mean"][:3])
                ratio = sum(stats[group + "_bound_quarter"]["mean"][:3]) / max(bound_base, 1e-12)
                metrics[group + "_bound"] = dict(mean_ratio=ratio, target=.25)
                checks[group + ":bound_material_observable"] = bound_base > .0001
                checks[group + ":bound_material_scales"] = abs(ratio - .25) < .03
    receipt = dict(source_sha=args.source_sha, binary_sha256=binary_hashes, device=args.device, groups=groups,
                   fixture_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   authoring=authoring, checks=checks, metrics=metrics, stats=stats, errors=errors, runs=runs,
                   generated_only=args.generate_only,
                   limits="One-bounce pure diffuse/glossy receivers; mixed-closure LPE and same-session edits need separate qualification",
                   passed=not args.generate_only and not errors and bool(checks) and all(checks.values()))
    (out / "geometry_emitter_weights_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
