#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render packaged native deep EXRs and verify transparency, volume and products.

Default execution is CPU SVM. OPTIX is an explicit option for the authorized GPU
worker. The native verifier reads real OpenEXR deep samples independently of the
renderer and compares their flattened RGBA with matching husk beauty products.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

SDK = Path(r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin")


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def specifications() -> list[dict]:
    return [
        {"id": "transparent", "fixture": "transparent_layers.usda", "outputs": [
            {"id": "transparent_layers", "deep": "deep_layers.deep.exr", "beauty": "deep_layers.beauty.exr",
             "args": ["--expect-full", "64", "64", "--expect-data", "0", "0", "64", "64",
                      "--expect-aspect", "1", "--expect-front-z", "4"]}]},
        {"id": "volume", "fixture": "volume_layers.usda", "outputs": [
            {"id": "volume_intervals", "deep": "deep_volume.deep.exr", "beauty": "deep_volume.beauty.exr",
             "args": ["--volume", "--expect-full", "64", "64", "--expect-data", "0", "0", "64", "64",
                      "--expect-aspect", "1"]}]},
        {"id": "distinct", "fixture": "distinct_products.usda", "outputs": [
            {"id": "distinct_front", "deep": "distinct_front.deep.exr", "beauty": "distinct_front.beauty.exr",
             "args": ["--expect-full", "64", "64", "--expect-data", "0", "0", "64", "64",
                      "--expect-aspect", "1", "--expect-front-z", "4"]},
            {"id": "distinct_far", "deep": "distinct_far.deep.exr", "beauty": "distinct_far.beauty.exr",
             "args": ["--expect-full", "96", "64", "--expect-data", "24", "8", "48", "48",
                      "--expect-aspect", "1.25", "--expect-front-z", "7"]}]},
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--husk", type=Path, default=SDK / "husk.exe")
    parser.add_argument("--hython", type=Path, default=SDK / "hython.exe")
    parser.add_argument("--verifier", required=True, type=Path)
    parser.add_argument("--device", choices=["CPU", "OPTIX"], default="CPU")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--renderer-library", type=Path)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": "cycles_houdini.native_deep_gate.v1", "status": "fail",
               "device": args.device, "shading_system": "SVM", "gpu_used": args.device != "CPU",
               "skipped_count": 0, "checks": [], "renders": []}
    result_code = 1
    try:
        root = Path(__file__).resolve().parents[2]
        receipt["git_head"] = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        receipt["verifier_sha256"] = digest(args.verifier)
        receipt["husk_sha256"] = digest(args.husk)
        receipt["package_dir"] = str(args.package_dir.resolve())
        receipt["package_json_sha256"] = {path.name: digest(path) for path in args.package_dir.glob("*.json")}
        if not receipt["package_json_sha256"]:
            raise ValueError("package-dir must contain the staged Houdini package JSON")
        if args.renderer_library:
            receipt["renderer_sha256"] = digest(args.renderer_library)
        environment = os.environ.copy()
        environment.update(HOUDINI_PACKAGE_DIR=str(args.package_dir.resolve()), CYCLES_DEVICE=args.device,
                           CYCLES_USE_OSL="0", HDCYCLES_IPR_MAX_SAMPLES="64", HDCYCLES_IPR_DEFAULT_SAMPLES="64")
        environment.pop("PXR_PLUGINPATH_NAME", None)
        environment.pop("CYCLES_DEVICE_ID", None)
        for fixture in specifications():
            directory = out / fixture["id"]
            directory.mkdir(exist_ok=True)
            preferences = directory / "preferences"
            preferences.mkdir(exist_ok=True)
            environment["HOUDINI_USER_PREF_DIR"] = str(preferences)
            source = root / "tests/usd_scenes/deep" / fixture["fixture"]
            for product in fixture["outputs"]:
                for key in ("deep", "beauty"):
                    (directory / product[key]).unlink(missing_ok=True)
            command = [str(args.husk.resolve()), "-R", "HdCyclesPlugin"]
            if args.device != "CPU":
                command.append("--gpu")
            command.append(str(source))
            start = time.perf_counter()
            render = {"id": fixture["id"], "command": command, "fixture_sha256": digest(source), "status": "fail"}
            try:
                proc = subprocess.run(command, env=environment, cwd=directory, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace", timeout=args.timeout, check=False)
                text = proc.stdout + "\n" + proc.stderr
                (directory / "husk.log").write_text(text, encoding="utf-8")
                rejected = re.search(r"HDCYCLES_(?:MATERIAL_REJECTED|SHADER_FALLBACK|OSL_FALLBACK)|"
                                     r"Could not (?:create node|find parameter)", text)
                render.update(returncode=proc.returncode,
                              status="pass" if proc.returncode == 0 and not rejected else "fail")
            except subprocess.TimeoutExpired as error:
                render["error"] = f"husk exceeded {args.timeout} seconds"
                (directory / "husk.log").write_text(str(error), encoding="utf-8")
            render["elapsed_seconds"] = time.perf_counter() - start
            receipt["renders"].append(render)
            for product in fixture["outputs"]:
                deep, beauty = directory / product["deep"], directory / product["beauty"]
                check = {"name": product["id"], "status": "fail", "deep_path": str(deep), "beauty_path": str(beauty)}
                if render["status"] == "pass" and deep.is_file() and beauty.is_file():
                    verification = subprocess.run([str(args.verifier.resolve()), str(deep), str(beauty)] + product["args"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
                        env=environment)
                    (directory / (product["id"] + ".verify.log")).write_text(
                        verification.stdout + "\n" + verification.stderr, encoding="utf-8")
                    check["returncode"] = verification.returncode
                    check["deep_sha256"], check["beauty_sha256"] = digest(deep), digest(beauty)
                    if verification.returncode == 0:
                        metrics = json.loads(verification.stdout.strip().splitlines()[-1])
                        check["metrics"] = metrics
                        valid = metrics.get("native_deep") is True and metrics.get("samples", 0) > 0 and \
                            metrics.get("multiple_depth_pixels", 0) > 0 and metrics.get("flatten_max_error", 1) < .005
                        if fixture["id"] == "volume":
                            valid = valid and metrics.get("volume_samples", 0) > 0
                        check["status"] = "pass" if valid else "fail"
                else:
                    check["error"] = "husk failed or did not produce both native product files"
                receipt["checks"].append(check)
                print(check["name"], check["status"], flush=True)
        from deep_gate_lifecycle import run_lifecycle_checks
        lifecycle_checks, lifecycle_renders = run_lifecycle_checks(root, out, args, environment)
        receipt["checks"].extend(lifecycle_checks)
        receipt["renders"].extend(lifecycle_renders)
        passed = len(receipt["checks"]) == 9 and all(check["status"] == "pass"
            for check in receipt["checks"] + receipt["renders"])
        receipt["status"] = "pass" if passed else "fail"
        result_code = 0 if passed else 1
    except Exception as error:
        receipt["error"] = str(error)
    finally:
        if ("verifier_sha256" in receipt and (not args.verifier.is_file() or digest(args.verifier) != receipt["verifier_sha256"])) or (
                args.renderer_library and "renderer_sha256" in receipt and
                (not args.renderer_library.is_file() or digest(args.renderer_library) != receipt["renderer_sha256"])):
            receipt.update(status="fail", error="native verifier or renderer changed during qualification")
            result_code = 1
        (out / "gate_deep.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return result_code


if __name__ == "__main__":
    raise SystemExit(main())
