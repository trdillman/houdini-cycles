#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify actual packaged MaterialX pattern images on CPU SVM and CPU OSL."""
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

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("mx_native_runner", ROOT / "tools/run_native_mx_pattern_contracts.py")
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)
NUMBER = r"[-+]?(?:\d*\.)?\d+(?:[eE][-+]?\d+)?"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    sdk = Path("C:/Program Files/Side Effects Software/Houdini 21.0.440/bin")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--renderer-library", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--husk", type=Path, default=sdk / "husk.exe")
    parser.add_argument("--hython", type=Path, default=sdk / "hython.exe")
    parser.add_argument("--oiiotool", type=Path, default=sdk / "hoiiotool.exe")
    parser.add_argument("--backend", action="append", choices=["SVM", "OSL"])
    parser.add_argument("--samples", type=int, default=16)
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args()
    if args.samples < 1 or not 0 < args.timeout <= 1800:
        parser.error("Use positive --samples and --timeout at most 1800 seconds")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    temporary = out / "tmp"; temporary.mkdir(exist_ok=True)
    env = os.environ.copy()
    env.update(TEMP=str(temporary), TMP=str(temporary), HOUDINI_TEMP_DIR=str(temporary),
               HOUDINI_USER_PREF_DIR=str(out / "generator_prefs" / "houdini__HVER__"),
               HOUDINI_PACKAGE_DIR=str(args.package_dir.resolve()), CYCLES_DEVICE="CPU",
               HDCYCLES_NATIVE_NODE_DIAGNOSTICS="1", HDCYCLES_GPU_DIAGNOSTICS="1")
    env.pop("PXR_PLUGINPATH_NAME", None); env.pop("CYCLES_DEVICE_ID", None)
    receipt = dict(schema="cycles_houdini.mx_pattern_images.v1", status="fail", gpu_execution=False,
                   renders=[], checks=[], jobs=[])

    def run(name, command):
        result = RUNNER.run_owned(command, env, args.timeout)
        log = out / (f"{len(receipt['jobs']):04d}_" + name + ".log")
        log.write_text(result["output"], encoding="utf-8")
        result.update(log_file=log.name, log_sha256=sha(log))
        receipt["jobs"].append(dict(name=name, command=command,
                                   **{k: v for k, v in result.items() if k != "output"}))
        return result

    def succeeded(result):
        return result["returncode"] == 0 and not result["timed_out"] and not result["launch_error"]

    def statistics(path):
        result = run(path.stem + "_stats", [str(args.oiiotool), "--stats", str(path)])
        stats = {}
        for label in ("Avg", "StdDev"):
            found = re.search(r"Stats " + label + r":([^\r\n]+)", result["output"])
            stats[label] = [float(v) for v in re.findall(NUMBER, found[1])] if found else []
        for label in ("NanCount", "InfCount"):
            found = re.search(r"Stats " + label + r":([^\r\n]+)", result["output"])
            if not found or any(int(v) != 0 for v in re.findall(r"\d+", found[1])):
                raise RuntimeError("Non-finite actual image pixels: " + str(path))
        if not succeeded(result) or any(len(v) < 3 or not all(math.isfinite(x) for x in v)
                                        for v in stats.values()):
            raise RuntimeError("Actual finite image statistics missing: " + str(path))
        return stats

    def rms(a, b, label):
        result = run(label, [str(args.oiiotool), "-v", str(a), str(b), "--diff"])
        found = re.search(r"RMS error\s*=\s*(" + NUMBER + ")", result["output"])
        # OIIO deliberately returns nonzero for unequal images; require its actual metric.
        if result["timed_out"] or result["launch_error"] or not found or not math.isfinite(float(found[1])):
            raise RuntimeError("Actual finite image RMS missing: " + label)
        return float(found[1])

    try:
        receipt.update(renderer_sha256=sha(args.renderer_library), catalog_sha256=sha(args.catalog),
                       renderer_library=str(args.renderer_library.resolve()),
                       husk_sha256=sha(args.husk), producer_sha256=sha(Path(__file__)),
                       fixture_generator_sha256=sha(Path(__file__).with_name("mx_pattern_fixtures.py")))
        for source, name in ((Path(__file__), "producer.py"),
                             (Path(__file__).with_name("mx_pattern_fixtures.py"), "fixture_generator.py"),
                             (args.catalog, "catalog.json")):
            shutil.copyfile(source, out / name)
        fixture = out / "fixtures"
        generated = run("generate", [str(args.hython), str(Path(__file__).with_name("mx_pattern_fixtures.py")),
                        "--out-dir", str(fixture), "--catalog", str(args.catalog.resolve()),
                        "--samples", str(args.samples)])
        if not succeeded(generated):
            raise RuntimeError("Real USD fixture generation or actual native catalog validation failed")
        manifest = json.loads((fixture / "mx_pattern_manifest.json").read_text())
        # Independent renderer witness, using an unmodified MaterialX graph.
        reference_scene = Path(manifest["native_karma_reference"])
        reference_image = out / "native_karma_noise.exr"; reference_image.unlink(missing_ok=True)
        env["HOUDINI_USER_PREF_DIR"] = str(out / "karma_prefs" / "houdini__HVER__")
        native = run("native_karma_noise", [str(args.husk), "-R", "BRAY_HdKarma", "-j", "2",
                     "-p", str(args.samples), "--lock-random", "17", "-r", "64", "64",
                     "-o", str(reference_image), str(reference_scene)])
        if not succeeded(native) or not reference_image.is_file():
            raise RuntimeError("Independent native Karma CPU noise witness did not render")
        native_stats = statistics(reference_image)
        if max(native_stats["StdDev"][:3]) < .05:
            raise RuntimeError("Independent Karma noise witness lacks the required spatial distribution")
        receipt["native_karma_reference"] = dict(renderer="BRAY_HdKarma CPU", returncode=native["returncode"],
            scene_sha256=sha(reference_scene), image_sha256=sha(reference_image),
            stats=native_stats, samples=args.samples, seed=17)
        backends = list(dict.fromkeys(args.backend or ["SVM", "OSL"]))
        receipt["skipped_backends"] = sorted({"SVM", "OSL"} - set(backends))
        images = {}
        for backend in backends:
            directory = out / backend; directory.mkdir(exist_ok=True)
            env.update(CYCLES_USE_OSL="1" if backend == "OSL" else "0",
                       HOUDINI_USER_PREF_DIR=str(directory / "prefs" / "houdini__HVER__"))
            for case in manifest["cases"]:
                image = directory / (case["id"] + ".exr"); image.unlink(missing_ok=True)
                result = run(backend + "_" + case["id"], [str(args.husk), "-R", "HdCyclesPlugin", "-j", "2",
                             "-o", str(image), case["path"]])
                text = result["output"]
                observed = set(re.findall(r"HDCYCLES_NATIVE_NODE_DIAGNOSTICS[^\r\n]*cyclesType=(\S+) backend=" + backend, text))
                missing = set(case["expected_nodes"]) - observed
                rejected = re.search(r"HDCYCLES_(?:MATERIAL_REJECTED|SHADER_FALLBACK|OSL_FALLBACK|RENDER_ERROR)|"
                                     r"Could not (?:create node|find parameter)|unsupported.*shader", text, re.I)
                active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\S+) shading=(\S+)", text)
                loaded = re.findall(r"HDCYCLES_GPU_DIAGNOSTICS plugin_library path=([^\r\n]+)", text)
                same_plugin = loaded and all(Path(p).resolve() == args.renderer_library.resolve() for p in loaded)
                ok = (succeeded(result) and image.is_file() and not missing and not rejected and same_plugin and
                      bool(active) and set(active) == {("CPU", backend)})
                record = dict(id=case["id"], backend=backend, passed=bool(ok),
                              fixture_sha256=sha(Path(case["path"])), missing_backend_nodes=sorted(missing))
                record.update(log_file=result["log_file"], log_sha256=result["log_sha256"])
                if ok:
                    record.update(image_sha256=sha(image), stats=statistics(image))
                    images[backend, case["id"]] = image
                receipt["renders"].append(record)
                print(backend, case["id"], "pass" if ok else "fail", flush=True)
            for index, comparison in enumerate(manifest["comparisons"]):
                a, b = comparison["actual"], comparison["reference"]
                error = rms(images[backend, a], images[backend, b], f"{backend}_comparison{index}")
                low, high = comparison["minimum_rms"], comparison["maximum_rms"]
                receipt["checks"].append(dict(backend=backend, **comparison, rms=error,
                    passed=(low is None or error > low) and (high is None or error < high)))
            for condition in manifest["conditions"]:
                stats = statistics(images[backend, condition["case"]])
                mean, variation = sum(stats["Avg"][:3]) / 3, max(stats["StdDev"][:3])
                ok = (("minimum_mean" not in condition or mean > condition["minimum_mean"]) and
                      ("maximum_mean" not in condition or mean < condition["maximum_mean"]) and
                      ("minimum_stddev" not in condition or variation > condition["minimum_stddev"]))
                receipt["checks"].append(dict(backend=backend, **condition, mean=mean,
                                               stddev=variation, passed=ok))
            for case in ("noise_perlin3", "noise_materialx"):
                error = rms(images[backend, case], reference_image, backend + "_karma_" + case)
                receipt["checks"].append(dict(backend=backend, id=case,
                    kind="independent native Karma MaterialX noise witness", rms=error,
                    maximum_rms=.003, passed=error < .003))
        if set(backends) == {"SVM", "OSL"}:
            for case in manifest["cases"]:
                error = rms(images["SVM", case["id"]], images["OSL", case["id"]], "cross_" + case["id"])
                limit = .025 if case["id"].startswith("hex_") else .003
                receipt["checks"].append(dict(id=case["id"], kind="actual SVM/OSL image agreement",
                                               rms=error, maximum_rms=limit, passed=error < limit))
        passed = (len(receipt["renders"]) == len(manifest["cases"]) * len(backends) and
                  bool(receipt["checks"]) and all(v["passed"] for v in receipt["renders"] + receipt["checks"]))
        receipt["status"] = "pass" if passed and not receipt["skipped_backends"] else "partial" if passed else "fail"
    except Exception as error:
        receipt["error"] = str(error)
    try:
        if "renderer_sha256" in receipt and (sha(args.renderer_library) != receipt["renderer_sha256"] or
                                             sha(args.catalog) != receipt["catalog_sha256"]):
            receipt.update(status="fail", error="Packaged renderer or actual catalog changed during qualification")
    except OSError as error:
        receipt.update(status="fail", error="Packaged evidence became unavailable: " + str(error))
    (out / "gate_mx_patterns.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return 0 if receipt["status"] in ("pass", "partial") else 1


if __name__ == "__main__":
    raise SystemExit(main())
