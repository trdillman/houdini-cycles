#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Qualify an actual connected Karma AO graph and native trace-set membership."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render
from instanced_lights_runtime import make_scene


def make_trace_scene(path: Path, case: str) -> dict[str, bool]:
    from pxr import Sdf, Usd, UsdGeom, UsdShade
    make_scene(path, "sphere", False, count=1)
    stage = Usd.Stage.Open(str(path))
    stage.RemovePrim("/World/Light0")
    material = UsdShade.Material.Define(stage, "/Looks/Trace")
    surface = UsdShade.Shader.Define(stage, "/Looks/Trace/Surface")
    surface.CreateIdAttr("ND_standard_surface_surfaceshader")
    surface.CreateInput("base", Sdf.ValueTypeNames.Float).Set(0)
    surface.CreateInput("specular", Sdf.ValueTypeNames.Float).Set(0)
    surface.CreateInput("emission", Sdf.ValueTypeNames.Float).Set(1)
    ao = UsdShade.Shader.Define(stage, "/Looks/Trace/AmbientOcclusion")
    ao.CreateIdAttr("kma_ao")
    ao.CreateInput("samples", Sdf.ValueTypeNames.Int).Set(16)
    ao.CreateInput("maxdistance", Sdf.ValueTypeNames.Float).Set(3)
    ao.CreateInput("traceset", Sdf.ValueTypeNames.String).Set("*" if case == "all" else "floor")
    surface.CreateInput("emission_color", Sdf.ValueTypeNames.Color3f).ConnectToSource(
        ao.CreateOutput("visibility", Sdf.ValueTypeNames.Float))
    material.CreateSurfaceOutput("mtlx").ConnectToSource(
        surface.CreateOutput("out", Sdf.ValueTypeNames.Token))
    UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath("/World/Target")).Bind(material)
    membership = UsdGeom.PrimvarsAPI(stage.GetPrimAtPath("/World/Floor")).CreatePrimvar(
        "karma:object:custom_tracesets", Sdf.ValueTypeNames.String, UsdGeom.Tokens.constant)
    membership.Set("floor" if case in ("selected", "restored") else "other" if case == "renamed" else "")
    if case == "restored":
        membership.Set("other")
        stage.GetRootLayer().Save()
        membership.Set("floor")
    stage.GetRootLayer().Save()
    reopened = Usd.Stage.Open(str(path))
    return {
        "connected_karma_pattern": bool(reopened.GetPrimAtPath("/Looks/Trace/Surface").GetAttribute(
            "inputs:emission_color").GetConnections()),
        "membership_survives_reopen": reopened.GetPrimAtPath("/World/Floor").GetAttribute(
            "primvars:karma:object:custom_tracesets").Get() == membership.Get(),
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
    env = make_env(args.package_dir.resolve(), out / "prefs")
    env["CYCLES_DEVICE"] = "CPU"
    authoring, checks, metrics, stats, images, errors = {}, {}, {}, {}, {}, {}
    for case in ("all", "selected", "empty", "renamed", "restored"):
        scene, image, log = (out / (case + suffix) for suffix in (".usda", ".exr", ".log"))
        authoring[case] = make_trace_scene(scene, case)
        if args.generate_only:
            continue
        ok, elapsed, error = render(scene, image, env, res=(96, 72), use_gpu=False, log_path=log)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        if not ok or any(text in diagnostics for text in (
                "HDCYCLES_MATERIAL_REJECTED", "HDCYCLES_SHADER_FALLBACK", "could not be translated",
                "MaterialX libraries not found", "Unknown MaterialX", "No value ")):
            errors[case] = error or "Actual renderer rejected the connected MaterialX graph"
        else:
            images[case], stats[case] = image, oiio_stats(image)
        print(f"{case}: {'rendered' if case in images else 'FAILED'} ({elapsed} ms)", flush=True)
    if not args.generate_only and not errors:
        for a, b, same in (("all", "selected", True), ("selected", "restored", True),
                           ("empty", "renamed", True), ("selected", "empty", False)):
            metric = oiio_diff_metrics(images[a], images[b])
            metrics[a + ":" + b] = metric
            checks[a + ":" + b] = metric["rms_reported"] and (
                metric["rms_error"] < .0001 if same else metric["rms_error"] > .005)
        checks["finite_nonblack"] = all(data["raw_rc"] == 0 and data["mean"] and
                                        data["finite"] == 96 * 72 * len(data["mean"]) and
                                        max(data["mean"][:3]) > .005
                                         for data in stats.values())
    binaries = {str(path.relative_to(args.package_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in args.package_dir.rglob("hdCycles.dll")}
    authoring_passed = all(all(data.values()) for data in authoring.values())
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, device="CPU", authoring=authoring,
                   authoring_passed=authoring_passed, checks=checks, metrics=metrics, stats=stats,
                   errors=errors, generated_only=args.generate_only,
                   limits="Separate CPU husk processes; OptiX and same-session membership edits unqualified",
                   passed=not args.generate_only and authoring_passed and not errors and bool(checks)
                          and all(checks.values()))
    (out / "materialx_trace_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only and authoring_passed or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
