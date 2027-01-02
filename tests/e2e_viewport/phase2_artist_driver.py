# SPDX-License-Identifier: Apache-2.0
"""Run only inside the explicitly leased Houdini GUI via dedicated MCP.

Every edit uses a real LOP, product widget, viewer state, or viewport camera.
This module records raw observations; the external scorer decides acceptance.
"""
from __future__ import annotations

import hashlib
import ctypes
import json
import os
from pathlib import Path
import re
import time
import traceback

import hou
from PySide6 import QtCore, QtTest, QtWidgets

_driver = None


SCENE_CODE = '''import hou
from pxr import Gf, Sdf, UsdGeom, UsdLux, UsdRender, UsdShade
s = hou.pwd().editableStage()
r = UsdRender.Settings.Define(s, '/Render/Settings')
r.CreateCameraRel().SetTargets(['/World/Camera'])
p = UsdRender.Product.Define(s, '/Render/Products/Viewport')
p.CreateProductTypeAttr('raster')
p.CreateProductNameAttr('artist_phase2.exr')
p.CreateResolutionAttr(Gf.Vec2i(640,480))
p.CreateCameraRel().SetTargets(['/World/Camera'])
for name, dtype in (('color','color4f'),('depth','float'),('normal','normal3f')):
    v = UsdRender.Var.Define(s, '/Render/Vars/'+name)
    v.CreateSourceTypeAttr('raw');v.CreateSourceNameAttr(name);v.CreateDataTypeAttr(dtype)
v=UsdRender.Var.Define(s,'/Render/Vars/lpe_direct')
v.CreateSourceTypeAttr('raw');v.CreateSourceNameAttr('lpe:C<RD>L');v.CreateDataTypeAttr('color3f')
p.CreateOrderedVarsRel().SetTargets([Sdf.Path('/Render/Vars/'+name) for name in ('color','depth','normal','lpe_direct')])
r.CreateProductsRel().SetTargets([p.GetPath()])
for name, ty, value in (
    ('cycles:samples', Sdf.ValueTypeNames.Int, 32),
    ('cycles:seed', Sdf.ValueTypeNames.Int, 17),
    ('cycles:use_denoising', Sdf.ValueTypeNames.Bool, False),
    ('cycles:device_type', Sdf.ValueTypeNames.String, DEVICE),
    ('cycles:hud:enabled', Sdf.ValueTypeNames.Bool, True),
    ('cycles:viewport:pixel_size', Sdf.ValueTypeNames.Int, 1),
    ('cycles:viewport:navigation_pixel_size', Sdf.ValueTypeNames.Int, 4)):
    r.GetPrim().CreateAttribute(name, ty, custom=True).Set(value)
for name, color in (('White', (.8,.8,.8)), ('Black', (.015,.015,.015))):
    m = UsdShade.Material.Define(s, '/World/Looks/'+name)
    p = UsdShade.Shader.Define(s, m.GetPath().AppendChild('P'))
    p.CreateIdAttr('UsdPreviewSurface')
    p.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*color))
    p.CreateInput('roughness', Sdf.ValueTypeNames.Float).Set(.7)
    m.CreateSurfaceOutput().ConnectToSource(p.ConnectableAPI(), 'surface')
    points, uvs = [], []
    for y in range(24):
        for x in range(24):
            if ((x+y)%2 == 0) != (name == 'White'):
                continue
            for dx,dy in ((0,0),(1,0),(1,1),(0,1)):
                px=-1.4+(x+dx)*2.8/24
                points.append(Gf.Vec3f(px, -1.4+(y+dy)*2.8/24, .15*px))
                uvs.append(Gf.Vec2f((x+dx)/24, (y+dy)/24))
    mesh = UsdGeom.Mesh.Define(s, '/World/'+name)
    mesh.CreatePointsAttr(points)
    mesh.CreateFaceVertexCountsAttr([4]*(len(points)//4))
    mesh.CreateFaceVertexIndicesAttr(list(range(len(points))))
    mesh.CreateSubdivisionSchemeAttr('none')
    UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, 'faceVarying').Set(uvs)
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(m)
for name, pos, group in (('KeyA',(-1.6,1.5,3),'key'), ('KeyB',(-.7,1,3),'key'), ('Fill',(1.5,-1,3),'fill')):
    light = UsdLux.SphereLight.Define(s, '/World/'+name)
    light.CreateIntensityAttr(8)
    light.CreateRadiusAttr(.15)
    light.CreateNormalizeAttr(True)
    UsdGeom.Xformable(light).AddTranslateOp().Set(Gf.Vec3d(*pos))
    light.GetPrim().CreateAttribute('inputs:cycles:light_group', Sdf.ValueTypeNames.Token).Set(group)
'''


