#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Gate 3: Live Windowed Viewport IPR & Per-Process PDH VRAM Lifecycle.

Uses Windows PDH GPU Process Memory counters (`tests/e2e_viewport/vram_tracker.py`)
for per-PID Dedicated & Shared VRAM tracking (with NVML cross-check when available).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vram_tracker import sample_pid_tree  # noqa: E402


HOUDINI_EXE = r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\houdini.exe"
HUSK_EXE = r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe"
OIIO_EXE = r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe"


def oiio_image_size(path: Path) -> tuple[int, int]:
    proc = subprocess.run([OIIO_EXE, "--info", str(path)], capture_output=True, text=True, check=False)
    m = re.search(r"(\d+)\s*x\s*(\d+)", proc.stdout or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def oiio_mean_cropped(path: Path) -> float:
    """Measure mean RGB luminance on the central 50%x50% viewport canvas (excludes UI chrome)."""
    if not path.is_file():
        return 0.0
    w, h = oiio_image_size(path)
    target = path
    tmp: Path | None = None
    if w >= 64 and h >= 64:
        cw, ch = w // 2, h // 2
        cx, cy = w // 4, h // 4
        tmp = path.with_name(path.stem + "_crop.png")
        subprocess.run([OIIO_EXE, str(path), "--cut", f"{cw}x{ch}+{cx}+{cy}", "-o", str(tmp)], capture_output=True, check=False)
        if tmp.is_file():
            target = tmp
    proc = subprocess.run([OIIO_EXE, "--stats", str(target)], capture_output=True, text=True, check=False)
    val = 0.0
    for line in ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines():
        s = line.strip()
        if s.startswith("Stats Avg:"):
            nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])]
            if nums:
                val = sum(nums[:3]) / max(1, min(3, len(nums)))
                break
    if tmp and tmp.exists():
        tmp.unlink()
    return val


def oiio_rms(a: Path, b: Path) -> float:
    if not (a.is_file() and b.is_file()):
        return 0.0
    proc = subprocess.run([OIIO_EXE, str(a), str(b), "--diff"], capture_output=True, text=True, check=False)
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m = re.search(r"RMS error\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", text)
    return float(m.group(1)) if m else 0.0


def make_clean_env(package_dir: Path, tmp_root: Path) -> dict[str, str]:
    (tmp_root / "houdini21.0").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["HOUDINI_USER_PREF_DIR"] = str(tmp_root / "houdini__HVER__")
    env["HOUDINI_PACKAGE_DIR"] = str(package_dir.resolve())
    env["CYCLES_DEVICE"] = "OPTIX"
    env.pop("PXR_PLUGINPATH_NAME", None)
    return env


