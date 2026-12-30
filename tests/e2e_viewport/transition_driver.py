# SPDX-License-Identifier: Apache-2.0
"""Run in Houdini's Qt event loop via waitforui."""
import json
import os
from pathlib import Path
import re
import sys
import traceback

import hou
import hdefereval
from PySide6 import QtCore, QtWidgets

out = Path(os.environ["HC_TRANSITIONS"])
root = Path(os.environ["HC_TESTS"])
sys.path.insert(0, str(root / "classic"))
import final_tiled_concave

trace = out / "display.log"
events = []
viewer = rop = None


def record(label, **values):
    events.append(dict(label=label, **values))
    (out / "events.json").write_text(json.dumps(events, indent=2))


def scene():
    template = (root / "usd_scenes/artist_contracts/z_w_varying.usda").read_text()
    strand = template[template.index("    def BasisCurves"):template.index("    def Material")]
    points = strand.replace('BasisCurves "C"', 'Points "P"').replace(
        '[0.3,0.3] (interpolation = "varying")', '[0.2,0.2,0.2,0.2] (interpolation = "vertex")')
    template = template.replace(strand, strand + points)
    template = re.sub(r"point3f\[\] points = .*", """point3f[] points.timeSamples = {
            0: [(-1.5,-0.4,0),(-0.5,0.4,0),(0.5,-1,0),(1.5,-0.4,0)],
            1: [(-1.5,0,0),(-0.5,0.8,0),(0.5,-0.6,0),(1.5,0,0)],
            2: [(-1.5,0.4,0),(-0.5,1.2,0),(0.5,-0.2,0),(1.5,0.4,0)]
        }""", template)
    return template.replace("float focalLength", """float fStop = 0.2
        float focusDistance = 1
        double shutter:open = -0.25
        double shutter:close = 0.25
        float focalLength""")


def run():
    global viewer, rop
    record("start", gui=hou.isUIAvailable(), version=hou.applicationVersionString())
    stage = hou.node("/stage")
    file = out / "source.usda"
    file.write_text(scene())
    layer = stage.createNode("sublayer")
    layer.parm("filepath1").set(file.as_posix())
    edit = stage.createNode("pythonscript")
    edit.setInput(0, layer)
    def lens(stop, opened, closed):
        edit.parm("python").set(f"""import hou
cam = hou.pwd().editableStage().GetPrimAtPath('/World/Camera')
cam.GetAttribute('fStop').Set({stop})
cam.GetAttribute('shutter:open').Set({opened})
cam.GetAttribute('shutter:close').Set({closed})
""")
        edit.cook(force=True)
        if edit.errors():
            raise RuntimeError(str(edit.errors()))
    lens(0.2, -0.25, 0.25)
    edit.setDisplayFlag(True)
    hou.ui.desktop("Solaris").setAsCurrent()
    viewer = hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
    viewer.setCurrentNode(edit)
    yield 1800
    vp = viewer.curViewport()
    vp.setCamera("/World/Camera")
    target = next(s for s in viewer.hydraRenderers() if "cycles" in s.lower())
    viewer.setHydraRenderer(target)
    yield 8000
    for label, action in [
        ("initial", None), ("pinhole", lambda: lens(0.0, -0.25, 0.25)),
        ("shutter", lambda: lens(0.0, 0.1, 0.4)),
        ("depth", lambda: hou.putenv("HDCYCLES_IPR_DIAG_AOV", "depth")),
        ("restored", lambda: hou.putenv("HDCYCLES_IPR_DIAG_AOV", "all")),
    ]:
        if action:
            action()
            vp.draw()
            yield 3300
        window = viewer.qtWindow()
        screen = QtWidgets.QApplication.primaryScreen()
        screen.grabWindow(int(window.winId())).save(str(out / (label + ".png")))
        record(label, renderer=viewer.currentHydraRenderer(), camera=str(vp.cameraPath()),
               offset=trace.stat().st_size)
    viewer.setHydraRenderer("Houdini VK")
    yield 2500
    hou.setFrame(1)
    rop = final_tiled_concave.build_scene()
    cam = hou.node("/obj/front")
    cam.parm("orthowidth").setExpression("if($F == 2, 4, 2)")
    rop.parm("device_type").set(1)
    rop.parm("device_id").set(rop.parm("device_id").menuItems()[0])
    rop.parmTuple("resolution").set((512, 270))
    rop.parm("aovs").set("combined")
    rop.parm("ipr_start").pressButton()
    yield 5000
    for frame in (1, 2, 3):
        if frame > 1:
            hou.setFrame(frame)
            yield 1500
        rop.parm("ipr_refresh").pressButton()
        record("frame", frame=frame, width=cam.evalParm("orthowidth"), **{
            name: rop.evalParm(name) for name in ("ipr_state", "ipr_update_count",
            "ipr_restart_count", "ipr_tile_updates", "ipr_last_update_kind", "ipr_error")})
    record("complete")


steps = run()


def advance():
    try:
        delay = next(steps)
    except StopIteration:
        finish(0)
    except Exception:
        record("error", message=traceback.format_exc())
        finish(1)
    else:
        QtCore.QTimer.singleShot(delay, advance)


def finish(code):
    if rop:
        rop.parm("ipr_cancel").pressButton()
    if viewer:
        viewer.setHydraRenderer("Houdini VK")
    hdefereval.executeDeferred(lambda: hou.exit(code, suppress_save_prompt=True))


QtCore.QTimer.singleShot(1000, advance)