def create_camera(stage, source):
    camera=stage.createNode('camera','cycles_camera')
    camera.setInput(0,source)
    camera.parm('primpath').set('/World/Camera')
    camera.parmTuple('t').set((0,0,6))
    camera.parm('focalLength').set(40)
    camera.parm('horizontalAperture').set(36)
    camera.parm('focusDistance').set(1)
    camera.parm('fStop').set(.3)
    return camera


class Driver:
    def __init__(self, config):
        self.config = config
        self.out = Path(config['output_dir'])
        self.trace = Path(config['display_trace'])
        self.state = {'status': 'starting', 'cases': {}, 'events': [], 'error': '', 'identity': {}}
        self.viewer = None
        self.mixer = None
        self.settings = {'hud': True, 'wire': False, 'aov': 'color', 'cop': False}
        self.original_renderer = ''
        self.started = time.monotonic()
        self.observer = QtCore.QTimer()
        self.observer.timeout.connect(self.observe_compile)

    def flush(self):
        target = self.out / 'artist_observations.json'
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.state, indent=2), encoding='utf-8')
        temporary.replace(target)

    def raw_trace(self, offset=0):
        if not self.trace.is_file():
            return ''
        with self.trace.open('rb') as stream:
            stream.seek(offset)
            return stream.read().decode('utf-8', errors='replace')

    def mark(self):
        return self.trace.stat().st_size if self.trace.is_file() else 0

    def capture(self, name, offset):
        if 'renderer_binary' not in self.state['identity']:
            kernel = ctypes.WinDLL('kernel32',use_last_error=True)
            kernel.GetModuleHandleW.argtypes=[ctypes.c_wchar_p]
            kernel.GetModuleHandleW.restype=ctypes.c_void_p
            kernel.GetModuleFileNameW.argtypes=[ctypes.c_void_p,ctypes.c_wchar_p,ctypes.c_uint]
            kernel.GetModuleFileNameW.restype=ctypes.c_uint
            module=kernel.GetModuleHandleW('hdCycles.dll')
            value=ctypes.create_unicode_buffer(32768)
            if not module or not kernel.GetModuleFileNameW(module,value,len(value)):
                raise RuntimeError('Cannot identify actual loaded native renderer DLL')
            binary=Path(value.value).resolve()
            self.state['identity']['renderer_binary']={'path':str(binary),'sha256':hashlib.sha256(binary.read_bytes()).hexdigest()}
        window = self.viewer.qtWindow()
        image = QtWidgets.QApplication.primaryScreen().grabWindow(int(window.winId()))
        if image.isNull():
            raise RuntimeError('Actual Scene Viewer window capture is empty')
        file = self.out / (name+'.png')
        if not image.save(str(file), 'PNG'):
            raise RuntimeError('Cannot save actual viewport capture')
        raw = self.raw_trace(offset)
        trace_file = self.out / (name+'.display.log')
        trace_file.write_text(raw, encoding='utf-8')
        stage = hou.node('/stage').displayNode().stage()
        authored = {}
        for name_ in ('KeyA','KeyB','Fill'):
            prim = stage.GetPrimAtPath('/World/'+name_)
            authored[name_] = {key: self.json_value(prim.GetAttribute(key).Get())
                               for key in ('inputs:intensity','inputs:exposure','inputs:color')}
        result = {'image': str(file), 'image_sha256': hashlib.sha256(file.read_bytes()).hexdigest(),
                  'display_trace': str(trace_file), 'trace_sha256': hashlib.sha256(trace_file.read_bytes()).hexdigest(),
                  'renderer': self.viewer.currentHydraRenderer(), 'camera': self.viewer.curViewport().cameraPath(),
                  'displayed_lop': hou.node('/stage').displayNode().path(), 'authored_lights': authored,
                  'focus_distance': self.camera.parm('focusDistance').eval(),
                  'settings': dict(self.settings), 'elapsed': time.monotonic()-self.started}
        result['aov_source'] = stage.GetPrimAtPath('/Render/Vars/'+self.settings['aov']).GetAttribute('sourceName').Get()
        if name == 'hud_values':
            from vram_tracker import sample_pid_tree
            result['vram'] = sample_pid_tree(os.getpid(),checkpoint=name)
        if name.startswith('cop_'):
            result['cop_category'] = self.cop.type().category().name()
            result['cop_file'] = stage.GetPrimAtPath('/World/Looks/Cop/Tex').GetAttribute('inputs:file').Get().path
            cache = Path(os.environ['HDCYCLES_TEXTURE_CACHE_DIR'])
            result['cop_cache'] = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in cache.glob('hdcycles_op_*.exr')}
        self.state['cases'][name] = result
        self.flush()

    @staticmethod
    def json_value(value):
        if value is None or isinstance(value, (str,int,float,bool)):
            return value
        return list(value)

    def fail(self, error):
        self.state['status'] = 'failed'
        self.state['error'] = str(error)
        self.state['traceback'] = traceback.format_exc()
        self.finish()

    def finish(self):
        self.observer.stop()
        try:
            if self.viewer is not None and self.original_renderer:
                self.viewer.setHydraRenderer(self.original_renderer)
        except Exception as error:
            self.state['restore_error'] = str(error)
        self.flush()

    def later(self, callback, delay=0):
        def guarded():
            try:
                callback()
            except Exception as error:
                self.fail(error)
        QtCore.QTimer.singleShot(delay, guarded)

    def settle(self, name, callback, *, offset=None, deadline=None, complete=True):
        offset = self.mark() if offset is None else offset
        deadline = time.monotonic()+45 if deadline is None else deadline
        def poll():
            trace = self.raw_trace(offset)
            published = 'event=display_driver_upload_success_resource_published' in trace
            converged = re.search(r'event=display_driver_upload_success_resource_published .*converged=1\b',trace)
            # Completion comes from the actual published render buffer even
            # with HUD disabled; neither a delay nor a screenshot implies it.
            ready = published and bool(converged)
            if ready and time.monotonic() >= deadline-42:
                self.capture(name, offset)
                self.later(callback, 150)
            elif time.monotonic() >= deadline:
                raise RuntimeError('No fresh completed viewport frame for '+name)
            else:
                self.later(poll, 100)
        self.later(poll, 200)

    def write_controls(self, **changes):
        self.settings.update(changes)
        payload = repr(json.dumps(self.settings))
        self.controls.parm('python').set('''import hou,json
from pxr import Sdf,UsdShade,UsdRender,Gf
data=json.loads(PAYLOAD)
s=hou.pwd().editableStage()
r=s.GetPrimAtPath('/Render/Settings')
for name,ty,value in (('cycles:hud:enabled',Sdf.ValueTypeNames.Bool,data['hud']),
 ('cycles:viewport:wireframe_overlay',Sdf.ValueTypeNames.Bool,data['wire']),
 ('cycles:display_aov',Sdf.ValueTypeNames.String,data['aov'])):
 r.CreateAttribute(name,ty,custom=True).Set(value)
product=UsdRender.Product(s.GetPrimAtPath('/Render/Products/Viewport'))
ordered=[data['aov'],*[name for name in ('color','depth','normal','lpe_direct') if name!=data['aov']]]
product.CreateOrderedVarsRel().SetTargets([Sdf.Path('/Render/Vars/'+name) for name in ordered])
if data['cop']:
 m=UsdShade.Material.Define(s,'/World/Looks/Cop')
 p=UsdShade.Shader.Define(s,m.GetPath().AppendChild('P'));p.CreateIdAttr('UsdPreviewSurface')
 t=UsdShade.Shader.Define(s,m.GetPath().AppendChild('Tex'));t.CreateIdAttr('UsdUVTexture')
 t.CreateInput('file',Sdf.ValueTypeNames.Asset).Set('op:/obj/cycles_phase2_cop/texture/chk')
 st=UsdShade.Shader.Define(s,m.GetPath().AppendChild('ST'));st.CreateIdAttr('UsdPrimvarReader_float2')
 st.CreateInput('varname',Sdf.ValueTypeNames.Token).Set('st')
 t.CreateInput('st',Sdf.ValueTypeNames.Float2).ConnectToSource(st.ConnectableAPI(),'result')
 p.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(0))
 p.CreateInput('emissiveColor',Sdf.ValueTypeNames.Color3f).ConnectToSource(t.ConnectableAPI(),'rgb')
 m.CreateSurfaceOutput().ConnectToSource(p.ConnectableAPI(),'surface')
 for name in ('White','Black'):
  UsdShade.MaterialBindingAPI.Apply(s.GetPrimAtPath('/World/'+name)).Bind(m)
'''.replace('PAYLOAD', payload))
        self.controls.cook(force=True)
        if self.controls.errors():
            raise RuntimeError(str(self.controls.errors()))

    def initialize(self):
        if not hou.isUIAvailable() or hou.getenv('HC_ARTIST_ACCEPTANCE_SESSION') != self.config['run_token']:
            raise RuntimeError('Not the explicitly leased disposable artist GUI session')
        if Path(os.environ.get('HDCYCLES_IPR_DISPLAY_DIAG_FILE','')).resolve() != self.trace.resolve():
            raise RuntimeError('The GUI is not writing the requested native display trace')
        if not os.environ.get('HDCYCLES_IPR_VERIFY_RAW_AOV'):
            raise RuntimeError('Enable native raw CPU/GPU AOV verification for this qualification session')
        pref=Path(hou.getenv('HOUDINI_USER_PREF_DIR') or '').resolve()
        if pref!=Path(self.config['preference_root']).resolve() or pref==Path.home()/'houdini21.0':
            raise RuntimeError('The GUI is not using the exact task-local preference root')
        if hou.node('/stage').children():
            raise RuntimeError('Artist gate requires an empty disposable /stage, never replaces user nodes')
        self.state['identity'] = {'pid':os.getpid(), 'houdini':hou.applicationVersionString(),
                                 'preference_root':hou.getenv('HOUDINI_USER_PREF_DIR'),
                                 'package_path':hou.getenv('HOUDINI_PATH'), 'run_token':hou.getenv('HC_ARTIST_ACCEPTANCE_SESSION'),
                                 'scene_path':hou.hipFile.path()}
        from cycles_houdini import light_mixer
        implementation = Path(light_mixer.__file__).resolve()
        if not implementation.is_relative_to(Path(self.config['package_dir']).resolve()):
            raise RuntimeError('Light Mixer was not imported from the tested package: '+str(implementation))
        self.state['identity']['mixer_implementation'] = str(implementation)
        self.state['identity']['mixer_sha256'] = hashlib.sha256(implementation.read_bytes()).hexdigest()
        desktop = hou.ui.desktop('Solaris')
        if desktop:
            desktop.setAsCurrent()
        self.viewer = hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
        if self.viewer is None:
            raise RuntimeError('No real Scene Viewer in leased Solaris desktop')
        self.original_renderer = self.viewer.currentHydraRenderer()
        stage = hou.node('/stage')
        self.source = stage.createNode('pythonscript','cycles_phase2_source')
        self.source.parm('python').set(SCENE_CODE.replace('DEVICE',repr(self.config['device'])))
        self.camera = create_camera(stage,self.source)
        self.controls = stage.createNode('pythonscript','cycles_phase2_controls')
        self.controls.setInput(0,self.camera)
        self.write_controls()
        self.controls.setDisplayFlag(True)
        self.viewer.setCurrentNode(self.controls)
        self.viewer.curViewport().setCamera('/World/Camera')
        if self.viewer.curViewport().cameraPath() != '/World/Camera':
            raise RuntimeError('Scene Viewer did not select actual USD camera')
        target = next(r for r in self.viewer.hydraRenderers() if 'cycles' in r.lower())
        self.state['status'] = 'running'
        offset = self.mark()
        self.observer.start(25)
        self.viewer.setHydraRenderer(target)
        self.settle('focus_before', self.focus_click, offset=offset)

    def observe_compile(self):
        if self.viewer is None or 'hud_compile' in self.state['cases']:
            return
        raw = self.raw_trace()
        if re.search(r'event=viewport_hud_text .*text_hex=([0-9a-f]+)', raw):
            recent = [bytes.fromhex(v).decode('utf-8') for v in re.findall(r'text_hex=([0-9a-f]+)',raw[-30000:])]
            if any(re.search(r'COMPIL|KERNEL|OSL', text) for text in recent):
                self.capture('hud_compile', max(0,self.mark()-30000))

    def focus_click(self):
        viewport = self.viewer.curViewport()
        pixel = viewport.mapToScreen(hou.Vector3(.1,.1,0))
        position, normal, hit = viewport.queryWorldPositionAndNormal(int(pixel[0]),int(pixel[1]))
        if not hit:
            raise RuntimeError('Focus fixture has no actual viewport hit')
        self.state['focus_hit'] = {'position':list(position),'pixel':list(pixel),'expected_depth':6-float(position[2])}
        point = hou.Vector3(pixel[0],pixel[1],0)*viewport.windowToViewportTransform().inverted()
        window = self.viewer.qtWindow()
        local = QtCore.QPoint(round(point[0]), window.height()-1-round(point[1]))
        global_point = window.mapToGlobal(local)
        target = QtWidgets.QApplication.widgetAt(global_point)
        if target is None:
            raise RuntimeError('No native viewport widget under focus click')
        self.viewer.setCurrentState('cyclesFocusPicker')
        offset = self.mark()
        QtTest.QTest.mouseClick(target,QtCore.Qt.LeftButton,QtCore.Qt.NoModifier,target.mapFromGlobal(global_point))
        self.state['focus_click_widget'] = target.metaObject().className()
        self.settle('focus_after',self.start_navigation,offset=offset)

    def start_navigation(self):
        self.camera.parm('fStop').set(0)
        self.viewer.setCurrentState('view')
        vp=self.viewer.curViewport();vp.useDefaultCamera()
        cam=vp.defaultCamera();cam.setTranslation((0,0,6));cam.setFocalLength(40)
        cam.setRotation(hou.hmath.buildRotate((0,0,0)).extractRotationMatrix3())
        offset=self.mark()
        self._move_index=0
        def move():
            self._move_index+=1
            cam.setTranslation((.015*self._move_index,0,6))
            layouts = re.findall(r'event=display_driver_upload_success_resource_published source_width=(\d+) source_height=(\d+) display_width=(\d+) display_height=(\d+)',self.raw_trace(offset))
            if layouts and 'navigation_reduced' not in self.state['cases']:
                sw,sh,dw,dh=map(int,layouts[-1])
                if sw < dw and sh < dh:
                    self.capture('navigation_reduced',offset)
            if self._move_index < 35:
                self.later(move,40)
            else:
                self.settle('navigation_idle', self.nonbeauty_navigation, offset=offset)
        self.later(move)

    def nonbeauty_navigation(self):
        offset=self.mark();self.write_controls(aov='depth')
        self.viewer.curViewport().defaultCamera().setTranslation((.6,0,6))
        self.settle('navigation_depth',self.normal_inspection,offset=offset)

    def normal_inspection(self):
        offset=self.mark();self.write_controls(aov='normal')
        self.settle('hud_normal',self.lpe_inspection,offset=offset)

    def lpe_inspection(self):
        offset=self.mark();self.write_controls(aov='lpe_direct')
        self.settle('hud_lpe',self.restore_beauty,offset=offset)

    def restore_beauty(self):
        offset=self.mark();self.write_controls(aov='color')
        self.viewer.curViewport().setCamera('/World/Camera')
        self.settle('hud_values', self.wire_off, offset=offset)

    def wire_off(self):
        offset=self.mark();self.write_controls(hud=False,wire=False)
        self.settle('wire_off',self.wire_on,offset=offset,complete=False)

    def wire_on(self):
        offset=self.mark();self.write_controls(wire=True)
        self.settle('wire_on',self.wire_restore,offset=offset,complete=False)

    def wire_restore(self):
        offset=self.mark();self.write_controls(wire=False)
        self.settle('wire_restored',self.start_mixer,offset=offset,complete=False)

    def start_mixer(self):
        from cycles_houdini import light_mixer, solaris_primary_ux
        opened=solaris_primary_ux.open_light_mixer_panel()
        if not opened.get('opened'):
            raise RuntimeError('Product Light Mixer panel failed to open: '+str(opened))
        def find():
            widgets=[w for w in QtWidgets.QApplication.allWidgets() if isinstance(w,light_mixer.CyclesLightMixerWidget) and w.isVisible()]
            if len(widgets)!=1:
                raise RuntimeError('Expected one actual visible product Light Mixer widget')
            self.mixer=widgets[0]
            self.mixer.refresh_btn.click()
            window=self.mixer.window()
            screen=QtWidgets.QApplication.primaryScreen()
            area=screen.availableGeometry()
            if int(window.winId()) != int(hou.qt.mainWindow().winId()):
                window.resize(min(window.width(),700),min(window.height(),area.height()-40))
                window.move(area.right()-window.width(),area.top()+20)
                QtTest.QTest.qWait(100)
            panel=self.out/'mixer_panel.png'
            image=screen.grabWindow(int(window.winId()))
            if image.isNull() or not image.save(str(panel),'PNG'):
                raise RuntimeError('Cannot capture the actual visible mixer panel')
            self.state['mixer_widget']={'class':self.mixer.metaObject().className(),'visible':self.mixer.isVisible(),
                'rows':self.mixer.table.rowCount(),'image':str(panel),'image_sha256':hashlib.sha256(panel.read_bytes()).hexdigest()}
            self.mixer_actions=iter([
                ('mixer_baseline',lambda:None),
                ('mixer_exposure',lambda:self.light_spin('KeyA',3).setValue(2)),
                ('mixer_exposure_restore',self.reset_mixer),
                ('mixer_tint',lambda:self.tint('KeyA',(.1,.2,1.4))),
                ('mixer_tint_restore',self.reset_mixer),
                ('mixer_mute',lambda:self.light_spin('KeyA',4).click()),
                ('mixer_mute_restore',self.reset_mixer),
                ('mixer_solo',lambda:self.light_spin('KeyA',5).click()),
                ('mixer_solo_restore',self.reset_mixer),
                ('mixer_group_values',self.group_values),
                ('mixer_group_values_restore',self.reset_mixer),
                ('mixer_group_mute',lambda:self.group_button('mute').click()),
                ('mixer_group_mute_restore',self.reset_mixer),
                ('mixer_group_solo',lambda:self.group_button('solo').click()),
                ('mixer_group_solo_restore',self.reset_mixer)])
            self.mixer_step()
        self.later(find,500)

    def light_spin(self,name,column):
        row=next(i for i,e in enumerate(self.mixer.state.lights) if e.name==name)
        return self.mixer.table.cellWidget(row,column)

    def tint(self,name,rgb):
        for spin,value in zip(self.light_spin(name,7).findChildren(QtWidgets.QDoubleSpinBox),rgb):
            spin.setValue(value)

    def reset_mixer(self):
        self.mixer.live_toggle.setChecked(False)
        for name in ('KeyA','KeyB','Fill'):
            self.light_spin(name,3).setValue(0)
            self.tint(name,(1,1,1))
            for column in (4,5):
                button=self.light_spin(name,column)
                if button.isChecked():button.click()
        self.mixer.live_toggle.setChecked(True)
        self.mixer.apply_btn.click()

    def group_button(self,operation):
        self.mixer.group_choice.setCurrentIndex(self.mixer.group_choice.findData('key'))
        return self.mixer.findChild(QtWidgets.QPushButton,'cycles_mixer_group_'+operation)

    def group_values(self):
        self.group_button('values')
        self.mixer.group_exposure.setValue(1)
        for spin,value in zip(self.mixer.group_color.findChildren(QtWidgets.QDoubleSpinBox),(.1,.2,1)):
            spin.setValue(value)
        self.group_button('values').click()

    def mixer_step(self):
        try:name,action=next(self.mixer_actions)
        except StopIteration:
            self.save_reopen();return
        offset=self.mark();action()
        # Initial apply exercises the real panel's ownership/branch behavior.
        if name=='mixer_baseline':self.mixer.apply_btn.click()
        self.settle(name,self.mixer_step,offset=offset,complete=False)

    def save_reopen(self):
        path=self.out/'artist_phase2.hip'
        hou.hipFile.save(str(path))
        hou.hipFile.load(str(path),suppress_save_prompt=True)
        self.camera=hou.node('/stage/cycles_camera')
        self.controls=hou.node('/stage/cycles_phase2_controls')
        offset=self.mark()
        self.viewer.setCurrentNode(hou.node('/stage').displayNode())
        self.viewer.curViewport().setCamera('/World/Camera')
        self.settle('mixer_reopened',self.start_cop,offset=offset,complete=False)

    def start_cop(self):
        geo=hou.node('/obj').createNode('geo','cycles_phase2_cop')
        net=geo.createNode('copnet','texture')
        self.cop=net.createNode('checkerboard','chk')
        if self.cop.type().category().name()!='Cop':
            raise RuntimeError('Expected actual Copernicus checkerboard')
        self.cop.parmTuple('even').set((1,1,1,1));self.cop.parmTuple('odd').set((0,0,0,1))
        offset=self.mark();self.write_controls(cop=True)
        self.settle('cop_baseline',self.change_cop,offset=offset,complete=False)

    def change_cop(self):
        self.state['cop_source_code_before']=hashlib.sha256(self.controls.parm('python').evalAsString().encode()).hexdigest()
        offset=self.mark()
        self.cop.parmTuple('even').set((1,0,0,1));self.cop.parmTuple('odd').set((0,1,0,1))
        self.settle('cop_changed',self.restore_cop,offset=offset,complete=False)

    def restore_cop(self):
        offset=self.mark()
        self.cop.parmTuple('even').set((1,1,1,1));self.cop.parmTuple('odd').set((0,0,0,1))
        self.settle('cop_restored',self.complete,offset=offset,complete=False)

    def complete(self):
        self.state['cop_source_code_after']=hashlib.sha256(self.controls.parm('python').evalAsString().encode()).hexdigest()
        self.state['status']='complete'
        self.finish()


def start(config):
    global _driver
    if _driver is not None:
        raise RuntimeError('An artist driver already exists in this GUI module')
    _driver=Driver(config)
    _driver.later(_driver.initialize)
    return {'scheduled':True}


def status():
    return _driver.state if _driver is not None else {'status':'missing'}
