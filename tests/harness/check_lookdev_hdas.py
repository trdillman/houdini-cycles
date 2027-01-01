#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Artist-node creation, cook, edit and save/reopen checks in real Houdini.

This headless proof establishes actual HDA cooks and state persistence. Visible
controls and interactive renderer refresh still require the GUI acceptance lane.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import cycles_houdini
cycles_houdini.__path__.insert(0, str(ROOT / "houdini/python3.11libs/cycles_houdini"))

KINDS = ("sunsky", "world", "cryptomatte", "water", "brushedmetal", "cameraglass")
SOURCE = '''from pxr import Sdf, UsdGeom, UsdRender
stage = hou.pwd().editableStage()
camera = UsdGeom.Camera.Define(stage, "/World/Camera")
camera.CreateFocalLengthAttr().Set(24, 1)
camera.GetFocalLengthAttr().Set(48, 2)
camera.CreateHorizontalApertureAttr(24)
camera.CreateVerticalApertureAttr(18)
camera.CreateHorizontalApertureOffsetAttr(4)
camera.CreateClippingRangeAttr((1, 1000))
UsdGeom.Sphere.Define(stage, "/World/geo")
UsdRender.Product.Define(stage, "/Render/Product")
'''


def main():
    import hou
    from pxr import UsdGeom, UsdShade
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    hou.hipFile.clear(suppress_save_prompt=True)
    network = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    source = network.createNode("pythonscript", "artist_scene")
    source.parm("python").set(SOURCE)
    checks, hashes = {}, {}
    for kind in KINDS:
        asset = ROOT / f"houdini/otls/lop_cycles_{kind}.hda"
        hashes[kind] = hashlib.sha256(asset.read_bytes()).hexdigest()
        hou.hda.installFile(str(asset), change_oplibraries_file=False, force_use_assets=True)
        node = network.createNode(f"cycles::{kind}::1.0", f"artist_{kind}")
        node.setInput(0, source)
        tool = node.type().definition().sections()["Tools.shelf"].contents()
        assert "<toolSubmenu>Cycles</toolSubmenu>" in tool
        if kind == "sunsky":
            node.parm("elevation").set(12)
            node.parm("fog_enabled").set(1)
            usd = node.stage()
            assert usd is not None, (node.errors(), node.warnings(),
                                      [(n.path(), n.errors()) for n in node.allSubChildren()])
            prim = usd.GetPrimAtPath(node.evalParm("primpath"))
            assert prim.GetAttribute("inputs:cycles:sky:elevation").Get() == 12
            assert prim.GetAttribute("inputs:cycles:fog:enabled").Get()
            node.parm("fog_enabled").set(0)
            assert not node.stage().GetPrimAtPath(node.evalParm("primpath")).GetAttribute("inputs:cycles:fog:enabled").Get()
        elif kind == "world":
            node.parm("strength").set(2.5)
            node.parm("rotation").set(75)
            prim = node.stage().GetPrimAtPath(node.evalParm("primpath"))
            assert prim.GetAttribute("inputs:intensity").Get() == 2.5
            assert prim.GetAttribute("inputs:cycles:world:rotation").Get() == 75
        elif kind == "cryptomatte":
            node.parm("productpath").set("/Render/Product")
            node.parm("depth").set(3)
            usd = node.stage()
            targets = usd.GetPrimAtPath("/Render/Product").GetRelationship("orderedVars").GetTargets()
            assert len(targets) == 9
            node.parm("depth").set(1)
            assert len(node.stage().GetPrimAtPath("/Render/Product").GetRelationship("orderedVars").GetTargets()) == 3
        elif kind in ("water", "brushedmetal"):
            node.parm("primpattern").set("/World/geo")
            node.parm("roughness").set(.37)
            if kind == "water":
                # Presets preserve deliberate artist edits, while explicit Reset
                # restores the selected preset's actual physical controls.
                node.parmTuple("color").set((.11, .22, .33))
                node.parm("preset").set("pool")
                node.hm().apply_preset(node)
                assert tuple(node.evalParmTuple("color")) == (.11, .22, .33)
                node.parm("resetpreset").pressButton()
                expected = node.hm().preset_values("pool")["color"]
                assert all(abs(a-b) < 1e-6 for a,b in zip(node.evalParmTuple("color"), expected))
                node.parm("roughness").set(.37)
            else:
                node.parm("pattern").set("linear")
                assert node.stage()
                node.parm("pattern").set("radial")
                node.parm("linestrength").set(.6)
            usd = node.stage()
            material = UsdShade.Material.Get(usd, node.evalParm("materialpath"))
            assert material.GetSurfaceOutput("cycles").HasConnectedSource()
            shader = UsdShade.Shader.Get(usd, str(material.GetPath()) + ("/water" if kind == "water" else "/metal"))
            assert shader, (kind, [str(p.GetPath()) for p in usd.Traverse()])
            if kind == "water":
                assert abs(shader.GetInput("roughness").Get() - .37) < 1e-6
            bound = UsdShade.MaterialBindingAPI(usd.GetPrimAtPath("/World/geo")).ComputeBoundMaterial()[0]
            assert bound.GetPath() == material.GetPath()
        else:
            node.parm("camera").set("/World/Camera")
            for amounts in ((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1)):
                for name, amount in zip(("rain", "frost", "dirt"), amounts):
                    node.parm(name).set(amount)
                usd = node.stage()
                pane = UsdGeom.Mesh.Get(usd, f"/World/Camera/{node.name()}")
                assert pane
                assert pane.GetPointsAttr().Get(1)[0][2] < -1
                assert len(pane.GetPointsAttr().GetTimeSamples()) >= 2
                # The camera's aperture offset must shift the pane centre.
                for frame in (1, 2):
                    points = pane.GetPointsAttr().Get(frame)
                    assert sum(p[0] for p in points) / 4 > 0
                    camera = UsdGeom.Camera.Get(usd, "/World/Camera")
                    window = camera.GetCamera(frame).frustum.GetWindow()
                    for axis in (0, 1):
                        sides = [p[axis] / -p[2] for p in points]
                        assert min(sides) < window.GetMin()[axis] and max(sides) > window.GetMax()[axis]
                material = UsdShade.MaterialBindingAPI(pane).ComputeBoundMaterial()[0]
                assert material.GetSurfaceOutput("cycles").HasConnectedSource()
                ids = [UsdShade.Shader(p).GetIdAttr().Get() for p in usd.Traverse() if p.IsA(UsdShade.Shader)]
                assert "cycles_ray_portal_bsdf" in ids
            for name in ("rain", "frost", "dirt"):
                node.parm(name).set(0)
            assert not node.stage().GetPrimAtPath(f"/World/Camera/{node.name()}")
            node.parm("rain").set(.75)
        node.cook(force=True)
        assert not node.errors(), (kind, node.errors())
        assert not node.warnings(), (kind, node.warnings())
        node.stage().Export(str(out / f"{kind}.usda"))
        checks[f"{kind}:create_cook_edit"] = True
        node.type().definition().copyToHDAFile("Embedded")
        node.matchCurrentDefinition()
        print(f"{kind}: created, cooked, edited", flush=True)
    hip = out / "lookdev_artist_journey.hip"
    hou.hipFile.save(str(hip))
    hou.hipFile.clear(suppress_save_prompt=True)
    hou.hipFile.load(str(hip), suppress_save_prompt=True)
    for kind in KINDS:
        node = hou.node(f"/stage/artist_{kind}")
        node.cook(force=True)
        assert node.stage() and not node.errors() and not node.warnings(), (kind, node.errors(), node.warnings())
        checks[f"{kind}:reopen_cook"] = True
    receipt = dict(houdini_version=hou.applicationVersionString(), hda_sha256=hashes,
                   checks=checks, hip=str(hip), passed=all(checks.values()),
                   limits="Headless node/cook/persistence proof; no GUI visibility or render refresh claim")
    (out / "lookdev_hda_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
