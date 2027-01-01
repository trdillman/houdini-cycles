"""CPU-only native Houdini check for upgrading device menus in saved HIP files."""
import os
import sys
from pathlib import Path

import hou

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "houdini" / "python3.11libs"))
from cycles_houdini import render_settings_bridge as bridge

stage = hou.node("/stage")
nodes = []
for name in ("device_value_migration", "device_expression_migration", "device_mask_migration"):
    node = stage.createNode("rendersettings", name)
    bridge.install_cycles_render_settings_controls(node, hou_module=hou)
    group = node.parmTemplateGroup()
    template = group.find("cycles_device")
    template.setMenuItems(("CPU", "CUDA", "OPTIX"))
    template.setMenuLabels(("CPU", "CUDA", "OptiX"))
    group.replace("cycles_device", template)
    node.setParmTemplateGroup(group)
    node.setUserData(bridge.CYCLES_RENDER_SETTINGS_CONTROLS_MARKER, "8")
    nodes.append(node)
nodes[0].parm("cycles_device").set("CUDA")
nodes[1].parm("cycles_device").setExpression('"CPU"', language=hou.exprLanguage.Hscript)
nodes[2].parm("cycles_device").set("OPTIX:0,1+CPU")
for node in nodes:
    result = bridge.install_cycles_render_settings_controls(node, hou_module=hou)
    print("migration", node.path(), result, "marker", node.userData(bridge.CYCLES_RENDER_SETTINGS_CONTROLS_MARKER))
    assert result.changed
    assert "HIPRT" in node.parmTemplateGroup().find("cycles_device").menuItems()
path = os.environ["CYCLES_DEVICE_CHECK_HIP"]
hou.hipFile.save(path)
hou.hipFile.load(path, suppress_save_prompt=True)
value = hou.node("/stage/device_value_migration").parm("cycles_device")
expression = hou.node("/stage/device_expression_migration").parm("cycles_device")
mask = hou.node("/stage/device_mask_migration").parm("cycles_device")
assert value.evalAsString() == "CUDA"
assert expression.expression() == '"CPU"'
assert expression.evalAsString() == "CPU"
assert mask.evalAsString() == "OPTIX:0,1+CPU"
assert "HIPRT" in value.parmTemplate().menuItems()
print("Houdini", hou.applicationVersionString(), "value", value.evalAsString(),
      "expression", expression.expression(), "expression_value", expression.evalAsString(), "mask", mask.evalAsString(),
      "menu", value.parmTemplate().menuItems(), "hip", path)
