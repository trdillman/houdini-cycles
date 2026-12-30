"""One-click Solaris focus picker for the package Camera LOP."""

import hou

from cycles_houdini import render_controls_panel


class State:
    def __init__(self, state_name, scene_viewer):
        self.scene_viewer = scene_viewer

    def onEnter(self, kwargs):
        self.scene_viewer.setPromptMessage(
            "Legacy Solaris Focus Picker: click visible Solaris geometry"
        )

    def onExit(self, kwargs):
        self.scene_viewer.clearPromptMessage()

    def onMouseEvent(self, kwargs):
        ui_event = kwargs["ui_event"]
        device = ui_event.device()
        if ui_event.reason() != hou.uiEventReason.Picked or not device.isLeftButton():
            return False
        try:
            viewport, x, y = render_controls_panel.viewport_pixel_from_ui_event(ui_event)
            position, distance = render_controls_panel.focus_camera_at_viewport_pixel(
                viewport,
                x,
                y,
                hou_module=hou,
            )
            self.scene_viewer.setPromptMessage(
                f"Focused at {distance:.6g} stage units ({position[0]:.4g}, {position[1]:.4g}, {position[2]:.4g})"
            )
        except Exception as exc:
            self.scene_viewer.setPromptMessage(
                f"Legacy Solaris Focus Picker: {exc}",
                hou.promptMessageType.Warning,
            )
        return True


def createViewerStateTemplate():
    template = hou.ViewerStateTemplate(
        "cyclesFocusPicker",
        "Legacy Solaris Focus Picker",
        hou.lopNodeTypeCategory(),
    )
    template.bindFactory(State)
    return template
