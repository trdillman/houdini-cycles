"""Houdini authoring check, separate from a renderer bake acceptance test."""
from pathlib import Path
import sys

import hou

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'houdini' / 'python3.11libs'))
from cycles_houdini import bake_controls

node = hou.node('/stage').createNode('rendersettings', 'bake_controls_check')
assert bake_controls.install(node, hou_module=hou)
assert not bake_controls.install(node, hou_module=hou)
for name, value in (('cycles_bake_target', '/World/Target'),
                    ('cycles_bake_sources', '/World/Source'),
                    ('cycles_bake_normal_space', 'tangent'),
                    ('cycles_bake_cage_extrusion', 0.5)):
    node.parm(name + '_control').set('set')
    node.parm(name).set(value)
node.cook(force=True)
stage = node.stage()
prim = stage.GetPrimAtPath('/Render/rendersettings')
assert prim.IsValid(), node.errors()
for name, expected in (('cycles:bake:target', '/World/Target'),
                       ('cycles:bake:sources', '/World/Source'),
                       ('cycles:bake:normal_space', 'tangent'),
                       ('cycles:bake:cage_extrusion', 0.5)):
    actual = prim.GetAttribute(name).Get()
    assert actual == expected, (name, actual)
    print(name, actual)