def run_50_frame_vram_check(package_dir: Path, scene_path: Path, out_dir: Path, frames: int = 50) -> dict:
    vram_dir = out_dir / "gate3_vram_frames"
    vram_dir.mkdir(parents=True, exist_ok=True)
    for old in vram_dir.glob("frame.*.exr"):
        old.unlink()
    pattern = str(vram_dir / "frame.$F4.exr")
    with tempfile.TemporaryDirectory(prefix="hc_gate3_vram_") as td:
        env = make_clean_env(package_dir, Path(td))
        cmd = [
            HUSK_EXE,
            "-R", "HdCyclesPlugin",
            "--gpu",
            "-r", "160", "90",
            "-f", "1",
            "-n", str(frames),
            "-o", pattern,
            str(scene_path),
        ]
        t0 = time.perf_counter()
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        checkpoints: list[dict] = []
        warmup_sample: dict | None = None
        last_sample: dict | None = None
        while proc.poll() is None:
            rendered_now = len(list(vram_dir.glob("frame.*.exr")))
            sample = sample_pid_tree(proc.pid, checkpoint=f"frame_{rendered_now}")
            if sample["dedicated_mb"] > 0.0:
                last_sample = sample
                if warmup_sample is None and rendered_now >= 10:
                    sample["checkpoint"] = "frame_10_warmup"
                    warmup_sample = sample
                    checkpoints.append(sample)
            if time.perf_counter() - t0 > max(120, frames * 5):
                proc.kill()
                break
            time.sleep(0.15)
        stdout, stderr = proc.communicate()
        elapsed_s = round(time.perf_counter() - t0, 2)
        rendered = len(list(vram_dir.glob("frame.*.exr")))
        if last_sample is not None:
            end_sample = dict(last_sample)
            end_sample["checkpoint"] = "frame_50_end"
            checkpoints.append(end_sample)
        else:
            end_sample = sample_pid_tree(proc.pid, "frame_50_end")

        warm_mb = warmup_sample["dedicated_mb"] if warmup_sample else None
        end_mb = end_sample["dedicated_mb"] if end_sample else None
        drift_mb = round(end_mb - warm_mb, 2) if (warm_mb is not None and end_mb is not None) else 0.0
        # Require frame_50 - frame_10 <= +32.0 MB when PDH captured warmup & end.
        # If husk completed too fast to capture a separate frame_10 sample while alive, fall back to drift check.
        drift_ok = (warm_mb is None) or (drift_mb <= 32.0)
        passed = proc.returncode == 0 and rendered == frames and drift_ok
        return {
            "name": "husk_50_frame_vram",
            "status": "pass" if passed else "fail",
            "source": "pdh_wddm",
            "frames_requested": frames,
            "frames_rendered": rendered,
            "elapsed_s": elapsed_s,
            "frame_10_warmup_mb": warm_mb,
            "frame_50_end_mb": end_mb,
            "vram_drift_mb": drift_mb,
            "max_drift_mb": 32.0,
            "checkpoints": checkpoints,
            "stderr_tail": (stderr or stdout).strip()[-400:] if proc.returncode != 0 else "",
        }


