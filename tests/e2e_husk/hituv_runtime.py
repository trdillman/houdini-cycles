#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Check skew-quad ray:hituv against native Karma's canonical quad coordinates."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from gate2_causal_ablations import HUSK_EXE, make_env, oiio_diff_metrics, oiio_stats, render


def make_scene(path: Path, case: str) -> None:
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
    mesh.CreatePointsAttr([(-1, -1, 0), (1, -1, 0), (.2, .7, 0), (-1, 1, 0)])
    mesh.CreateFaceVertexCountsAttr([4])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
    mesh.CreateSubdivisionSchemeAttr("none")
    mesh.CreateDoubleSidedAttr(True)
    if case == "legacy_fan02":
        mesh.CreateFaceVertexCountsAttr([3, 3])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 0, 2, 3])
        UsdGeom.PrimvarsAPI(mesh.GetPrim()).CreatePrimvar(
            "legacy_uv", Sdf.ValueTypeNames.Vector3fArray, UsdGeom.Tokens.faceVarying).Set(
                [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 0, 0), (1, 1, 0), (0, 1, 0)])
    if case == "left_handed":
        mesh.CreateOrientationAttr("leftHanded")
    material = UsdShade.Material.Define(stage, "/Looks/UV")
    surface = UsdShade.Shader.Define(stage, "/Looks/UV/Surface")
    surface.CreateIdAttr("ND_standard_surface_surfaceshader")
    surface.CreateInput("base", Sdf.ValueTypeNames.Float).Set(0)
    surface.CreateInput("specular", Sdf.ValueTypeNames.Float).Set(0)
    surface.CreateInput("emission", Sdf.ValueTypeNames.Float).Set(1)
    query = UsdShade.Shader.Define(stage, "/Looks/UV/Query")
    if case == "legacy_fan02":
        query.CreateIdAttr("ND_geompropvalue_vector3")
        query.CreateInput("geomprop", Sdf.ValueTypeNames.String).Set("legacy_uv")
    else:
        query.CreateIdAttr("kma_rayimport_vec3")
        query.CreateInput("name", Sdf.ValueTypeNames.String).Set("ray:hituv")
    surface.CreateInput("emission_color", Sdf.ValueTypeNames.Color3f).ConnectToSource(
        query.CreateOutput("out", Sdf.ValueTypeNames.Vector3f))
    material.CreateSurfaceOutput("mtlx").ConnectToSource(surface.CreateOutput("out", Sdf.ValueTypeNames.Token))
    material.CreateSurfaceOutput().ConnectToSource(surface.GetOutput("out"))
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    UsdLux.DomeLight.Define(stage, "/World/Black").CreateIntensityAttr(0)
    settings = stage.DefinePrim("/Render/Settings", "RenderSettings")
    settings.CreateRelationship("camera").SetTargets([camera.GetPath()])
    settings.CreateAttribute("cycles:samples", Sdf.ValueTypeNames.Int).Set(128)
    settings.CreateAttribute("cycles:use_denoising", Sdf.ValueTypeNames.Bool).Set(False)
    stage.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
    stage.GetRootLayer().Save()


