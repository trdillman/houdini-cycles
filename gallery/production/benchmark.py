#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run unchanged 4K gallery contracts on an explicitly supplied native package."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "harness"))
from metal_telemetry import configure_metal_telemetry, metal_telemetry_context
sys.path.insert(0, str(REPO / "tests" / "e2e_viewport"))
from vram_tracker import sample_pid_tree


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_identity(root):
    files = [{"path": p.relative_to(root).as_posix(), "sha256": sha256(p), "bytes": p.stat().st_size}
             for p in sorted(root.rglob("*")) if p.is_file()]
    if not files:
        raise ValueError("Candidate package is empty")
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return {"root": str(root), "tree_sha256": hashlib.sha256(encoded).hexdigest(), "files": files}


def loaded_modules(pid):
    """Observe loaded renderer identity; requested search paths are insufficient."""
    if sys.platform.startswith("linux"):
        try:
            return sorted({line.split(None, 5)[5].removesuffix(" (deleted)").strip()
                           for line in Path(f"/proc/{pid}/maps").read_text().splitlines()
                           if len(line.split(None, 5)) == 6 and "hdcycles" in line.lower()})
        except OSError:
            return []
    if os.name != "nt":
        return []
    from ctypes import wintypes
    class Module(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("GlblcntUsage", wintypes.DWORD),
                    ("ProccntUsage", wintypes.DWORD), ("modBaseAddr", ctypes.c_void_p),
                    ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
                    ("szModule", wintypes.WCHAR * 256), ("szExePath", wintypes.WCHAR * 260)]
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Module)]
    api.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Module)]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = api.CreateToolhelp32Snapshot(0x08 | 0x10, pid)
    if handle in (0, ctypes.c_void_p(-1).value):
        return []
    result = []
    try:
        entry = Module()
        entry.dwSize = ctypes.sizeof(Module)
        ok = api.Module32FirstW(handle, ctypes.byref(entry))
        while ok:
            if "hdcycles" in entry.szModule.lower():
                result.append(entry.szExePath)
            ok = api.Module32NextW(handle, ctypes.byref(entry))
    finally:
        api.CloseHandle(handle)
    return result


def validate_trial(trial, package, device):
    errors = []
    if trial["exit_code"] != 0:
        errors.append("native renderer exited unsuccessfully")
    if not trial["exr_exists"] or not trial["image_is_4k"] or not trial["nonconstant_rgb"]:
        errors.append("missing, non-4K or constant render output")
    if trial.get("image_stats", {}).get("all_components_finite") is not True:
        errors.append("native image statistics failed or not every component is finite")
    if device not in trial["active_backends"]:
        errors.append("requested backend not observed in native renderer diagnostics")
    if any(backend not in {device, "MULTI"} for backend in trial["active_backends"]):
        errors.append("unexpected backend/fallback observed")
    measured = [p for p in trial["vram"] if p.get("available") and p.get("dedicated_mb", 0) > 0]
    if len(measured) < 3:
        errors.append("insufficient positive per-PID resident/dedicated VRAM observations")
    modules = trial["loaded_modules"]
    if not modules or any(not Path(p).resolve().is_relative_to(package) for p in modules):
        errors.append("loaded hdCycles module was absent or outside candidate package")
    return errors