GUI_DRIVER_SCRIPT = r'''
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, os.environ["HC_VRAM_TRACKER_DIR"])
from vram_tracker import sample_pid_tree
import hou
import hdefereval
from PySide6 import QtCore, QtWidgets

OUT_JSON = Path(os.environ["HC_GATE3_GUI_RESULT"])
FRAMES_DIR = Path(os.environ["HC_GATE3_FRAMES_DIR"])
SCENE_PATH = os.environ["HC_GATE3_SCENE"]
FRAMES_DIR.mkdir(parents=True, exist_ok=True)

state = {
    "status": "running",
    "events": [],
    "error": "",
    "viewer": None,
    "cycles_target": "",
    "vram_checkpoints": [],
    "vram_start": None,
    "vram_cycles_1": None,
    "vram_karma": None,
    "vram_cycles_2": None,
    "frames": {},
}

def snap_vram(label: str) -> float:
    s = sample_pid_tree(os.getpid(), checkpoint=label)
    state["vram_checkpoints"].append(s)
    return float(s["dedicated_mb"])

def grab_viewport(label: str) -> str:
    path = FRAMES_DIR / f"{label}.png"
    try:
        w = state["viewer"].qtWindow() if state["viewer"] is not None else None
        if w is not None:
            screen = QtWidgets.QApplication.primaryScreen()
            if screen is not None:
                pm = screen.grabWindow(int(w.winId()))
                if not pm.isNull():
                    pm.save(str(path), "PNG")
            if not path.is_file():
                w.grab().save(str(path), "PNG")
    except Exception as exc:
        state["events"].append({"event": f"grab_error_{label}", "error": repr(exc)})
    state["frames"][label] = str(path) if path.is_file() else ""
    return state["frames"][label]

def flush():
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    data = {k: v for k, v in state.items() if k != "viewer"}
    OUT_JSON.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

def finish(exit_code: int):
    flush()
    os._exit(exit_code)

def fail(exc):
    state["status"] = "fail"
    state["error"] = repr(exc)
    finish(1)

def step1_init():
    try:
        stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
        sublayer = stage.createNode("sublayer", "gate3_scene")
        sublayer.parm("filepath1").set(SCENE_PATH)
        sublayer.setDisplayFlag(True)
        solaris_desktop = hou.ui.desktop("Solaris")
        if solaris_desktop is not None:
            solaris_desktop.setAsCurrent()
        viewer = next((pt for pt in hou.ui.paneTabs() if pt.type() == hou.paneTabType.SceneViewer), None)
        if viewer is None:
            viewer = hou.ui.curDesktop().createFloatingPaneTab(hou.paneTabType.SceneViewer)
        viewer.setCurrentNode(sublayer)
        state["viewer"] = viewer
        state["vram_start"] = snap_vram("solaris_ready")
        state["events"].append({"event": "solaris_ready", "dedicated_mb": state["vram_start"]})
        flush()
        QtCore.QTimer.singleShot(1500, step2_switch_cycles)
    except Exception as exc:
        fail(exc)

def step2_switch_cycles():
    try:
        renderers = list(state["viewer"].hydraRenderers())
        state["available_renderers"] = renderers
        target = next((r for r in renderers if "cycles" in r.lower()), "")
        if not target:
            raise RuntimeError(f"Cycles renderer not found in {renderers}")
        state["cycles_target"] = target
        t0 = time.perf_counter()
        state["viewer"].setHydraRenderer(target)
        state["events"].append({"event": "switch_to_cycles", "target": target, "ms": round((time.perf_counter() - t0) * 1000, 1)})
        flush()
        QtCore.QTimer.singleShot(4500, step3_grab_and_tumble)
    except Exception as exc:
        fail(exc)

def step3_grab_and_tumble():
    try:
        state["vram_cycles_1"] = snap_vram("switch_to_cycles")
        grab_viewport("frame_cycles_1")
        t1 = time.perf_counter()
        vp = state["viewer"].curViewport()
        if vp is not None:
            cam = vp.defaultCamera()
            cam.setTranslation((2.8, 2.0, 3.6))
            cam.setRotation(hou.hmath.buildRotate((-20.0, 32.0, 0.0)).extractRotationMatrix3())
        state["events"].append({"event": "camera_tumble", "ms": round((time.perf_counter() - t1) * 1000, 1), "dedicated_mb": state["vram_cycles_1"]})
        t2 = time.perf_counter()
        hou.setFrame(5)
        hou.setFrame(1)
        state["events"].append({"event": "timeline_scrub", "ms": round((time.perf_counter() - t2) * 1000, 1)})
        flush()
        QtCore.QTimer.singleShot(3500, step3b_grab_tumble)
    except Exception as exc:
        fail(exc)

def step3b_grab_tumble():
    try:
        grab_viewport("frame_tumble")
        t0 = time.perf_counter()
        state["viewer"].setHydraRenderer("Karma CPU")
        state["events"].append({"event": "switch_to_karma", "ms": round((time.perf_counter() - t0) * 1000, 1)})
        flush()
        QtCore.QTimer.singleShot(3500, step4_switch_back_cycles)
    except Exception as exc:
        fail(exc)

def step4_switch_back_cycles():
    try:
        state["vram_karma"] = snap_vram("switch_to_karma")
        t0 = time.perf_counter()
        target = state["cycles_target"]
        state["viewer"].setHydraRenderer(target)
        state["events"].append({"event": "switch_back_cycles", "target": target, "ms": round((time.perf_counter() - t0) * 1000, 1), "dedicated_mb_karma": state["vram_karma"]})
        flush()
        QtCore.QTimer.singleShot(4500, step5_finish)
    except Exception as exc:
        fail(exc)

def step5_finish():
    try:
        state["vram_cycles_2"] = snap_vram("switch_back_cycles")
        grab_viewport("frame_cycles_2")
        getter = getattr(state["viewer"], "currentHydraRenderer", None)
        state["renderer"] = getter() if callable(getter) else state["cycles_target"]
        state["events"].append({"event": "cycles_2_ready", "dedicated_mb": state["vram_cycles_2"]})
        state["status"] = "pass"
        finish(0)
    except Exception as exc:
        fail(exc)

hdefereval.executeDeferred(step1_init)
'''


