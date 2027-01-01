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
import signal
import subprocess
import time


def run_owned(command: list[str], env: dict[str, str], timeout: float) -> dict:
    """Bound this invocation and terminate only its owned process tree on timeout."""
    started = time.monotonic()
    options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
               else {"start_new_session": True})
    try:
        process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, **options)
    except OSError as error:
        return dict(returncode=None, timed_out=False, output=str(error), launch_error=True,
                    elapsed_seconds=time.monotonic() - started)
    timed_out = False
    cleanup = None
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if os.name == "nt":
            # The PID belongs to the Popen created above. Never kill by image name.
            try:
                stopped = subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                                         capture_output=True, text=True, timeout=15)
                cleanup = dict(returncode=stopped.returncode,
                               output=stopped.stdout + stopped.stderr)
            except (OSError, subprocess.TimeoutExpired) as error:
                cleanup = dict(error=str(error))
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        # Bound pipe collection too: an unexpected inherited pipe cannot hang qualification.
        try:
            output, _ = process.communicate(timeout=15)
        except subprocess.TimeoutExpired as error:
            process.kill()
            partial = error.output or b""
            output = partial.decode(errors="replace") if isinstance(partial, bytes) else partial
            process.stdout.close()
            process.wait(timeout=15)
    return dict(returncode=process.returncode, timed_out=timed_out, output=output,
                launch_error=False, cleanup=cleanup, elapsed_seconds=time.monotonic() - started)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-src", type=Path, required=True)
    parser.add_argument("--oslc", type=Path, required=True)
    parser.add_argument("--svm-exe", type=Path)
    parser.add_argument("--osl-exe", type=Path)
    parser.add_argument("--compile-only", action="store_true",
                        help="Compile the four actual shaders as a CTest setup fixture")
    parser.add_argument("--timeout", type=float, default=180,
                        help="Maximum seconds per compiler/test invocation (default: 180)")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--dependency-dir", type=Path, action="append", default=[])
    args = parser.parse_args()
    if not 0 < args.timeout <= 1800:
        parser.error("--timeout must be greater than zero and at most 1800")
    if not args.compile_only and (args.svm_exe is None or args.osl_exe is None):
        parser.error("--svm-exe and --osl-exe are required unless --compile-only is used")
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

    def run(name: str, command: list[str]) -> dict:
        result = run_owned(command, env, args.timeout)
        (out / (name + ".log")).write_text(result["output"], encoding="utf-8")
        jobs.append(dict(name=name, command=command,
                         **{key: value for key, value in result.items() if key != "output"}))
        return result

    def passed(result: dict) -> bool:
        return result["returncode"] == 0 and not result["timed_out"] and not result["launch_error"]

    succeeded = True
    for name in ("node_mx_noise", "node_mx_flake", "node_mx_hextile", "node_geometry"):
        source, compiled = shaders / (name + ".osl"), out / (name + ".oso")
        # A previous successful artifact must never mask an unsuccessful current compiler.
        compiled.unlink(missing_ok=True)
        result = run(name, [str(args.oslc.resolve()), "-I" + str(shaders), "-o", str(compiled), str(source)])
        succeeded &= passed(result) and compiled.is_file()
        files[name] = dict(source_sha256=sha(source) if source.is_file() else None,
                           compiled_sha256=sha(compiled)
                           if passed(result) and compiled.is_file() else None)
    metrics = {}
    if succeeded and not args.compile_only:
        svm = run("svm", [str(args.svm_exe.resolve())])
        osl = run("osl", [str(args.osl_exe.resolve()), str(out)])
        metrics = {name: float(value) for name, value in re.findall(
            r"OSL/SVM (.*?) max_error=([\d.eE+-]+)", osl["output"])}
        succeeded &= passed(svm) and passed(osl) and len(metrics) == 11
        succeeded &= "4 native MaterialX pattern kernel groups passed" in svm["output"]
        succeeded &= "4 native MaterialX pattern kernel groups passed" in osl["output"]
    receipt = dict(kind="actual OSL shader compilation" if args.compile_only
                   else "actual native SVM and OSL CPU execution", passed=bool(succeeded),
                   gpu_execution=False, jobs=jobs, comparison_max_errors=metrics, files=files,
                   oslc_sha256=sha(args.oslc) if args.oslc.is_file() else None,
                   svm_exe_sha256=sha(args.svm_exe) if args.svm_exe and args.svm_exe.is_file() else None,
                   osl_exe_sha256=sha(args.osl_exe) if args.osl_exe and args.osl_exe.is_file() else None,
                   limits="Native numeric execution; packaged Hydra/material translation and images remain separate gates")
    receipt_name = "mx_pattern_shader_compile_receipt.json" if args.compile_only else "native_mx_pattern_receipt.json"
    (out / receipt_name).write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"passed": receipt["passed"], "comparison_max_errors": metrics}))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
