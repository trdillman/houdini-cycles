#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Prove actual OptiX OSL execution, parameter causality, and cached OSO reuse."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "package"))
from package_provenance import verify_staged_package  # noqa: E402
sys.path.insert(0, str(ROOT / "tests" / "harness"))
from runtime_command import run_logged_command


def scene(shader: Path, frequency: float) -> str:
    return f'''#usda 1.0
(
    defaultPrim = "World"
    renderSettingsPrimPath = "/Render/Settings"
)
def Xform "World" {{
    def Camera "Camera" {{
        float focalLength = 24
        float horizontalAperture = 24
        float verticalAperture = 13.5
        double3 xformOp:translate = (0, 0, 3)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Material "Material" {{
        token outputs:surface.connect = </World/Material/OSL.outputs:CL>
        def Shader "OSL" {{
            uniform token info:id = "CyclesOSLShader"
            string inputs:filepath = "{shader.as_posix()}"
            float inputs:Freq = {frequency}
            token outputs:CL
        }}
    }}
    def Mesh "Quad" (prepend apiSchemas = ["MaterialBindingAPI"]) {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-1.8,-1,0),(1.8,-1,0),(1.8,1,0),(-1.8,1,0)]
        rel material:binding = </World/Material>
    }}
    def DomeLight "BlackEnvironment" {{
        float inputs:intensity = 0
    }}
}}
def Scope "Render" {{
    def RenderVar "Color" {{
        token dataType = "color4f"
        string sourceName = "color"
        token sourceType = "raw"
        custom string driver:parameters:aov:husk:name = "C"
    }}
    def RenderProduct "Product" {{
        uniform token productType = "raster"
        uniform token productName = "gpu_osl.exr"
        uniform int2 resolution = (160, 90)
        rel camera = </World/Camera>
        rel orderedVars = [</Render/Color>]
    }}
    def RenderSettings "Settings" {{
        rel camera = </World/Camera>
        rel products = [</Render/Product>]
        custom int cycles:samples = 4
        custom token cycles:device_type = "OPTIX"
    }}
}}
'''


