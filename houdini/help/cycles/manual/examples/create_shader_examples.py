#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Author and reopen complete advanced manual examples; never launch a renderer."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender, UsdShade
from create_quickstart import create


def author(args: argparse.Namespace) -> dict:
    output = args.output.resolve()
    create(output)  # Refuses to overwrite an existing scene.
    stage = Usd.Stage.Open(str(output))
    settings = UsdRender.Settings(stage.GetPrimAtPath('/Render/Settings'))
    settings.GetPrim().CreateAttribute('cycles:device_type', Sdf.ValueTypeNames.Token).Set('CPU')
    settings.GetPrim().CreateAttribute('cycles:use_osl', Sdf.ValueTypeNames.Bool).Set(False)
    product = UsdRender.Product(stage.GetPrimAtPath('/Render/Products/Beauty'))
    product.CreateProductNameAttr(str(output.with_suffix('.exr')))

    if args.kind in ('hair', 'glass'):
        material = UsdShade.Material.Define(stage, '/World/Looks/Example')
        shader = UsdShade.Shader.Define(stage, '/World/Looks/Example/Surface')
        values = {}
        if args.kind == 'hair':
            stage.RemovePrim('/World/Subject')
            shape = UsdGeom.BasisCurves.Define(stage, '/World/Fibers')
            shape.CreateTypeAttr('linear')
            shape.CreatePointsAttr([Gf.Vec3f(i * .065, y, 0) for i in range(-18, 19) for y in (.1, 2.1)])
            shape.CreateCurveVertexCountsAttr([2] * 37)
            shape.CreateWidthsAttr([.05])
            shape.SetWidthsInterpolation('constant')
            shader.CreateIdAttr('kma_hair')
            values = {'baseColor': (Sdf.ValueTypeNames.Color3f, (.8, .45, .18)),
                      'melanin': (Sdf.ValueTypeNames.Float, .3),
                      'roughness': (Sdf.ValueTypeNames.Float, .3),
                      'roughness_advanced': (Sdf.ValueTypeNames.Int, 1),
                      'roughness_ttscale': (Sdf.ValueTypeNames.Float, args.hair_tt_scale),
                      'roughness_trtscale': (Sdf.ValueTypeNames.Float, args.hair_trt_scale),
                      'tint': (Sdf.ValueTypeNames.Color3f, tuple(args.hair_tint)),
                      'melaninRandomize': (Sdf.ValueTypeNames.Float, .5),
                      'roughnessRandomize': (Sdf.ValueTypeNames.Float, .3),
                      'customHairID': (Sdf.ValueTypeNames.Int, 1),
                      'hairID': (Sdf.ValueTypeNames.Int, args.hair_id),
                      'randSeed': (Sdf.ValueTypeNames.Int, args.hair_seed)}
            context, terminal = 'kma', 'out'
        else:
            shape = UsdGeom.Cube(stage.GetPrimAtPath('/World/Subject'))
            shader.CreateIdAttr('cycles_principled_bsdf')
            values = {'base_color': (Sdf.ValueTypeNames.Color3f, (.9, .95, 1)),
                      'roughness': (Sdf.ValueTypeNames.Float, .3),
                      'transmission_weight': (Sdf.ValueTypeNames.Float, 1),
                      'ior': (Sdf.ValueTypeNames.Float, 1.45),
                      'transmission_roughness': (Sdf.ValueTypeNames.Float, args.transmission_roughness)}
            context, terminal = 'cycles', 'BSDF'
        for name, (value_type, value) in values.items():
            shader.CreateInput(name, value_type).Set(value)
        material.CreateSurfaceOutput(context).ConnectToSource(shader.CreateOutput(terminal, Sdf.ValueTypeNames.Token))
        UsdShade.MaterialBindingAPI.Apply(shape.GetPrim()).Bind(material)
    elif args.kind == 'lighting':
        emitter = UsdGeom.Mesh.Define(stage, '/World/Emitter')
        emitter.CreatePointsAttr([(-2, 3, -1), (2, 3, -1), (2, 3, 1), (-2, 3, 1)])
        emitter.CreateFaceVertexCountsAttr([4])
        emitter.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
        emitter.CreateSubdivisionSchemeAttr('none')
        UsdLux.MeshLightAPI.Apply(emitter.GetPrim())
        light = UsdLux.LightAPI.Apply(emitter.GetPrim())
        light.CreateIntensityAttr(10)
        light.CreateNormalizeAttr(False)
        light.CreateMaterialSyncModeAttr('noMaterialResponse')
        light.CreateDiffuseAttr(.25)
        light.CreateSpecularAttr(2)
        dome = UsdLux.DomeLight.Define(stage, '/World/Dome')
        dome.CreateIntensityAttr(.2)
        dome.CreateDiffuseAttr(1)
        dome.CreateSpecularAttr(.5)
        stage.GetPrimAtPath('/World/Key').CreateAttribute('inputs:cycles:light_group', Sdf.ValueTypeNames.Token).Set('key')
        key = UsdRender.Var.Define(stage, '/Render/Vars/Key')
        key.CreateSourceTypeAttr('raw')
        key.CreateSourceNameAttr('lightgroup:key')
        key.CreateDataTypeAttr('color3f')
        product.CreateOrderedVarsRel().SetTargets([Sdf.Path('/Render/Vars/Beauty'), key.GetPath()])
    else:
        stage.RemovePrim('/World/Subject')
        points = UsdGeom.Points.Define(stage, '/World/Splats')
        points.CreatePointsAttr([(0, 1, .3), (.15, 1, -.3)])
        for name, value_type, value, interpolation in (
                ('cycles:gaussian_splats', Sdf.ValueTypeNames.Bool, True, 'constant'),
                ('scales', Sdf.ValueTypeNames.Vector3fArray, [(.7, .7, .15)] * 2, 'vertex'),
                ('orientations', Sdf.ValueTypeNames.QuatfArray, [Gf.Quatf(1)] * 2, 'vertex'),
                ('opacities', Sdf.ValueTypeNames.FloatArray, [.5, .5], 'vertex'),
                ('radiance:sphericalHarmonicsDegree', Sdf.ValueTypeNames.Int, 0, 'constant'),
                ('radiance:sphericalHarmonicsCoefficients', Sdf.ValueTypeNames.Vector3fArray,
                 [(1.77245, -1.77245, -1.77245), (-1.77245, -1.77245, 1.77245)], 'vertex')):
            attribute = points.GetPrim().CreateAttribute('primvars:' + name, value_type)
            attribute.Set(value)
            attribute.SetMetadata('interpolation', interpolation)
        settings.GetPrim().CreateAttribute('cycles:integrator:use_gsplat_peeling', Sdf.ValueTypeNames.Bool).Set(True)
        settings.GetPrim().CreateAttribute('cycles:integrator:gsplat_peel_transmittance_min', Sdf.ValueTypeNames.Float).Set(.0001)

    stage.GetRootLayer().Save()
    reopened = Usd.Stage.Open(str(output))
    assert reopened and reopened.GetPrimAtPath('/Render/Settings')
    assert UsdRender.Product(reopened.GetPrimAtPath('/Render/Products/Beauty')).GetOrderedVarsRel().GetTargets()
    if args.kind in ('hair', 'glass'):
        saved = UsdShade.Shader(reopened.GetPrimAtPath('/World/Looks/Example/Surface'))
        for name, (_, value) in values.items():
            actual = saved.GetInput(name).Get()
            if isinstance(value, tuple):
                assert all(abs(a - b) < 1e-5 for a, b in zip(actual, value)), name
            elif isinstance(value, float):
                assert abs(actual - value) < 1e-5, name
            else:
                assert actual == value, name
    elif args.kind == 'lighting':
        assert UsdLux.LightAPI(reopened.GetPrimAtPath('/World/Emitter')).GetDiffuseAttr().Get() == .25
        assert UsdLux.LightAPI(reopened.GetPrimAtPath('/World/Emitter')).GetSpecularAttr().Get() == 2
        assert UsdLux.DomeLight(reopened.GetPrimAtPath('/World/Dome')).GetSpecularAttr().Get() == .5
        assert UsdRender.Var(reopened.GetPrimAtPath('/Render/Vars/Key')).GetSourceNameAttr().Get() == 'lightgroup:key'
    else:
        assert reopened.GetPrimAtPath('/World/Splats').GetAttribute('primvars:opacities').Get() == [.5, .5]
        assert reopened.GetPrimAtPath('/Render/Settings').GetAttribute('cycles:integrator:use_gsplat_peeling').Get() is True
    return {'kind': args.kind, 'scene': str(output), 'reopened': True, 'rendered': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kind', choices=('hair', 'glass', 'lighting', 'peeling'), required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--hair-tt-scale', type=float, default=.25)
    parser.add_argument('--hair-trt-scale', type=float, default=4)
    parser.add_argument('--hair-tint', type=float, nargs=3, default=(1, 1, 1))
    parser.add_argument('--hair-id', type=int, default=17)
    parser.add_argument('--hair-seed', type=int, default=7)
    parser.add_argument('--transmission-roughness', type=float, default=-1)
    print(json.dumps(author(parser.parse_args())))
