#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify actual library-backed MaterialX/Karma graphs and parameter causality."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from gate2_causal_ablations import make_env
from gate_temporal_denoise import mean_square, rgb_pixels

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "package"))
from package_provenance import verify_staged_package  # noqa: E402


def scene(context: str, frequency: float) -> str:
    return '''#usda 1.0
(
    defaultPrim = "World"
    renderSettingsPrimPath = "/Render/Settings"
)
def Xform "World" {
    def Camera "Camera" {
        float focalLength = 24
        float horizontalAperture = 24
        float verticalAperture = 13.5
        double3 xformOp:translate = (0, 0, 3)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }
    def Material "Pattern" {
        token outputs:CONTEXT:surface.connect = </World/Pattern/Surface.outputs:out>
        def Shader "Position" {
            uniform token info:id = "ND_position_vector3"
            string inputs:space = "world"
            vector3f outputs:out
        }
        def Shader "Scale" {
            uniform token info:id = "ND_multiply_vector3"
            vector3f inputs:in1.connect = </World/Pattern/Position.outputs:out>
            vector3f inputs:in2 = (FREQUENCY, FREQUENCY, FREQUENCY)
            vector3f outputs:out
        }
        def Shader "Noise" {
            uniform token info:id = "ND_noise3d_float"
            vector3f inputs:position.connect = </World/Pattern/Scale.outputs:out>
            float inputs:amplitude = 0.5
            float inputs:pivot = 0.5
            float outputs:out
        }
        def Shader "Mix" {
            uniform token info:id = "ND_mix_color3"
            color3f inputs:bg = (0.02, 0.05, 0.8)
            color3f inputs:fg = (0.95, 0.6, 0.02)
            float inputs:mix.connect = </World/Pattern/Noise.outputs:out>
            color3f outputs:out
        }
        def Shader "Surface" {
            uniform token info:id = "ND_standard_surface_surfaceshader"
            float inputs:base = 0
            float inputs:specular = 0
            float inputs:emission = 1
            color3f inputs:emission_color.connect = </World/Pattern/Mix.outputs:out>
            token outputs:out
        }
    }
    def Mesh "Quad" (prepend apiSchemas = ["MaterialBindingAPI"]) {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-1.8,-1,0),(1.8,-1,0),(1.8,1,0),(-1.8,1,0)]
        uniform token subdivisionScheme = "none"
        rel material:binding = </World/Pattern>
    }
    def DomeLight "Environment" {
        float inputs:intensity = 0
    }
}
def Scope "Render" {
    def RenderSettings "Settings" {
        rel camera = </World/Camera>
        custom int cycles:samples = 4
        custom string cycles:device_type = "CPU"
        custom bool cycles:use_denoising = false
    }
}
'''.replace("CONTEXT", context).replace("FREQUENCY", str(frequency))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--oiiotool", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=180)
    args = parser.parse_args()
    if not 1 <= args.timeout_seconds <= 300:
        parser.error("timeout must be between 1 and 300 seconds")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"gate": "materialx_full_graph", "status": "fail", "runs": []}
    try:
        if any(out.iterdir()):
            raise RuntimeError("Use a fresh output directory")
        manifest, _, encoded = verify_staged_package(ROOT, args.package_dir)
        receipt.update(build=manifest["build"], package_manifest_sha256=hashlib.sha256(encoded).hexdigest())
        env = make_env(args.package_dir, out)
        env.update(CYCLES_DEVICE="CPU", CYCLES_USE_OSL="0", HDCYCLES_MATERIAL_DIAGNOSTICS="1")
        images = {}
        for name, context, frequency in (("mtlx", "mtlx", 2), ("kma", "kma", 2), ("ablation", "mtlx", 9)):
            usd, image = out / (name + ".usda"), out / (name + ".exr")
            usd.write_text(scene(context, frequency), encoding="utf-8")
            result = subprocess.run([str(args.husk), "-R", "HdCyclesPlugin", "-r", "160", "90",
                                     "-s", "/Render/Settings", "-o", str(image), str(usd)],
                                    env=env, capture_output=True, text=True, timeout=args.timeout_seconds)
            log = result.stdout + "\n" + result.stderr
            (out / (name + ".log")).write_text(log, encoding="utf-8")
            receipt["runs"].append({"name": name, "returncode": result.returncode,
                                    "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest() if image.is_file() else None})
            if result.returncode or not image.is_file() or "HDCYCLES_ACTIVE_RENDER backend=CPU shading=SVM" not in log:
                raise RuntimeError(name + ": actual CPU/SVM render failed")
            if "translator=MaterialX" not in log or "HDCYCLES_MATERIAL_REJECTED" in log:
                raise RuntimeError(name + ": full MaterialX graph was not used")
            images[name] = rgb_pixels(args.oiiotool, image)
            if max(images[name]) < 0.05:
                raise RuntimeError(name + ": material produced no observable image")
        if len({len(image) for image in images.values()}) != 1:
            raise RuntimeError("Rendered image dimensions differ")
        equivalent = mean_square([a - b for a, b in zip(images["mtlx"], images["kma"])]) ** 0.5
        causal = mean_square([a - b for a, b in zip(images["mtlx"], images["ablation"])]) ** 0.5
        receipt.update(context_rms=equivalent, frequency_ablation_rms=causal)
        if equivalent > 1e-6 or causal < 0.005:
            raise RuntimeError("Material contexts or real procedural parameter causality failed")
        receipt["status"] = "pass"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        receipt["error"] = str(error)
    (out / "gate_materialx_full_graph.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
