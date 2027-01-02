#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Create a complete small USD scene; no renderer or GUI is launched."""
from __future__ import annotations

import argparse
from pathlib import Path

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender, UsdShade


def create(output: Path) -> None:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(output))
    world = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(world.GetPrim())
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    material = UsdShade.Material.Define(stage, "/World/Looks/Blue")
    shader = UsdShade.Shader.Define(stage, "/World/Looks/Blue/Surface")
    shader.CreateIdAttr("ND_standard_surface_surfaceshader")
    shader.CreateInput("base_color", Sdf.ValueTypeNames.Color3f).Set((.05, .25, .65))
    shader.CreateInput("specular_roughness", Sdf.ValueTypeNames.Float).Set(.28)
    shader.CreateOutput("out", Sdf.ValueTypeNames.Token)
    material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "out")
    for name, position, scale in (("Subject", (0, 1, 0), (1, 1, 1)),
                                  ("Ground", (0, -.1, 0), (6, .1, 6))):
        geom = UsdGeom.Cube.Define(stage, "/World/" + name)
        UsdGeom.Xformable(geom).AddTranslateOp().Set(Gf.Vec3d(*position))
        UsdGeom.Xformable(geom).AddScaleOp().Set(Gf.Vec3f(*scale))
        UsdShade.MaterialBindingAPI.Apply(geom.GetPrim()).Bind(material)
    lamp = UsdLux.SphereLight.Define(stage, "/World/Key")
    lamp.CreateIntensityAttr(2000)
    lamp.CreateRadiusAttr(1)
    UsdGeom.Xformable(lamp).AddTranslateOp().Set(Gf.Vec3d(-3, 5, 4))
    cam = UsdGeom.Camera.Define(stage, "/World/Camera")
    cam.CreateFocalLengthAttr(45)
    cam.CreateHorizontalApertureAttr(36)
    cam.CreateVerticalApertureAttr(20.25)
    view = Gf.Matrix4d().SetLookAt(Gf.Vec3d(6, 4, 8), Gf.Vec3d(0, .8, 0), Gf.Vec3d(0, 1, 0))
    UsdGeom.Xformable(cam).AddTransformOp().Set(view.GetInverse())
    settings = UsdRender.Settings.Define(stage, "/Render/Settings")
    settings.CreateCameraRel().SetTargets([cam.GetPath()])
    settings.CreateResolutionAttr(Gf.Vec2i(1280, 720))
    settings.GetPrim().CreateAttribute("cycles:samples", Sdf.ValueTypeNames.Int).Set(64)
    settings.GetPrim().CreateAttribute("cycles:seed", Sdf.ValueTypeNames.Int).Set(7)
    settings.GetPrim().CreateAttribute("cycles:use_denoising", Sdf.ValueTypeNames.Bool).Set(False)
    var = UsdRender.Var.Define(stage, "/Render/Vars/Beauty")
    var.CreateSourceNameAttr("color")
    var.CreateSourceTypeAttr("raw")
    var.CreateDataTypeAttr("color3f")
    product = UsdRender.Product.Define(stage, "/Render/Products/Beauty")
    product.CreateProductTypeAttr("raster")
    product.CreateProductNameAttr("beauty.exr")
    product.CreateOrderedVarsRel().SetTargets([var.GetPath()])
    settings.CreateProductsRel().SetTargets([product.GetPath()])
    stage.SetMetadata("renderSettingsPrimPath", str(settings.GetPath()))
    stage.GetRootLayer().Save()
    print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    create(parser.parse_args().output)
