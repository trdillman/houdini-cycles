#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Causal native images for per-lobe light weights, shadow tint and shadow range."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render
from instanced_lights_runtime import make_scene


def main():
    from pxr import Sdf, Usd, UsdShade
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cases = {}
    for kind in ("diffuse", "specular"):
        for factor in (0, .25, 1, 2):
            cases[f"{kind}_{factor}"] = (kind, {kind: factor})
    cases.update({
        "shadow_black": ("diffuse", {"shadow:color": (0,0,0)}),
        "shadow_white": ("diffuse", {"shadow:color": (1,1,1)}),
        "shadow_red": ("diffuse", {"shadow:color": (1,0,0)}),
        "shadow_disabled": ("diffuse", {"shadow:enable": False}),
        "shadow_distance_zero": ("diffuse", {"shadow:distance": 0}),
        "shadow_distance_long": ("diffuse", {"shadow:distance": 1000}),
    })
    errors, metrics, checks, images, stats = {}, {}, {}, {}, {}
    env = make_env(args.package_dir, out / "prefs")
    env["CYCLES_DEVICE"] = "CPU"
    for name, (kind, attributes) in cases.items():
        scene, image, log = (out / f"{name}{suffix}" for suffix in (".usda", ".exr", ".log"))
        make_scene(scene, "sphere", False, count=1)
        stage = Usd.Stage.Open(str(scene))
        if kind == "specular":
            shader = UsdShade.Shader.Get(stage, "/Looks/Target/Diffuse")
            shader.GetPrim().RemoveProperty("inputs:color")
            shader.CreateIdAttr("cycles_principled_bsdf")
            shader.CreateInput("base_color", Sdf.ValueTypeNames.Color3f).Set((.6,.6,.6))
            shader.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(1)
            shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.3)
        light = stage.GetPrimAtPath("/World/Light0")
        if any(key.startswith("shadow:") for key in attributes):
            light.AddAppliedSchema("ShadowAPI")
        for key, value in attributes.items():
            kind_type = Sdf.ValueTypeNames.Bool if isinstance(value, bool) else (
                Sdf.ValueTypeNames.Color3f if isinstance(value, tuple) else Sdf.ValueTypeNames.Float)
            light.CreateAttribute("inputs:"+key, kind_type).Set(value)
        stage.GetRootLayer().Save()
        if args.generate_only: continue
        ok, elapsed, error = render(scene, image, env, res=(96,72), use_gpu=False, log_path=log)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        if not ok or "HDCYCLES_MATERIAL_REJECTED" in diagnostics:
            errors[name] = error or "Native material rejected"
        else: images[name], stats[name] = image, oiio_stats(image)
        print(f"{name}: {'rendered' if name in images else 'FAILED'} ({elapsed} ms)", flush=True)
    if not args.generate_only and not errors:
        for kind in ("diffuse", "specular"):
            baseline = sum(stats[f"{kind}_1"]["mean"][:3])
            checks[kind+":baseline_nonblack"] = baseline > .005
            for factor in (.25, 2):
                ratio = sum(stats[f"{kind}_{factor}"]["mean"][:3]) / max(baseline, 1e-12)
                metrics[f"{kind}:{factor}:ratio"] = ratio
                checks[f"{kind}:{factor}:linear_scale"] = abs(ratio-factor) < .05*factor
            checks[kind+":zero_off"] = max(stats[f"{kind}_0"]["max"][:3]) < .00001
        for key,a,b,same in (
            ("white_shadows_restore_blocked_energy", "shadow_black", "shadow_white", False),
            ("shadow_enable_false_equals_white", "shadow_white", "shadow_disabled", True),
            ("tinted_shadow_changes_image", "shadow_black", "shadow_red", False),
            ("zero_shadow_distance_changes_image", "shadow_black", "shadow_distance_zero", False),
            ("long_shadow_distance_preserves_image", "shadow_black", "shadow_distance_long", True),
        ):
            metrics[key] = oiio_diff_metrics(images[a], images[b])
            rms = metrics[key]["rms_error"]
            checks[key] = metrics[key]["rms_reported"] and (rms < .00001 if same else rms > .001)
        red = stats["shadow_red"]["mean"]
        black = stats["shadow_black"]["mean"]
        checks["shadow_tint_is_red_only"] = red[0] > black[0]+.0001 and abs(red[1]-black[1]) < .00001 and abs(red[2]-black[2]) < .00001
        checks["finite_images"] = all(s["finite"] for s in stats.values())
    from native_gate_artifacts import renderer_binary_hashes
    binaries = renderer_binary_hashes(args.package_dir)
    receipt = dict(source_sha=args.source_sha, binary_sha256=binaries, device="CPU", checks=checks,
                   metrics=metrics, errors=errors, stats=stats, generated_only=args.generate_only,
                   passed=not args.generate_only and not errors and bool(checks) and all(checks.values()))
    (out / "lighting_semantics_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__": raise SystemExit(main())
