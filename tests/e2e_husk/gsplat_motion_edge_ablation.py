#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render witnesses for asymmetric shutter SH and ACEScg color fallback."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from gate2_causal_ablations import HUSK_EXE, make_env, write_scene
from gsplat_gate_support import oiio_diff_metrics, render
from runtime_command import run_logged_command
from gsplat_motion_ablation import scene


def sh_scene(variant: str) -> str:
    text = scene("radiance", False).replace("double shutter:open = -0.5", "double shutter:open = 0.2").replace("double shutter:close = 0.5", "double shutter:close = 0.8")
    text = text.replace("sphericalHarmonicsDegree = 0", "sphericalHarmonicsDegree = 1")
    old = "[(-1, -1, 1.4), (0, 0, 0), (1, 0, 0), (0, 0, 0)]"
    new = "[(-1, -1, 1.4), (0, 0, 0), (-1, 0, 0), (0, 0, 0)]"
    value = {"sampled": f".timeSamples = {{ 1: {old}, 1.2: {new}, 2: {new} }}", "midpoint": " = " + new, "frame": " = " + old}[variant]
    return text.replace(" = [(-1, -1, 1.4)]", value)


def srgb(v: float) -> float:
    v = max(0.0, v)
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def aces_scene(variant: str) -> str:
    # ACEScg/AP1 scene-linear to linear Rec.709, with D60-to-D65 adaptation.
    color = (0.3, 0.2, 0.1)
    matrix = ((1.70505, -0.62179, -0.08326), (-0.13026, 1.14080, -0.01055), (-0.02400, -0.12897, 1.15297))
    linear = color if variant == "naive" else tuple(sum(a*b for a, b in zip(row, color)) for row in matrix)
    coeff = tuple((srgb(v) - 0.5) / 0.28209479177387814 for v in linear)
    text = scene("displayColor", True).replace("[(0.9, 0.05, 0.05)]", "[(0.3, 0.2, 0.1)]")
    if variant != "fallback":
        text = text.replace('color3f[] primvars:displayColor = [(0.3, 0.2, 0.1)] (interpolation = "constant")',
                            f"vector3f[] primvars:radiance:sphericalHarmonicsCoefficients = [{coeff}]")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--aces-config", type=Path, required=True, help="OCIO config whose scene_linear role is ACEScg")
    parser.add_argument('--device', choices=('CPU', 'CUDA', 'OPTIX'), default='CPU')
    args = parser.parse_args()
    if not args.aces_config.is_file():
        parser.error("ACES OCIO config does not exist")
    out = args.out_dir.resolve(); out.mkdir(parents=True, exist_ok=True)
    from native_gate_artifacts import renderer_binary_hashes
    from houdini_runtime import executable_name
    identity = renderer_binary_hashes(args.package_dir)
    results = {}
    with tempfile.TemporaryDirectory(prefix="hc_gsplat_edges_") as tmp:
        env = make_env(args.package_dir, Path(tmp), device=args.device)
        env["OCIO"] = str(args.aces_config.resolve())
        # Blender's color manager derives the scene transform through the ACES
        # interchange role. Refuse a mislabeled or unrelated OCIO config.
        ocio_probe = ("import json, PyOpenColorIO as o; c=o.GetCurrentConfig(); "
                      "s=c.getColorSpace('scene_linear'); "
                      "print(json.dumps({'scene_linear': s.getName() if s else '', "
                      "'aces_interchange': c.hasRole('aces_interchange')}))")
        proc = run_logged_command([str(Path(HUSK_EXE).parent / executable_name("hython")), "-c", ocio_probe],
                                  out / 'ocio_probe.log', env=env, timeout=60).receipt()
        if proc['returncode'] != 0 or proc['timed_out'] or proc['cleanup']['errors']:
            raise RuntimeError("OCIO role probe failed")
        config_roles = json.loads((out / 'ocio_probe.log').read_text(encoding='utf-8').strip().splitlines()[-1])
        role_name = config_roles["scene_linear"].lower().replace(" ", "").replace("-", "")
        if "acescg" not in role_name or not config_roles["aces_interchange"]:
            raise ValueError("OCIO config must use ACEScg as scene_linear and define aces_interchange")
        for group, variants in (("sh", ("sampled", "midpoint", "frame")), ("aces", ("fallback", "reference", "naive"))):
            case_env = env.copy()
            if group == "aces":
                case_env["OCIO"] = str(args.aces_config.resolve())
            for variant in variants:
                label = f"{group}_{variant}"
                text = sh_scene(variant) if group == "sh" else aces_scene(variant)
                usd = write_scene(out / f"{label}.usda", text.replace('cycles:device_type = "CPU"', f'cycles:device_type = "{args.device}"'))
                ok, _, error = render(usd, out / f"{label}.exr", case_env, res=(96, 96), use_gpu=args.device != 'CPU',
                                      extra_args=["-f", "1", "-s", "/Render/Settings"], log_path=out / f"{label}.log")
                results[label] = {"rendered": ok, "error": error,
                                  "command": json.loads((out / f'{label}.log.command.json').read_text())}
            if all(results[f"{group}_{v}"]["rendered"] for v in variants):
                results[group + "_match"] = oiio_diff_metrics(out / f"{group}_{variants[0]}.exr", out / f"{group}_{variants[1]}.exr")
                results[group + "_control"] = oiio_diff_metrics(out / f"{group}_{variants[0]}.exr", out / f"{group}_{variants[2]}.exr")
    def passed(group: str) -> bool:
        same = results.get(group + "_match", {}); diff = results.get(group + "_control", {})
        return bool(same.get("rms_reported") and same.get("rms_error", 1) < 0.002 and diff.get("rms_reported") and diff.get("rms_error", 0) > 0.002)
    receipt = {"pass": bool(identity and passed("sh") and passed("aces")), "device_requested": args.device, "plugin_sha256": identity,
               "ocio_config": str(args.aces_config.resolve()), "ocio_roles": config_roles, "ocio_sha256": hashlib.sha256(args.aces_config.read_bytes()).hexdigest(), "results": results}
    (out / "gsplat_motion_edges_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
