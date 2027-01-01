#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Require real husk failure for rejected native graphs, with a valid control."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from gate2_causal_ablations import HUSK_EXE, make_env, oiio_stats
from instanced_lights_runtime import make_scene


def make_material_scene(path: Path, case: str) -> None:
    from pxr import Sdf, Usd, UsdShade
    if case.startswith("filter_"):
        from light_filters_runtime import make_filter_scene
        make_filter_scene(path, "connected_one", path.parent)
        stage = Usd.Stage.Open(str(path))
        node = UsdShade.Shader(stage.GetPrimAtPath("/lightFilters/Multiplier"))
        if case == "filter_missing_node":
            UsdShade.Shader(stage.GetPrimAtPath("/lightFilters/Filter")).GetInput("intensity").GetAttr().SetConnections(
                [Sdf.Path("/lightFilters/Missing.outputs:out")])
        elif case == "filter_missing_output":
            UsdShade.Shader(stage.GetPrimAtPath("/lightFilters/Filter")).GetInput("intensity").GetAttr().SetConnections(
                [Sdf.Path("/lightFilters/Multiplier.outputs:NoSuchOutput")])
        else:
            node.GetIdAttr().Set("ND_add_float")
            node.GetPrim().RemoveProperty("inputs:value")
            node.CreateInput("in1", Sdf.ValueTypeNames.Float).ConnectToSource(node.GetOutput("out"))
            node.CreateInput("in2", Sdf.ValueTypeNames.Float).Set(1)
        stage.GetRootLayer().Save()
        return
    make_scene(path, "sphere", False, count=1)
    stage = Usd.Stage.Open(str(path))
    material = UsdShade.Material.Define(stage, "/Looks/NativeValidation")
    shader = UsdShade.Shader.Define(stage, "/Looks/NativeValidation/Surface")
    shader.CreateIdAttr("cycles_node_does_not_exist" if case == "unknown_node" else "cycles_principled_bsdf")
    color = shader.CreateInput("base_color", Sdf.ValueTypeNames.Color3f)
    color.Set((.8, .15, .05))
    if case == "invalid_color_space":
        color.GetAttr().SetMetadata("colorSpace", "hdcycles_nonexistent_color_space")
    if case == "wrong_type":
        shader.CreateInput("roughness", Sdf.ValueTypeNames.String).Set("not a number")
    else:
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.4)
    if case == "unknown_input":
        shader.CreateInput("hdcycles_nonexistent_socket", Sdf.ValueTypeNames.Float).Set(.5)
    output = "NoSuchOutput" if case == "unknown_output" else "BSDF"
    material.CreateSurfaceOutput("cycles").ConnectToSource(shader.CreateOutput(output, Sdf.ValueTypeNames.Token))
    UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath("/World/Target")).Bind(material)
    stage.GetRootLayer().Save()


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
    cases = ("valid", "wrong_type", "unknown_input", "unknown_output", "unknown_node", "invalid_color_space",
             "filter_missing_node", "filter_missing_output", "filter_cycle")
    results, checks = {}, {}
    for case in cases:
        scene, image, log = (out / (case + suffix) for suffix in (".usda", ".exr", ".log"))
        make_material_scene(scene, case)
        if args.generate_only:
            continue
        if image.exists():
            image.unlink()
        command = [HUSK_EXE, "-R", "HdCyclesPlugin", "-j", "2", "-r", "64", "48",
                   "-s", "/Render/Settings", "-o", str(image), str(scene)]
        try:
            process = subprocess.run(command, env=env, capture_output=True, text=True,
                                     timeout=120, check=False)
            diagnostics = process.stdout + "\n" + process.stderr
            code = process.returncode
        except subprocess.TimeoutExpired:
            diagnostics, code = "husk exceeded the 120 second limit", None
        log.write_text(diagnostics, encoding="utf-8")
        rejected = "HDCYCLES_MATERIAL_REJECTED" in diagnostics
        result = dict(returncode=code, rejection_visible=rejected, image_exists=image.is_file())
        if case == "valid":
            data = oiio_stats(image) if code == 0 and image.is_file() else {}
            result["stats"] = data
            checks[case] = (code == 0 and not rejected and data.get("raw_rc") == 0 and
                            bool(data.get("mean")) and data.get("finite") == 64 * 48 * len(data["mean"]) and
                            max(data.get("mean", [0])[:3]) > .005)
        else:
            # A timeout, signal, access violation or process crash is not a
            # successful diagnostic. Require ordinary failure plus the actual
            # shader rejection reported by the renderer.
            checks[case] = code is not None and 0 < code < 128 and rejected
        results[case] = result
        print(f"{case}: rc={code} rejected={rejected} check={checks[case]}", flush=True)
    binaries = {str(path.relative_to(args.package_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in args.package_dir.rglob("hdCycles.dll")}
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, device="CPU", checks=checks,
                   results=results, generated_only=args.generate_only,
                   fixture_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   limits="Initial public husk graph translation; same-session valid-to-invalid edits unqualified",
                   passed=not args.generate_only and bool(checks) and all(checks.values()))
    (out / "native_material_errors_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
