#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Compare packaged Cycles' real subdivision domains with native Karma evidence.

The gate checks local primitive semantics, not equality of two adaptive grids.
Run with hython for the actual OpenUSD authoring bindings; all renders use CPU.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil

from subdivision_hituv_reference import make_scene

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("subd_owned_runner", ROOT / "tools/run_native_mx_pattern_contracts.py")
RUNNER = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(RUNNER)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    sdk = Path("C:/Program Files/Side Effects Software/Houdini 21.0.440/bin")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", required=True, type=Path)
    parser.add_argument("--renderer-library", required=True, type=Path)
    parser.add_argument("--native-reference-receipt", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--husk", type=Path, default=sdk / "husk.exe")
    parser.add_argument("--oiiotool", type=Path, default=sdk / "hoiiotool.exe")
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    out = args.out_dir.resolve(); out.mkdir(parents=True, exist_ok=True)
    tmp = out / "tmp"; tmp.mkdir(exist_ok=True)
    env = os.environ.copy(); env.pop("PXR_PLUGINPATH_NAME", None); env.pop("CYCLES_DEVICE_ID", None)
    env.update(TEMP=str(tmp), TMP=str(tmp), HOUDINI_TEMP_DIR=str(tmp),
               HOUDINI_PACKAGE_DIR=str(args.package_dir.resolve()), CYCLES_DEVICE="CPU", CYCLES_USE_OSL="0",
               HDCYCLES_GPU_DIAGNOSTICS="1",
               HOUDINI_USER_PREF_DIR=str(out / "prefs" / "houdini__HVER__"))
    receipt = dict(status="fail", gpu_execution=False, checks={}, runs=[], witnesses={},
                   equivalence="actual local primitive domains; adaptive-grid pixel identity is not asserted")

    def run(name, command):
        result = RUNNER.run_owned(command, env, args.timeout)
        log = out / (name + ".log"); log.write_text(result["output"])
        result.update(log_file=log.name, log_sha256=sha(log))
        receipt["runs"].append(dict(name=name, command=command,
                                   **{k: v for k, v in result.items() if k != "output"}))
        if result["returncode"] != 0 or result["timed_out"] or result["launch_error"]:
            raise RuntimeError("Actual candidate command failed: " + name)
        return result["output"]

    def pixels(path):
        text = run(path.stem + "_pixels", [str(args.oiiotool), "--dumpdata", str(path)])
        data = {(int(x), int(y)): [float(v) for v in values.split()] for x, y, values in re.findall(
            r"Pixel \((\d+), (\d+)\): ([^\r\n]+)", text)}
        if not data or any(not all(math.isfinite(v) for v in values) for values in data.values()):
            raise RuntimeError("Actual finite pixel values missing: " + str(path))
        return data

    try:
        native = json.loads(args.native_reference_receipt.read_text())
        native_root = args.native_reference_receipt.resolve().parent
        if not native.get("passed") or len(native.get("files", {})) != 18 or not all(native.get("checks", {}).values()):
            raise RuntimeError("All eighteen actual native Karma reference renders are required")
        for name, hashes in native["files"].items():
            retained = out / "native_reference"; retained.mkdir(exist_ok=True)
            for suffix, key in ((".usda", "scene_sha256"), (".exr", "image_sha256"), (".log", "log_sha256")):
                if sha(native_root / (name + suffix)) != hashes[key]:
                    raise RuntimeError("Native reference source/image/log changed: " + name)
                shutil.copyfile(native_root / (name + suffix), retained / (name + suffix))
        shutil.copyfile(args.native_reference_receipt, out / "native_reference" / "native_domain_receipt.json")
        shutil.copyfile(Path(__file__), out / "producer.py")
        shutil.copyfile(Path(__file__).with_name("subdivision_hituv_reference.py"), out / "fixture_generator.py")
        receipt.update(renderer_sha256=sha(args.renderer_library), source_sha256=sha(Path(__file__)),
                       renderer_library=str(args.renderer_library.resolve()),
                       fixture_generator_sha256=sha(Path(__file__).with_name("subdivision_hituv_reference.py")),
                       native_reference_sha256=sha(args.native_reference_receipt), files={})
        shapes = dict(square=[(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)],
                      triangle=[(-1, -1, 0), (1, -1, 0), (0, 1, 0)],
                      pentagon=[(1.25 * math.cos(-3 * math.pi / 4 + i * 2 * math.pi / 5),
                                 1.25 * math.sin(-3 * math.pi / 4 + i * 2 * math.pi / 5), 0) for i in range(5)])
        sample_pixels = [(30, 60), (35, 55), (40, 50), (48, 48), (48, 40), (55, 55), (60, 60), (40, 65)]
        for shape, points in shapes.items():
            data = {}
            for query in ("uv", "position"):
                name = shape + "_" + query
                scene, image = out / (name + ".usda"), out / (name + ".exr")
                make_scene(scene, points, query, 2)
                image.unlink(missing_ok=True)
                text = run(name, [str(args.husk), "-R", "HdCyclesPlugin", "-j", "2", "-p", "1",
                           "--lock-random", "17", "-r", "96", "96", "-o", str(image), str(scene)])
                active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\S+) shading=(\S+)", text)
                loaded = re.findall(r"HDCYCLES_GPU_DIAGNOSTICS plugin_library path=([^\r\n]+)", text)
                if (not active or set(active) != {("CPU", "SVM")} or not loaded or
                        any(Path(p).resolve() != args.renderer_library.resolve() for p in loaded) or
                        re.search(r"HDCYCLES_(?:MATERIAL_REJECTED|SHADER_FALLBACK|OSL_FALLBACK|RENDER_ERROR)", text)):
                    raise RuntimeError("Candidate plugin/CPU/SVM render attestation missing: " + name)
                data[query] = pixels(image)
                receipt["files"][name] = dict(scene_sha256=sha(scene), image_sha256=sha(image),
                                             log_sha256=sha(out / (name + ".log")))
            witnesses = []
            for xy in sample_pixels:
                uv, position = data["uv"][xy], data["position"][xy]
                if len(uv) < 4 or len(position) < 4 or min(uv[3], position[3]) < .999:
                    continue
                if shape == "triangle":
                    x, y = (2 * v - 1 for v in position[:2])
                    coarse = [(x + 1 - (y + 1) / 2) / 2, (y + 1) / 2]
                else:
                    coarse = position[:2]
                witnesses.append(dict(pixel=list(xy), uv=uv[:2], encoded_position=position[:2],
                                      coarse_chart_error=max(abs(a - b) for a, b in zip(uv, coarse))))
            if len(witnesses) < 5:
                raise RuntimeError("Too few unfiltered actual interior witnesses: " + shape)
            receipt["witnesses"][shape] = witnesses
            receipt["checks"][shape + "_bounded_actual_local_domain"] = all(
                -.002 <= v <= 1.002 for w in witnesses for v in w["uv"])
            receipt["checks"][shape + "_spatially_varying_primitive_domain"] = max(
                max(w["uv"][axis] for w in witnesses) - min(w["uv"][axis] for w in witnesses)
                for axis in (0, 1)) > .02
            if shape in ("square", "triangle"):
                receipt["checks"][shape + "_rejects_coarse_chart"] = max(
                    w["coarse_chart_error"] for w in witnesses) > .1
            reference = {tuple(v["pixel"]): v for v in native["witnesses"][shape + "_2"]}
            differences = [abs(a - b) for w in witnesses if tuple(w["pixel"]) in reference
                           for a, b in zip(w["uv"], reference[tuple(w["pixel"])]["uv"])]
            receipt["witnesses"][shape + "_native_difference_observation"] = dict(
                maximum_uv_difference=max(differences), qualification_threshold=None,
                reason="Different actual adaptive tessellations may have different primitive UVs")
        receipt["checks"]["six_actual_candidate_renders"] = len(receipt["files"]) == 6
        receipt["status"] = "pass" if all(receipt["checks"].values()) else "fail"
    except Exception as error:
        receipt["error"] = str(error)
    try:
        if "renderer_sha256" in receipt and sha(args.renderer_library) != receipt["renderer_sha256"]:
            receipt.update(status="fail", error="Renderer library changed during qualification")
    except OSError as error:
        receipt.update(status="fail", error="Renderer library became unavailable: " + str(error))
    (out / "gate_subdivision_hituv.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
