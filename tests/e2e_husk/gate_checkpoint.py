#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify raw-film resume through the public hython/husk checkpoint launcher."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import sys

import gate2_causal_ablations as metrics

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "package"))
from package_provenance import verify_staged_package
sys.path.insert(0, str(ROOT / "tests" / "harness"))
from runtime_command import run_logged_command
from native_gate_artifacts import image_statistics
from checkpoint_film_evidence import film_evidence


def inspect_checkpoint_image(image: Path, executable: Path, env: dict, log_path: Path) -> dict:
    process = run_logged_command([str(executable), "--info", "-v", "--stats", str(image)],
                                 log_path, env=env, timeout=30)
    text = log_path.read_text(encoding="utf-8", errors="replace")
    stats = image_statistics(text, process.returncode)
    average = re.search(r"Stats Avg:\s*([^\r\n]+)", text)
    try:
        stats["mean"] = [float(value) for value in average[1].split("(")[0].split()] if average else []
    except ValueError:
        stats["mean"] = []
    if (process.timed_out or process.cleanup["errors"] or
            (stats["width"], stats["height"], stats["channels"]) != (128, 96, 4) or
            not stats["all_components_finite"] or len(stats["mean"]) != 4 or
            not all(math.isfinite(value) for value in stats["mean"]) or max(stats["mean"][:3]) <= .005):
        raise RuntimeError("Checkpoint image is missing, nonfinite, black, or has incorrect dimensions: " + str(image))
    return {"image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(), "image_stats": stats,
            "image_stats_process": process.receipt(),
            "image_stats_log_sha256": hashlib.sha256(log_path.read_bytes()).hexdigest()}


def checkpoint_difference(first: Path, second: Path, executable: Path, env: dict, log_path: Path) -> dict:
    process = run_logged_command([str(executable), "-v", str(first), str(second), "--diff"],
                                 log_path, env=env, timeout=30)
    text = log_path.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"RMS error\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", text)
    if process.timed_out or process.cleanup["errors"] or process.returncode not in (0, 1):
        raise RuntimeError("Checkpoint image comparison failed or timed out")
    return {"rms_reported": match is not None, "rms_error": float(match[1]) if match else 0,
            "process": process.receipt(), "log_sha256": hashlib.sha256(log_path.read_bytes()).hexdigest()}


def verify_rejected_resume(process, log: str) -> None:
    """A crash, launch failure, timeout or rc=0 black image is not rejection proof."""
    expected = ("HDCYCLES_RENDER_ERROR status=1 message=Checkpoint restore failed: "
                "Checkpoint belongs to a different scene, build, or film layout")
    if process.timed_out or process.cleanup["errors"] or process.returncode != 1 or expected not in log:
        raise RuntimeError("Incompatible checkpoint did not report its specific native error with exit status 1")
    if "HDCYCLES_CHECKPOINT resumed samples=" in log:
        raise RuntimeError("Incompatible checkpoint was restored before reporting rejection")


