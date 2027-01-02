#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify persistent OptiX temporal history against spatial and reference renders."""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time

from gate2_causal_ablations import make_env

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "package"))
from package_provenance import verify_staged_package  # noqa: E402


def scene(temporal: bool, samples: int, denoise: bool = True) -> str:
    # Motion is genuine USD transform animation. The reference sequence removes
    # its deterministic image change before measuring residual temporal noise.
    return '''#usda 1.0
(
    defaultPrim = "World"
    renderSettingsPrimPath = "/Render/Settings"
    startTimeCode = 1
    endTimeCode = 6
    timeCodesPerSecond = 24
)
def Xform "World" {
    def Camera "Camera" {
        float focalLength = 35
        float horizontalAperture = 36
        float verticalAperture = 27
        double shutter:open = -0.5
        double shutter:close = 0.5
        double3 xformOp:translate = (0, 0, 7)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }
    def Material "Diffuse" {
        token outputs:surface.connect = </World/Diffuse/Surface.outputs:surface>
        def Shader "Surface" {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor = (0.45, 0.15, 0.055)
            float inputs:roughness = 0.5
            token outputs:surface
        }
    }
    def Cube "MovingCube" (prepend apiSchemas = ["MaterialBindingAPI"]) {
        double size = 1.4
        double3 xformOp:translate.timeSamples = {
            0: (-0.4, 0, 0), 1: (-0.3, 0, 0), 2: (-0.2, 0, 0),
            3: (-0.1, 0, 0), 4: (0, 0, 0), 5: (0.1, 0, 0),
            6: (0.2, 0, 0), 7: (0.3, 0, 0)
        }
        uniform token[] xformOpOrder = ["xformOp:translate"]
        rel material:binding = </World/Diffuse>
    }
    def Mesh "Backdrop" (prepend apiSchemas = ["MaterialBindingAPI"]) {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-5,-4,-1.5),(5,-4,-1.5),(5,4,-1.5),(-5,4,-1.5)]
        rel material:binding = </World/Diffuse>
    }
    def RectLight "Key" {
        float inputs:intensity = 800
        float inputs:width = 1.2
        float inputs:height = 1.2
        double3 xformOp:translate = (-2, 2, 3)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }
    def DomeLight "Fill" {
        float inputs:intensity = 0.05
    }
}
def Scope "Render" {
    def RenderSettings "Settings" {
        rel camera = </World/Camera>
        custom int cycles:samples = SAMPLES
        custom bool cycles:use_adaptive_sampling = false
        custom bool cycles:integrator:motion_blur = false
        custom bool cycles:use_denoising = DENOISE
        custom token cycles:denoiser = "OPTIX"
        custom bool cycles:denoising_temporal = TEMPORAL
        custom int cycles:denoising_history_id.timeSamples = { 1: 0, 4: 1 }
        custom double cycles:scene_frame.timeSamples = { 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6 }
        custom int cycles:seed.timeSamples = { 1: 31, 2: 73, 3: 127, 4: 179, 5: 233, 6: 283 }
    }
}
'''.replace("SAMPLES", str(samples)).replace("DENOISE", str(denoise).lower()).replace(
        "TEMPORAL", str(temporal).lower())


def rgb_pixels(tool: Path, image: Path) -> list[float]:
    pfm = image.with_suffix(".pfm")
    subprocess.run([str(tool), str(image), "--ch", "R,G,B", "-o", str(pfm)],
                   check=True, capture_output=True, timeout=30)
    with pfm.open("rb") as stream:
        if stream.readline().strip() != b"PF":
            raise RuntimeError("Expected RGB float PFM")
        width, height = map(int, stream.readline().split())
        scale = float(stream.readline())
        values = array.array("f")
        values.frombytes(stream.read())
    if (scale < 0) != (sys.byteorder == "little"):
        values.byteswap()
    pfm.unlink()
    if len(values) != width * height * 3 or not all(math.isfinite(x) for x in values):
        raise RuntimeError("Invalid or non-finite rendered pixels")
    if max(values) <= 0.01:
        raise RuntimeError("Rendered image is black")
    return list(values)


