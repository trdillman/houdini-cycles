#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify raw-film resume through the public hython/husk checkpoint launcher."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

import gate2_causal_ablations as metrics

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "package"))
from package_provenance import verify_staged_package
sys.path.insert(0, str(ROOT / "tests" / "harness"))
from runtime_command import run_logged_command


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
            record = {**process.receipt(), "name": name, "expected_success": expect, "failed": failed}
            if not expect:
                checkpoint_after = hashlib.sha256(checkpoint.read_bytes()).hexdigest() if checkpoint.is_file() else None
                record.update(checkpoint_sha256_before=checkpoint_before, checkpoint_sha256_after=checkpoint_after,
                              checkpoint_unchanged=checkpoint_before == checkpoint_after, rejection_verified=False)
            receipt["runs"].append(record)
            if process.timed_out or process.cleanup["errors"]:
                raise RuntimeError(name + " timed out or failed cleanup; inspect " + process.log_path)
            if expect and (failed or not image.is_file()):
                raise RuntimeError(name + " did not render successfully")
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
            difference = metrics.oiio_diff_metrics(resumed, reference)
            previous = hashlib.sha256(film.read_bytes()).hexdigest()
            reference_hash = hashlib.sha256(reference_film.read_bytes()).hexdigest()
            receipt[prefix] = {"partial_samples": int(saves[-1]), "difference": difference,
                               "resumed_film_sha256": previous, "reference_film_sha256": reference_hash,
                               "raw_film_identical": previous == reference_hash}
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
