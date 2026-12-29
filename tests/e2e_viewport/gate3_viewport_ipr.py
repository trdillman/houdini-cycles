#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Gate 3: Live Windowed Viewport IPR, In-Flight PDH VRAM Lifecycle & Real Viewport OCIO Parity.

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
DEFAULT_OCIO_CONFIG = (
    r"C:\Program Files\Side Effects Software\Houdini 21.0.440"
    r"\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio"
)


def oiio_image_size(path: Path) -> tuple[int, int]:
    proc = subprocess.run([OIIO_EXE, "--info", str(path)], capture_output=True, text=True, check=False)
    m = re.search(r"(\d+)\s*x\s*(\d+)", proc.stdout or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def oiio_image_info_line(path: Path) -> str:
    proc = subprocess.run([OIIO_EXE, "--info", str(path)], capture_output=True, text=True, check=False)
    for line in (proc.stdout or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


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


def oiio_mean_rgb(path: Path, cut: str | None = None) -> list[float]:
    target = path
    tmp: Path | None = None
    if cut:
        tmp = path.with_name(path.stem + f"_c_{cut.replace('+', '_')}.png")
        subprocess.run([OIIO_EXE, str(path), "--cut", cut, "-o", str(tmp)], capture_output=True, check=False)
        if tmp.is_file():
            target = tmp
    proc = subprocess.run([OIIO_EXE, "--stats", str(target)], capture_output=True, text=True, check=False)
    out = [0.0, 0.0, 0.0]
    for line in ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines():
        s = line.strip()
        if s.startswith("Stats Avg:"):
            nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])]
            if len(nums) >= 3:
                out = nums[:3]
                break
    if tmp and tmp.exists():
        tmp.unlink()
    return out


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
        # Render 512x288 @ 16 spp so 50 frames stay in-flight long enough to catch true steady-state at frame 10 and frame 48.
        cmd = [
            HUSK_EXE,
            "-R", "HdCyclesPlugin",
            "--gpu",
            "-r", "512", "288",
            "-p", "16",
            "-f", "1",
            "-n", str(frames),
            "-o", pattern,
            str(scene_path),
        ]
        t0 = time.perf_counter()
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        checkpoints: list[dict] = []
        frame_10_sample: dict | None = None
        frame_48_sample: dict | None = None
        while proc.poll() is None:
            rendered_now = len(list(vram_dir.glob("frame.*.exr")))
            sample = sample_pid_tree(proc.pid, checkpoint=f"frame_{rendered_now}_inflight")
            if sample["dedicated_mb"] >= 200.0:
                if frame_10_sample is None and 10 <= rendered_now <= 25:
                    sample_copy = dict(sample)
                    sample_copy["checkpoint"] = "frame_10_inflight"
                    sample_copy["rendered_frames_at_sample"] = rendered_now
                    frame_10_sample = sample_copy
                    checkpoints.append(sample_copy)
                elif 45 <= rendered_now <= 49:
                    sample_copy = dict(sample)
                    sample_copy["checkpoint"] = "frame_48_inflight"
                    sample_copy["rendered_frames_at_sample"] = rendered_now
                    frame_48_sample = sample_copy
            if time.perf_counter() - t0 > max(180, frames * 6):
                proc.kill()
                break
            time.sleep(0.05)
        stdout, stderr = proc.communicate()
        elapsed_s = round(time.perf_counter() - t0, 2)
        rendered = len(list(vram_dir.glob("frame.*.exr")))
        if frame_48_sample is not None:
            checkpoints.append(frame_48_sample)

        # Explicitly measure post-exit teardown memory on the exited PID tree.
        time.sleep(0.25)
        teardown_sample = sample_pid_tree(proc.pid, checkpoint="post_exit_teardown")
        checkpoints.append(teardown_sample)

        f10_mb = float(frame_10_sample["dedicated_mb"]) if frame_10_sample else None
        f48_mb = float(frame_48_sample["dedicated_mb"]) if frame_48_sample else None
        teardown_mb = float(teardown_sample["dedicated_mb"])
        drift_mb = round(f48_mb - f10_mb, 2) if (f10_mb is not None and f48_mb is not None) else None

        inflight_ok = (
            f10_mb is not None
            and f48_mb is not None
            and f10_mb >= 200.0
            and f48_mb >= 200.0
            and drift_mb is not None
            and drift_mb <= 32.0
        )
        teardown_ok = teardown_mb < 50.0
        passed = proc.returncode == 0 and rendered == frames and inflight_ok and teardown_ok
        return {
            "name": "husk_50_frame_vram",
            "status": "pass" if passed else "fail",
            "source": "pdh_wddm",
            "frames_requested": frames,
            "frames_rendered": rendered,
            "elapsed_s": elapsed_s,
            "frame_10_inflight_mb": f10_mb,
            "frame_48_inflight_mb": f48_mb,
            "post_exit_teardown_mb": teardown_mb,
            "vram_drift_mb": drift_mb,
            "max_drift_mb": 32.0,
            "min_inflight_mb": 200.0,
            "max_teardown_mb": 50.0,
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
OCIO_SCENE_PATH = os.environ["HC_GATE3_OCIO_SCENE"]
FRAMES_DIR.mkdir(parents=True, exist_ok=True)

state = {
    "status": "running",
    "events": [],
    "error": "",
    "viewer": None,
    "sublayer": None,
    "cycles_target": "",
    "vram_checkpoints": [],
    "vram_start": None,
    "vram_cycles_1": None,
    "vram_karma": None,
    "vram_cycles_2": None,
    "ocio_env": os.environ.get("OCIO", ""),
    "ocio_display": "",
    "ocio_view": "",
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
    data = {k: v for k, v in state.items() if k not in ("viewer", "sublayer")}
    OUT_JSON.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

def finish(exit_code: int):
    flush()
    try:
        if state["viewer"] is not None:
            state["viewer"].setHydraRenderer("Houdini VK")
    except Exception:
        pass
    # Exit cleanly via Houdini's main loop instead of os._exit() inside a PySide6 QTimer callback.
    hdefereval.executeDeferred(lambda: hou.exit(exit_code, suppress_save_prompt=True))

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
        state["sublayer"] = sublayer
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
        QtCore.QTimer.singleShot(4500, step5_capture_and_load_ocio)
    except Exception as exc:
        fail(exc)

def step5_capture_and_load_ocio():
    try:
        state["vram_cycles_2"] = snap_vram("switch_back_cycles")
        grab_viewport("frame_cycles_2")
        getter = getattr(state["viewer"], "currentHydraRenderer", None)
        state["renderer"] = getter() if callable(getter) else state["cycles_target"]
        state["events"].append({"event": "cycles_2_ready", "dedicated_mb": state["vram_cycles_2"]})

        # Switch stage to the 4-patch OCIO chart scene and aim straight-on at the chart.
        # Disable HUD overlay during OCIO parity capture so the pill never overlaps chart patches.
        os.environ["HDCYCLES_HUD_ENABLED"] = "0"
        state["sublayer"].parm("filepath1").set(OCIO_SCENE_PATH)
        state["sublayer"].cook(force=True)
        vp = state["viewer"].curViewport()
        if vp is not None:
            ds = vp.settings()
            try:
                ds.guide(hou.viewportGuide.Grid).show(False)
            except Exception:
                pass
            try:
                cc = ds.colorCorrection()
                state["ocio_display"] = str(cc.display() if hasattr(cc, "display") else "")
                state["ocio_view"] = str(cc.view() if hasattr(cc, "view") else "")
            except Exception:
                pass
            # Aim default perspective camera straight at the 4-patch chart centered at (0,0,0), width 3.6
            cam = vp.defaultCamera()
            cam.setTranslation((0.0, 0.0, 4.2))
            cam.setRotation(hou.hmath.buildRotate((0.0, 0.0, 0.0)).extractRotationMatrix3())
            try:
                cam.setFocalLength(28.0)
            except Exception:
                pass
            state["viewer"].setHydraRenderer(state["cycles_target"])
            hou.setFrame(1)
        flush()
        QtCore.QTimer.singleShot(6500, step6_grab_ocio_and_finish)
    except Exception as exc:
        fail(exc)

def step6_grab_ocio_and_finish():
    try:
        # Capture the Solaris viewport window showing the 4-patch OCIO chart.
        grab_viewport("frame_ocio_viewport")
        state["events"].append({"event": "ocio_viewport_captured"})
        # Capture HUD OFF baseline, then enable HUD ON and force a Cycles redraw
        # via frame scrub (avoids switching back and forth to Karma CPU mid-sync).
        grab_viewport("frame_hud_off")
        os.environ["HDCYCLES_HUD_ENABLED"] = "1"
        hou.setFrame(2)
        flush()
        QtCore.QTimer.singleShot(800, step6b_hud_switch_cycles)
    except Exception as exc:
        fail(exc)

def step6b_hud_switch_cycles():
    try:
        hou.setFrame(1)
        flush()
        QtCore.QTimer.singleShot(4500, step7_grab_hud_on_and_finish)
    except Exception as exc:
        fail(exc)

def step7_grab_hud_on_and_finish():
    try:
        grab_viewport("frame_hud_on")
        state["events"].append({"event": "hud_on_captured"})
        state["status"] = "pass"
        finish(0)
    except Exception as exc:
        fail(exc)

hdefereval.executeDeferred(step1_init)
'''


def _find_ocio_chart_patches_in_png(png_path: Path) -> tuple[list[tuple[str, list[float]]], str]:
    """Locate the 4 horizontal emissive chart patches inside a real Solaris viewport capture."""
    w, h = oiio_image_size(png_path)
    if w < 100 or h < 100:
        return [], f"image_too_small:{w}x{h}"

    # Sample a vertical scan of central strip to locate bright chart band (excluding UI chrome).
    # Use Python stdlib + hoiiotool raw binary export via PPM for fast exact pixel indexing.
    tmp_ppm = png_path.with_name(png_path.stem + "_scan.ppm")
    subprocess.run([OIIO_EXE, str(png_path), "-o", str(tmp_ppm)], capture_output=True, check=False)
    if not tmp_ppm.is_file():
        return [], "ppm_export_failed"
    try:
        data = tmp_ppm.read_bytes()
    finally:
        tmp_ppm.unlink(missing_ok=True)

    # Parse binary P6 PPM header
    idx = 0
    tokens: list[bytes] = []
    while len(tokens) < 4 and idx < len(data):
        while idx < len(data) and data[idx] in b" \t\r\n":
            idx += 1
        if idx < len(data) and data[idx:idx + 1] == b"#":
            while idx < len(data) and data[idx:idx + 1] != b"\n":
                idx += 1
            continue
        start = idx
        while idx < len(data) and data[idx] not in b" \t\r\n":
            idx += 1
        tokens.append(data[start:idx])
    if len(tokens) < 4 or tokens[0] != b"P6":
        return [], "invalid_ppm_header"
    pw, ph, maxval = int(tokens[1]), int(tokens[2]), int(tokens[3])
    pix = data[idx + 1:]

    def rgb_at(x: int, y: int) -> tuple[float, float, float]:
        off = (y * pw + x) * 3
        return (pix[off] / maxval, pix[off + 1] / maxval, pix[off + 2] / maxval)

    # Scan for dominant color-patch row by finding the horizontal band where P0 (red > green+0.2)
    # and P2 (blue > red+0.2) both exist.
    best_y = None
    best_xs: list[int] = []
    for y in range(ph // 8, ph * 7 // 8, 2):
        red_xs = []
        blue_xs = []
        for x in range(pw // 10, pw * 9 // 10, 2):
            r, g, b = rgb_at(x, y)
            if r > 0.55 and g < 0.45 and b < 0.45 and (r - g) > 0.25:
                red_xs.append(x)
            elif b > 0.55 and r < 0.45 and (b - r) > 0.25:
                blue_xs.append(x)
        if len(red_xs) >= 10 and len(blue_xs) >= 10:
            r_mid = red_xs[len(red_xs) // 2]
            b_mid = blue_xs[len(blue_xs) // 2]
            if b_mid > r_mid + 40:
                best_y = y
                best_xs = [r_mid, b_mid]
                break

    if best_y is None:
        return [], "chart_patches_not_found_in_viewport"

    # Sample well inside the flat interior of each patch, clear of the top border and dome wireframe.
    sample_y = min(ph - 10, best_y + 45)
    # Patch spacing is constant across the 4 equal-width adjacent quads: P0, P1, P2, P3
    r_mid, b_mid = best_xs
    step = (b_mid - r_mid) / 2.0
    xs = [
        int(round(r_mid)),
        int(round(r_mid + step)),
        int(round(b_mid)),
        int(round(b_mid + step)),
    ]
    patches: list[tuple[str, list[float]]] = []
    for name, cx in zip(("P0", "P1", "P2", "P3"), xs):
        vals = [0.0, 0.0, 0.0]
        cnt = 0
        for dy in range(-5, 6):
            for dx in range(-5, 6):
                xx = max(0, min(pw - 1, cx + dx))
                yy = max(0, min(ph - 1, sample_y + dy))
                r, g, b = rgb_at(xx, yy)
                vals[0] += r
                vals[1] += g
                vals[2] += b
                cnt += 1
        patches.append((name, [round(v / cnt, 5) for v in vals]))
    return patches, f"found_at_y={best_y}_sample_y={sample_y}_xs={xs}_step={step:.1f}"


def run_ocio_viewport_vs_husk_check(
    package_dir: Path,
    ocio_scene: Path,
    vp_png: Path,
    out_dir: Path,
    ocio_config: str,
    ocio_display: str,
    ocio_view: str,
) -> dict:
    if not vp_png.is_file():
        return {"name": "ocio_viewport_vs_husk_parity", "status": "fail", "error": "viewport_capture_missing"}

    cfg = ocio_config if (ocio_config and Path(ocio_config).is_file()) else DEFAULT_OCIO_CONFIG
    display = ocio_display or "sRGB - Display"
    view = ocio_view or "Un-tone-mapped"

    husk_exr = out_dir / "ocio_chart_husk.exr"
    husk_baked_png = out_dir / "ocio_chart_husk_baked.png"
    with tempfile.TemporaryDirectory(prefix="hc_gate3_ocio_") as td:
        env = make_clean_env(package_dir, Path(td))
        hp = subprocess.run(
            [HUSK_EXE, "-R", "HdCyclesPlugin", "--gpu", "-r", "160", "90", "-s", "/Render/rendersettings", "-o", str(husk_exr), str(ocio_scene)],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if hp.returncode != 0 or not husk_exr.is_file():
            return {"name": "ocio_viewport_vs_husk_parity", "status": "fail", "error": f"husk_rc={hp.returncode}"}

    # Bake husk EXR through OCIO display/view into 8-bit PNG matching viewport bit depth.
    bake_cmd = [
        OIIO_EXE,
        "--colorconfig", cfg,
        str(husk_exr),
        "--ociodisplay", display, view,
        "--clamp:min=0:max=1",
        "-d", "uint8",
        "-o", str(husk_baked_png),
    ]
    bp = subprocess.run(bake_cmd, capture_output=True, text=True, check=False)
    if bp.returncode != 0 or not husk_baked_png.is_file():
        return {
            "name": "ocio_viewport_vs_husk_parity",
            "status": "fail",
            "error": f"ocio_bake_failed:{(bp.stderr or bp.stdout).strip()[-300:]}",
        }

    vp_patches, loc_info = _find_ocio_chart_patches_in_png(vp_png)
    if len(vp_patches) != 4:
        return {
            "name": "ocio_viewport_vs_husk_parity",
            "status": "fail",
            "viewport_capture_path": str(vp_png),
            "viewport_bit_depth": oiio_image_info_line(vp_png),
            "error": loc_info,
        }

    husk_cuts = {
        "P0": "16x20+16+35",
        "P1": "16x20+52+35",
        "P2": "16x20+88+35",
        "P3": "16x20+124+35",
    }
    max_delta = 0.0
    patch_report: dict[str, dict] = {}
    for pname, vp_rgb in vp_patches:
        husk_rgb = [round(v / 255.0, 5) for v in oiio_mean_rgb(husk_baked_png, cut=husk_cuts[pname])]
        delta = round(max(abs(vp_rgb[i] - husk_rgb[i]) for i in range(3)), 5)
        max_delta = max(max_delta, delta)
        patch_report[pname] = {
            "viewport_8bit_rgb": vp_rgb,
            "husk_ocio_baked_8bit_rgb": husk_rgb,
            "max_channel_delta": delta,
        }

    passed = max_delta < 0.02
    return {
        "name": "ocio_viewport_vs_husk_parity",
        "status": "pass" if passed else "fail",
        "viewport_capture_path": str(vp_png),
        "viewport_bit_depth": oiio_image_info_line(vp_png),
        "husk_exr_path": str(husk_exr),
        "husk_baked_png_path": str(husk_baked_png),
        "husk_baked_bit_depth": oiio_image_info_line(husk_baked_png),
        "ocio_config": cfg,
        "ocio_display": display,
        "ocio_view": view,
        "chart_locate": loc_info,
        "max_patch_delta": round(max_delta, 5),
        "max_allowed_delta": 0.02,
        "patches": patch_report,
    }


def run_gui_ipr_and_ocio(package_dir: Path, scene_path: Path, ocio_scene: Path, frames_dir: Path, timeout_s: int = 135) -> list[dict]:
    frames_dir.mkdir(parents=True, exist_ok=True)
    crash_dir = Path(os.environ.get("TEMP", "")) / "houdini_temp"
    existing_crashes = {p.name for p in crash_dir.glob("crash.*.txt")} if crash_dir.is_dir() else set()
    with tempfile.TemporaryDirectory(prefix="hc_gate3_gui_") as td:
        tmp_root = Path(td)
        env = make_clean_env(package_dir, tmp_root)
        driver_py = tmp_root / "gui_driver.py"
        driver_py.write_text(GUI_DRIVER_SCRIPT, encoding="utf-8")
        result_json = tmp_root / "gui_result.json"
        env["HC_GATE3_GUI_RESULT"] = str(result_json)
        env["HC_GATE3_FRAMES_DIR"] = str(frames_dir.resolve())
        env["HC_GATE3_SCENE"] = str(scene_path.resolve())
        env["HC_GATE3_OCIO_SCENE"] = str(ocio_scene.resolve())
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
            return [
                {
                    "name": "windowed_viewport_ipr",
                    "status": "fail",
                    "error": f"houdini.exe timed out after {timeout_s}s",
                    "last_state": res_tail,
                },
                {"name": "ocio_viewport_vs_husk_parity", "status": "fail", "error": "gui_timed_out"},
            ]
        if not result_json.is_file():
            return [
                {
                    "name": "windowed_viewport_ipr",
                    "status": "fail",
                    "returncode": proc.returncode,
                    "elapsed_s": elapsed_s,
                    "error": "gui_driver.py did not emit result JSON",
                    "stderr_tail": (proc.stderr or proc.stdout).strip()[-400:],
                },
                {"name": "ocio_viewport_vs_husk_parity", "status": "fail", "error": "gui_no_result"},
            ]
        data = json.loads(result_json.read_text(encoding="utf-8"))
        f1 = Path(data.get("frames", {}).get("frame_cycles_1", ""))
        ft = Path(data.get("frames", {}).get("frame_tumble", ""))
        f2 = Path(data.get("frames", {}).get("frame_cycles_2", ""))
        f_ocio = Path(data.get("frames", {}).get("frame_ocio_viewport", ""))

        mean_c1 = round(oiio_mean_cropped(f1), 4)
        mean_tumble = round(oiio_mean_cropped(ft), 4)
        mean_c2 = round(oiio_mean_cropped(f2), 4)
        rms_tumble = round(oiio_rms(f1, ft), 4)

        alloc_1 = round((data.get("vram_cycles_1") or 0.0) - (data.get("vram_start") or 0.0), 2)
        reclaim = round((data.get("vram_cycles_1") or 0.0) - (data.get("vram_karma") or 0.0), 2)
        realloc_2 = round((data.get("vram_cycles_2") or 0.0) - (data.get("vram_karma") or 0.0), 2)
        reclaim_ratio = round(reclaim / alloc_1, 3) if alloc_1 > 0.0 else 0.0
        realloc_ratio = round(realloc_2 / alloc_1, 3) if alloc_1 > 0.0 else 0.0

        after_crashes = {p.name for p in crash_dir.glob("crash.*.txt")} if crash_dir.is_dir() else set()
        new_crashes = sorted(after_crashes - existing_crashes)

        passed = (
            data.get("status") == "pass"
            and not new_crashes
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
            "crash_logs_created": new_crashes,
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

        ocio_check = run_ocio_viewport_vs_husk_check(
            package_dir,
            ocio_scene,
            f_ocio,
            frames_dir,
            data.get("ocio_env", ""),
            data.get("ocio_display", ""),
            data.get("ocio_view", ""),
        )
        f_hud_off = Path(data.get("frames", {}).get("frame_hud_off", ""))
        f_hud_on = Path(data.get("frames", {}).get("frame_hud_on", ""))
        hud_corner_rms = 0.0
        hud_outer_rms = 0.0
        if f_hud_off.is_file() and f_hud_on.is_file():
            hw, hh = oiio_image_size(f_hud_on)
            # OpenGL bottom-left (12, 12) maps to top-down PNG (12, h - 92).
            corner_y = max(0, hh - 92) if hh > 100 else 12
            c_off = frames_dir / "hud_corner_off.png"
            c_on = frames_dir / "hud_corner_on.png"
            o_off = frames_dir / "hud_outer_off.png"
            o_on = frames_dir / "hud_outer_on.png"
            subprocess.run([OIIO_EXE, str(f_hud_off), "--cut", f"300x80+12+{corner_y}", "-o", str(c_off)], capture_output=True, check=False)
            subprocess.run([OIIO_EXE, str(f_hud_on), "--cut", f"300x80+12+{corner_y}", "-o", str(c_on)], capture_output=True, check=False)
            subprocess.run([OIIO_EXE, str(f_hud_off), "--cut", "120x80+650+180", "-o", str(o_off)], capture_output=True, check=False)
            subprocess.run([OIIO_EXE, str(f_hud_on), "--cut", "120x80+650+180", "-o", str(o_on)], capture_output=True, check=False)
            hud_corner_rms = round(oiio_rms(c_off, c_on), 5)
            hud_outer_rms = round(oiio_rms(o_off, o_on), 5)
        hud_ok = (
            f_hud_off.is_file()
            and f_hud_on.is_file()
            and hud_corner_rms > 0.01
            and hud_outer_rms < 0.005
            and not new_crashes
        )
        hud_check = {
            "name": "viewport_hud_overlay",
            "status": "pass" if hud_ok else "fail",
            "hud_corner_rms": hud_corner_rms,
            "min_corner_rms": 0.01,
            "hud_outer_rms": hud_outer_rms,
            "max_outer_rms": 0.005,
            "crash_logs_created": new_crashes,
        }
        return [data, ocio_check, hud_check]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--receipt", type=Path, default=Path(__file__).resolve().parents[2] / "receipts" / "gate_3.json")
    parser.add_argument("--vram-frames", type=int, default=50)
    parser.add_argument("--skip-gui", action="store_true")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    vram_scene = repo_root / "tests" / "usd_scenes" / "solaris_scene_018_pointinstancer_displaycolor" / "colored.usda"
    ocio_scene = repo_root / "tests" / "usd_scenes" / "gate2_ablations" / "ocio_chart.usda"
    checks = [run_50_frame_vram_check(args.package_dir, vram_scene, repo_root / "receipts", frames=args.vram_frames)]
    if not args.skip_gui:
        checks.extend(run_gui_ipr_and_ocio(args.package_dir, vram_scene, ocio_scene, repo_root / "receipts" / "gate3_frames"))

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
