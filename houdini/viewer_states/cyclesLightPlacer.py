"""Viewport placement state for the Cycles Universal Light Object HDA."""

from __future__ import annotations

import hou

from cycles_houdini import universal_light


STATE_NAME = "cyclesLightPlacer"


def _light_node(kwargs):
    node = kwargs.get("node")
    if node is not None and node.type().name() == universal_light.HDA_TYPE_NAME:
        return node
    selected = [
        item
        for item in hou.selectedNodes()
        if item.type().name() == universal_light.HDA_TYPE_NAME
    ]
    return selected[0] if len(selected) == 1 else None


def _placement(ui_event):
    snapping = ui_event.snappingRay()
    if isinstance(snapping, dict) and snapping.get("snapped"):
        position = snapping.get("snapped_position")
        if position is not None:
            return tuple(float(value) for value in position)
    origin, direction = ui_event.ray()
    return tuple(float(origin[index] + direction[index] * 5.0) for index in range(3))


class State:
    def __init__(self, state_name, scene_viewer):
        self.scene_viewer = scene_viewer

    def onEnter(self, kwargs):
        self.scene_viewer.setPromptMessage(
            "Cycles Light Placer: click geometry or empty space to place the selected Universal Light"
        )

    def onExit(self, kwargs):
        self.scene_viewer.clearPromptMessage()

    def onMouseEvent(self, kwargs):
        ui_event = kwargs["ui_event"]
        device = ui_event.device()
        if ui_event.reason() != hou.uiEventReason.Picked or not device.isLeftButton():
            return False
        node = _light_node(kwargs)
        if node is None:
            self.scene_viewer.setPromptMessage(
                "Select exactly one Cycles Universal Light before placing it",
                hou.promptMessageType.Warning,
            )
            return True
        try:
            node.parmTuple("t").set(_placement(ui_event))
            universal_light.sync_to_solaris(node, hou_module=hou)
            self.scene_viewer.setPromptMessage(
                f"Placed {node.path()}; click again to reposition"
            )
        except Exception as exc:
            self.scene_viewer.setPromptMessage(
                f"Cycles Light Placer: {exc}",
                hou.promptMessageType.Warning,
            )
        return True


def createViewerStateTemplate():
    template = hou.ViewerStateTemplate(
        STATE_NAME,
        "Cycles Light Placer",
        hou.objNodeTypeCategory(),
    )
    template.bindFactory(State)
    template.bindIcon("Cycles_Light.svg")
    return template
