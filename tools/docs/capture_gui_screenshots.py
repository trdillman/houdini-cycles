#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Capture real Houdini 21.0 Solaris GUI screenshots for docs/USER_GUIDE.md.

Launches houdini.exe against the staged dist/h21 package in a clean temp
preference directory, builds a lookdev scene in /stage, renders live with
Cycles (OptiX), and captures 4 full-window screenshots into docs/images/.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


HOUDINI_EXE = r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\houdini.exe"

GUI_DRIVER = r'''
import json, os, sys
from pathlib import Path
import hou
import hdefereval
from PySide6 import QtCore, QtWidgets

OUT_DIR = Path(os.environ["HC_DOCS_OUT_DIR"])
RESULT_JSON = Path(os.environ["HC_DOCS_RESULT_JSON"])
OUT_DIR.mkdir(parents=True, exist_ok=True)

state = {
    "status": "running",
    "captured": [],
    "events": [],
    "error": "",
    "nodes": {},
    "viewer": None,
    "net_editor": None,
    "cycles_target": "",
}

def flush():
    RESULT_JSON.parent.mkdir(parents=True, exist_ok=True)
    safe = {k: v for k, v in state.items() if k not in ("nodes", "viewer", "net_editor")}
    RESULT_JSON.write_text(json.dumps(safe, indent=2) + "\n", encoding="utf-8")

def log_event(name, **extra):
    entry = {"event": name}
    entry.update(extra)
    state["events"].append(entry)
    flush()

def finish(exit_code=0):
    flush()
    try:
        if state["viewer"] is not None:
            state["viewer"].setHydraRenderer("Houdini VK")
    except Exception:
        pass
    hdefereval.executeDeferred(lambda: hou.exit(exit_code, suppress_save_prompt=True))

def fail(exc):
    import traceback
    state["status"] = "fail"
    state["error"] = traceback.format_exc()
    finish(1)

def grab_main_window(filename: str):
    path = OUT_DIR / filename
    try:
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.processEvents()
        mw = hou.qt.mainWindow()
        screen = QtWidgets.QApplication.primaryScreen()
        saved = False
        if screen is not None and mw is not None:
            pm = screen.grabWindow(int(mw.winId()))
            if not pm.isNull():
                saved = pm.save(str(path), "PNG")
        if (not saved or not path.is_file()) and mw is not None:
            pm = mw.grab()
            if not pm.isNull():
                saved = pm.save(str(path), "PNG")
        size = path.stat().st_size if path.is_file() else 0
        state["captured"].append({"file": str(path), "bytes": size, "saved": bool(saved)})
        log_event("captured", file=filename, bytes=size, saved=bool(saved))
    except Exception as exc:
        log_event("grab_error", file=filename, error=repr(exc))

def activate_cycles_shelf():
    try:
        shelves = hou.shelves.shelves()
        if "cycles_shelf" in shelves:
            cur_desktop = hou.ui.curDesktop()
            dock = cur_desktop.shelfDock() if cur_desktop is not None else None
            if dock is not None:
                shelf_sets = list(dock.shelfSets())
                added = False
                for ss in shelf_sets:
                    members = list(ss.shelves())
                    if shelves["cycles_shelf"] in members:
                        added = True
                        break
                if not added and shelf_sets:
                    members = list(shelf_sets[0].shelves())
                    shelf_sets[0].setShelves(members + [shelves["cycles_shelf"]])
            log_event("cycles_shelf_found", label=shelves["cycles_shelf"].label())
    except Exception as exc:
        log_event("shelf_warn", error=repr(exc))

def build_scene():
    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")

    # Hero geometry: Shaderball / Rubber Toy via SOP Create
    hero = stage.createNode("sopcreate", "hero_geo")
    hero.parm("primpath").set("/World/Hero")
    hero_sop = hero.node("sopnet/create")
    # Clear any default nodes inside sopnet/create
    for ch in list(hero_sop.children()):
        ch.destroy()
    try:
        toy = hero_sop.createNode("testgeometry_shaderball", "shaderball")
    except Exception:
        toy = hero_sop.createNode("testgeometry_rubbertoy", "rubbertoy")
    xform = hero_sop.createNode("xform", "lift")
    xform.setInput(0, toy)
    # Center above ground plane after cooking bounds
    xform.cook(force=True)
    bbox = toy.geometry().boundingBox()
    scale_factor = 1.35 / max(bbox.sizevec().y(), 0.001)
    y_shift = -bbox.minvec().y() * scale_factor
    xform.parm("scale").set(scale_factor)
    xform.parm("ty").set(y_shift)
    hero_out = hero_sop.createNode("output", "OUT")
    hero_out.setInput(0, xform)
    hero_out.setDisplayFlag(True)
    hero_out.setRenderFlag(True)
    hero_sop.layoutChildren()

    # Ground plane
    ground = stage.createNode("sopcreate", "ground_geo")
    ground.parm("primpath").set("/World/Ground")
    ground_sop = ground.node("sopnet/create")
    for ch in list(ground_sop.children()):
        ch.destroy()
    grid = ground_sop.createNode("grid", "floor_grid")
    grid.parm("sizex").set(14.0)
    grid.parm("sizey").set(14.0)
    grid.parm("rows").set(2)
    grid.parm("cols").set(2)
    g_out = ground_sop.createNode("output", "OUT")
    g_out.setInput(0, grid)
    g_out.setDisplayFlag(True)
    g_out.setRenderFlag(True)
    ground_sop.layoutChildren()

    merge = stage.createNode("merge", "scene_geo")
    merge.setInput(0, hero)
    merge.setInput(1, ground)

    # Material Library with MaterialX Standard Surface (for live Cycles lookdev)
    # and a native Cycles Material Builder VOP for UI showcase.
    matlib = stage.createNode("materiallibrary", "cycles_materials")
    matlib.setInput(0, merge)
    matlib.parm("materials").set(2)

    # Material 1: Warm terracotta / copper ceramic lookdev material
    mat_hero_mtlx = matlib.createNode("mtlxstandard_surface", "hero_lookdev")
    mat_hero_mtlx.parmTuple("base_color").set((0.76, 0.24, 0.11))
    mat_hero_mtlx.parm("metalness").set(0.18)
    mat_hero_mtlx.parm("specular").set(0.9)
    mat_hero_mtlx.parm("specular_roughness").set(0.18)
    mat_hero_mtlx.parm("coat").set(0.4)
    mat_hero_mtlx.parm("coat_roughness").set(0.08)

    # Material 2: Neutral matte dark-slate ground so the hero pops and shadows read clearly
    mat_ground_mtlx = matlib.createNode("mtlxstandard_surface", "ground_matte")
    mat_ground_mtlx.parmTuple("base_color").set((0.26, 0.28, 0.32))
    mat_ground_mtlx.parm("specular").set(0.15)
    mat_ground_mtlx.parm("specular_roughness").set(0.82)

    matlib.parm("matnode1").set("hero_lookdev")
    matlib.parm("matpath1").set("/materials/hero_lookdev")
    matlib.parm("assign1").set(1)
    # Match both possible sopcreate prim paths (/shaderball and /World/Hero)
    matlib.parm("geopath1").set("/shaderball /shaderball/** /World/Hero /World/Hero/**")

    matlib.parm("matnode2").set("ground_matte")
    matlib.parm("matpath2").set("/materials/ground_matte")
    matlib.parm("assign2").set(1)
    matlib.parm("geopath2").set("/ground_geo /ground_geo/** /World/Ground /World/Ground/**")

    # Also drop the Cycles Material Builder VOP inside the Material Library
    # so Step 3 shows its real Principled BSDF & Principled Volume UI.
    cycles_mat_builder = matlib.createNode("cycles::materialbuilder::1.0", "hero_cycles_mat")
    cycles_mat_builder.parmTuple("base_color").set((0.76, 0.24, 0.11))
    cycles_mat_builder.parm("roughness").set(0.18)
    cycles_mat_builder.parm("metallic").set(0.18)
    matlib.layoutChildren()

    def _is_numeric_parm(p):
        try:
            t = p.parmTemplate().type()
            return t in (hou.parmTemplateType.Float, hou.parmTemplateType.Int)
        except Exception:
            return False

    def _set_first_matching_parm(node, needles, value):
        for n in needles:
            p = node.parm(n)
            if p is not None and _is_numeric_parm(p):
                p.set(value)
                return n
        for p in node.parms():
            lname = p.name().lower()
            if "control" in lname or not _is_numeric_parm(p):
                continue
            for n in needles:
                if n.lower() in lname:
                    p.set(value)
                    return p.name()
        return None

    def _set_first_matching_tuple(node, needles, value):
        for n in needles:
            pt = node.parmTuple(n)
            if pt is not None and len(pt) == len(value) and _is_numeric_parm(pt[0]):
                pt.set(value)
                return n
        for pt in node.parmTuples():
            lname = pt.name().lower()
            if "control" in lname or len(pt) != len(value) or not _is_numeric_parm(pt[0]):
                continue
            for n in needles:
                if n.lower() in lname:
                    pt.set(value)
                    return pt.name()
        return None

    # Key Area Light (warm)
    key = stage.createNode("light::2.0", "key_light")
    key.setInput(0, matlib)
    key.parm("primpath").set("/lights/key_light")
    _set_first_matching_parm(key, ("xn__inputsintensity_i0a", "inputsintensity"), 12.0)
    _set_first_matching_tuple(key, ("xn__inputscolor_zta", "inputscolor"), (1.0, 0.94, 0.86))
    _set_first_matching_parm(key, ("xn__inputswidth_zta", "inputswidth"), 3.0)
    _set_first_matching_parm(key, ("xn__inputsheight_q1a", "inputsheight"), 3.0)
    key.parmTuple("t").set((3.6, 3.8, 3.0))
    key.parmTuple("r").set((-38.0, 48.0, 0.0))

    # Cool Rim Light
    rim = stage.createNode("light::2.0", "rim_light")
    rim.setInput(0, key)
    rim.parm("primpath").set("/lights/rim_light")
    _set_first_matching_parm(rim, ("xn__inputsintensity_i0a", "inputsintensity"), 10.0)
    _set_first_matching_tuple(rim, ("xn__inputscolor_zta", "inputscolor"), (0.68, 0.82, 1.0))
    _set_first_matching_parm(rim, ("xn__inputswidth_zta", "inputswidth"), 2.5)
    _set_first_matching_parm(rim, ("xn__inputsheight_q1a", "inputsheight"), 2.5)
    rim.parmTuple("t").set((-3.2, 2.8, -2.8))
    rim.parmTuple("r").set((-32.0, -132.0, 0.0))

    # Soft Studio Dome Light
    dome = stage.createNode("domelight::3.0", "studio_dome")
    dome.setInput(0, rim)
    dome.parm("primpath").set("/lights/studio_dome")
    _set_first_matching_parm(dome, ("xn__inputsintensity_i0a", "inputsintensity"), 0.55)
    _set_first_matching_tuple(dome, ("xn__inputscolor_zta", "inputscolor"), (0.76, 0.84, 0.96))

    # Render Camera — pulled back cleanly to frame the full shaderball and cast shadow
    cam = stage.createNode("camera", "render_cam")
    cam.setInput(0, dome)
    cam.parm("primpath").set("/cameras/render_cam")
    cam.parmTuple("t").set((4.6, 2.35, 5.2))
    cam.parmTuple("r").set((-15.0, 41.0, 0.0))
    _set_first_matching_parm(cam, ("focalLength", "focal"), 36.0)

    # Cycles Render Geometry Settings LOP (targets ground plane)
    gs = stage.createNode("cycles::geomsettings::1.0", "ground_geom_settings")
    gs.setInput(0, cam)
    gs.parm("primpattern").set("/ground_geo*")
    gs.parm("cycles_is_shadow_catcher").set(0)

    # Cycles Render Settings LOP
    rs = stage.createNode("cycles::rendersettings::1.0", "cycles_render_settings")
    rs.setInput(0, gs)
    rs.parm("primpath").set("/Render/rendersettings")
    rs.parm("cycles_samples").set(64)
    rs.parm("cycles_use_denoising").set(1)
    rs.parm("cycles_denoiser").set("OPTIX")

    rs.setDisplayFlag(True)
    stage.layoutChildren()

    state["nodes"] = {
        "stage": stage,
        "matlib": matlib,
        "cycles_mat_builder": cycles_mat_builder,
        "gs": gs,
        "rs": rs,
    }
    log_event("scene_built", hero_node=toy.type().name(), scale=round(scale_factor, 4), y_shift=round(y_shift, 4))

def _frame_all_children(net_editor, parent_node):
    if net_editor is None or parent_node is None:
        return
    net_editor.setPwd(parent_node)
    children = list(parent_node.children())
    if not children:
        return
    prev = [n for n in children if n.isSelected()]
    for n in children:
        n.setSelected(True)
    net_editor.homeToSelection()
    for n in children:
        n.setSelected(n in prev)

def step1_init():
    try:
        solaris_desktop = hou.ui.desktop("Solaris")
        if solaris_desktop is not None:
            solaris_desktop.setAsCurrent()
        mw = hou.qt.mainWindow()
        if mw is not None:
            mw.move(40, 40)
            mw.resize(1600, 960)
            mw.show()
            mw.raise_()
            mw.activateWindow()

        activate_cycles_shelf()
        build_scene()

        viewer = next((pt for pt in hou.ui.paneTabs() if pt.type() == hou.paneTabType.SceneViewer), None)
        net_editor = next((pt for pt in hou.ui.paneTabs() if pt.type() == hou.paneTabType.NetworkEditor), None)
        if viewer is None:
            raise RuntimeError("No SceneViewer pane tab found in Solaris desktop")
        state["viewer"] = viewer
        state["net_editor"] = net_editor

        rs = state["nodes"]["rs"]
        stage = state["nodes"]["stage"]
        viewer.setCurrentNode(rs)
        if net_editor is not None:
            _frame_all_children(net_editor, stage)

        vp = viewer.curViewport()
        if vp is not None:
            ds = vp.settings()
            for guide_name in ("Grid", "ConstructionPlane", "OriginGnomon", "Lights", "Cameras", "ObjectNames"):
                g_enum = getattr(hou.viewportGuide, guide_name, None)
                if g_enum is not None:
                    try:
                        ds.guide(g_enum).show(False)
                    except Exception:
                        pass
            try:
                viewer.setShowConstructionPlane(False)
            except Exception:
                pass
            try:
                vp.setCamera("/cameras/render_cam")
            except Exception:
                c = vp.defaultCamera()
                c.setTranslation((4.6, 2.35, 5.2))
                c.setRotation(hou.hmath.buildRotate((-15.0, 41.0, 0.0)).extractRotationMatrix3())
                try:
                    c.setFocalLength(36.0)
                except Exception:
                    pass

        renderers = list(viewer.hydraRenderers())
        target = next((r for r in renderers if "cycles" in r.lower()), "")
        if not target:
            raise RuntimeError(f"Cycles renderer not found in {renderers}")
        state["cycles_target"] = target
        viewer.setHydraRenderer(target)
        log_event("switched_to_cycles", target=target, renderers=renderers)
        QtCore.QTimer.singleShot(8500, step2_capture_shot1)
    except Exception as exc:
        fail(exc)

def step2_capture_shot1():
    try:
        # Shot 1: Full Solaris desktop with live Cycles viewport + entire /stage network framed
        stage = state["nodes"]["stage"]
        rs = state["nodes"]["rs"]
        rs.setSelected(False, clear_all_selected=True)
        net_editor = state["net_editor"]
        if net_editor is not None:
            _frame_all_children(net_editor, stage)
        grab_main_window("01_solaris_viewport_cycles.png")

        # Prepare Shot 2: Select Cycles Render Settings LOP so its tabs show in Parameter Pane
        rs.setSelected(True, clear_all_selected=True)
        if net_editor is not None:
            _frame_all_children(net_editor, stage)
        log_event("prepared_shot2_rendersettings")
        QtCore.QTimer.singleShot(2500, step3_capture_shot2)
    except Exception as exc:
        fail(exc)

def step3_capture_shot2():
    try:
        grab_main_window("02_cycles_render_settings_lop.png")

        # Prepare Shot 3: Navigate into Material Library, frame all material nodes, select Cycles Material Builder
        matlib = state["nodes"]["matlib"]
        cmb = state["nodes"]["cycles_mat_builder"]
        net_editor = state["net_editor"]
        if net_editor is not None:
            _frame_all_children(net_editor, matlib)
        cmb.setSelected(True, clear_all_selected=True)
        log_event("prepared_shot3_materialbuilder")
        QtCore.QTimer.singleShot(2500, step4_capture_shot3)
    except Exception as exc:
        fail(exc)

def step4_capture_shot3():
    try:
        grab_main_window("03_cycles_material_builder.png")

        # Prepare Shot 4: Back to /stage, select Cycles Render Geometry Settings LOP,
        # toggle Shadow Catcher ON, wait for Cycles to update viewport.
        gs = state["nodes"]["gs"]
        net_editor = state["net_editor"]
        if net_editor is not None:
            net_editor.setPwd(state["nodes"]["stage"])
        gs.parm("cycles_is_shadow_catcher").set(1)
        gs.setSelected(True, clear_all_selected=True)
        if net_editor is not None:
            net_editor.homeToSelection()
        log_event("prepared_shot4_geomsettings_shadow_catcher")
        QtCore.QTimer.singleShot(5500, step5_capture_shot4)
    except Exception as exc:
        fail(exc)

def step5_capture_shot4():
    try:
        grab_main_window("04_cycles_geom_settings.png")
        state["status"] = "pass"
        finish(0)
    except Exception as exc:
        fail(exc)

hdefereval.executeDeferred(step1_init)
'''


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture Houdini Solaris GUI screenshots for Cycles docs.")
    repo_root = Path(__file__).resolve().parents[2]
    parser.add_argument("--package-dir", type=Path, default=repo_root / "dist" / "h21")
    parser.add_argument("--out-dir", type=Path, default=repo_root / "docs" / "images")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()

    package_dir = args.package_dir.resolve()
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="hc_docs_gui_") as td:
        tmp_root = Path(td)
        (tmp_root / "houdini21.0").mkdir(parents=True, exist_ok=True)
        driver_py = tmp_root / "capture_driver.py"
        result_json = tmp_root / "result.json"
        stdout_log = tmp_root / "houdini_stdout.log"
        stderr_log = tmp_root / "houdini_stderr.log"

        driver_py.write_text(GUI_DRIVER, encoding="utf-8")

        env = os.environ.copy()
        env["HOUDINI_USER_PREF_DIR"] = str(tmp_root / "houdini__HVER__")
        env["HOUDINI_PACKAGE_DIR"] = str(package_dir)
        env["CYCLES_DEVICE"] = "OPTIX"
        env["HC_DOCS_OUT_DIR"] = str(out_dir)
        env["HC_DOCS_RESULT_JSON"] = str(result_json)
        env.pop("PXR_PLUGINPATH_NAME", None)

        print(f"Launching Houdini with package: {package_dir}")
        print(f"Saving screenshots to: {out_dir}")
        t0 = time.perf_counter()
        with stdout_log.open("w", encoding="utf-8") as f_out, stderr_log.open("w", encoding="utf-8") as f_err:
            proc = subprocess.Popen(
                [HOUDINI_EXE, "-foreground", str(driver_py)],
                env=env,
                stdout=f_out,
                stderr=f_err,
            )
            try:
                rc = proc.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
                print(f"ERROR: Houdini timed out after {args.timeout}s", file=sys.stderr)
                return 2

        elapsed = round(time.perf_counter() - t0, 2)
        print(f"Houdini exited with rc={rc} in {elapsed}s")

        if result_json.is_file():
            res = json.loads(result_json.read_text(encoding="utf-8"))
            print(json.dumps(res, indent=2))
            if res.get("status") != "pass":
                print("STDERR TAIL:", stderr_log.read_text(encoding="utf-8", errors="replace")[-1500:], file=sys.stderr)
                return 1
            return 0 if rc == 0 else rc

        print("ERROR: result.json was not written", file=sys.stderr)
        print("STDERR TAIL:", stderr_log.read_text(encoding="utf-8", errors="replace")[-1500:], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