def run_trial(args, scene_root, trial_index, identity):
    scene = json.loads((scene_root / "scene.json").read_text(encoding="utf-8"))
    for asset in scene["assets"]:
        if sha256(scene_root / asset["path"]) != asset["sha256"]:
            raise ValueError("Generated scene changed after qualification: " + asset["path"])
    if scene["resolution"] != [3840, 2160]:
        raise ValueError("The benchmark contract requires 3840x2160")
    out = args.output / scene["scene"] / f"trial-{trial_index:02d}"
    out.mkdir(parents=True, exist_ok=False)
    exr, png = out / "hero.exr", out / "hero.png"
    command = [str(args.hfs / "bin" / ("husk.exe" if os.name == "nt" else "husk")),
               "-R", "HdCyclesPlugin", "--gpu", "-s", scene["settings"], "-f", "1",
               "-r", "3840", "2160", "-o", str(exr), str(scene_root / "scene.usdc")]
    env = os.environ.copy()
    env.update(CYCLES_DEVICE=args.device, HDCYCLES_GPU_DIAGNOSTICS="1")
    env.pop("HC_GALLERY_PRELOAD_PROBE_ONLY", None)
    package_json = list(args.package_dir.glob("cycles.json"))
    if not package_json:
        raise ValueError("Pass staged package root containing cycles.json")
    env["HOUDINI_PACKAGE_DIR"] = str(args.package_dir)
    configure_metal_telemetry(env, out)
    if scene["scene"] == "07_live_cop":
        command.extend(["--prerender-script", str(Path(__file__).with_name("cop_preload.py"))])
        env["HC_GALLERY_COP_HIP"] = str(scene_root / "live_cop.hip")
        env["HC_GALLERY_COP_PRELOAD_RECEIPT"] = str(out / "cop_preload.json")
        env["HDCYCLES_TEXTURE_CACHE_DIR"] = str(out / "cop_cache")
    samples, modules = [], set()
    with metal_telemetry_context(env), tempfile.TemporaryDirectory(prefix="hc-gallery-prefs-") as prefs:
        env["HOUDINI_USER_PREF_DIR"] = str(Path(prefs) / "houdini__HVER__")
        with (out / "husk.log").open("w", encoding="utf-8") as log:
            started = time.perf_counter()
            process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
            timed_out = False
            while process.poll() is None:
                if time.perf_counter() - started > args.timeout:
                    process.kill()  # Only this runner's owned subprocess.
                    timed_out = True
                    break
                samples.append(sample_pid_tree(process.pid, f"trial-{trial_index}"))
                modules.update(loaded_modules(process.pid))
                time.sleep(.25)
            code = process.wait()
            elapsed = time.perf_counter() - started
    text = (out / "husk.log").read_text(encoding="utf-8", errors="replace")
    backends = sorted(set(re.findall(r"HDCYCLES_ACTIVE_RENDER backend=([A-Z0-9_]+)", text)))
    tool = args.hfs / "bin" / ("hoiiotool.exe" if os.name == "nt" else "hoiiotool")
    stats = subprocess.run([str(tool), "--info", "-v", "--stats", str(exr)], capture_output=True, text=True, check=False) if exr.is_file() else None
    info = (stats.stdout + stats.stderr) if stats else ""
    from native_gate_artifacts import image_statistics
    image_stats = image_statistics(info, stats.returncode if stats else None)
    (out / "image_info.log").write_text(info, encoding="utf-8")
    # Require variation in RGB, not just a nonzero alpha channel.
    ranges = re.search(r"Stats Min:\s*([^\r\n]+).*?Stats Max:\s*([^\r\n]+)", info, re.S)
    nonconstant = False
    if ranges:
        numbers = lambda line: [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", line)[:3]]
        low, high = numbers(ranges[1]), numbers(ranges[2])
        nonconstant = len(low) == len(high) == 3 and any(b - a > .001 for a, b in zip(low, high))
    trial = {"schema": 1, "scene": scene["scene"], "trial": trial_index, "command": command,
             "pid": process.pid, "exit_code": code, "timed_out": timed_out,
             "elapsed_s": elapsed, "timing_boundary": "husk process start through process exit; excludes generation and PNG export",
             "cache_policy": "fresh process and preference directory; system GPU/kernel/OS caches retained",
             "scene_contract": scene, "package_tree_sha256": identity["tree_sha256"],
             "controlled_environment": {key: env[key] for key in sorted(env)
                                        if key.startswith(("CYCLES_", "HDCYCLES_", "HC_GALLERY_", "HC_METAL_"))
                                        or key in {"HOUDINI_PACKAGE_DIR", "HOUDINI_USER_PREF_DIR"}},
             "loaded_modules": sorted(modules), "active_backends": backends, "vram": samples,
             "exr_exists": exr.is_file(), "image_is_4k": bool(re.search(r"3840\s*x\s*2160", info)),
             "image_stats": image_stats,
             "nonconstant_rgb": nonconstant, "host": platform.platform()}
    trial["errors"] = validate_trial(trial, args.package_dir, args.device)
    if scene["scene"] == "07_live_cop" and "event=materialized_houdini_op_texture" not in text:
        trial["errors"].append("live op: texture materialization not observed in renderer process")
    if not trial["errors"]:
        ocio = args.hfs / "packages/ocio/houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio"
        export = subprocess.run([str(tool), "--colorconfig", str(ocio), str(exr), "--ociodisplay",
                                 "sRGB - Display", "ACES 1.0 - SDR Video", "--clamp:min=0:max=1", "-d", "uint8", "-o", str(png)], capture_output=True, text=True, check=False)
        (out / "png_export.log").write_text(export.stdout + export.stderr, encoding="utf-8")
        if export.returncode or not png.is_file():
            trial["errors"].append("showcase PNG export failed")
    trial["output_hashes"] = {p.name: sha256(p) for p in (exr, png) if p.is_file()}
    trial["loaded_module_hashes"] = {p: sha256(p) for p in modules if Path(p).is_file()}
    expected = {entry["path"]: entry["sha256"] for entry in identity["files"]}
    for module, digest in trial["loaded_module_hashes"].items():
        path = Path(module).resolve()
        if path.is_relative_to(args.package_dir) and expected.get(path.relative_to(args.package_dir).as_posix()) != digest:
            trial["errors"].append("loaded module changed after candidate package hashing")
    trial["verdict"] = "measured" if not trial["errors"] else "failed"
    (out / "receipt.json").write_text(json.dumps(trial, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"scene": scene["scene"], "trial": trial_index, "verdict": trial["verdict"], "elapsed_s": elapsed}), flush=True)
    return trial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--hfs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", choices=["OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"], default="OPTIX")
    parser.add_argument("--scene", default="all")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=7200)
    parser.add_argument("--execute", action="store_true", help="Explicitly launch native GPU renders; coordinate the workstation singleton first")
    args = parser.parse_args()
    if not args.execute:
        parser.error("No render launched: --execute requires the owner's GPU scheduling authorization")
    if args.trials < 3:
        parser.error("Published absolute timing uses at least three independent process trials")
    args.package_dir, args.output = args.package_dir.resolve(), args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    identity = package_identity(args.package_dir)
    (args.output / "package_identity.json").write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
    roots = sorted(p for p in args.assets.resolve().iterdir() if (p / "scene.json").is_file())
    if args.scene != "all":
        roots = [p for p in roots if p.name == args.scene]
    if not roots or (args.scene == "all" and len(roots) != 7):
        raise ValueError("Selected gallery scenes are missing; generate the complete production workloads first")
    trials = [run_trial(args, root, index, identity) for index in range(args.trials) for root in roots]
    summary = []
    for root in roots:
        rows = [t for t in trials if t["scene"] == root.name]
        good = all(not t["errors"] for t in rows)
        times = [t["elapsed_s"] for t in rows]
        summary.append({"scene": root.name, "all_trials_valid": good, "trials": len(rows),
                        "median_s": statistics.median(times) if good else None,
                        "range_s": [min(times), max(times)],
                        "peak_per_pid_dedicated_mb": max((v.get("dedicated_mb", 0) for t in rows for v in t["vram"]), default=None)})
    report = {"schema": 1, "resolution": [3840, 2160], "scenes": summary,
              "claim": "absolute end-to-end timings; no baseline speedup or release budget verdict",
              "package_tree_sha256": identity["tree_sha256"],
              "visual_acceptance": "owner review of exported hero PNGs required"}
    (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0 if all(row["all_trials_valid"] for row in summary) else 1


if __name__ == "__main__":
    raise SystemExit(main())
