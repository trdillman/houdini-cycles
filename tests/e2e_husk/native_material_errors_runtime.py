#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Require real husk failure for rejected native graphs, with a valid control."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from gate2_causal_ablations import HUSK_EXE, make_env, oiio_stats
from instanced_lights_runtime import make_scene
from runtime_command import run_logged_command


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
    package_manifest_sha256 = None
    if not args.generate_only:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/package"))
        from package_provenance import verify_staged_package
        manifest, _, raw = verify_staged_package(Path(__file__).resolve().parents[2], args.package_dir.resolve())
        if manifest["build"]["source"]["git_head"] != args.source_sha:
            raise ValueError("--source-sha differs from the actual candidate source")
        package_manifest_sha256 = hashlib.sha256(raw).hexdigest()
    env = make_env(args.package_dir.resolve(), out / "prefs", device="CPU")
    env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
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
        process = run_logged_command(command, log, env=env, timeout=120)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        code = process.returncode
        completed = not process.timed_out and not process.cleanup.get("errors")
        rejected = "HDCYCLES_MATERIAL_REJECTED" in diagnostics
        devices = re.findall(r"HDCYCLES_GPU_DIAGNOSTICS active_session_device type=(\w+)\b", diagnostics)
        backend_verified = bool(devices) and set(devices) == {"CPU"}
        result = dict(returncode=code, rejection_visible=rejected, image_exists=image.is_file(),
                      actual_device_types=devices, backend_verified=backend_verified,
                      process=process.receipt(), log_sha256=hashlib.sha256(log.read_bytes()).hexdigest())
        if case == "valid":
            data = oiio_stats(image) if code == 0 and image.is_file() else {}
            result["stats"] = data
            result["image_sha256"] = hashlib.sha256(image.read_bytes()).hexdigest() if image.is_file() else None
            checks[case] = (completed and backend_verified and code == 0 and not rejected and data.get("raw_rc") == 0 and
                            bool(data.get("mean")) and data.get("finite") == 64 * 48 * len(data["mean"]) and
                            max(data.get("mean", [0])[:3]) > .005)
        else:
            # A timeout, signal, access violation or process crash is not a
            # successful diagnostic. Require ordinary failure plus the actual
            # shader rejection reported by the renderer.
            checks[case] = completed and backend_verified and code is not None and 0 < code < 128 and rejected
        results[case] = result
        print(f"{case}: rc={code} rejected={rejected} check={checks[case]}", flush=True)
    from native_gate_artifacts import renderer_binary_hashes
    binaries = renderer_binary_hashes(args.package_dir)
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, device="CPU", checks=checks,
                   package_manifest_sha256=package_manifest_sha256,
                   results=results, generated_only=args.generate_only,
                   fixture_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   limits="Initial public husk graph translation; same-session valid-to-invalid edits unqualified",
                   passed=not args.generate_only and bool(checks) and all(checks.values()))
    (out / "native_material_errors_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
