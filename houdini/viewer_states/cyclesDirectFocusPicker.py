"""One-click focus picker for the direct Cycles OBJ-camera workflow."""

import hou

from cycles_houdini import direct_camera, render_controls_panel


class State:
    def __init__(self, state_name, scene_viewer):
        self.scene_viewer = scene_viewer

    def onEnter(self, kwargs):
        self.scene_viewer.setPromptMessage(
            "Cycles Focus Picker: click visible geometry"
        )

    def onExit(self, kwargs):
        self.scene_viewer.clearPromptMessage()

    def onGenerate(self, kwargs):
        self.onEnter(kwargs)

    def onMouseEvent(self, kwargs):
        ui_event = kwargs["ui_event"]
        device = ui_event.device()
        if ui_event.reason() != hou.uiEventReason.Picked or not device.isLeftButton():
            return False
        try:
            viewport, x, y = render_controls_panel.viewport_pixel_from_ui_event(ui_event)
            position, distance = direct_camera.focus_camera_at_viewport_pixel(
                viewport,
                x,
                y,
                hou_module=hou,
            )
            self.scene_viewer.setPromptMessage(
                f"Focused direct camera at {distance:.6g} units "
                f"({position[0]:.4g}, {position[1]:.4g}, {position[2]:.4g})"
            )
        except Exception as exc:
            self.scene_viewer.setPromptMessage(
                f"Cycles Focus Picker: {exc}",
                hou.promptMessageType.Warning,
            )
        return True


def createViewerStateTemplate():
    template = hou.ViewerStateTemplate(
        "cyclesDirectFocusPicker",
        "Cycles Focus Picker",
        hou.objNodeTypeCategory(),
    )
    template.bindFactory(State)
    return template
