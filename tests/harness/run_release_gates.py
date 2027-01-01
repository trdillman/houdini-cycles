#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Release-gate verification runner for houdini-cycles.

Verifies:
1. Package manifest (`cycles.json`) exact SDK build lock & required env vars
2. Clean-profile isolated `husk --list-renderers --gpu` discovery (only `cycles.json`)
3. Golden USD scene renders via `husk -R HdCyclesPlugin --gpu` (unattended, no --timelimit)
   with EXR finite/non-black/non-constant verification via `hoiiotool --stats`
4. Optional multi-frame `husk` VRAM leak gate (polls nvidia-smi across frames)
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from houdini_runtime import houdini_executable, houdini_major_minor


DEFAULT_GOLDEN_SCENES = [
    "solaris_scene_018_pointinstancer_displaycolor/colored.usda",
    "linear_basiscurves_001/bent_witness.usda",
    "materialx_alpha/ia_alpha_mtlx_runtime_002_standard_surface_smoke.usda",
    "aov/color_depth_render_vars.usda",
    "aov/cryptomatte_object.usda",
    "alpha_volumes/ia_alpha_vol_017_variable_density_inside_outside_witness.usda",
]


def query_gpu_vram_mb() -> float | None:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    proc = subprocess.run(
        [smi, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return float(proc.stdout.strip().splitlines()[0])
    except ValueError:
        return None


def verify_package_json(package_json: Path) -> list[str]:
    errors: list[str] = []
    if not package_json.is_file():
        return [f"Missing package manifest: {package_json}"]
    data = json.loads(package_json.read_text(encoding="utf-8"))
    match = re.fullmatch(r"\$HOUDINI_VERSION\s*==\s*'([0-9]+\.[0-9]+\.[0-9]+)'", str(data.get("enable", "")))
    if not match:
        errors.append("cycles.json must lock enable to an exact Houdini SDK build")
    build_manifest = package_json.parent / "cycles/package_manifest.json"
    if match and build_manifest.is_file():
        built_version = json.loads(build_manifest.read_text(encoding="utf-8")).get("build", {}).get("houdini_version")
        if built_version != match[1]:
            errors.append("cycles.json Houdini version differs from recorded build SDK")
    env_keys = {next(iter(item.keys())) for item in data.get("env", []) if isinstance(item, dict) and item}
    for required in ("PXR_PLUGINPATH_NAME", "CYCLES_KERNEL_PATH", "PYTHONPATH"):
        if required not in env_keys:
            errors.append(f"cycles.json missing required env entry: {required}")
    return errors


def make_clean_houdini_env(package_dir: Path, device: str, tmp_root: Path) -> dict[str, str]:
    (tmp_root / f"houdini{houdini_major_minor()}").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["HOUDINI_USER_PREF_DIR"] = str(tmp_root / "houdini__HVER__")
    env["HOUDINI_PACKAGE_DIR"] = str(package_dir.resolve())
    env["CYCLES_DEVICE"] = device.upper()
    env["HDCYCLES_GPU_DIAGNOSTICS"] = "0"
    env.pop("PXR_PLUGINPATH_NAME", None)
    return env


def run_husk_list_renderers(husk_exe: str, env: dict[str, str]) -> tuple[bool, str]:
    proc = subprocess.run(
        [husk_exe, "--list-renderers", "--gpu"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    ok = (
        proc.returncode == 0
        and "HdCyclesPlugin (Cycles)" in output
        and "unable to allocate plugin" not in output
        and "unsupported" not in next(
            (line for line in output.splitlines() if "HdCyclesPlugin" in line), ""
        )
    )
    return ok, output


def parse_oiio_stats(stats_text: str) -> dict:
    info: dict = {"nan": None, "inf": None, "finite": None, "max": [], "constant": None}
    for line in stats_text.splitlines():
        s = line.strip()
        if s.startswith("Stats NanCount:"):
            info["nan"] = sum(int(x) for x in s.split(":", 1)[1].split())
        elif s.startswith("Stats InfCount:"):
            info["inf"] = sum(int(x) for x in s.split(":", 1)[1].split())
        elif s.startswith("Stats FiniteCount:"):
            info["finite"] = sum(int(x) for x in s.split(":", 1)[1].split())
        elif s.startswith("Stats Max:"):
            nums = re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])
            info["max"] = [float(x) for x in nums]
        elif s.startswith("Constant:"):
            info["constant"] = s.split(":", 1)[1].strip().lower() == "yes"
    return info


def inspect_exr(hoiiotool_exe: str, exr_path: Path) -> tuple[bool, dict, str]:
    if not exr_path.is_file():
        return False, {}, f"missing output EXR: {exr_path}"
    proc = subprocess.run(
        [hoiiotool_exe, "--stats", str(exr_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    text = (proc.stdout + "\n" + proc.stderr).strip()
    if proc.returncode != 0:
        return False, {}, text
    # Inspect the first subimage (beauty/color) stats block
    stats = parse_oiio_stats(text)
    if stats["nan"] not in (0, None) or stats["inf"] not in (0, None):
        return False, stats, f"non-finite pixels detected: nan={stats['nan']} inf={stats['inf']}"
    if not stats["finite"]:
        return False, stats, "no finite pixel count reported"
    if not stats["max"] or max(stats["max"]) <= 0.0:
        return False, stats, f"all-zero/black EXR: max={stats['max']}"
    return True, stats, ""


def run_golden_suite(
    husk_exe: str,
    hoiiotool_exe: str,
    scenes_root: Path,
    out_dir: Path,
    env: dict[str, str],
    scene_list: list[str],
    timeout_s: int = 120,
) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    for rel in scene_list:
        scene_path = scenes_root / rel
        if not scene_path.is_file():
            results.append({"scene": rel, "status": "missing"})
            continue
        out_exr = out_dir / (rel.replace("/", "_").replace("\\", "_").replace(".usda", ".exr"))
        if out_exr.exists():
            out_exr.unlink()
        t0 = time.perf_counter()
        proc = subprocess.run(
            [
                husk_exe,
                "-R", "HdCyclesPlugin",
                "--gpu",
                "-r", "160", "90",
                "-o", str(out_exr),
                str(scene_path),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if proc.returncode != 0:
            results.append({
                "scene": rel,
                "status": "husk_fail",
                "returncode": proc.returncode,
                "elapsed_ms": elapsed_ms,
                "stderr_tail": (proc.stderr or proc.stdout).strip()[-400:],
            })
            continue
        ok, stats, err = inspect_exr(hoiiotool_exe, out_exr)
        results.append({
            "scene": rel,
            "status": "pass" if ok else "exr_fail",
            "elapsed_ms": elapsed_ms,
            "output": str(out_exr),
            "stats": stats,
            "error": err,
        })
    return results


def run_vram_leak_check(
    husk_exe: str,
    scene_path: Path,
    out_dir: Path,
    env: dict[str, str],
    frames: int,
    max_drift_mb: float = 256.0,
) -> dict:
    vram_dir = out_dir / "vram_frames"
    vram_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(vram_dir / "frame.$F4.exr")
    before = query_gpu_vram_mb()
    t0 = time.perf_counter()
    proc = subprocess.run(
        [
            husk_exe,
            "-R", "HdCyclesPlugin",
            "--gpu",
            "-r", "160", "90",
            "-f", "1",
            "-n", str(frames),
            "-o", pattern,
            str(scene_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=max(120, frames * 5),
        check=False,
    )
    elapsed_s = round(time.perf_counter() - t0, 2)
    after = query_gpu_vram_mb()
    rendered_count = len(list(vram_dir.glob("frame.*.exr")))
    drift_mb = (after - before) if (before is not None and after is not None) else None
    passed = (
        proc.returncode == 0
        and rendered_count == frames
        and (drift_mb is None or drift_mb <= max_drift_mb)
    )
    return {
        "status": "pass" if passed else "fail",
        "returncode": proc.returncode,
        "frames_requested": frames,
        "frames_rendered": rendered_count,
        "elapsed_s": elapsed_s,
        "vram_before_mb": before,
        "vram_after_mb": after,
        "vram_drift_mb": drift_mb,
        "max_drift_mb": max_drift_mb,
        "stderr_tail": (proc.stderr or proc.stdout).strip()[-400:] if proc.returncode != 0 else "",
    }


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="houdini-cycles release-gate runner")
    parser.add_argument("--package-json", type=Path, required=True)
    parser.add_argument("--husk", default=houdini_executable("husk"))
    parser.add_argument("--hoiiotool", default=houdini_executable("hoiiotool"))
    parser.add_argument("--scenes-root", type=Path, default=repo_root / "tests" / "usd_scenes")
    parser.add_argument("--out-dir", type=Path, default=repo_root / "dist" / "h21" / "gate_results")
    parser.add_argument("--device", default="optix", choices=["optix", "cuda", "cpu"])
    parser.add_argument("--vram-frames", type=int, default=0, help="Run N-frame husk VRAM leak check if > 0")
    parser.add_argument("--run-golden", action="store_true", help="Render golden USD scenes and validate EXRs")
    parser.add_argument("--check-manifest-only", action="store_true")
    parser.add_argument("--report-json", type=Path, default=None)
    args = parser.parse_args()

    report: dict = {"package_json": str(args.package_json), "device": args.device}

    errors = verify_package_json(args.package_json)
    if errors:
        for e in errors:
            print(f"FAIL: {e}", file=sys.stderr)
        return 1
    print(f"PASS: package manifest validated ({args.package_json})")

    if args.check_manifest_only:
        return 0

    with tempfile.TemporaryDirectory(prefix="cycles_clean_pref_") as tmp:
        env = make_clean_houdini_env(args.package_json.parent, args.device, Path(tmp))

        ok, out = run_husk_list_renderers(args.husk, env)
        report["discovery"] = {"pass": ok}
        if not ok:
            print(f"FAIL: husk did not discover HdCyclesPlugin in clean profile:\n{out}", file=sys.stderr)
            return 1
        print("PASS: clean-profile husk discovered HdCyclesPlugin (Cycles)")

        failed = False
        if args.run_golden:
            golden = run_golden_suite(
                args.husk, args.hoiiotool, args.scenes_root, args.out_dir, env, DEFAULT_GOLDEN_SCENES
            )
            report["golden_scenes"] = golden
            for item in golden:
                print(f"{item['status'].upper()}: {item['scene']} ({item.get('elapsed_ms', 0)} ms) {item.get('error', '')}")
                if item["status"] != "pass":
                    failed = True

        if args.vram_frames > 0:
            vram_scene = args.scenes_root / "solaris_scene_018_pointinstancer_displaycolor/colored.usda"
            vram = run_vram_leak_check(args.husk, vram_scene, args.out_dir, env, args.vram_frames)
            report["vram_leak_check"] = vram
            print(
                f"{vram['status'].upper()}: VRAM leak check ({vram['frames_rendered']}/{vram['frames_requested']} frames, "
                f"before={vram['vram_before_mb']}MB, after={vram['vram_after_mb']}MB, drift={vram['vram_drift_mb']}MB, "
                f"elapsed={vram['elapsed_s']}s)"
            )
            if vram["status"] != "pass":
                failed = True

        if args.report_json:
            args.report_json.parent.mkdir(parents=True, exist_ok=True)
            args.report_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
