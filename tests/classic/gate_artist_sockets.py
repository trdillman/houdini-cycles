#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run genuine generated-HDA -> HDK -> classic CPU/SVM artist socket witnesses."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from classic_artist_socket_qualification import CASES, artifact_errors, pixel_checks
from native_image_evidence import clean_process, read_exr, sha

SPEC = importlib.util.spec_from_file_location("classic_owned_runner", ROOT / "tools/run_native_mx_pattern_contracts.py")
RUNNER = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(RUNNER)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", required=True, type=Path)
    parser.add_argument("--renderer-library", required=True, type=Path,
                        help="The actual packaged classic HDK ROP DLL, not the Hydra DLL")
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--hython", type=Path,
                        default=Path("C:/Program Files/Side Effects Software/Houdini 21.0.440/bin/hython.exe"))
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    if not 0 < args.timeout <= 1800:
        parser.error("Use positive --timeout at most 1800 seconds per owned process")
    out = args.out_dir.resolve(); out.mkdir(parents=True, exist_ok=True)
    receipt = dict(schema="cycles_houdini.classic_artist_sockets.v1", status="fail", gpu_execution=False,
                   profile="classic CPU/SVM", renders=[], checks={},
                   trace_semantics="all 32 UINT bits are extracted; native physical trace sets remain 31-bit")
    try:
        fixture = Path(__file__).with_name("artist_socket_fixture.py")
        shutil.copyfile(__file__, out / "producer.py"); shutil.copyfile(fixture, out / "fixture.py")
        shutil.copyfile(args.catalog, out / "catalog.json")
        receipt.update(producer_sha256=sha(out / "producer.py"), fixture_sha256=sha(out / "fixture.py"),
                       catalog_sha256=sha(out / "catalog.json"), hython_sha256=sha(args.hython),
                       renderer_library=str(args.renderer_library.resolve()), renderer_sha256=sha(args.renderer_library))
        images = {}
        for case in CASES:
            target = out / case; target.mkdir(exist_ok=True)
            temporary = target / "tmp"; temporary.mkdir(exist_ok=True)
            env = os.environ.copy()
            env.update(HOUDINI_PACKAGE_DIR=str(args.package_dir.resolve()), CYCLES_DEVICE="CPU",
                       PYTHONDONTWRITEBYTECODE="1",
                       CYCLES_USE_OSL="0", HDCYCLES_CLASSIC_SOCKET_DIAGNOSTICS="1",
                       HOUDINI_USER_PREF_DIR=str(target / "prefs/houdini__HVER__"),
                       TEMP=str(temporary), TMP=str(temporary), HOUDINI_TEMP_DIR=str(temporary))
            env.pop("PXR_PLUGINPATH_NAME", None); env.pop("CYCLES_DEVICE_ID", None)
            command = [str(args.hython), str(fixture), "--case", case,
                       "--package-dir", str(args.package_dir.resolve()),
                       "--renderer-library", receipt["renderer_library"], "--catalog", str(args.catalog.resolve()),
                       "--out-dir", str(target)]
            job = RUNNER.run_owned(command, env, args.timeout)
            (target / "render.log").write_text(job.pop("output"), encoding="utf-8")
            job.update(command=command, log_file=case + "/render.log", log_sha256=sha(target / "render.log"))
            render = dict(case=case, job=job, passed=False)
            receipt["renders"].append(render)
            if not clean_process(job):
                raise RuntimeError("Actual classic fixture failed/crashed/timed out: " + case)
            record = json.loads((target / "fixture_receipt.json").read_bytes())
            render["fixture_receipt_sha256"] = sha(target / "fixture_receipt.json")
            if record["status"] != "pass":
                raise RuntimeError("Actual public classic ROP fixture failed: " + case)
            retained = out / "definitions"; retained.mkdir(exist_ok=True)
            for definition in record["definitions"]:
                path = Path(definition["path"])
                if sha(path) != definition["sha256"]:
                    raise RuntimeError("Generated HDA changed during actual render")
                destination = retained / definition["sha256"]
                if not destination.exists():
                    shutil.copyfile(path, destination)
            images[case] = read_exr(target / "image.exr", layer="Combined")
            render["passed"] = True
            print("Retained classic CPU/SVM " + case, flush=True)
        if sha(args.renderer_library) != receipt["renderer_sha256"]:
            raise RuntimeError("Actual classic HDK module changed during qualification")
        receipt["checks"] = pixel_checks(images)
        receipt["status"] = "pass" if all(receipt["checks"].values()) else "fail"
        if receipt["status"] == "pass":
            errors = artifact_errors(receipt, out)
            if errors:
                receipt.update(status="fail", artifact_errors=errors)
    except Exception as error:
        receipt["error"] = str(error)
    (out / "classic_artist_socket_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
