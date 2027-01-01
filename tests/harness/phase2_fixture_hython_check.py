# SPDX-License-Identifier: Apache-2.0
"""Native author/cook smoke of the exact Phase2 driver fixture; no GUI/render."""
import argparse
import importlib.util
import json
from pathlib import Path
import hou
from pxr import UsdRender

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--output-dir',type=Path,required=True)
args=parser.parse_args()
args.output_dir.mkdir(parents=True,exist_ok=False)
file=Path(__file__).resolve().parents[1]/'e2e_viewport/phase2_artist_driver.py'
spec=importlib.util.spec_from_file_location('phase2_artist_driver',file)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
node=hou.node('/stage').createNode('pythonscript','phase2_smoke')
node.parm('python').set(module.SCENE_CODE.replace('DEVICE',repr('CPU')))
try:
    node.cook(force=True)
except hou.OperationFailed:
    print(node.errors())
    raise
assert not node.errors(),node.errors()
camera=module.create_camera(hou.node('/stage'),node)
driver=object.__new__(module.Driver)
driver.settings={'hud':True,'wire':False,'aov':'color','cop':False}
driver.controls=hou.node('/stage').createNode('pythonscript','phase2_controls_smoke')
driver.controls.setInput(0,camera)
for aov in ('color','depth','normal','lpe_direct'):
    driver.write_controls(aov=aov)
driver.write_controls(cop=True)
s=driver.controls.stage()
assert len(s.GetPrimAtPath('/World/White').GetAttribute('points').Get())==1152
assert len(s.GetPrimAtPath('/World/Black').GetAttribute('points').Get())==1152
assert len(UsdRender.Product(s.GetPrimAtPath('/Render/Products/Viewport')).GetOrderedVarsRel().GetTargets())==4
assert s.GetPrimAtPath('/Render/Settings').GetAttribute('cycles:device_type').Get()=='CPU'
assert len([p for p in s.Traverse() if p.GetTypeName()=='SphereLight'])==3
assert s.GetPrimAtPath('/World/Camera').GetAttribute('focusDistance').Get()==1
assert s.GetPrimAtPath('/World/Looks/Cop/Tex').GetAttribute('inputs:file').Get().path=='op:/obj/cycles_phase2_cop/texture/chk'
s.Export(str(args.output_dir/'artist_phase2.usda'))
receipt={'author_cook_passed':True,'houdini':hou.applicationVersionString(),'gui':False,'rendered':False,
         'limits':'Exact driver fixture authoring only; no widget/viewport behavior accepted.'}
(args.output_dir/'authoring_receipt.json').write_text(json.dumps(receipt,indent=2))
print(json.dumps(receipt))
