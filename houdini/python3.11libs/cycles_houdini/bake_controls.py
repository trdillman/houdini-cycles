"""Install typed Cycles texture-bake properties on a Render Settings LOP.

SPDX-License-Identifier: Apache-2.0
"""
from __future__ import annotations

from typing import Any
from cycles_houdini import render_settings_bridge as bridge


SPECS = (
    bridge.CyclesRenderSettingControlSpec('cycles_bake_target', 'Bake Target Prim', 'cycles:bake:target', 'string', '', 'string'),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_uv_map', 'UV Primvar (blank = default)', 'cycles:bake:uv_map', 'string', '', 'string'),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_sources', 'Source Prim Paths', 'cycles:bake:sources', 'string', '', 'string'),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_cage', 'Cage Prim', 'cycles:bake:cage', 'string', '', 'string'),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_instance', 'Target Instance', 'cycles:bake:instance', 'int', 0, 'int', 0),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_udim', 'UDIM Tile', 'cycles:bake:udim', 'int', 1001, 'int', 0),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_cage_extrusion', 'Cage Extrusion', 'cycles:bake:cage_extrusion', 'float', 0.0, 'float', 0.0),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_max_distance', 'Max Ray Distance (0 = unlimited)', 'cycles:bake:max_distance', 'float', 0.0, 'float', 0.0),
    bridge.CyclesRenderSettingControlSpec('cycles_bake_normal_space', 'Normal Space', 'cycles:bake:normal_space', 'string', 'world', 'string_menu',
                                          menu_items=('world', 'object', 'tangent', 'tangent_signed'),
                                          menu_labels=('World', 'Object', 'Tangent 0–1', 'Tangent -1–1')),
)


def install(node: Any, *, hou_module: Any = None) -> bool:
    """Add a bake folder, preserving existing values; return whether it changed."""
    if not bridge._is_render_settings_node(node):
        raise ValueError('Select a standard Render Settings LOP')
    hou = hou_module
    if hou is None:
        import hou as hou
    group = node.parmTemplateGroup()
    names = [name for spec in SPECS for name in (spec.parm_name, spec.parm_name + '_control')]
    present = [group.find(name) is not None for name in names]
    if all(present):
        return False
    if any(present):
        raise RuntimeError('Partial Cycles bake controls detected; refusing to overwrite them')
    bridge._append_cycles_render_settings_folder(group, hou, 'cycles_texture_bake', 'Cycles Texture Bake', SPECS)
    node.setParmTemplateGroup(group)
    return True


def install_on_selected() -> None:
    import hou
    selected = hou.selectedNodes()
    if len(selected) != 1:
        raise ValueError('Select one Render Settings LOP')
    install(selected[0], hou_module=hou)
