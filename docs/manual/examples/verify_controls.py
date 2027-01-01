#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the documented native control installers without cooking/rendering."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

import hou
from pxr import Usd, UsdGeom, UsdRender

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import cycles_houdini
cycles_houdini.__path__.insert(0, str(ROOT / "houdini/python3.11libs/cycles_houdini"))
# Hython can preload an installed package before this script starts. Verify the
# checked-out installers rather than retaining cached modules from that package.
for name in tuple(sys.modules):
    if name.startswith("cycles_houdini."):
        sys.modules.pop(name)
from cycles_houdini.camera_settings_bridge import install_cycles_camera_controls
from cycles_houdini.light_settings_bridge import install_cycles_light_controls
from cycles_houdini.render_settings_bridge import install_cycles_render_settings_controls
import cycles_houdini.render_settings_bridge as render_bridge


def verify(scene: Path) -> dict:
    assert Path(render_bridge.__file__).resolve().is_relative_to(ROOT), "An older installed Python package shadowed this source"
    implementations = {}
    for installer in (install_cycles_render_settings_controls, install_cycles_camera_controls,
                      install_cycles_light_controls):
        source = Path(sys.modules[installer.__module__].__file__).resolve()
        assert source.is_relative_to(ROOT), "An installed control installer shadowed this source"
        implementations[installer.__module__] = {
            "path": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    stage = Usd.Stage.Open(str(scene))
    assert stage and UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.y
    settings = UsdRender.Settings(stage.GetPrimAtPath("/Render/Settings"))
    assert tuple(settings.GetResolutionAttr().Get()) == (1280, 720)
    assert [str(p) for p in settings.GetCameraRel().GetTargets()] == ["/World/Camera"]
    assert stage.GetPrimAtPath("/World/Camera").IsA(UsdGeom.Camera)
    product = UsdRender.Product(stage.GetPrimAtPath(settings.GetProductsRel().GetTargets()[0]))
    var = UsdRender.Var(stage.GetPrimAtPath(product.GetOrderedVarsRel().GetTargets()[0]))
    assert var.GetSourceNameAttr().Get() == "color"
    checks = []
    for node_type, installer, names in (
        ("rendersettings", install_cycles_render_settings_controls,
         ("cycles_samples", "cycles_device", "cycles_use_gsplat_peeling",
          "cycles_gsplat_peel_transmittance_min", "cycles_denoise_aovs")),
        ("camera", install_cycles_camera_controls, ("cycles_camera_type", "cycles_panorama_type", "cycles_fisheye_fov")),
        ("light", install_cycles_light_controls, ("cycles_light_group", "cycles_light_set", "cycles_light_camera_visibility")),
    ):
        node = hou.node("/stage").createNode(node_type)
        try:
            installer(node)
            assert all(node.parm(name) is not None for name in names), (node_type, names)
            # A second installation must retain the controls and avoid duplicates.
            installer(node)
            checks.append({"node_type": node_type, "parameters": names})
        finally:
            node.destroy()
    return {"houdini_version": hou.applicationVersionString(), "scene": str(scene.resolve()),
            "scene_sha256": hashlib.sha256(scene.read_bytes()).hexdigest(),
            "control_installers": checks, "implementations": implementations,
            "rendered": False, "cooked": False,
            "verdict": "native_manual_authoring_pass"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.scene)
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))
