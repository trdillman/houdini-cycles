#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compile actual pattern OSL shaders and execute native SVM/OSL CPU contracts."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-src", type=Path, required=True)
    parser.add_argument("--oslc", type=Path, required=True)
    parser.add_argument("--svm-exe", type=Path, required=True)
    parser.add_argument("--osl-exe", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--dependency-dir", type=Path, action="append", default=[])
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    temporary = out / "tmp"
    temporary.mkdir(exist_ok=True)
    env = os.environ.copy()
    env.update(TEMP=str(temporary), TMP=str(temporary))
    env["PATH"] = os.pathsep.join(str(p.resolve()) for p in
                                  [args.oslc.parent, *args.dependency_dir]) + os.pathsep + env.get("PATH", "")
    shaders = args.engine_src.resolve() / "kernel" / "osl" / "shaders"
    jobs, files = [], {}

    def run(name: str, command: list[str]) -> subprocess.CompletedProcess:
        process = subprocess.run(command, env=env, capture_output=True, text=True, timeout=180)
        (out / (name + ".log")).write_text(process.stdout + "\n" + process.stderr)
        jobs.append(dict(name=name, command=command, returncode=process.returncode))
        return process

    succeeded = True
    for name in ("node_mx_noise", "node_mx_flake", "node_mx_hextile", "node_geometry"):
        source, compiled = shaders / (name + ".osl"), out / (name + ".oso")
        result = run(name, [str(args.oslc.resolve()), "-I" + str(shaders), "-o", str(compiled), str(source)])
        succeeded &= result.returncode == 0 and compiled.is_file()
        files[name] = dict(source_sha256=sha(source), compiled_sha256=sha(compiled)
                           if result.returncode == 0 and compiled.is_file() else None)
    metrics = {}
    if succeeded:
        svm = run("svm", [str(args.svm_exe.resolve())])
        osl = run("osl", [str(args.osl_exe.resolve()), str(out)])
        metrics = {name: float(value) for name, value in re.findall(
            r"OSL/SVM (.*?) max_error=([\d.eE+-]+)", osl.stdout)}
        succeeded &= svm.returncode == 0 and osl.returncode == 0 and len(metrics) == 11
        succeeded &= "4 native MaterialX pattern kernel groups passed" in svm.stdout
        succeeded &= "4 native MaterialX pattern kernel groups passed" in osl.stdout
    receipt = dict(kind="actual native SVM and OSL CPU execution", passed=bool(succeeded),
                   gpu_execution=False, jobs=jobs, comparison_max_errors=metrics, files=files,
                   oslc_sha256=sha(args.oslc), svm_exe_sha256=sha(args.svm_exe),
                   osl_exe_sha256=sha(args.osl_exe),
                   limits="Native numeric execution; packaged Hydra/material translation and images remain separate gates")
    (out / "native_mx_pattern_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"passed": receipt["passed"], "comparison_max_errors": metrics}))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
