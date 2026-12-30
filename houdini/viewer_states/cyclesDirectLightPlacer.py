"""Direct Cycles surface light placement using native Houdini picking and undo."""
import hou
from cycles_houdini import direct_light


class State:
    def __init__(self, state_name, scene_viewer):
        self.scene_viewer = scene_viewer
        self.light = None
        self.hit = None
        self.shadow_target = None
        self.distance = 5.0
        self.mode = 'specular'

    def onEnter(self, kwargs):
        selected = [n for n in hou.selectedNodes() if n.type().name() == direct_light.HDA_TYPE_NAME]
        if len(selected) != 1:
            raise ValueError('Select exactly one Cycles Light')
        self.light = selected[0]
        if direct_light.resolve_reference(self.light).mode == 'dome':
            raise ValueError('Dome lighting has no position; use its rotation controls')
        self.scene_viewer.setPromptMessage('Click surface to place and aim. Shift-click: shadow target. Wheel: distance. Shift-wheel: size. Esc: exit.')

    def onExit(self, kwargs):
        self.scene_viewer.clearPromptMessage()

    def onGenerate(self, kwargs):
        # setCurrentState can generate a state without first delivering onEnter.
        self.onEnter(kwargs)

    def _place(self):
        if self.hit is None:
            return
        point, normal, ray = self.hit
        position = hou.Vector3(direct_light.placement_position(point, normal, ray, self.distance, self.mode, self.shadow_target))
        direction = (hou.Vector3(point) - position).normalized()
        up = hou.Vector3(0, 1, 0) if abs(direction[1]) < 0.99 else hou.Vector3(1, 0, 0)
        scale = self.light.worldTransform().extractScales()
        transform = hou.hmath.buildScale(scale) * hou.hmath.buildRotateLookAt(position, hou.Vector3(point), up) * hou.hmath.buildTranslate(position)
        with hou.undos.group('Place Cycles Light'):
            self.light.setWorldTransform(transform)

    def _report(self, action):
        try:
            action()
        except Exception as exc:
            self.scene_viewer.setPromptMessage(str(exc), hou.promptMessageType.Warning)

    def onMouseEvent(self, kwargs):
        event = kwargs['ui_event']
        if event.reason() != hou.uiEventReason.Picked or not event.device().isLeftButton():
            return False
        def pick():
            point, normal = direct_light.pick_visible_surface(*event.ray(), hou_module=hou)
            if event.device().isShiftKey():
                self.shadow_target = tuple(point)
                self.scene_viewer.setPromptMessage('Shadow target set; click the shadow-casting pivot')
                return
            self.hit = (tuple(point), tuple(normal), tuple(event.ray()[1]))
            self._place()
        self._report(pick)
        return True

    def onMouseWheelEvent(self, kwargs):
        event = kwargs['ui_event']
        factor = 1.1 ** max(-10, min(10, event.device().mouseWheel()))
        def adjust():
            if event.device().isShiftKey():
                with hou.undos.group('Resize Cycles Light'):
                    scale = self.light.parmTuple('s')
                    scale.set(tuple(v * factor for v in scale.eval()))
            else:
                self.distance = max(0.001, min(1e6, self.distance * factor))
                kwargs['state_parms']['distance']['value'] = self.distance
                self._place()
        self._report(adjust)
        return True

    def onParmChangeEvent(self, kwargs):
        self.mode = str(kwargs['state_parms']['mode']['value'])
        self.distance = float(kwargs['state_parms']['distance']['value'])
        self._report(self._place)


def createViewerStateTemplate():
    template = hou.ViewerStateTemplate('cyclesDirectLightPlacer', 'Cycles Light Placer', hou.objNodeTypeCategory())
    template.bindFactory(State)
    template.bindIcon('Cycles_Light.svg')
    template.bindParameter(hou.parmTemplateType.Menu, name='mode', label='Mode', menu_items=[('specular', 'Specular'), ('diffuse', 'Diffuse'), ('shadow', 'Shadow')], default_value='specular')
    template.bindParameter(hou.parmTemplateType.Float, name='distance', label='Distance', default_value=5.0, min_limit=0.001, max_limit=1000)
    return template