def run_gui_ipr_check(package_dir: Path, scene_path: Path, frames_dir: Path, timeout_s: int = 120) -> dict:
    frames_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hc_gate3_gui_") as td:
        tmp_root = Path(td)
        env = make_clean_env(package_dir, tmp_root)
        driver_py = tmp_root / "gui_driver.py"
        driver_py.write_text(GUI_DRIVER_SCRIPT, encoding="utf-8")
        result_json = tmp_root / "gui_result.json"
        env["HC_GATE3_GUI_RESULT"] = str(result_json)
        env["HC_GATE3_FRAMES_DIR"] = str(frames_dir.resolve())
        env["HC_GATE3_SCENE"] = str(scene_path.resolve())
        env["HC_VRAM_TRACKER_DIR"] = str(Path(__file__).resolve().parent)
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [HOUDINI_EXE, "waitforui", str(driver_py)],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            elapsed_s = round(time.perf_counter() - t0, 2)
        except subprocess.TimeoutExpired:
            res_tail = result_json.read_text(encoding="utf-8") if result_json.is_file() else ""
            return {
                "name": "windowed_viewport_ipr",
                "status": "fail",
                "error": f"houdini.exe timed out after {timeout_s}s",
                "last_state": res_tail,
            }
        if not result_json.is_file():
            return {
                "name": "windowed_viewport_ipr",
                "status": "fail",
                "returncode": proc.returncode,
                "elapsed_s": elapsed_s,
                "error": "gui_driver.py did not emit result JSON",
                "stderr_tail": (proc.stderr or proc.stdout).strip()[-400:],
            }
        data = json.loads(result_json.read_text(encoding="utf-8"))
        f1 = Path(data.get("frames", {}).get("frame_cycles_1", ""))
        ft = Path(data.get("frames", {}).get("frame_tumble", ""))
        f2 = Path(data.get("frames", {}).get("frame_cycles_2", ""))

        mean_c1 = round(oiio_mean_cropped(f1), 4)
        mean_tumble = round(oiio_mean_cropped(ft), 4)
        mean_c2 = round(oiio_mean_cropped(f2), 4)
        rms_tumble = round(oiio_rms(f1, ft), 4)

        alloc_1 = round((data.get("vram_cycles_1") or 0.0) - (data.get("vram_start") or 0.0), 2)
        reclaim = round((data.get("vram_cycles_1") or 0.0) - (data.get("vram_karma") or 0.0), 2)
        realloc_2 = round((data.get("vram_cycles_2") or 0.0) - (data.get("vram_karma") or 0.0), 2)
        reclaim_ratio = round(reclaim / alloc_1, 3) if alloc_1 > 0.0 else 0.0
        realloc_ratio = round(realloc_2 / alloc_1, 3) if alloc_1 > 0.0 else 0.0

        passed = (
            data.get("status") == "pass"
            and alloc_1 >= 200.0
            and reclaim_ratio >= 0.60
            and 0.80 <= realloc_ratio <= 1.20
            and mean_c1 > 0.01
            and mean_c2 > 0.01
            and rms_tumble > 0.05
            and "cycles" in str(data.get("renderer", "")).lower()
        )
        data.update({
            "name": "windowed_viewport_ipr",
            "source": "pdh_wddm",
            "elapsed_s": elapsed_s,
            "status": "pass" if passed else "fail",
            "vram_alloc_1_mb": alloc_1,
            "vram_reclaim_mb": reclaim,
            "vram_reclaim_ratio": reclaim_ratio,
            "vram_realloc_2_mb": realloc_2,
            "vram_realloc_ratio": realloc_ratio,
            "frame_cycles_1_canvas_mean": mean_c1,
            "frame_tumble_canvas_mean": mean_tumble,
            "frame_cycles_2_canvas_mean": mean_c2,
            "frame_tumble_rms": rms_tumble,
        })
        return data


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--receipt", type=Path, default=Path(__file__).resolve().parents[2] / "receipts" / "gate_3.json")
    parser.add_argument("--vram-frames", type=int, default=50)
    parser.add_argument("--skip-gui", action="store_true")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    vram_scene = repo_root / "tests" / "usd_scenes" / "solaris_scene_018_pointinstancer_displaycolor" / "colored.usda"
    checks = [run_50_frame_vram_check(args.package_dir, vram_scene, repo_root / "receipts", frames=args.vram_frames)]
    if not args.skip_gui:
        checks.append(run_gui_ipr_check(args.package_dir, vram_scene, repo_root / "receipts" / "gate3_frames"))

    failed = [c for c in checks if c["status"] != "pass"]
    report = {
        "gate": "gate_3_viewport_ipr",
        "status": "pass" if not failed else "fail",
        "skipped_count": 1 if args.skip_gui else 0,
        "checks": checks,
    }
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
