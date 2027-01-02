#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render real Hair/VEX control ablations through the staged Houdini translator.

This gate proves packaged control causality on CPU SVM and OSL. It does not
substitute for pixel comparisons with Karma or GPU backend qualification.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys

from gate2_causal_ablations import make_env
from gate_temporal_denoise import mean_square, rgb_pixels

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
sys.path.insert(0, str(ROOT / "tests/harness"))
from package_provenance import verify_staged_package  # noqa: E402
from runtime_command import run_logged_command  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--hython", type=Path, required=True)
    parser.add_argument("--oiiotool", type=Path, required=True)
    parser.add_argument("--backend", choices=("SVM", "OSL"), action="append")
    parser.add_argument("--connected-inputs", action="store_true",
                        help="Check connected Principled/Classic upstream operand ablations")
    parser.add_argument("--samples", type=int, default=64)
    parser.add_argument("--timeout-seconds", type=int, default=180)
    args = parser.parse_args()
    if not 1 <= args.samples <= 4096 or not 1 <= args.timeout_seconds <= 300:
        parser.error("samples must be 1..4096 and timeout 1..300 seconds")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": "cycles_houdini.houdini_shader_controls.v1", "status": "fail",
               "qualification": "packaged CPU control causality", "gpu_used": False,
               "connected_inputs": args.connected_inputs, "renders": [], "comparisons": []}
    try:
        if any(out.iterdir()):
            raise RuntimeError("Use a fresh output directory")
        manifest, _, encoded = verify_staged_package(ROOT, args.package_dir)
        receipt.update(build=manifest["build"], package_manifest_sha256=hashlib.sha256(encoded).hexdigest())
        fixtures = out / "fixtures"
        prepare_env = make_env(args.package_dir, out / "author", device="CPU")
        prepare_env.update(TEMP=str(out), TMP=str(out))
        fixture_script = "vex_connected_fixtures.py" if args.connected_inputs else "houdini_shader_fixtures.py"
        prepared = run_logged_command([str(args.hython), str(ROOT / "tests/e2e_husk" / fixture_script),
                                      "--out-dir", str(fixtures), "--samples", str(args.samples)],
                                     out / "prepare.log", env=prepare_env, timeout=120)
        receipt["prepare"] = prepared.receipt()
        if prepared.timed_out or prepared.returncode:
            raise RuntimeError("Houdini shader fixture authoring or save/reopen failed")
        cases = json.loads((fixtures / "manifest.json").read_text(encoding="utf-8"))
        receipt["fixture_schema"] = cases["schema"]
        backends = list(dict.fromkeys(args.backend or ("SVM", "OSL")))
        receipt.update(backends=backends, skipped_backends=sorted({"SVM", "OSL"} - set(backends)), samples=args.samples)
        for backend in backends:
            target = out / backend
            target.mkdir()
            env = make_env(args.package_dir, target, device="CPU")
            env.update(CYCLES_DEVICE="CPU", CYCLES_USE_OSL="1" if backend == "OSL" else "0",
                       HDCYCLES_MATERIAL_DIAGNOSTICS="1", TEMP=str(target), TMP=str(target))
            images = {}
            for case in cases["cases"]:
                image = target / (case["id"] + ".exr")
                result = run_logged_command([str(args.husk), "-R", "HdCyclesPlugin", "-s", "/Render/Settings",
                                             "-o", str(image), case["path"]], target / (case["id"] + ".log"),
                                            env=env, timeout=args.timeout_seconds)
                log = Path(result.log_path).read_text(encoding="utf-8", errors="replace")
                record = {**result.receipt(), "id": case["id"], "backend": backend,
                          "fixture_sha256": hashlib.sha256(Path(case["path"]).read_bytes()).hexdigest(),
                          "backend_verified": False, "translator_verified": False, "finite_components": 0}
                receipt["renders"].append(record)
                if result.timed_out or result.returncode or not image.is_file():
                    raise RuntimeError(case["id"] + ": packaged render failed")
                if "HDCYCLES_ACTIVE_RENDER backend=CPU shading=" + backend not in log:
                    raise RuntimeError(case["id"] + ": actual requested CPU shading system was not constructed")
                record["backend_verified"] = True
                if "HDCYCLES_MATERIAL_GRAPH material=/World/Material translator=Houdini" not in log:
                    raise RuntimeError(case["id"] + ": full Houdini builder was not used")
                if "HDCYCLES_MATERIAL_REJECTED" in log or "HDCYCLES_OSL_FALLBACK" in log:
                    raise RuntimeError(case["id"] + ": shader rejection or backend fallback")
                record["translator_verified"] = True
                pixels = rgb_pixels(args.oiiotool, image)
                if not pixels or not all(math.isfinite(value) for value in pixels) or max(pixels) < 0.01:
                    raise RuntimeError(case["id"] + ": nonfinite or empty image")
                record["finite_components"] = len(pixels)
                images[case["id"]] = pixels
                record["image_sha256"] = hashlib.sha256(image.read_bytes()).hexdigest()
                print(backend, case["id"], "rendered", flush=True)
            for comparison in cases["comparisons"]:
                a, b = images[comparison["a"]], images[comparison["b"]]
                if len(a) != len(b):
                    raise RuntimeError("Control ablation image sizes differ")
                rms = math.sqrt(mean_square([x - y for x, y in zip(a, b)]))
                record = dict(comparison, backend=backend, rms=rms)
                receipt["comparisons"].append(record)
                if rms < comparison["minimum_rms"]:
                    raise RuntimeError(comparison["b"] + ": artist control has no observable effect")
        receipt["status"] = "pass"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        receipt["error"] = str(error)
    (out / "gate_houdini_shader_controls.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
