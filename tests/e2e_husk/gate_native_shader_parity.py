#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Actual packaged CPU SVM/OSL causal qualification for native shader parity.

Run only on the authorized renderer worker. This launches husk serially; it never
uses --gpu. Fixture generation, package/source hashes and skipped backends are
reported separately from actual image and native backend checks.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

FEATURES = {"scene_time", "integer_math", "boolean_math", "get_vector_component", "openpbr",
            "layered", "glint", "outline", "parallax_occlusion", "dome_texture", "dielectric"}
SDK = Path(r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin")
NUMBER = r"[-+]?(?:\d*\.)?\d+(?:[eE][-+]?\d+)?"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def command(arguments: list[str], env: dict | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=timeout, check=False)


def stats(oiio: Path, image: Path) -> dict:
    proc = command([str(oiio), "--stats", str(image)])
    text = proc.stdout + "\n" + proc.stderr
    result = {}
    for label, key in [("Avg", "mean"), ("Min", "minimum"), ("Max", "maximum"), ("StdDev", "stddev")]:
        match = re.search(r"Stats " + label + r":([^\r\n]+)", text)
        if match:
            result[key] = [float(value) for value in re.findall(NUMBER, match.group(1))]
    if proc.returncode or len(result.get("mean", [])) < 3 or not all(
            math.isfinite(value) for values in result.values() for value in values):
        raise RuntimeError("OIIO did not report finite image statistics: " + text[-1000:])
    return result


def rms(oiio: Path, actual: Path, reference: Path) -> float:
    proc = command([str(oiio), "-v", str(actual), str(reference), "--diff"])
    text = proc.stdout + "\n" + proc.stderr
    match = re.search(r"RMS error\s*=\s*(" + NUMBER + r")", text)
    # OIIO reports a nonzero exit for unequal images. The parsed finite metric is
    # required even for ON/OFF comparisons; missing output never becomes zero.
    if not match or not math.isfinite(float(match.group(1))):
        raise RuntimeError("OIIO did not report a finite RMS error: " + text[-1000:])
    return float(match.group(1))


def crop(oiio: Path, image: Path, region: str | None) -> Path:
    if not region:
        return image
    output = image.with_name(image.stem + "." + region.replace("+", "_") + ".exr")
    proc = command([str(oiio), str(image), "--cut", region, "-o", str(output)])
    if proc.returncode or not output.is_file():
        raise RuntimeError("OIIO crop failed: " + (proc.stdout + proc.stderr)[-1000:])
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--renderer-library", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--feature", action="append", choices=sorted(FEATURES))
    parser.add_argument("--backend", action="append", choices=["SVM", "OSL"])
    parser.add_argument("--samples", type=int, default=128)
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--husk", type=Path, default=SDK / "husk.exe")
    parser.add_argument("--hython", type=Path, default=SDK / "hython.exe")
    parser.add_argument("--oiio", type=Path, default=SDK / "hoiiotool.exe")
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": "cycles_houdini.native_shader_parity.v1", "status": "fail",
               "qualification": "actual packaged CPU images", "gpu_used": False,
               "checks": [], "renders": []}
    exit_code = 1
    try:
        root = Path(__file__).resolve().parents[2]
        receipt["git_head"] = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        receipt["catalog_sha256"] = sha256(args.catalog)
        receipt["renderer_sha256"] = sha256(args.renderer_library)
        receipt["renderer_library"] = str(args.renderer_library.resolve())
        receipt["package_dir"] = str(args.package_dir.resolve())
        receipt["catalog_build_identity"] = json.loads(args.catalog.read_text(encoding="utf-8"))["build_identity"]
        selected = set(args.feature or FEATURES)
        fixture_dir = out / "fixtures"
        generation = command([str(args.hython), str(root / "tests/e2e_husk/native_shader_fixtures.py"),
            "--out-dir", str(fixture_dir), "--samples", str(args.samples), "--catalog", str(args.catalog.resolve())] +
            [argument for feature in sorted(selected) for argument in ("--feature", feature)])
        (out / "fixture_generation.log").write_text(generation.stdout + generation.stderr, encoding="utf-8")
        if generation.returncode:
            raise RuntimeError("fixture generation or exact native catalog validation failed")
        manifest = json.loads((fixture_dir / "manifest.json").read_text(encoding="utf-8"))
        backends = list(dict.fromkeys(args.backend or ["SVM", "OSL"]))
        receipt.update(selected_features=sorted(selected), backends=backends, samples=args.samples,
                       skipped_features=sorted(FEATURES - selected),
                       skipped_backends=sorted({"SVM", "OSL"} - set(backends)))
        cases = [case for case in manifest["cases"] if case["feature"] in selected]
        for backend in backends:
            target = out / backend
            target.mkdir(exist_ok=True)
            preference = target / "preferences"
            preference.mkdir(exist_ok=True)
            env = os.environ.copy()
            env.update(HOUDINI_PACKAGE_DIR=str(args.package_dir.resolve()),
                       HOUDINI_USER_PREF_DIR=str(preference), CYCLES_DEVICE="CPU",
                       CYCLES_USE_OSL="1" if backend == "OSL" else "0",
                       HDCYCLES_NATIVE_NODE_DIAGNOSTICS="1", HDCYCLES_GPU_DIAGNOSTICS="0",
                       HDCYCLES_IPR_MAX_SAMPLES=str(args.samples),
                       HDCYCLES_IPR_DEFAULT_SAMPLES=str(args.samples))
            env.pop("PXR_PLUGINPATH_NAME", None)
            env.pop("CYCLES_DEVICE_ID", None)
            rendered = {}
            for case in cases:
                image = target / (case["id"] + ".exr")
                image.unlink(missing_ok=True)
                start = time.perf_counter()
                proc = command([str(args.husk), "-R", "HdCyclesPlugin", "-o", str(image), case["path"]],
                               env, args.timeout)
                text = proc.stdout + "\n" + proc.stderr
                log = target / (case["id"] + ".log")
                log.write_text(text, encoding="utf-8")
                expected = set(case["expected_nodes"])
                observed = set(re.findall(r"HDCYCLES_NATIVE_NODE_DIAGNOSTICS[^\r\n]*cyclesType=(\S+) backend=" + backend, text))
                rejected = re.search(r"HDCYCLES_(?:MATERIAL_REJECTED|SHADER_FALLBACK|OSL_FALLBACK)|"
                                     r"Could not (?:create node|find parameter)|unsupported.*(?:shader|raycast)", text,
                                     re.IGNORECASE)
                ok = proc.returncode == 0 and image.is_file() and not rejected and expected <= observed
                expected_error = case.get("expected_error")
                if expected_error:
                    ok = proc.returncode != 0 and expected_error in text
                result = {"id": case["id"], "backend": backend, "feature": case["feature"],
                          "status": "pass" if ok else "fail", "returncode": proc.returncode,
                          "elapsed_seconds": time.perf_counter() - start, "log": str(log),
                          "fixture_sha256": sha256(Path(case["path"])),
                          "missing_native_backend_nodes": sorted(expected - observed)}
                if expected_error:
                    result.update(expected_rejection=expected_error, output_exists=image.is_file())
                    result.pop("missing_native_backend_nodes")
                elif ok:
                    result["image_sha256"] = sha256(image)
                    result["stats"] = stats(args.oiio, image)
                    rendered[case["id"]] = image
                receipt["renders"].append(result)
                print(backend, case["id"], result["status"], flush=True)
            for comparison in manifest["comparisons"]:
                if comparison["feature"] not in selected:
                    continue
                result = dict(comparison, backend=backend, status="fail")
                if comparison["actual"] in rendered and comparison["reference"] in rendered:
                    actual = crop(args.oiio, rendered[comparison["actual"]], comparison["region"])
                    reference = crop(args.oiio, rendered[comparison["reference"]], comparison["region"])
                    error = rms(args.oiio, actual, reference)
                    result["rms"] = error
                    upper, lower = comparison["maximum_rms"], comparison["minimum_rms"]
                    result["status"] = "pass" if ((upper is None or error < upper) and
                                                     (lower is None or error > lower)) else "fail"
                receipt["checks"].append(result)
            for condition in manifest["conditions"]:
                if condition["feature"] not in selected:
                    continue
                result = dict(condition, backend=backend, status="fail")
                if condition["case"] in rendered:
                    image = crop(args.oiio, rendered[condition["case"]], condition.get("region"))
                    measured = stats(args.oiio, image)
                    color = measured["mean"][:3]
                    mean = sum(color) / 3
                    ok = (("minimum_mean" not in condition or mean > condition["minimum_mean"]) and
                          ("maximum_mean" not in condition or mean < condition["maximum_mean"]) and
                          ("red_less_than_blue_ratio" not in condition or
                           color[0] < color[2] * condition["red_less_than_blue_ratio"]))
                    result.update(status="pass" if ok else "fail", stats=measured)
                receipt["checks"].append(result)
        passed = bool(receipt["checks"]) and all(item["status"] == "pass"
                 for item in receipt["checks"] + receipt["renders"])
        complete = not receipt["skipped_features"] and not receipt["skipped_backends"]
        receipt["status"] = "pass" if passed and complete else "partial" if passed else "fail"
        exit_code = 0 if passed else 1
    except Exception as error:
        receipt["error"] = str(error)
        exit_code = 1
    finally:
        if ("renderer_sha256" in receipt and (not args.renderer_library.is_file() or
                sha256(args.renderer_library) != receipt["renderer_sha256"])) or (
                "catalog_sha256" in receipt and (not args.catalog.is_file() or sha256(args.catalog) != receipt["catalog_sha256"])):
            receipt.update(status="fail", error="renderer library or native catalog changed during qualification")
            exit_code = 1
        (out / "native_shader_parity.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
