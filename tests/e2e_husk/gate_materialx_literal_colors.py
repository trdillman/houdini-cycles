#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Prove literal OCIO conversion and color4 alpha in packaged CPU SVM and OSL."""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
from pathlib import Path
import sys

from gate2_causal_ablations import make_env

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
sys.path.insert(0, str(ROOT / "tests/harness"))
from package_provenance import verify_staged_package  # noqa: E402
from runtime_command import run_logged_command  # noqa: E402


def fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split() if "=" in part)


def read_pixels(tool: Path, image: Path, env: dict, record: dict) -> list[float]:
    pfm = image.with_suffix(".pfm")
    result = run_logged_command([str(tool), str(image), "--ch", "R,G,B", "-o", str(pfm)],
                                image.with_suffix(".pixels.log"), env=env, timeout=30)
    record["pixel_reader"] = result.receipt()
    if result.timed_out or result.returncode:
        raise RuntimeError("Actual EXR pixel reader failed")
    with pfm.open("rb") as stream:
        if stream.readline().strip() != b"PF":
            raise RuntimeError("Expected RGB float PFM")
        width, height = map(int, stream.readline().split())
        scale = float(stream.readline())
        if (width, height) != (160, 120) or abs(scale) != 1:
            raise RuntimeError("Unexpected literal witness image dimensions or scale")
        values = array.array("f")
        values.frombytes(stream.read())
    if (scale < 0) != (sys.byteorder == "little"):
        values.byteswap()
    pfm.unlink()
    if len(values) != width * height * 3:
        raise RuntimeError("Incomplete literal witness pixels")
    return list(values)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--hython", type=Path, required=True)
    parser.add_argument("--oiiotool", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument("--timeout-seconds", type=int, default=180)
    args = parser.parse_args()
    if not 1 <= args.samples <= 4096 or not 1 <= args.timeout_seconds <= 300:
        parser.error("Samples must be 1..4096 and timeout 1..300 seconds")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": "cycles_houdini.materialx_literal_colors.v1", "status": "fail",
               "gpu_used": False, "backends": ["SVM", "OSL"], "renders": [], "comparisons": []}
    try:
        if any(out.iterdir()):
            raise RuntimeError("Use a fresh output directory")
        manifest, _, encoded = verify_staged_package(ROOT, args.package_dir)
        receipt.update(build=manifest["build"], package_manifest_sha256=hashlib.sha256(encoded).hexdigest())
        fixtures = out / "fixtures"
        env = make_env(args.package_dir, out / "author", device="CPU")
        env.update(TEMP=str(out), TMP=str(out))
        prepared = run_logged_command([str(args.hython), str(ROOT / "tests/e2e_husk/materialx_literal_fixtures.py"),
                                       "--out-dir", str(fixtures), "--samples", str(args.samples)],
                                      out / "prepare.log", env=env, timeout=120)
        receipt["prepare"] = prepared.receipt()
        if prepared.timed_out or prepared.returncode:
            raise RuntimeError("Native OCIO reference/fixture authoring failed")
        fixture_file = fixtures / "manifest.json"
        cases = json.loads(fixture_file.read_text(encoding="utf-8"))
        if len(cases["cases"]) != 8 or len(cases["comparisons"]) != 6:
            raise RuntimeError("Expected all 8 literal witnesses and 6 comparisons")
        profile = Path(cases["ocio_config"])
        if hashlib.sha256(profile.read_bytes()).hexdigest() != cases["ocio_config_sha256"]:
            raise RuntimeError("Independent OCIO reference profile changed")
        library = Path(cases["library_dir"]) / "literal_colors.mtlx"
        if hashlib.sha256(library.read_bytes()).hexdigest() != cases["library_sha256"]:
            raise RuntimeError("Actual default-value library changed")
        receipt.update(fixture_manifest_sha256=hashlib.sha256(fixture_file.read_bytes()).hexdigest(),
                       ocio_config_sha256=cases["ocio_config_sha256"],
                       library_sha256=cases["library_sha256"],
                       canonical_rgb=cases["canonical_rgb"], original_rgb=cases["original_rgb"])
        for backend in receipt["backends"]:
            target = out / backend
            target.mkdir()
            env = make_env(args.package_dir, target, device="CPU")
            env.update(OCIO=str(profile), CYCLES_DEVICE="CPU", CYCLES_USE_OSL="1" if backend == "OSL" else "0",
                       PXR_MTLX_PLUGIN_SEARCH_PATHS=cases["library_dir"],
                       HDCYCLES_MATERIAL_DIAGNOSTICS="1", TEMP=str(target), TMP=str(target))
            images = {}
            for case in cases["cases"]:
                image = target / (case["id"] + ".exr")
                result = run_logged_command([str(args.husk), "-R", "HdCyclesPlugin", "-s", "/Render/Settings",
                                             "-o", str(image), case["path"]],
                                            target / (case["id"] + ".log"), env=env,
                                            timeout=args.timeout_seconds)
                record = {**result.receipt(), "id": case["id"], "backend": backend,
                          "fixture_sha256": hashlib.sha256(Path(case["path"]).read_bytes()).hexdigest(),
                          "backend_verified": False, "translator_verified": False,
                          "constant_verified": False, "finite_components": 0}
                receipt["renders"].append(record)
                if result.timed_out or result.returncode or not image.is_file():
                    raise RuntimeError(case["id"] + ": packaged render failed")
                log = Path(result.log_path).read_text(encoding="utf-8", errors="replace")
                record["backend_verified"] = any(
                    line.startswith("HDCYCLES_ACTIVE_RENDER ") and
                    fields(line).get("backend") == "CPU" and fields(line).get("shading") == backend
                    for line in log.splitlines())
                record["translator_verified"] = "HDCYCLES_MATERIAL_GRAPH material=/World/Material translator=MaterialX" in log
                record["constant_verified"] = any(
                    line.startswith("HDCYCLES_MATERIAL_NODE material=/World/Material ") and
                    fields(line).get("node") == "/World/Material/Constant" and
                    fields(line).get("identifier") == case["constant_identifier"] and
                    fields(line).get("phase") == "translation" and fields(line).get("evaluation") == "eval" and
                    fields(line).get("representation") == "constant" and
                    (not case["library_default"] or
                     fields(line).get("definition_document_sha256") == cases["library_sha256"] and
                     fields(line).get("implementation_document_sha256") == cases["library_sha256"] and
                     fields(line).get("implementation_kind") == "nodegraph")
                    for line in log.splitlines())
                if not all(record[key] for key in ("backend_verified", "translator_verified", "constant_verified")):
                    raise RuntimeError(case["id"] + ": actual backend/translator/constant evaluation was not observed")
                if "HDCYCLES_MATERIAL_REJECTED" in log or "HDCYCLES_OSL_FALLBACK" in log:
                    raise RuntimeError(case["id"] + ": shader rejection or backend fallback")
                pixels = read_pixels(args.oiiotool, image, env, record)
                if not pixels or not all(math.isfinite(value) for value in pixels) or max(pixels) < 0.01:
                    raise RuntimeError(case["id"] + ": nonfinite or empty image")
                record.update(finite_components=len(pixels), image_sha256=hashlib.sha256(image.read_bytes()).hexdigest())
                images[case["id"]] = pixels
            for comparison in cases["comparisons"]:
                a, b = images[comparison["a"]], images[comparison["b"]]
                if len(a) != len(b):
                    raise RuntimeError("Literal image sizes differ")
                rms = math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)) / len(a))
                receipt["comparisons"].append(dict(comparison, backend=backend, rms=rms))
                if rms > comparison.get("maximum_rms", math.inf) or rms < comparison.get("minimum_rms", 0):
                    raise RuntimeError(comparison["a"] + ": OCIO equivalence or operand/alpha effect failed")
        receipt["status"] = "pass"
    except (OSError, RuntimeError, ValueError) as error:
        receipt["error"] = str(error)
    (out / "gate_materialx_literal_colors.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
