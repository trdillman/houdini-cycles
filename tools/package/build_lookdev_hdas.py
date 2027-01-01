#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Build packaged, TAB-discoverable Solaris lookdev HDAs using real USD cooks."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import cycles_houdini
cycles_houdini.__path__.insert(0, str(ROOT / "houdini/python3.11libs/cycles_houdini"))

COOK = '''import hou
from cycles_houdini.lookdev_lops import cook_lookdev_lop
cook_lookdev_lop(hou.pwd().parent(), hou.pwd().editableStage(), {kind!r})
'''

TOOL_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<shelfDocument><tool name="$HDA_DEFAULT_TOOL" label="$HDA_LABEL" icon="$HDA_ICON">
<toolMenuContext name="viewer"><contextNetType>LOP</contextNetType></toolMenuContext>
<toolMenuContext name="network"><contextOpType>$HDA_TABLE_AND_NAME</contextOpType></toolMenuContext>
<toolSubmenu>Cycles</toolSubmenu><script scriptType="python"><![CDATA[import loptoolutils
loptoolutils.genericTool(kwargs, '$HDA_NAME')]]></script></tool></shelfDocument>'''


def parameter_group(hou, kind, assign=None):
    if kind == "cameraglass":
        from cycles_houdini.camera_glass import parameter_group as camera_parameters
        return camera_parameters(hou)
    if kind == "water":
        from cycles_houdini.water_lookdev import parameter_group as water_parameters, MODULE
        module = {}
        exec(MODULE, module)
        return water_parameters(hou, assign, module)
    if kind == "brushedmetal":
        from cycles_houdini.brushedmetal_lookdev import parameter_group as brushed_parameters
        return brushed_parameters(hou, assign)
    group = hou.ParmTemplateGroup()
    def text(name, label, default="", file=False):
        template = hou.StringParmTemplate(name, label, 1, default_value=(default,))
        if file:
            template.setStringType(hou.stringParmType.FileReference)
        group.append(template)
    def scalar(name, label, default, low=0, high=1):
        group.append(hou.FloatParmTemplate(name, label, 1, default_value=(default,), min=low, max=high))
    def color(name, label, default):
        group.append(hou.FloatParmTemplate(name, label, 3, default_value=default, min=0, max=1,
                                          look=hou.parmLook.ColorSquare, naming_scheme=hou.parmNamingScheme.RGBA))
    if kind == "sunsky":
        text("primpath", "Environment Prim", "/lights/cycles_sun_sky")
        for args in (("elevation", "Sun Elevation (degrees)", 35, -90, 90),
                     ("azimuth", "Sun Azimuth (degrees)", 45, 0, 360),
                     ("intensity", "Sky Strength", 1, 0, 10),
                     ("sun_size", "Sun Angular Diameter (degrees)", .545, 0, 10),
                     ("air", "Air Density", 1, 0, 10), ("dust", "Dust Density", 1, 0, 10),
                     ("ozone", "Ozone Density", 1, 0, 10)):
            scalar(*args)
        group.append(hou.ToggleParmTemplate("fog_enabled", "Height Scattering", default_value=False))
        scalar("fog_density", "Fog Density (per stage unit)", .01, 0, 1)
        scalar("fog_height", "Fog Base Height (stage units)", 20, 0, 100)
        scalar("fog_falloff", "Fog Height Falloff", .1, 0, 10)
        color("fog_color", "Fog Scattering Color", (.75, .82, .9))
    elif kind == "world":
        text("primpath", "Environment Prim", "/lights/cycles_world")
        color("background_color", "Background / Texture Tint", (.05, .05, .05))
        scalar("strength", "Strength", 1, 0, 10)
        text("texture_path", "Environment Texture", "", file=True)
        scalar("rotation", "Rotation About Stage Up (degrees)", 0, 0, 360)
        scalar("volume_density", "World Scattering Density (per stage unit)", 0, 0, 1)
    elif kind == "cryptomatte":
        text("primpath", "RenderVar Scope", "/Render/Vars/CyclesCryptomatte")
        text("productpath", "Render Product (optional)")
        for name, label in (("object_aov", "Object IDs"), ("material_aov", "Material IDs"), ("asset_aov", "Asset IDs")):
            group.append(hou.ToggleParmTemplate(name, label, default_value=True))
        group.append(hou.IntParmTemplate("depth", "Layers (two IDs per layer)", 1, default_value=(2,), min=1, max=8))
    else:
        raise ValueError(kind)
    return group


def build_lookdev_hdas(otls_dir: Path):
    import hou
    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    assets = {}
    for kind, label in (("sunsky", "Cycles Sun & Sky"), ("world", "Cycles World"),
                        ("cryptomatte", "Cycles Cryptomatte"), ("water", "Cycles Water"),
                        ("brushedmetal", "Cycles Brushed Metal"), ("cameraglass", "Cycles Camera Glass")):
        subnet = stage.createNode("subnet", f"build_cycles_{kind}")
        python = subnet.createNode("pythonscript", "author_native_cycles_usd")
        python.setInput(0, subnet.indirectInputs()[0])
        if kind == "cameraglass":
            from cycles_houdini.camera_glass import AUTHOR_SCRIPT
            python.parm("python").set(AUTHOR_SCRIPT)
        elif kind == "water":
            from cycles_houdini.water_lookdev import AUTHOR_SCRIPT
            python.parm("python").set(AUTHOR_SCRIPT)
        elif kind == "brushedmetal":
            from cycles_houdini.brushedmetal_lookdev import AUTHOR_SCRIPT
            python.parm("python").set(AUTHOR_SCRIPT)
        else:
            python.parm("python").set(COOK.format(kind=kind))
        assign = None
        if kind in ("water", "brushedmetal"):
            assign = subnet.createNode("assignmaterial", "assign")
            assign.setInput(0, python)
            assign.parm("primpattern1").setExpression('chs("../primpattern")', hou.exprLanguage.Hscript)
            assign.parm("matspecpath1").setExpression('chs("../materialpath")', hou.exprLanguage.Hscript)
            assign.parm("enable1").setExpression('strcmp(chs("../primpattern"), "") != 0', hou.exprLanguage.Hscript)
        output = subnet.node("output0") or subnet.createNode("output", "OUT")
        output.setInput(0, assign or python)
        (assign or python).setDisplayFlag(True)
        group = parameter_group(hou, kind, assign)
        subnet.setParmTemplateGroup(group)
        path = otls_dir / f"lop_cycles_{kind}.hda"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        asset = subnet.createDigitalAsset(name=f"cycles::{kind}::1.0", hda_file_name=str(path),
                                           description=label, min_num_inputs=0, max_num_inputs=1)
        definition = asset.type().definition()
        definition.setParmTemplateGroup(group)
        definition.setIcon("LOP_light" if kind in ("sunsky", "world") else "LOP_materiallibrary")
        definition.addSection("Tools.shelf", TOOL_XML)
        definition.addSection("MessageNodes", "assign" if assign else "author_native_cycles_usd")
        if kind == "water":
            from cycles_houdini.water_lookdev import MODULE
            definition.addSection("PythonModule", MODULE)
            definition.setExtraFileOption("PythonModule/IsPython", True)
            definition.addSection("OnCreated", "kwargs['node'].hm().on_created(kwargs['node'])")
            definition.setExtraFileOption("OnCreated/IsPython", True)
        definition.addSection("Help", f"= {label} =\n\nAuthors native Cycles USD shader graphs through its parameter interface.\n")
        definition.save(str(path), asset)
        assets[kind] = str(path)
        asset.destroy()
        print(f"SAVED: {path}", flush=True)
    return assets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, default=ROOT / "houdini/otls")
    args = parser.parse_args()
    build_lookdev_hdas(args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
