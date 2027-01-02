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


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
from houdini_runtime import executable_name, gpu_backend, houdini_executable, houdini_major_minor, ocio_config

HOUDINI_EXE = houdini_executable("houdini")
HUSK_EXE = houdini_executable("husk")
OIIO_EXE = houdini_executable("hoiiotool")
DEFAULT_OCIO_CONFIG = ocio_config()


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
    (tmp_root / f"houdini{houdini_major_minor()}").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["HOUDINI_USER_PREF_DIR"] = str(tmp_root / "houdini__HVER__")
    env["HOUDINI_PACKAGE_DIR"] = str(package_dir.resolve())
    env["CYCLES_DEVICE"] = gpu_backend()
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
            "--restart-delegate", "0",
            "-r", "512", "288",
            "-p", "16",
            "-f", "1",
            "-n", str(frames),
            "-o", pattern,
            str(scene_path),
        ]
        t0 = time.perf_counter()
        log_path = vram_dir / "husk_vram.log"
        log_f = open(log_path, "w", encoding="utf-8", errors="replace")
        proc = subprocess.Popen(cmd, env=env, stdout=log_f, stderr=subprocess.STDOUT, text=True)
        checkpoints: list[dict] = []
        frame_10_sample: dict | None = None
        frame_48_sample: dict | None = None
        while proc.poll() is None:
            rendered_now = len(list(vram_dir.glob("frame.*.exr")))
            sample = sample_pid_tree(proc.pid, checkpoint=f"frame_{rendered_now}_inflight")
            if sample.get("available", False) and sample["dedicated_mb"] >= 200.0:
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
        proc.wait()
        log_f.close()
        stderr = log_path.read_text(encoding="utf-8", errors="replace")
        stdout = ""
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
        teardown_ok = teardown_sample.get("available", False) and teardown_mb < 50.0
        passed = proc.returncode == 0 and rendered == frames and inflight_ok and teardown_ok
        return {
            "name": "husk_50_frame_vram",
            "status": "pass" if passed else "fail",
            "source": frame_10_sample["source"] if frame_10_sample else "unavailable",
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
import json, os, re, sys, time
from pathlib import Path
sys.path.insert(0, os.environ["HC_VRAM_TRACKER_DIR"])
from vram_tracker import sample_pid_tree
import hou
import hdefereval
from PySide6 import QtCore, QtWidgets

OUT_JSON = Path(os.environ["HC_GATE3_GUI_RESULT"])
FRAMES_DIR = Path(os.environ["HC_GATE3_FRAMES_DIR"])
SCENE_PATH = os.environ["HC_GATE3_SCENE"]
HUD_SCENES = json.loads(os.environ["HC_GATE3_HUD_SCENES"])
DISPLAY_TRACE = Path(os.environ["HDCYCLES_IPR_DISPLAY_DIAG_FILE"])
FRAMES_DIR.mkdir(parents=True, exist_ok=True)

state = {
    "status": "running",
    "effective_delegate_cache": hou.getenv("HOUDINI_ACTIVE_RENDER_DELEGATE_COUNT"),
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
    "hud_telemetry": {},
}

def mark_display_trace() -> int:
    return DISPLAY_TRACE.stat().st_size if DISPLAY_TRACE.is_file() else 0

def read_display_trace(offset: int) -> str:
    if not DISPLAY_TRACE.is_file():
        return ""
    with DISPLAY_TRACE.open("rb") as stream:
        stream.seek(offset)
        return stream.read().decode("utf-8", errors="replace")

def snap_vram(label: str) -> float:
    s = sample_pid_tree(os.getpid(), checkpoint=label)
    state["vram_checkpoints"].append(s)
    if not s.get("available", False):
        raise RuntimeError("Per-process GPU memory telemetry is unavailable: " + str(s))
    return float(s["dedicated_mb"])

def grab_viewport(label: str) -> str:
    path = FRAMES_DIR / f"{label}.png"
    path.unlink(missing_ok=True)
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
        from cycles_houdini.solaris_primary_ux import switch_to_cycles_solaris
        switched = switch_to_cycles_solaris()
        if not switched["switched_viewports"] or state["viewer"].currentHydraRenderer() != target:
            raise RuntimeError(f"Shelf did not activate {target}: {switched}")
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
        offset = mark_display_trace()
        state["viewer"].setHydraRenderer(target)
        state["events"].append({"event": "switch_back_cycles", "target": target, "ms": round((time.perf_counter() - t0) * 1000, 1), "dedicated_mb_karma": state["vram_karma"]})
        flush()
        deadline = time.monotonic() + 30.0
        QtCore.QTimer.singleShot(1500, lambda: wait_for_cycles_2_ready(offset, deadline))
    except Exception as exc:
        fail(exc)

def wait_for_cycles_2_ready(offset: int, deadline: float):
    try:
        draws = read_display_trace(offset).count("event=display_driver_draw_enter")
        if draws >= 2 or time.monotonic() >= deadline:
            QtCore.QTimer.singleShot(1000, step5_capture_and_load_ocio)
            return
        QtCore.QTimer.singleShot(500, lambda: wait_for_cycles_2_ready(offset, deadline))
    except Exception as exc:
        fail(exc)

def step5_capture_and_load_ocio():
    try:
        state["vram_cycles_2"] = snap_vram("switch_back_cycles")
        grab_viewport("frame_cycles_2")
        getter = getattr(state["viewer"], "currentHydraRenderer", None)
        state["renderer"] = getter() if callable(getter) else state["cycles_target"]
        state["events"].append({"event": "cycles_2_ready", "dedicated_mb": state["vram_cycles_2"]})

        # The chart's active RenderSettings disables the HUD for OCIO parity.
        state["sublayer"].parm("filepath1").set(HUD_SCENES["off"])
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
        QtCore.QTimer.singleShot(5500, step5b_mark_hud_off)
    except Exception as exc:
        fail(exc)

def step5b_mark_hud_off():
    try:
        state["hud_off_trace_start"] = mark_display_trace()
        QtCore.QTimer.singleShot(1000, step6_grab_ocio_and_toggle_hud)
    except Exception as exc:
        fail(exc)

def step6_grab_ocio_and_toggle_hud():
    try:
        # Capture the Solaris viewport window showing the 4-patch OCIO chart.
        grab_viewport("frame_ocio_viewport")
        state["events"].append({"event": "ocio_viewport_captured"})
        grab_viewport("frame_hud_off")
        state["hud_off_composites"] = read_display_trace(state["hud_off_trace_start"]).count(
            "event=viewport_hud_composited"
        )
        load_hud_scene(16)
    except Exception as exc:
        fail(exc)

def load_hud_scene(samples: int):
    offset = mark_display_trace()
    state["sublayer"].parm("filepath1").set(HUD_SCENES[str(samples)])
    state["sublayer"].cook(force=True)
    deadline = time.monotonic() + 15.0
    QtCore.QTimer.singleShot(800, lambda: wait_for_hud(samples, offset, deadline))

def wait_for_hud(samples: int, offset: int, deadline: float):
    try:
        snapshots = [
            line for line in read_display_trace(offset).splitlines()
            if "event=viewport_hud_composited " in line
        ]
        complete = re.compile(rf"\bsample={samples} target={samples} percent=100\b")
        if not any(complete.search(line) for line in snapshots) and time.monotonic() < deadline:
            QtCore.QTimer.singleShot(200, lambda: wait_for_hud(samples, offset, deadline))
            return
        state["hud_telemetry"][str(samples)] = snapshots
        grab_viewport(f"frame_hud_{samples}")
        if samples == 16:
            load_hud_scene(32)
            return
        start_cop_op_check()
    except Exception as exc:
        fail(exc)

def start_cop_op_check():
    try:
        cop_scenes = json.loads(os.environ.get("HC_GATE3_COP_SCENES", "{}"))
        if not cop_scenes:
            state["status"] = "pass"
            finish(0)
            return
        geo = hou.node("/obj").createNode("geo", "cycles_cop_test")
        copnet = geo.createNode("copnet", "texture")
        chk = copnet.createNode("checkerboard", "chk")
        state["cop_category"] = chk.type().category().name()
        if state["cop_category"] != "Cop":
            raise RuntimeError("The texture fixture must exercise Copernicus, not legacy COP2")
        # Verify the intentional ABI import resolves to Houdini's own library,
        # rather than a second copy shipped in the plug-in package.
        import ctypes
        if sys.platform == "win32":
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel.GetModuleHandleW.restype = wintypes.HMODULE
            kernel.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
            kernel.GetModuleFileNameW.restype = wintypes.DWORD
            til = kernel.GetModuleHandleW("libTIL.dll")
            resolved = ctypes.create_unicode_buffer(32768)
            if not til or not kernel.GetModuleFileNameW(til, resolved, len(resolved)):
                raise RuntimeError("Houdini's TIL resolver library is not loaded")
            expected = os.path.join(hou.expandString("$HFS"), "bin", "libTIL.dll")
            if not os.path.samefile(resolved.value, expected):
                raise RuntimeError("TIL resolver loaded outside Houdini: " + resolved.value)
            resolved_library = resolved.value
        else:
            loaded = []
            if sys.platform.startswith("linux"):
                for line in Path("/proc/self/maps").read_text().splitlines():
                    fields = line.split(None, 5)
                    if len(fields) == 6 and fields[5].startswith("/"):
                        loaded.append(fields[5].removesuffix(" (deleted)"))
            elif sys.platform == "darwin":
                dyld = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
                dyld._dyld_image_count.restype = ctypes.c_uint32
                dyld._dyld_get_image_name.argtypes = [ctypes.c_uint32]
                dyld._dyld_get_image_name.restype = ctypes.c_char_p
                loaded = [os.fsdecode(dyld._dyld_get_image_name(index)) for index in range(dyld._dyld_image_count())]
            candidates = {os.path.realpath(path) for path in loaded if Path(path).name.startswith(("libTIL.so", "libTIL.dylib", "libTIL."))}
            sdk = Path(hou.expandString("$HFS")).resolve()
            if len(candidates) != 1 or not all(Path(path).is_relative_to(sdk) for path in candidates):
                raise RuntimeError("TIL resolver is absent, duplicated, or outside Houdini: " + str(candidates))
            resolved_library = next(iter(candidates))
        state["cop_resolver_library"] = resolved_library
        chk.cook(force=True)
        state["cop_node_path"] = chk.path()
        state["cop_op_path"] = f"op:{chk.path()}"
        state["events"].append({"event": "cop_node_created", "op_path": state["cop_op_path"]})
        offset = mark_display_trace()
        state["sublayer"].parm("filepath1").set(cop_scenes["off"])
        state["sublayer"].cook(force=True)
        vp = state["viewer"].curViewport()
        if vp is not None:
            cam = vp.defaultCamera()
            cam.setTranslation((0.0, 0.0, 3.0))
            cam.setRotation(hou.hmath.buildRotate((0.0, 0.0, 0.0)).extractRotationMatrix3())
        flush()
        deadline = time.monotonic() + 20.0
        QtCore.QTimer.singleShot(1200, lambda: wait_for_cop_frame("off", cop_scenes, offset, deadline))
    except Exception as exc:
        fail(exc)

def wait_for_cop_frame(mode: str, cop_scenes: dict, offset: int, deadline: float):
    try:
        trace = read_display_trace(offset)
        draws = trace.count("event=display_driver_draw_enter")
        complete = re.search(r"\bsample=8 target=8 percent=100\b", trace) is not None
        files = {p.name for p in Path(os.environ["HDCYCLES_TEXTURE_CACHE_DIR"]).glob("hdcycles_op_*.exr")}
        changed = mode != "changed" or bool(files - set(state["cop_files_before_edit"]))
        if not (draws >= 3 and complete and changed):
            if time.monotonic() >= deadline:
                raise RuntimeError(f"COP {mode} did not finish a fresh texture render")
            QtCore.QTimer.singleShot(200, lambda: wait_for_cop_frame(mode, cop_scenes, offset, deadline))
            return
        grab_viewport(f"frame_cop_op_{mode}")
        state["events"].append({"event": f"cop_op_{mode}_captured", "draws": draws})
        if mode == "off":
            next_offset = mark_display_trace()
            state["sublayer"].parm("filepath1").set(cop_scenes["on"])
            state["sublayer"].cook(force=True)
            flush()
            next_deadline = time.monotonic() + 25.0
            QtCore.QTimer.singleShot(1500, lambda: wait_for_cop_frame("on", cop_scenes, next_offset, next_deadline))
            return
        if mode == "on":
            state["cop_files_before_edit"] = sorted(files)
            node = hou.node(state["cop_node_path"])
            next_offset = mark_display_trace()
            node.parmTuple("even").set((1.0, 0.0, 0.0, 1.0))
            node.parmTuple("odd").set((0.0, 1.0, 0.0, 1.0))
            # Do not change/reload the USD stage. Houdini's COP dependency
            # notification must invalidate the renderer's existing image.
            flush()
            next_deadline = time.monotonic() + 25.0
            QtCore.QTimer.singleShot(500, lambda: wait_for_cop_frame("changed", cop_scenes, next_offset, next_deadline))
            return
        state["status"] = "pass"
        finish(0)
    except Exception as exc:
        fail(exc)

hdefereval.executeDeferred(step1_init)
'''


def _read_png_rgb(png_path: Path) -> tuple[int, int, bytes]:
    """Use Houdini's OIIO to read screenshots without adding a Python imaging dependency."""
    tmp_ppm = png_path.with_name(png_path.stem + "_scan.ppm")
    tmp_ppm.unlink(missing_ok=True)
    subprocess.run(
        [OIIO_EXE, str(png_path), "--ch", "R,G,B", "-d", "uint8", "-o", str(tmp_ppm)],
        capture_output=True, check=True,
    )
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
        raise ValueError("Invalid PPM header")
    pw, ph, maxval = int(tokens[1]), int(tokens[2]), int(tokens[3])
    pix = data[idx + 1:]
    if maxval != 255 or len(pix) != pw * ph * 3:
        raise ValueError("Expected an 8-bit RGB PPM matching the header")
    # Houdini 21 writes PPM scanlines bottom first. Match Qt PNG coordinates.
    stride = pw * 3
    return pw, ph, b"".join(pix[i:i + stride] for i in range(len(pix) - stride, -1, -stride))


def _find_ocio_chart_patches_in_png(png_path: Path) -> tuple[list[tuple[str, list[float]]], str]:
    """Locate the 4 horizontal emissive chart patches inside a real Solaris viewport capture."""
    try:
        pw, ph, pix = _read_png_rgb(png_path)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return [], f"image_read_failed:{error}"
    if pw < 100 or ph < 100:
        return [], f"image_too_small:{pw}x{ph}"

    def rgb_at(x: int, y: int) -> tuple[float, float, float]:
        off = (y * pw + x) * 3
        return (pix[off] / 255, pix[off + 1] / 255, pix[off + 2] / 255)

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


_HUD_GLYPHS = {
    "A": (14, 17, 17, 31, 17, 17, 17),
    "C": (14, 17, 16, 16, 16, 17, 14),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "I": (31, 4, 4, 4, 4, 4, 31),
    "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
    "O": (14, 17, 17, 17, 17, 17, 14),
    "P": (30, 17, 17, 30, 16, 16, 16),
    "S": (15, 16, 16, 14, 1, 1, 30),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "X": (17, 17, 10, 4, 10, 17, 17),
    "Y": (17, 17, 10, 4, 4, 4, 4),
    "1": (4, 12, 4, 4, 4, 4, 14),
    "2": (14, 17, 1, 2, 4, 8, 31),
    "3": (30, 1, 1, 14, 1, 1, 30),
    "6": (14, 16, 16, 30, 17, 17, 14),
    "/": (1, 1, 2, 4, 8, 16, 16),
    "|": (4, 4, 4, 4, 4, 4, 4),
    " ": (0, 0, 0, 0, 0, 0, 0),
}


def _hud_capture_metrics(off_path: Path, on_path: Path, samples: int, geometry: tuple[int, int]) -> dict:
    """Read the displayed sample digits and verify the overlay stays in the corner."""
    try:
        w, h, on = _read_png_rgb(on_path)
        ow, oh, off = _read_png_rgb(off_path)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"error": str(error)}
    if (w, h) != (ow, oh):
        return {"error": "HUD captures have different dimensions"}

    def accent(x: int, y: int) -> bool:
        i = (y * w + x) * 3
        r, g, b = on[i:i + 3]
        return r > 130 and r - g > 24 and g - b > 12 and r - off[i] > 24

    def glyph_score(x: int, y: int, scale: float, message: str) -> float:
        correct = 0
        for column, char in enumerate(message):
            for gy, bits in enumerate(_HUD_GLYPHS[char]):
                for gx in range(5):
                    px = x + round(scale * (column * 12 + gx * 2 + 1))
                    py = y + round(scale * (gy * 2 + 1))
                    i = (py * w + px) * 3
                    rgb = on[i:i + 3]
                    ink = min(rgb) > 140 and max(rgb) - min(rgb) < 55
                    correct += ink == bool(bits & (1 << (4 - gx)))
        return correct / (len(message) * 35)

    def rms(x0: int, y0: int, width: int, height: int) -> float:
        squared = 0
        for y in range(y0, y0 + height):
            start = (y * w + x0) * 3
            end = start + width * 3
            squared += sum((a - b) ** 2 for a, b in zip(on[start:end], off[start:end]))
        return round((squared / (width * height * 3)) ** 0.5 / 255, 5)

    best_score = 0.0
    expected_sample_text = f"SAMPLE {samples}/{samples}"
    hud_w, hud_h = geometry
    for y in range(2, min(h // 3, 180)):
        for x in range(2, min(w // 4, 180)):
            if (not accent(x, y) or accent(x - 1, y) or accent(x, y - 1)
                    or not all(accent(x, y + dy) for dy in (8, 16, 24, 32))):
                continue
            for scale in (1.0, 0.75, 1.25, 1.5, 2.0):
                width, height = round(scale * hud_w), round(scale * hud_h)
                if x + width >= w or y + height >= h:
                    continue
                # Qt capture and the GL target can differ by a device-pixel ratio.
                for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
                    text_x = x + round(12 * scale) + dx
                    title_y = y + round(12 * scale) + dy
                    sample_y = y + round(30 * scale) + dy
                    score = min(glyph_score(text_x, title_y, scale, "CYCLES | OPTIX"),
                                glyph_score(text_x, sample_y, scale, expected_sample_text))
                    best_score = max(score, best_score)
                    if score < 0.92:
                        continue
                    outer_x = max(w // 2, x + width + 12)
                    outer_y = max(h // 4, y + height)
                    outer_width, outer_height = min(120, w - outer_x), min(80, h - outer_y)
                    return {
                        "observed_sample_text": expected_sample_text,
                        "glyph_match": round(score, 5),
                        "corner_xywh": [x, y, width, height],
                        "corner_rms": rms(x, y, width, height),
                        "outer_rms": rms(outer_x, outer_y, outer_width, outer_height)
                        if outer_width > 0 and outer_height > 0 else None,
                    }
    return {"error": "HUD text not found in the viewport corner", "best_glyph_match": round(best_score, 5)}


def _verify_viewport_hud(data: dict, new_crashes: list[str]) -> dict:
    frame_paths = data.get("frames", {})
    off = Path(frame_paths.get("frame_hud_off", ""))
    result = {"name": "viewport_hud_overlay", "status": "fail",
              "off_composites": data.get("hud_off_composites"),
              "crash_logs_created": new_crashes, "captures": {}}
    if not off.is_file():
        result["error"] = "HUD OFF capture is missing"
        return result

    pattern = re.compile(
        r"backend=(\S+) sample=(\d+) target=(\d+) percent=(\d+) elapsed_s=([\d.]+) "
        r"memory_bytes=(\d+) tx_hits=(\d+) tx_misses=(\d+) width=(\d+) height=(\d+) status=(.*)"
    )
    passed = not new_crashes and result["off_composites"] == 0
    for samples in (16, 32):
        capture: dict = {}
        result["captures"][str(samples)] = capture
        for line in data.get("hud_telemetry", {}).get(str(samples), []):
            match = pattern.search(line)
            if not match:
                continue
            backend, sample, target, percent, elapsed, memory, hits, misses, width, height, status = match.groups()
            if (backend == "OPTIX" and int(sample) == samples and int(target) == samples
                    and int(percent) == 100 and float(elapsed) > 0 and int(memory) > 0):
                capture["telemetry"] = {
                    "backend": backend, "sample": int(sample), "target": int(target),
                    "percent": int(percent), "elapsed_s": float(elapsed), "memory_bytes": int(memory),
                    "process_tx_hits": int(hits), "process_tx_misses": int(misses), "status": status,
                }
                capture["pixels"] = _hud_capture_metrics(
                    off, Path(frame_paths.get(f"frame_hud_{samples}", "")), samples, (int(width), int(height))
                )
                break
        pixels = capture.get("pixels", {})
        passed &= (
            bool(capture.get("telemetry"))
            and pixels.get("corner_rms", 0) > 0.01
            and pixels.get("outer_rms") is not None
            and pixels["outer_rms"] < 0.005
        )
    result["status"] = "pass" if passed else "fail"
    return result


def _make_hud_scenes(ocio_scene: Path, temp_dir: Path) -> dict[str, str]:
    source = ocio_scene.read_text(encoding="utf-8")
    sample_setting = "custom int cycles:samples = 8"
    if source.count(sample_setting) != 1:
        raise ValueError("OCIO chart fixture changed its sample setting")
    variants = {}
    for label, samples, enabled in (("off", 16, "false"), ("16", 16, "true"), ("32", 32, "true")):
        path = temp_dir / f"hud_{label}.usda"
        path.write_text(source.replace(sample_setting, "\n        ".join((
            f"custom int cycles:samples = {samples}",
            "custom int cycles:seed = 0",
            "custom bool cycles:use_adaptive_sampling = false",
            f"custom bool cycles:hud:enabled = {enabled}",
        ))), encoding="utf-8")
        variants[label] = str(path)
    return variants


def _make_cop_op_scenes(temp_dir: Path) -> dict[str, str]:
    variants = {}
    for label, use_op in (("off", False), ("on", True)):
        if use_op:
            mat = """
            token outputs:surface.connect = </World/Looks/M/P.outputs:surface>
            def Shader "P" {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor.connect = </World/Looks/M/Tex.outputs:rgb>
                color3f inputs:emissiveColor.connect = </World/Looks/M/Tex.outputs:rgb>
                float inputs:roughness = 0.6
                token outputs:surface
            }
            def Shader "ST" {
                uniform token info:id = "UsdPrimvarReader_float2"
                token inputs:varname = "st"
                float2 outputs:result
            }
            def Shader "Tex" {
                uniform token info:id = "UsdUVTexture"
                asset inputs:file = @op:/obj/cycles_cop_test/texture/chk@
                float2 inputs:st.connect = </World/Looks/M/ST.outputs:result>
                float3 outputs:rgb
            }"""
        else:
            mat = """
            token outputs:surface.connect = </World/Looks/M/P.outputs:surface>
            def Shader "P" {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.25, 0.25, 0.25)
                color3f inputs:emissiveColor = (0.25, 0.25, 0.25)
                float inputs:roughness = 0.6
                token outputs:surface
            }"""
        path = temp_dir / f"cop_op_{label}.usda"
        path.write_text(f"""#usda 1.0
(
    defaultPrim = "World"
    upAxis = "Y"
)
def Xform "World" {{
    def Mesh "Plane" (prepend apiSchemas = ["MaterialBindingAPI"]) {{
        rel material:binding = </World/Looks/M>
        point3f[] points = [(-1.2, -1.2, 0.0), (1.2, -1.2, 0.0), (1.2, 1.2, 0.0), (-1.2, 1.2, 0.0)]
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        texCoord2f[] primvars:st = [(0, 0), (1, 0), (1, 1), (0, 1)] (interpolation = "faceVarying")
    }}
    def Scope "Looks" {{
        def Material "M" {{
            {mat}
        }}
    }}
}}
def Scope "Render" {{
    def RenderSettings "rendersettings" {{
        custom int cycles:samples = 8
        custom bool cycles:use_denoising = false
        custom bool cycles:hud:enabled = true
    }}
}}
""", encoding="utf-8")
        variants[label] = str(path)
    return variants


def _cop_texture_pixels(path: Path) -> dict:
    width, height, pixels = _read_png_rgb(path)
    values = [tuple(pixels[3 * (y * width + x) + c] / 255.0 for c in range(3))
              for y in range(height * 3 // 8, height * 5 // 8)
              for x in range(width * 3 // 8, width * 5 // 8)]
    if not values:
        return {"contrast": 0.0, "gray_fraction": 0.0, "red_green_fraction": 0.0}
    luminance = [sum(v) / 3 for v in values]
    return {
        "contrast": max(luminance) - min(luminance),
        "gray_fraction": sum(max(v) - min(v) < 0.1 for v in values) / len(values),
        "red_green_fraction": sum((r > g + 0.15 and r > b + 0.15) or
                                  (g > r + 0.15 and g > b + 0.15)
                                  for r, g, b in values) / len(values),
    }


def _verify_cop_op_check(data: dict, proc_log: str, cache_dir: Path, new_crashes: list[str]) -> dict:
    frames = data.get("frames", {})
    f_off = Path(frames.get("frame_cop_op_off", ""))
    f_on = Path(frames.get("frame_cop_op_on", ""))
    f_changed = Path(frames.get("frame_cop_op_changed", ""))
    cache_files = sorted(p.name for p in cache_dir.glob("hdcycles_op_*.exr")) if cache_dir.is_dir() else []
    diag_hit = "event=materialized_houdini_op_texture source=op:/obj/cycles_cop_test/texture/chk" in proc_log
    materialized = bool(diag_hit or cache_files)
    mean_off = oiio_mean_cropped(f_off) if f_off.is_file() else 0.0
    mean_on = oiio_mean_cropped(f_on) if f_on.is_file() else 0.0
    rms = oiio_rms(f_on, f_off) if (f_on.is_file() and f_off.is_file()) else 0.0
    original_pixels = _cop_texture_pixels(f_on) if f_on.is_file() else {}
    changed_pixels = _cop_texture_pixels(f_changed) if f_changed.is_file() else {}
    edit_rms = oiio_rms(f_changed, f_on) if (f_changed.is_file() and f_on.is_file()) else 0.0
    passed = (data.get("cop_category") == "Cop" and materialized and mean_off > 1.0
              and mean_on > 1.0 and rms > 0.05 and not new_crashes
              and original_pixels.get("contrast", 0) > 0.25
              and original_pixels.get("gray_fraction", 0) > 0.85
              and changed_pixels.get("red_green_fraction", 0) > 0.7
              and edit_rms > 0.05 and len(cache_files) >= 2)
    return {
        "name": "live_copernicus_op_texture",
        "status": "pass" if passed else "fail",
        "op_path": data.get("cop_op_path", ""),
        "node_category": data.get("cop_category", ""),
        "materialized_diag": diag_hit,
        "original_pixels": original_pixels,
        "changed_pixels": changed_pixels,
        "live_edit_rms": edit_rms,
        "stage_reloaded_for_edit": False,
        "cache_files": cache_files,
        "mean_off": round(mean_off, 4),
        "mean_on": round(mean_on, 4),
        "rms_on_vs_off": round(rms, 6),
        "crash_logs_created": new_crashes,
    }


def run_gui_ipr_and_ocio(package_dir: Path, scene_path: Path, ocio_scene: Path, frames_dir: Path, timeout_s: int = 300) -> list[dict]:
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
        env["HC_GATE3_HUD_SCENES"] = json.dumps(_make_hud_scenes(ocio_scene, tmp_root))
        cop_cache_dir = tmp_root / "cop_op_cache"
        cop_cache_dir.mkdir(parents=True, exist_ok=True)
        env["HC_GATE3_COP_SCENES"] = json.dumps(_make_cop_op_scenes(tmp_root))
        env["HDCYCLES_TEXTURE_DIAGNOSTICS"] = "1"
        env["HDCYCLES_TEXTURE_CACHE_DIR"] = str(cop_cache_dir)
        env.pop("HDCYCLES_HUD_ENABLED", None)
        env["HDCYCLES_IPR_MAX_SAMPLES"] = "64"
        env["HDCYCLES_IPR_DEFAULT_SAMPLES"] = "64"
        trace_path = frames_dir.resolve() / "display.log"
        trace_path.write_text("", encoding="utf-8")
        env["HDCYCLES_IPR_DISPLAY_DIAG_FILE"] = str(trace_path)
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
                {"name": "viewport_hud_overlay", "status": "fail", "error": "gui_timed_out"},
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
                {"name": "viewport_hud_overlay", "status": "fail", "error": "gui_no_result"},
            ]
        (frames_dir / "gui_stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (frames_dir / "gui_stderr.log").write_text(proc.stderr or "", encoding="utf-8")
        (frames_dir / "gui_result.json").write_bytes(result_json.read_bytes())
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
            proc.returncode == 0
            and data.get("status") == "pass"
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
            "source": next((sample.get("source", "unavailable") for sample in data.get("vram_checkpoints", []) if sample.get("available")), "unavailable"),
            "returncode": proc.returncode,
            "display_trace": str(trace_path),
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
        hud_check = _verify_viewport_hud(data, new_crashes)
        cop_check = _verify_cop_op_check(data, (proc.stdout or "") + "\n" + (proc.stderr or ""), cop_cache_dir, new_crashes)
        return [data, ocio_check, hud_check, cop_check]


def run_interactive_transitions(package_dir: Path, frames_dir: Path) -> list[dict]:
    """Start an isolated GUI and require evidence from this launch only."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="transitions-", dir=frames_dir.resolve()))
    driver = Path(__file__).with_name("transition_driver.py").resolve()
    with tempfile.TemporaryDirectory(prefix="hc_transitions_") as prefs:
        env = make_clean_env(package_dir, Path(prefs))
        env.update(HC_TESTS=str(driver.parents[1]), HC_TRANSITIONS=str(out),
                   HDCYCLES_IPR_DISPLAY_DIAG_FILE=str(out / "display.log"),
                   CYCLES_HOUDINI_IPR_TRACE_PATH=str(out / "classic.log"),
                   HOUDINI_NO_START_PAGE="1", HOUDINI_DISABLE_CONSOLE="1",
                   HDCYCLES_IPR_MAX_SAMPLES="16", HDCYCLES_CAMERA_DIAG="1",
                   HDCYCLES_CURVE_MOTION_DIAGNOSTICS="1", HDCYCLES_POINT_MOTION_DIAGNOSTICS="1")
        env.pop("HDCYCLES_IPR_DIAG_AOV", None)
        try:
            with (out / "stdout.log").open("w") as log:
                subprocess.run([HOUDINI_EXE, "waitforui", str(driver)], env=env, stdout=log,
                               stderr=subprocess.STDOUT, timeout=300, check=True)
            return score_transitions(out)
        except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
            return [{"name": "interactive_transitions", "status": "fail",
                     "error": str(exc), "artifacts": str(out)}]


def score_transitions(out: Path) -> list[dict]:
    events = json.loads((out / "events.json").read_text())
    if not events[0]["gui"] or events[-1]["label"] != "complete":
        raise ValueError("Houdini GUI did not finish the transition sequence")
    log = (out / "display.log").read_bytes()
    segments = {}
    start = 0
    for event in events:
        if "offset" in event:
            if "cycles" not in event["renderer"].lower() or event["camera"] != "/World/Camera":
                raise ValueError(f"Incorrect viewport binding at {event}")
            end = event["offset"]
            segments[event["label"]] = log[start:end].decode(errors="replace")
            start = end

    checks = []

    def check(name, passed, **metrics):
        checks.append(dict(name=name, status="pass" if passed else "fail", artifacts=str(out), **metrics))

    lenses = {}
    for name, segment in segments.items():
        matches = re.findall(r"active_lens pass=(\w+) id=/World/Camera aperture=(\S+) open=(\S+) close=(\S+)", segment)
        if matches:
            lenses[name] = matches[-1]
    same_pass = len(lenses) == 5 and len({lens[0] for lens in lenses.values()}) == 1
    for label in segments:
        if not (out / f"{label}.png").is_file():
            raise ValueError(f"Missing viewport capture for {label}")
    aperture_rms = oiio_rms(out / "initial.png", out / "pinhole.png")
    shutter_rms = oiio_rms(out / "pinhole.png", out / "shutter.png")
    restore_rms = oiio_rms(out / "shutter.png", out / "restored.png")
    aperture = [float(lenses[name][1]) for name in ("initial", "pinhole")]
    published = "display_driver_upload_success_resource_published"
    check("live_aperture_reset", same_pass and aperture[0] > 0 and aperture[1] == 0 and
          aperture_rms > 0.02 and all(published in segments[name] for name in ("initial", "pinhole")),
          aperture=aperture, rms=aperture_rms)

    shutter = segments["shutter"]
    interval = [float(x) for x in lenses["shutter"][2:]]
    refreshed = [name for name in ("curve", "point") if f"{name}_shutter_refresh" in shutter]
    output = (out / "stdout.log").read_text(errors="replace")
    samples = {kind: re.findall(rf"HDCYCLES_{kind}_MOTION .*? open=(\S+) close=(\S+)", output)
               for kind in ("CURVE", "POINT")}
    sampled = all(times and times[0] == ("-0.25", "0.25") and times[-1] == ("0.1", "0.4")
                  for times in samples.values())
    check("live_shutter_edit", sampled and shutter_rms > 0.02 and same_pass and interval == [0.1, 0.4] and
          lenses["pinhole"][2:] == ("-0.25", "0.25") and "changed=1" in shutter and
          len(refreshed) == 2 and published in shutter, interval=interval, refreshed=refreshed,
          samples=samples, rms=shutter_rms)

    depth = segments["depth"]
    selected = "render_pass_display_aov_selected name=color"
    bindings = re.findall(r"render_pass_aov_binding index=\d+ name=(\w+)", depth)
    check("live_depth_only_restore", same_pass and selected in segments["initial"] and
          bindings == ["depth"] and re.search(r"display_aov_selected name= buffer=0+ ", depth)
          and selected in segments["restored"] and published in segments["restored"]
          and restore_rms < 0.02,
          isolated_bindings=bindings, render_pass=lenses["initial"][0], rms=restore_rms)

    frames = [e for e in events if e["label"] == "frame"]
    trace = [json.loads(line) for line in (out / "classic.log").read_text().splitlines()]
    applied = [dict(pair.split("=") for pair in e["detail"].split())
               for e in trace if e["milestone"] == "content_applied"]
    tiles = [e["ipr_tile_updates"] for e in frames]
    check("live_classic_timeline", [e["width"] for e in frames] == [2, 4, 2] and
          all(not e["ipr_error"] and e["ipr_restart_count"] == 0 for e in frames) and
          0 < tiles[0] < tiles[1] < tiles[2] and
          [(float(e["frame"]), float(e["ortho_width"])) for e in applied] == [(2, 4), (3, 2)] and
          all(e[key] == "0" for e in applied for key in ("geometry", "materials", "lights")),
          frames=frames, applied=applied)
    return checks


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
        checks.extend(run_interactive_transitions(args.package_dir, repo_root / "receipts" / "gate3_frames"))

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
    from gate_identity import run_identified_gate
    raise SystemExit(run_identified_gate(main, "gate_3.json"))
