#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Karma CPU vs. Cycles OptiX MaterialX Parity Harness.

Renders the exact same deterministic USD stage with both `BRAY_HdKarma`
(Karma CPU) and `HdCyclesPlugin` (Cycles OptiX) across 4 core shaders:
  1. UsdPreviewSurface
  2. ND_standard_surface_surfaceshader
  3. ND_open_pbr_surface_surfaceshader
  4. ND_gltf_pbr_surfaceshader

Asserts both delegates exit 0, produce non-black output, and match within
per-shader RMS tolerance (< 0.15).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
import re
import subprocess
import tempfile
import time


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
from houdini_runtime import executable_name, gpu_backend, houdini_executable, houdini_major_minor, ocio_config

HUSK_EXE = houdini_executable("husk")
OIIO_EXE = houdini_executable("hoiiotool")


SHADER_CASES: list[tuple[str, str]] = [
    (
        "usd_preview_surface",
        """token outputs:surface.connect = </World/Looks/M/Shader.outputs:surface>
        def Shader "Shader" {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor = (0.7, 0.25, 0.15)
            float inputs:roughness = 0.35
            float inputs:metallic = 0.0
            token outputs:surface
        }""",
    ),
    (
        "standard_surface",
        """token outputs:mtlx:surface.connect = </World/Looks/M/Shader.outputs:out>
        token outputs:surface.connect = </World/Looks/M/Shader.outputs:out>
        def Shader "Shader" {
            uniform token info:id = "ND_standard_surface_surfaceshader"
            color3f inputs:base_color = (0.2, 0.55, 0.8)
            float inputs:base = 1.0
            float inputs:specular = 1.0
            float inputs:specular_roughness = 0.3
            float inputs:metalness = 0.0
            token outputs:out
        }""",
    ),
    (
        "open_pbr_surface",
        """token outputs:mtlx:surface.connect = </World/Looks/M/Shader.outputs:out>
        token outputs:surface.connect = </World/Looks/M/Shader.outputs:out>
        def Shader "Shader" {
            uniform token info:id = "ND_open_pbr_surface_surfaceshader"
            color3f inputs:base_color = (0.8, 0.65, 0.25)
            float inputs:base_weight = 1.0
            float inputs:base_metalness = 0.85
            float inputs:specular_roughness = 0.25
            token outputs:out
        }""",
    ),
    (
        "gltf_pbr",
        """token outputs:mtlx:surface.connect = </World/Looks/M/Shader.outputs:out>
        token outputs:surface.connect = </World/Looks/M/Shader.outputs:out>
        def Shader "Shader" {
            uniform token info:id = "ND_gltf_pbr_surfaceshader"
            color3f inputs:base_color = (0.25, 0.75, 0.35)
            float inputs:metallic = 0.2
            float inputs:roughness = 0.4
            token outputs:out
        }""",
    ),
]


def _build_stage(shader_block: str) -> str:
    return f"""#usda 1.0
(
    defaultPrim = "World"
    upAxis = "Y"
    metersPerUnit = 1.0
)

def Xform "World" {{
    def Sphere "Hero" (prepend apiSchemas = ["MaterialBindingAPI"]) {{
        double radius = 0.9
        rel material:binding = </World/Looks/M>
    }}

    def DomeLight "Env" {{
        float inputs:intensity = 0.8
        color3f inputs:color = (0.95, 0.97, 1.0)
        bool inputs:visibleInPrimaryRay = false
    }}

    def DistantLight "Key" {{
        float inputs:intensity = 3.0
        color3f inputs:color = (1.0, 0.98, 0.94)
        float inputs:angle = 2.0
        float3 xformOp:rotateXYZ = (-35, 35, 0)
        uniform token[] xformOpOrder = ["xformOp:rotateXYZ"]
    }}

    def Scope "Looks" {{
        def Material "M" {{
            {shader_block}
        }}
    }}
}}

def Scope "Render" {{
    def Camera "Cam" {{
        float focalLength = 35
        float horizontalAperture = 36
        float verticalAperture = 20.25
        double3 xformOp:translate = (0, 0, 3.2)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}

    def RenderSettings "rendersettings" {{
        rel camera = </Render/Cam>
        int2 resolution = (160, 90)
        int cycles:samples = 32
        bool cycles:use_denoising = false
        bool cycles:film_transparent = true
        int pathtracedsamples = 32
    }}
}}
"""


