#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Author actual Houdini Hair and VEX shader control fixtures with the HDK USD bindings."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def build_fixtures(destination: Path, samples: int = 64, case_filter: set[str] | None = None) -> dict:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender, UsdShade, Vt

    destination.mkdir(parents=True, exist_ok=True)
    manifest = {"schema": "cycles_houdini.houdini_shader_controls.v1", "cases": [], "comparisons": []}
    F, I, C = Sdf.ValueTypeNames.Float, Sdf.ValueTypeNames.Int, Sdf.ValueTypeNames.Color3f

    def material(stage, path, kind, values):
        mat = UsdShade.Material.Define(stage, path)
        shader = UsdShade.Shader.Define(stage, path + "/Surface")
        if kind == "hair":
            shader.CreateIdAttr("kma_hair")
            context = "kma"
        else:
            context = "vex"
            asset = "principledshader::2.0" if kind == "principled" else "classicshader"
            shader.SetSourceAsset(Sdf.AssetPath("opdef:/Vop/" + asset + "?SurfaceVexCode"), "vex")
        for name, value in values.items():
            value_type = I if isinstance(value, int) else C if isinstance(value, tuple) else Sdf.ValueTypeNames.String if isinstance(value, str) else F
            shader.CreateInput(name, value_type).Set(value)
        shader.CreateOutput("out", Sdf.ValueTypeNames.Token)
        mat.CreateSurfaceOutput(context).ConnectToSource(shader.GetOutput("out"))
        return mat

    def author(name, kind, values):
        if case_filter is not None and name not in case_filter:
            return
        path = destination / (name + ".usda")
        stage = Usd.Stage.CreateNew(str(path))
        world = UsdGeom.Xform.Define(stage, "/World")
        stage.SetDefaultPrim(world.GetPrim())
        stage.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
        camera = UsdGeom.Camera.Define(stage, "/World/Camera")
        camera.CreateFocalLengthAttr(45)
        camera.CreateHorizontalApertureAttr(36)
        camera.CreateVerticalApertureAttr(27)
        camera.AddTranslateOp().Set(Gf.Vec3d(0, 0, 4.5))
        mat = material(stage, "/World/Material", kind, values)
        if kind == "hair":
            shape = UsdGeom.BasisCurves.Define(stage, "/World/Fibers")
            shape.CreateTypeAttr("linear")
            points = [Gf.Vec3f(x * 0.065, y, 0.08 * (x % 3)) for x in range(-18, 19) for y in (-1.1, 1.1)]
            shape.CreatePointsAttr(Vt.Vec3fArray(points))
            shape.CreateCurveVertexCountsAttr(Vt.IntArray([2] * 37))
            shape.CreateWidthsAttr(Vt.FloatArray([0.05]))
            shape.SetWidthsInterpolation("constant")
        else:
            shape = UsdGeom.Sphere.Define(stage, "/World/Sphere")
            shape.CreateRadiusAttr(1.0)
        UsdShade.MaterialBindingAPI.Apply(shape.GetPrim()).Bind(mat)
        for name_, position, intensity, rotation in (
                ("Key", (-1.5, 2, 3), 80, 0), ("Back", (0, 0, -2), 40, 180)):
            light = UsdLux.RectLight.Define(stage, "/World/" + name_)
            light.CreateIntensityAttr(intensity)
            light.CreateWidthAttr(2)
            light.CreateHeightAttr(2)
            light.AddTranslateOp().Set(Gf.Vec3d(*position))
            if rotation:
                light.AddRotateYOp().Set(rotation)
        dome = UsdLux.DomeLight.Define(stage, "/World/Fill")
        dome.CreateIntensityAttr(0.15)
        # The patterned luminous background makes real refraction blur observable.
        for index, color in enumerate(((0.8, 0.05, 0.02), (0.03, 0.3, 0.9))):
            bg = UsdShade.Material.Define(stage, "/World/BackgroundMat" + str(index))
            s = UsdShade.Shader.Define(stage, str(bg.GetPath()) + "/Shader")
            s.CreateIdAttr("UsdPreviewSurface")
            s.CreateInput("diffuseColor", C).Set(Gf.Vec3f(0))
            s.CreateInput("emissiveColor", C).Set(Gf.Vec3f(*color))
            s.CreateOutput("surface", Sdf.ValueTypeNames.Token)
            bg.CreateSurfaceOutput().ConnectToSource(s.GetOutput("surface"))
            mesh = UsdGeom.Mesh.Define(stage, "/World/Background" + str(index))
            left, right = (-3, 0) if index == 0 else (0, 3)
            mesh.CreatePointsAttr([(left, -2, -3), (right, -2, -3), (right, 2, -3), (left, 2, -3)])
            mesh.CreateFaceVertexCountsAttr([4])
            mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
            mesh.CreateSubdivisionSchemeAttr("none")
            UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(bg)
        var = UsdRender.Var.Define(stage, "/Render/Color")
        var.CreateSourceNameAttr("color")
        var.CreateSourceTypeAttr("raw")
        var.CreateDataTypeAttr("color4f")
        var.GetPrim().CreateAttribute("driver:parameters:aov:husk:name", Sdf.ValueTypeNames.String).Set("C")
        product = UsdRender.Product.Define(stage, "/Render/Product")
        product.CreateProductNameAttr(name + ".exr")
        product.CreateProductTypeAttr("raster")
        product.CreateResolutionAttr(Gf.Vec2i(160, 120))
        product.CreateOrderedVarsRel().SetTargets([var.GetPath()])
        settings = UsdRender.Settings.Define(stage, "/Render/Settings")
        settings.CreateCameraRel().SetTargets([camera.GetPath()])
        settings.CreateProductsRel().SetTargets([product.GetPath()])
        for key, type_, value in (("cycles:samples", I, samples), ("cycles:threads", I, 2),
                ("cycles:device_type", Sdf.ValueTypeNames.String, "CPU"),
                ("cycles:use_denoising", Sdf.ValueTypeNames.Bool, False),
                ("cycles:use_adaptive_sampling", Sdf.ValueTypeNames.Bool, False)):
            settings.GetPrim().CreateAttribute(key, type_).Set(value)
        stage.GetRootLayer().Save()
        reopened = Usd.Stage.Open(str(path))
        shader = UsdShade.Shader(reopened.GetPrimAtPath("/World/Material/Surface"))
        if kind != "hair" and not shader.GetSourceAsset("vex"):
            raise RuntimeError("VEX source asset was lost on save/reopen")
        manifest["cases"].append({"id": name, "kind": kind, "path": str(path.resolve()), "parameters": values})

    hair = {"baseColor": (0.8, 0.45, 0.18), "melanin": 0.3, "roughness": 0.3,
            "melaninRandomize": 0.5, "roughnessRandomize": 0.3,
            "customHairID": 1, "hairID": 17, "randSeed": 7}
    author("hair_base", "hair", hair)
    for name, values in (("melanin", {"melanin": 0.8}),
            ("tt", {"roughness_advanced": 1, "roughness_ttscale": 2.0}),
            ("trt", {"roughness_advanced": 1, "roughness_trtscale": 0.5}),
            ("seed", {"randSeed": 8}), ("identity", {"hairID": 53}),
            ("tint", {"tint": (0.2, 0.8, 1.4)}), ("thickness", {"thicknessScale": 2.5}),
            ("diffuse", {"diffuse": 0.8, "diffuseColor": (0.1, 0.8, 0.2)})):
        author("hair_" + name, "hair", dict(hair, **values))
        manifest["comparisons"].append({"a": "hair_base", "b": "hair_" + name, "minimum_rms": 0.0001})
    for kind, base, variant in (
            ("principled", {"basecolor": (0.15, 0.3, 0.7), "rough": 0.15, "metallic": 0.8}, {"rough": 0.7}),
            ("classic", {"diff_enable": 0, "refr_enable": 1, "refr_model": "ggx", "refr_rough": 0.05}, {"refr_rough": 0.65})):
        author(kind + "_base", kind, base)
        author(kind + "_variant", kind, dict(base, **variant))
        manifest["comparisons"].append({"a": kind + "_base", "b": kind + "_variant", "minimum_rms": 0.001})
    present = {case["id"] for case in manifest["cases"]}
    manifest["comparisons"] = [pair for pair in manifest["comparisons"]
                               if pair["a"] in present and pair["b"] in present]
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=64)
    args = parser.parse_args()
    result = build_fixtures(args.out_dir, args.samples)
    print(json.dumps({"authored_cases": len(result["cases"]), "comparisons": len(result["comparisons"])}))