def cache_state(directory: Path) -> dict:
    """Record owned disk state without assuming a driver cache hit."""
    files = [path for path in directory.rglob("*") if path.is_file()]
    return {"path": str(directory), "files": len(files),
            "bytes": sum(path.stat().st_size for path in files)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--oiiotool", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=180, metavar="1..300")
    args = parser.parse_args()
    if not 1 <= args.timeout_seconds <= 300:
        parser.error("--timeout-seconds must be between 1 and 300")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"gate": "gpu_osl", "status": "fail", "runs": []}
    try:
        manifest, _, manifest_bytes = verify_staged_package(ROOT, args.package_dir)
        receipt["build"] = manifest["build"]
        receipt["package_manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
        cache = out / "cache"
        optix_cache = out / "optix_cache"
        cuda_cache = out / "cuda_cache"
        for directory in (cache, optix_cache, cuda_cache):
            if directory.exists():
                raise RuntimeError("Use a fresh output directory so the cold compile is observable")
            directory.mkdir()
        receipt["cache_directories"] = {
            "osl": str(cache), "optix": str(optix_cache), "cuda": str(cuda_cache)}
        shader = out / "stripe_emit.osl"
        shader.write_text(
            "shader stripe_emit(float Freq=6, output closure color CL=0) {\n"
            "  float s = sin(P[0]*Freq)>0 ? 1 : 0;\n"
            "  CL=emission()*mix(color(.05,.2,.9),color(.95,.75,.05),s);\n}\n",
            encoding="utf-8",
        )
        env = make_env(args.package_dir, out, device="OPTIX")
        env["CYCLES_HOUDINI_ROOT"] = str(args.package_dir.resolve() / "cycles")
        env.update(CYCLES_DEVICE="OPTIX", CYCLES_USE_OSL="1", CYCLES_OPTIX_OSL="1",
                   CYCLES_OSL_CACHE_DIR=str(cache), HDCYCLES_GPU_DIAGNOSTICS="1",
                   CYCLES_STARTUP_DIAGNOSTICS="1", OPTIX_CACHE_PATH=str(optix_cache),
                   OPTIX_CACHE_MAXSIZE=str(2 * 1024**3),
                   CUDA_CACHE_PATH=str(cuda_cache), CUDA_CACHE_DISABLE="0")
        # The existing metric helpers accept an explicitly selected native tool.
        import gate2_causal_ablations as metrics
        metrics.OIIO_EXE = str(args.oiiotool)
        for name, frequency in (("cold", 6), ("warm", 6), ("ablation", 12), ("precompiled", 6)):
            source = shader
            if name == "precompiled":
                shaders = list(cache.glob("stripe_emit_*.oso"))
                if len(shaders) != 1:
                    raise RuntimeError(f"Expected one content-addressed OSO, found {len(shaders)}")
                source = shaders[0]
            usd, exr = out / f"{name}.usda", out / f"{name}.exr"
            usd.write_text(scene(source, frequency), encoding="utf-8")
            command = [str(args.husk), "-R", "HdCyclesPlugin", "--gpu", "-r", "160", "90",
                       "-s", "/Render/Settings", "-o", str(exr), str(usd)]
            caches_before = {kind: cache_state(directory) for kind, directory in
                             (("osl", cache), ("optix", optix_cache), ("cuda", cuda_cache))}
            result = run_logged_command(command, out / f"{name}.log", env=env, timeout=args.timeout_seconds)
            log = Path(result.log_path).read_text(encoding="utf-8", errors="replace")
            actual = "HDCYCLES_ACTIVE_RENDER backend=OPTIX shading=OSL" in log
            fallback = any(marker in log for marker in (
                "event=gpu_osl_deferred", "event=gpu_osl_unsupported", "HDCYCLES_OSL_FALLBACK"))
            cache_status = next((line for line in log.splitlines() if
                                 "CYCLES_STARTUP_DIAG phase=optix.cache event=state " in line), "")
            cache_path = cache_status.partition(" path=")[2]
            cache_verified = ("enabled=1 " in cache_status and
                              "enabled_result=0 " in cache_status and
                              "location_result=0 " in cache_status and
                              bool(cache_path) and Path(cache_path).resolve() == optix_cache.resolve())
            record = {**result.receipt(), "name": name,
                      "actual_optix_osl": actual, "fallback": fallback,
                      "optix_cache_runtime": cache_status, "optix_cache_verified": cache_verified,
                      "driver_cache_messages": [line for line in log.splitlines() if
                                                "phase=optix.driver_log " in line and
                                                "cache" in line.lower()],
                      "caches_before": caches_before,
                      "caches_after": {kind: cache_state(directory) for kind, directory in
                                       (("osl", cache), ("optix", optix_cache), ("cuda", cuda_cache))},
                      "image_sha256": hashlib.sha256(exr.read_bytes()).hexdigest() if exr.is_file() else None}
            receipt["runs"].append(record)
            if result.timed_out or result.cleanup["errors"] or result.returncode != 0 or not exr.is_file() or not actual or fallback:
                raise RuntimeError(f"{name}: actual OptiX OSL rendering failed; inspect {name}.log")
            if not cache_verified:
                raise RuntimeError(f"{name}: OptiX did not confirm the isolated enabled disk cache")
            if name == "cold" and "HDCYCLES_OSL_CACHE status=miss" not in log:
                raise RuntimeError("Cold run did not compile the authored OSL shader")
            if name == "warm" and "HDCYCLES_OSL_CACHE status=hit" not in log:
                raise RuntimeError("Warm run did not use the compiled shader cache")
            stats = oiio_stats(exr)
            if not stats.get("max") or max(stats["max"][:3]) <= 0.05:
                raise RuntimeError(f"{name}: shader emitted no observable light")
        for name, threshold, expect_equal in (("warm", 0.000001, True),
                                               ("ablation", 0.05, False),
                                               ("precompiled", 0.000001, True)):
            difference = oiio_diff_metrics(out / "cold.exr", out / f"{name}.exr")
            receipt[f"cold_vs_{name}"] = difference
            rms = difference.get("rms_error", 0)
            if not difference.get("rms_reported") or (rms > threshold if expect_equal else rms <= threshold):
                raise RuntimeError(f"{name}: causal image comparison failed: {difference}")
        receipt["status"] = "pass"
    except (OSError, RuntimeError, ValueError) as error:
        receipt["error"] = str(error)
    (out / "gate_gpu_osl.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in receipt.items() if key != "build"}, indent=2))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