def mean_square(values: list[float]) -> float:
    return sum(x * x for x in values) / len(values)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--oiiotool", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=300)
    args = parser.parse_args()
    if not 1 <= args.timeout_seconds <= 600:
        parser.error("--timeout-seconds must be in 1..600")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt: dict = {"gate": "temporal_denoise", "status": "fail", "runs": []}
    try:
        if list(out.iterdir()):
            raise RuntimeError("Use a fresh output directory")
        manifest, _, manifest_bytes = verify_staged_package(ROOT, args.package_dir)
        receipt["build"] = manifest["build"]
        receipt["package_manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
        env = make_env(args.package_dir, out)
        env.update(CYCLES_DEVICE="OPTIX", CYCLES_USE_OSL="0",
                   HDCYCLES_GPU_DIAGNOSTICS="1", HDCYCLES_TEMPORAL_DIAGNOSTICS="1")
        pixels: dict[str, list[list[float]]] = {}
        for name, temporal, samples, denoise, frames in (
                ("temporal", True, 4, True, [1, 2, 3, 4, 5, 6]),
                ("spatial", False, 4, True, [1, 2, 3, 4, 5, 6]),
                ("reference", False, 256, False, [1, 2, 3, 4, 5, 6]),
                ("gap", True, 4, True, [1, 3]),
                ("cut_independent", False, 4, True, [4])):
            usd = out / f"{name}.usda"
            usd.write_text(scene(temporal, samples, denoise), encoding="utf-8")
            pattern = out / f"{name}.$F4.exr"
            command = [str(args.husk), "-R", "HdCyclesPlugin", "-r", "128", "96",
                       "--restart-delegate", "0",
                       "-f", str(frames[0]),
                       "-i", str(frames[1] - frames[0] if len(frames) > 1 else 1),
                       "-n", str(len(frames)),
                       "-s", "/Render/Settings", "-o", str(pattern), str(usd)]
            started = time.perf_counter()
            result = subprocess.run(command, env=env, capture_output=True, text=True,
                                    timeout=args.timeout_seconds, check=False)
            log = result.stdout + "\n" + result.stderr
            (out / f"{name}.log").write_text(log, encoding="utf-8")
            events = [dict(frame=int(f), history_id=int(h), model=m, previous_layers=int(p))
                      for f, h, m, p in re.findall(
                          r"HDCYCLES_TEMPORAL_DENOISE frame=(-?\d+) history_id=(\d+) "
                          r"model=(\w+) previous_layers=(\d+)", log)]
            receipt["runs"].append({"name": name, "command": command,
                "returncode": result.returncode, "elapsed_seconds": time.perf_counter() - started,
                "events": events})
            if result.returncode or "HDCYCLES_ACTIVE_RENDER backend=OPTIX" not in log:
                raise RuntimeError(f"{name}: actual OptiX render failed; inspect log")
            images = [out / f"{name}.{frame:04d}.exr" for frame in frames]
            pixels[name] = [rgb_pixels(args.oiiotool, image) for image in images]
            receipt["runs"][-1]["image_sha256"] = [
                hashlib.sha256(image.read_bytes()).hexdigest() for image in images]
            if temporal:
                final = {event["frame"]: event for event in events}
                if set(final) != set(frames):
                    raise RuntimeError(f"{name}: missing actual per-frame denoiser invocation")
                reset_frames = [1, 4] if name == "temporal" else frames
                for frame in reset_frames:
                    if final[frame]["model"] != "SPATIAL" or final[frame]["previous_layers"]:
                        raise RuntimeError(f"{name}: frame {frame} retained stale history")
                if name == "temporal":
                    for frame in (3, 6):
                        if final[frame]["model"] != "TEMPORAL" or not final[frame]["previous_layers"]:
                            raise RuntimeError(f"Frame {frame} did not use actual previous OptiX layers")
        cut_rms = math.sqrt(mean_square([a-b for a, b in zip(
            pixels["temporal"][3], pixels["cut_independent"][0], strict=True)]))
        receipt["cut_reset_rms"] = cut_rms
        if cut_rms > 1e-6:
            raise RuntimeError("Camera-cut reset differs from the independent spatial frame")
        flicker = {}
        for name in ("temporal", "spatial"):
            errors = [[a-b for a, b in zip(image, ref, strict=True)]
                      for image, ref in zip(pixels[name], pixels["reference"], strict=True)]
            flicker[name] = sum(mean_square([a-b for a, b in zip(
                errors[last], errors[last-1], strict=True)]) for last in (2, 5)) / 2
        receipt["reference_corrected_flicker_mse"] = flicker
        if flicker["spatial"] <= 1e-10 or flicker["temporal"] >= flicker["spatial"] * 0.95:
            raise RuntimeError("Temporal history did not reduce residual frame variance by at least 5%")
        # Requesting temporal denoising on CPU must fail visibly before an image
        # can be mistaken for a spatial fallback.
        invalid_usd = out / "invalid_cpu.usda"
        invalid_usd.write_text(scene(True, 4), encoding="utf-8")
        invalid_image = out / "invalid_cpu.exr"
        invalid_env = dict(env, CYCLES_DEVICE="CPU")
        invalid_command = [str(args.husk), "-R", "HdCyclesPlugin", "-r", "32", "24",
                           "-s", "/Render/Settings", "-o", str(invalid_image), str(invalid_usd)]
        invalid = subprocess.run(invalid_command, env=invalid_env, capture_output=True,
                                 text=True, timeout=args.timeout_seconds, check=False)
        invalid_log = invalid.stdout + "\n" + invalid.stderr
        (out / "invalid_cpu.log").write_text(invalid_log, encoding="utf-8")
        receipt["invalid_cpu"] = {"returncode": invalid.returncode,
                                   "image_created": invalid_image.exists()}
        if ("Temporal denoising requires the active OptiX denoiser" not in invalid_log or
                invalid_image.exists()):
            raise RuntimeError("CPU temporal request did not fail closed before output")
        receipt["status"] = "pass"
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        receipt["error"] = str(error)
    (out / "gate_temporal_denoise.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in receipt.items() if key != "build"}, indent=2))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