def _oiio_max_rgb(exr_path: Path) -> list[float]:
    proc = subprocess.run([OIIO_EXE, "--stats", str(exr_path)], capture_output=True, text=True, timeout=60, check=False)
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        s = line.strip()
        if s.startswith("Stats Max:"):
            vals = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])]
            return vals[:3]
    return []


def _oiio_diff_rms(img_a: Path, img_b: Path) -> float:
    proc = subprocess.run([OIIO_EXE, "-v", str(img_a), str(img_b), "--diff"], capture_output=True, text=True, timeout=60, check=False)
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m = re.search(r"RMS error\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", text)
    return float(m.group(1)) if m else 1.0


def run_karma_mtlx_parity(
    package_dir: Path,
    out_dir: Path,
    *,
    max_rms: float = 0.15,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = {}
    all_pass = True

    with tempfile.TemporaryDirectory(prefix="karma_mtlx_pref_") as td:
        tmp = Path(td)
        (tmp / f"houdini{houdini_major_minor()}").mkdir(parents=True, exist_ok=True)

        base_env = os.environ.copy()
        base_env["HOUDINI_USER_PREF_DIR"] = str(tmp / "houdini__HVER__")
        base_env["HOUDINI_PACKAGE_DIR"] = str(package_dir.resolve())
        base_env.pop("PXR_PLUGINPATH_NAME", None)

        cycles_env = dict(base_env)
        cycles_env["CYCLES_DEVICE"] = gpu_backend()

        for name, shader_block in SHADER_CASES:
            scene_path = out_dir / f"{name}.usda"
            scene_path.write_text(_build_stage(shader_block), encoding="utf-8")

            karma_exr = out_dir / f"{name}_karma.exr"
            cycles_exr = out_dir / f"{name}_cycles.exr"
            for p in (karma_exr, cycles_exr):
                if p.exists():
                    p.unlink()

            t0 = time.perf_counter()
            k_proc = subprocess.run(
                [HUSK_EXE, "-R", "BRAY_HdKarma", "-r", "160", "90", "-s", "/Render/rendersettings",
                 "-o", str(karma_exr), str(scene_path)],
                env=base_env, capture_output=True, text=True, timeout=180, check=False,
            )
            k_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            t1 = time.perf_counter()
            c_proc = subprocess.run(
                [HUSK_EXE, "-R", "HdCyclesPlugin", "--gpu", "-r", "160", "90", "-s", "/Render/rendersettings",
                 "-o", str(cycles_exr), str(scene_path)],
                env=cycles_env, capture_output=True, text=True, timeout=180, check=False,
            )
            c_ms = round((time.perf_counter() - t1) * 1000.0, 1)

            k_ok = k_proc.returncode == 0 and karma_exr.is_file()
            c_ok = c_proc.returncode == 0 and cycles_exr.is_file()
            k_max = _oiio_max_rgb(karma_exr) if k_ok else []
            c_max = _oiio_max_rgb(cycles_exr) if c_ok else []
            k_non_black = len(k_max) == 3 and max(k_max) > 0.1
            c_non_black = len(c_max) == 3 and max(c_max) > 0.1
            rms = _oiio_diff_rms(cycles_exr, karma_exr) if (k_ok and c_ok) else 1.0

            ok = k_ok and c_ok and k_non_black and c_non_black and rms < max_rms
            all_pass = all_pass and ok
            results[name] = {
                "status": "pass" if ok else "fail",
                "karma_rc": k_proc.returncode,
                "cycles_rc": c_proc.returncode,
                "karma_ms": k_ms,
                "cycles_ms": c_ms,
                "karma_max_rgb": k_max,
                "cycles_max_rgb": c_max,
                "rms_vs_karma": round(rms, 6),
                "max_rms": max_rms,
                "error": "" if ok else (k_proc.stderr or c_proc.stderr)[-300:],
            }

    return {
        "name": "karma_vs_cycles_mtlx_parity",
        "status": "pass" if all_pass else "fail",
        "max_rms": max_rms,
        "shaders": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parents[2] / "receipts" / "karma_mtlx_parity")
    parser.add_argument("--max-rms", type=float, default=0.15)
    args = parser.parse_args()
    res = run_karma_mtlx_parity(args.package_dir, args.out_dir, max_rms=args.max_rms)
    print(json.dumps(res, indent=2))
    return 0 if res["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