def scene(adaptive: bool) -> str:
    return '''#usda 1.0
(
    defaultPrim = "World"
    renderSettingsPrimPath = "/Render/Settings"
)
def Xform "World" {
    def Camera "Camera" {
        float focalLength = 35
        double3 xformOp:translate = (0, 0, 5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }
    def Sphere "Sphere" (prepend apiSchemas = ["MaterialBindingAPI"]) {
        double radius = 1
        rel material:binding = </World/Material>
    }
    def Material "Material" {
        token outputs:surface.connect = </World/Material/Surface.outputs:surface>
        def Shader "Surface" {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor = (0.7, 0.1, 0.03)
            float inputs:roughness = 0.4
            token outputs:surface
        }
    }
    def DomeLight "Environment" {
        color3f inputs:color = (0.2, 0.4, 0.8)
        float inputs:intensity = 0.8
    }
}
def Scope "Render" {
    def RenderSettings "Settings" {
        rel camera = </World/Camera>
        int2 resolution = (128, 96)
        custom int cycles:samples = 512
        custom token cycles:device_type = "CPU"
        custom bool cycles:use_adaptive_sampling = ADAPTIVE
        custom float cycles:adaptive_threshold = 0.001
        custom int cycles:min_samples = 32
        custom bool cycles:use_denoising = false
        rel products = [</Render/Beauty>]
    }
    def RenderVar "Color" {
        token dataType = "color4f"
        token sourceType = "raw"
        string sourceName = "color"
        custom string driver:parameters:aov:husk:name = "C"
    }
    def RenderProduct "Beauty" {
        token productName = "checkpoint.exr"
        token productType = "raster"
        rel orderedVars = [</Render/Color>]
    }
}
'''.replace("ADAPTIVE", "true" if adaptive else "false")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("package-dir", "out-dir", "hython", "husk", "oiiotool"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"gate": "checkpoint", "status": "fail", "runs": []}
    try:
        manifest, _, manifest_bytes = verify_staged_package(ROOT, args.package_dir)
        receipt.update(build=manifest["build"],
                       package_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest())
        metrics.OIIO_EXE = str(args.oiiotool)
        env = metrics.make_env(args.package_dir, out, device="CPU")
        env.update(CYCLES_USE_OSL="0", HOUDINI_NO_ENV_FILE="1")
        launcher = ROOT / "tools" / "render" / "checkpoint_husk.py"

        def run(source: Path, checkpoint: Path, name: str, *, resume=False, limit=0, expect=True):
            image = out / (name + ".exr")
            checkpoint_before = hashlib.sha256(checkpoint.read_bytes()).hexdigest() if not expect else None
            command = [str(args.hython), str(launcher), str(source), "--settings", "/Render/Settings",
                       "--checkpoint", str(checkpoint), "--husk", str(args.husk), "--interval", "0",
                       "--time-limit", str(limit), "--output", str(image)]
            if resume:
                command.append("--resume")
            process = run_logged_command(command, out / (name + ".log"), env=env, timeout=240)
            log = Path(process.log_path).read_text(encoding="utf-8", errors="replace")
            failed = (process.timed_out or process.returncode != 0 or bool(process.cleanup["errors"]) or
                      "Cycles checkpoint:" in log or "HDCYCLES_RENDER_ERROR" in log or
                      "Checkpoint restore failed:" in log)
            record = {**process.receipt(), "name": name, "expected_success": expect, "failed": failed,
                      "log_sha256": hashlib.sha256(Path(process.log_path).read_bytes()).hexdigest(),
                      "checkpoint_file": checkpoint.name}
            if not expect:
                checkpoint_after = hashlib.sha256(checkpoint.read_bytes()).hexdigest() if checkpoint.is_file() else None
                record.update(checkpoint_sha256_before=checkpoint_before, checkpoint_sha256_after=checkpoint_after,
                              checkpoint_unchanged=checkpoint_before == checkpoint_after, rejection_verified=False)
            receipt["runs"].append(record)
            if process.timed_out or process.cleanup["errors"]:
                raise RuntimeError(name + " timed out or failed cleanup; inspect " + process.log_path)
            if expect and (failed or not image.is_file()):
                raise RuntimeError(name + " did not render successfully")
            if expect:
                record.update(inspect_checkpoint_image(image, args.oiiotool, env,
                                                       out / (name + "_image_stats.log")))
                if name.endswith("_partial"):
                    preserved = out / (name + ".film")
                    shutil.copyfile(checkpoint, preserved)
                    record["checkpoint_file"] = preserved.name
                record["checkpoint_sha256_after"] = hashlib.sha256(checkpoint.read_bytes()).hexdigest()
                record["film"] = film_evidence(out / record["checkpoint_file"])
            if not expect:
                verify_rejected_resume(process, log)
                if not record["checkpoint_unchanged"]:
                    raise RuntimeError("Rejected resume modified the existing checkpoint")
                record["rejection_verified"] = True
            return image, log

        for adaptive in (False, True):
            prefix = "adaptive" if adaptive else "uniform"
            source = out / (prefix + ".usda")
            source.write_text(scene(adaptive), encoding="utf-8")
            film = out / (prefix + ".film")
            if film.exists():
                raise RuntimeError("Use a fresh output directory for interruption evidence")
            _, partial_log = run(source, film, prefix + "_partial", limit=0.01)
            saves = re.findall(r"HDCYCLES_CHECKPOINT saved samples=(\d+)", partial_log)
            if not film.is_file() or not saves or not 0 < int(saves[-1]) < 512:
                raise RuntimeError(prefix + " did not produce a genuinely partial raw film")
            resumed, resume_log = run(source, film, prefix + "_resumed", resume=True)
            if "HDCYCLES_CHECKPOINT resumed samples=" not in resume_log:
                raise RuntimeError(prefix + " restarted instead of restoring raw film")
            reference_film = out / (prefix + "_reference.film")
            reference, _ = run(source, reference_film, prefix + "_reference")
            difference = checkpoint_difference(resumed, reference, args.oiiotool, env,
                                               out / (prefix + "_difference.log"))
            previous = hashlib.sha256(film.read_bytes()).hexdigest()
            reference_hash = hashlib.sha256(reference_film.read_bytes()).hexdigest()
            partial_hash = hashlib.sha256((out / (prefix + "_partial.film")).read_bytes()).hexdigest()
            films = {operation: next(item["film"] for item in receipt["runs"]
                                     if item["name"] == prefix + "_" + operation)
                     for operation in ("partial", "resumed", "reference")}
            partial, final = films["partial"], films["reference"]
            sampling_advanced = (partial["rendered_samples"] == int(saves[-1]) and
                partial["rendered_samples"] < final["rendered_samples"] and
                partial["raw_pixels_sha256"] != final["raw_pixels_sha256"] and
                all(partial[key] == final[key] for key in
                    ("width", "height", "pass_stride", "sample_offset", "pixel_count")) and
                films["resumed"] == final)
            receipt[prefix] = {"partial_samples": int(saves[-1]), "difference": difference,
                               "partial_film_sha256": partial_hash, "partial_film_distinct": partial_hash != previous,
                               "sampling_advanced": sampling_advanced,
                               "resumed_film_sha256": previous, "reference_film_sha256": reference_hash,
                               "raw_film_identical": previous == reference_hash}
            if not sampling_advanced:
                raise RuntimeError(prefix + " resume did not advance actual completed sampling and raw pixel accumulation")
            if partial_hash == previous:
                raise RuntimeError(prefix + " interrupted film was already the completed accumulation")
            if previous != reference_hash:
                raise RuntimeError(prefix + " resumed raw accumulation differs from uninterrupted rendering")
            if not difference["rms_reported"] or difference["rms_error"] > 1e-5:
                raise RuntimeError(prefix + " resumed image differs from uninterrupted rendering")
            changed = out / (prefix + "_changed.usda")
            changed.write_text(scene(adaptive).replace("double radius = 1", "double radius = 0.5"),
                               encoding="utf-8")
            run(changed, film, prefix + "_wrong_scene", resume=True, expect=False)
            if hashlib.sha256(film.read_bytes()).hexdigest() != previous:
                raise RuntimeError("Rejected resume modified the existing checkpoint")
        receipt["status"] = "pass"
    except Exception as error:
        receipt["error"] = str(error)
    (out / "gate_checkpoint.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