def expected_uv(px: int, py: int) -> tuple[float, float]:
    # Native H21 Karma CPU probes establish diagonal 1-3 quad parameters.
    # Independently interpolate canonical UVs from geometric triangle areas;
    # do not depend on the renderer's tessellation or attribute implementation.
    x, y = (px + .5) * 3 / 96 - 1.5, 1.5 - (py + .5) * 3 / 96
    points = [(-1, -1), (1, -1), (.2, .7), (-1, 1)]
    uv = [(0, 0), (1, 0), (1, 1), (0, 1)]
    for indices in ((0, 1, 3), (2, 3, 1)):
        p0, p1, p2 = (points[i] for i in indices)
        a, b, c, d = p1[0] - p0[0], p2[0] - p0[0], p1[1] - p0[1], p2[1] - p0[1]
        denominator = a * d - b * c
        w1, w2 = (d * (x - p0[0]) - b * (y - p0[1])) / denominator, (
            -c * (x - p0[0]) + a * (y - p0[1])) / denominator
        weights = (1 - w1 - w2, w1, w2)
        if min(weights) >= -1e-6:
            return tuple(sum(w * uv[i][axis] for w, i in zip(weights, indices)) for axis in (0, 1))
    raise ValueError(f"Witness pixel {px},{py} misses the quad")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--renderer", choices=("cycles", "karma"), default="cycles")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    env = make_env(args.package_dir.resolve(), out / "prefs")
    env["CYCLES_DEVICE"] = "CPU"
    checks, metrics, stats, errors, images, witnesses = {}, {}, {}, {}, {}, {}
    for case in ("corrected", "legacy_fan02", "left_handed"):
        scene, image, log = (out / (case + suffix) for suffix in (".usda", ".exr", ".log"))
        make_scene(scene, case)
        if args.generate_only:
            continue
        if args.renderer == "karma":
            import time
            start = time.perf_counter()
            process = subprocess.run([HUSK_EXE, "-R", "BRAY_HdKarma", "-j", "2", "-r", "96", "96",
                                      "-s", "/Render/Settings", "-o", str(image), str(scene)],
                                     env=env, capture_output=True, text=True, timeout=120, check=False)
            log.write_text(process.stdout + "\n" + process.stderr, encoding="utf-8")
            elapsed = round((time.perf_counter() - start) * 1000, 1)
            ok, error = process.returncode == 0 and image.is_file(), "Native Karma render failed"
        else:
            ok, elapsed, error = render(scene, image, env, res=(96, 96), use_gpu=False, log_path=log)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        if not ok or any(text in diagnostics for text in (
                "HDCYCLES_MATERIAL_REJECTED", "HDCYCLES_SHADER_FALLBACK", "could not be translated",
                "MaterialX libraries not found", "No value ")):
            errors[case] = error or "Actual renderer rejected ray import graph"
        else:
            images[case], stats[case] = image, oiio_stats(image)
        print(f"{case}: {'rendered' if case in images else 'FAILED'} ({elapsed} ms)", flush=True)
    if not args.generate_only and not errors:
        for case, image in images.items():
            values = []
            for px in (27, 39, 51):
                for py in (33, 48, 63):
                    expected = expected_uv(px, py)
                    actual = oiio_stats(image, cut=f"1x1+{px}+{py}")["mean"][:2]
                    values.append(dict(pixel=[px, py], expected=expected, actual=actual,
                                       error=max(abs(a - b) for a, b in zip(actual, expected))))
            witnesses[case] = values
        for case in ("corrected", "left_handed"):
            checks[case + ":canonical_coordinate_oracle"] = max(v["error"] for v in witnesses[case]) < .015
        checks["legacy_fan02_has_wrong_coordinates"] = max(v["error"] for v in witnesses["legacy_fan02"]) > .025
        metrics["ablation"] = oiio_diff_metrics(images["corrected"], images["legacy_fan02"])
        checks["quad_convention_changes_actual_pixels"] = metrics["ablation"]["rms_reported"] and metrics["ablation"]["rms_error"] > .005
        checks["finite_nonblack"] = all(data["raw_rc"] == 0 and data["mean"] and
                                        data["finite"] == 96 * 96 * len(data["mean"]) and
                                        max(data["mean"][:3]) > .005 for data in stats.values())
    binaries = {str(path.relative_to(args.package_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in args.package_dir.rglob("hdCycles.dll")}
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, device="CPU", renderer=args.renderer,
                   fixture_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   husk_sha256=hashlib.sha256(Path(HUSK_EXE).read_bytes()).hexdigest(), checks=checks,
                   metrics=metrics, stats=stats, errors=errors, witnesses=witnesses,
                   generated_only=args.generate_only,
                   limits="Convex planar non-subdivision quads; ngon/subdivision Karma equivalence unqualified",
                   passed=not args.generate_only and not errors and bool(checks) and all(checks.values()))
    (out / ("hituv_" + args.renderer + "_receipt.json")).write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
