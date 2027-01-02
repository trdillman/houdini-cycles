#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Author native shader causal scenes with Houdini's real OpenUSD Python bindings.

Generation does not render or qualify a feature. The companion gate renders both
CPU SVM and CPU OSL and compares native nodes with independent reference graphs.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def build_fixtures(destination: Path, samples: int = 128, catalog_path: Path | None = None,
                   features: set[str] | None = None) -> dict:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender, UsdShade

    destination.mkdir(parents=True, exist_ok=True)
    catalog = None
    if catalog_path:
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
        catalog = {n["runtime_type"]: n for n in payload["nodes"]}
    manifest = {"schema": "cycles_houdini.native_shader_cases.v1", "samples": samples,
                "catalog": str(catalog_path) if catalog_path else None,
                "cases": [], "comparisons": [], "conditions": []}

    def node(stage, name, kind, values=None, outputs=None):
        if catalog is not None and (features is None or manifest["cases"][-1]["feature"] in features):
            if kind not in catalog:
                raise ValueError(f"native catalog has no {kind}")
            known_in = {s["name"] for s in catalog[kind]["inputs"]}
            known_out = {s["name"] for s in catalog[kind]["outputs"]}
            if set(values or ()) - known_in or set(outputs or ()) - known_out:
                raise ValueError(f"fixture uses an unregistered socket on {kind}: {values}, {outputs}")
        shader = UsdShade.Shader.Define(stage, "/World/Material/" + name)
        shader.CreateIdAttr("cycles:" + kind)
        for raw, (type_name, value) in (values or {}).items():
            shader.CreateInput(raw, type_name).Set(value)
        for raw, type_name in (outputs or {}).items():
            shader.CreateOutput(raw, type_name)
        return shader

    F, I, C, V, P, T = (Sdf.ValueTypeNames.Float, Sdf.ValueTypeNames.Int,
                        Sdf.ValueTypeNames.Color3f, Sdf.ValueTypeNames.Vector3f,
                        Sdf.ValueTypeNames.Point3f, Sdf.ValueTypeNames.Token)

    def link(source, output, target, input_name, type_name=F):
        target.CreateInput(input_name, type_name).ConnectToSource(source.GetOutput(output))

    def math(stage, name, operation, first=None, second=0, third=0):
        result = node(stage, name, "math", {"math_type": (Sdf.ValueTypeNames.String, operation),
                      "value2": (F, second), "value3": (F, third)}, {"value": F})
        if isinstance(first, tuple):
            link(first[0], first[1], result, "value1")
        elif first is not None:
            result.CreateInput("value1", F).Set(first)
        return result

    def terminal(stage, source, output):
        UsdShade.Material(stage.GetPrimAtPath("/World/Material")).CreateSurfaceOutput("cycles").ConnectToSource(
            source.GetOutput(output))

    def emission(stage, color=(1, 1, 1), strength=1):
        result = node(stage, "Surface", "emission", {"color": (C, Gf.Vec3f(*color)),
                      "strength": (F, strength)}, {"emission": T})
        terminal(stage, result, "emission")
        return result

    def plane(stage, path="/World/Plane", half=2, z=0):
        mesh = UsdGeom.Mesh.Define(stage, path)
        mesh.CreatePointsAttr([(-half, -half, z), (half, -half, z),
                               (half, half, z), (-half, half, z)])
        mesh.CreateFaceVertexCountsAttr([4])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
        mesh.CreateSubdivisionSchemeAttr("none")
        UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray,
            UsdGeom.Tokens.vertex).Set([(0, 0), (1, 0), (1, 1), (0, 1)])
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(
            UsdShade.Material(stage.GetPrimAtPath("/World/Material")))
        return mesh

    def dome(stage, color=(1, 1, 1), name="Dome", external=False):
        result = UsdLux.DomeLight.Define(stage, "/World/" + name)
        result.CreateColorAttr(Gf.Vec3f(*color))
        result.CreateIntensityAttr(1)
        if external:
            result.GetPrim().CreateAttribute("inputs:cycles:light:material", Sdf.ValueTypeNames.String).Set(
                "/World/Material")
        return result

    def scene(name, feature, shape="plane", lit=False, oblique=False):
        path = destination / (name + ".usda")
        stage = Usd.Stage.CreateNew(str(path))
        world = UsdGeom.Xform.Define(stage, "/World")
        stage.SetDefaultPrim(world.GetPrim())
        UsdGeom.SetStageMetersPerUnit(stage, 1)
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
        stage.SetTimeCodesPerSecond(24)
        camera = UsdGeom.Camera.Define(stage, "/World/Camera")
        camera.CreateProjectionAttr(UsdGeom.Tokens.orthographic)
        camera.CreateHorizontalApertureAttr(24)
        camera.CreateVerticalApertureAttr(24)
        camera.CreateClippingRangeAttr(Gf.Vec2f(.01, 100))
        camera.AddTranslateOp().Set((2, 0, 4) if oblique else (0, 0, 4))
        if oblique:
            camera.AddRotateYOp().Set(26.565051177)
        UsdShade.Material.Define(stage, "/World/Material")
        if shape == "plane":
            plane(stage)
        elif shape == "outline":
            plane(stage, half=.75)
        if lit:
            dome(stage)
        settings = UsdRender.Settings.Define(stage, "/Render/Settings")
        settings.CreateCameraRel().SetTargets([camera.GetPath()])
        settings.CreateResolutionAttr(Gf.Vec2i(96, 96))
        for key, type_name, value in [("cycles:samples", I, samples), ("cycles:seed", I, 17),
                ("cycles:use_adaptive_sampling", Sdf.ValueTypeNames.Bool, False),
                ("cycles:use_denoising", Sdf.ValueTypeNames.Bool, False),
                ("cycles:denoising_temporal", Sdf.ValueTypeNames.Bool, False),
                ("cycles:max_bounces", I, 16), ("cycles:scene_fps", Sdf.ValueTypeNames.Double, 24)]:
            settings.GetPrim().CreateAttribute(key, type_name).Set(value)
        color = UsdRender.Var.Define(stage, "/Render/Color")
        color.CreateDataTypeAttr("color4f")
        color.CreateSourceNameAttr("color")
        color.GetPrim().CreateAttribute("driver:parameters:aov:husk:name", Sdf.ValueTypeNames.String).Set("C")
        product = UsdRender.Product.Define(stage, "/Render/Beauty")
        product.CreateProductNameAttr(name + ".exr")
        product.CreateProductTypeAttr("raster")
        product.CreateOrderedVarsRel().SetTargets([color.GetPath()])
        settings.CreateProductsRel().SetTargets([product.GetPath()])
        stage.SetMetadata("renderSettingsPrimPath", str(settings.GetPath()))
        manifest["cases"].append({"id": name, "feature": feature, "path": str(path)})
        return stage

    def save(stage):
        expected_nodes = set()
        for prim in stage.Traverse():
            if prim.IsA(UsdShade.Shader):
                identifier = UsdShade.Shader(prim).GetIdAttr().Get() or ""
                if identifier.startswith("cycles:"):
                    expected_nodes.add(identifier.removeprefix("cycles:"))
        manifest["cases"][-1]["expected_nodes"] = sorted(expected_nodes)
        if catalog is not None and (features is None or manifest["cases"][-1]["feature"] in features):
            for prim in stage.Traverse():
                if not prim.IsA(UsdShade.Shader):
                    continue
                shader = UsdShade.Shader(prim)
                kind = shader.GetIdAttr().Get().removeprefix("cycles:")
                if kind not in catalog:
                    raise ValueError(f"native catalog has no {kind}")
                for direction, sockets in (("inputs", shader.GetInputs()), ("outputs", shader.GetOutputs())):
                    registered = {s["name"] for s in catalog[kind][direction]}
                    unknown = {s.GetBaseName() for s in sockets} - registered
                    if unknown:
                        raise ValueError(f"fixture uses unregistered {direction} on {kind}: {unknown}")
        stage.GetRootLayer().Save()

    def compare(feature, actual, reference, maximum=None, minimum=None, region=None):
        manifest["comparisons"].append({"feature": feature, "actual": actual,
            "reference": reference, "maximum_rms": maximum, "minimum_rms": minimum,
            "region": region})

    # A varying Window coordinate prevents these tests from being constant-fold-only.
    for feature in ("integer_math", "boolean_math", "get_vector_component"):
        for variant in ("native", "reference", "off"):
            name = feature + "_" + variant
            stage = scene(name, feature)
            uv = node(stage, "Coordinates", "texture_coordinate", outputs={"window": P})
            separate = node(stage, "Channels", "separate_xyz", outputs={"x": F, "y": F})
            link(uv, "window", separate, "vector", C)
            surface = emission(stage)
            if variant == "off":
                surface.GetInput("strength").Set(0)
            elif feature == "get_vector_component":
                if variant == "native":
                    component = node(stage, "Component", feature, {"index": (I, 1)}, {"value": F})
                    link(uv, "window", component, "vector", V)
                    link(component, "value", surface, "strength")
                else:
                    link(separate, "y", surface, "strength")
            else:
                scale = math(stage, "Scale", "multiply", (separate, "x"), 4)
                floor = math(stage, "Floor", "floor", (scale, "value"))
                if feature == "integer_math":
                    if variant == "native":
                        arithmetic = node(stage, "Arithmetic", feature,
                            {"math_type": (Sdf.ValueTypeNames.String, "multiply_add"),
                             "value2": (I, 2), "value3": (I, 1)}, {"value": I})
                        link(floor, "value", arithmetic, "value1", I)
                    else:
                        arithmetic = math(stage, "Arithmetic", "multiply_add", (floor, "value"), 2, 1)
                    normalized = math(stage, "Normalize", "multiply", (arithmetic, "value"), .1)
                    link(normalized, "value", surface, "strength")
                elif variant == "native":
                    boolean = node(stage, "Boolean", feature,
                        {"math_type": (Sdf.ValueTypeNames.String, "xor"), "boolean2": (I, 1)},
                        {"boolean": I})
                    link(floor, "value", boolean, "boolean1", I)
                    link(boolean, "boolean", surface, "strength")
                else:
                    boolean = math(stage, "BooleanReference", "less_than", (floor, "value"), .5)
                    link(boolean, "value", surface, "strength")
            save(stage)
        compare(feature, feature + "_native", feature + "_reference", maximum=.002)
        compare(feature, feature + "_native", feature + "_off", minimum=.05)

    for output, frame, expected in [("seconds", 13, .5), ("seconds", 25, 1),
                                     ("frame", 13, .26), ("frame", 25, .5)]:
        suffix = f"{output}_{frame}"
        for variant in ("native", "reference"):
            name = "scene_time_" + suffix + "_" + variant
            stage = scene(name, "scene_time")
            stage.GetPrimAtPath("/Render/Settings").CreateAttribute(
                "cycles:scene_frame", Sdf.ValueTypeNames.Double).Set(frame)
            surface = emission(stage, strength=expected)
            if variant == "native":
                time = node(stage, "Time", "scene_time", outputs={output: F})
                scale = math(stage, "TimeScale", "multiply", (time, output), .02 if output == "frame" else 1)
                link(scale, "value", surface, "strength")
            save(stage)
        compare("scene_time", "scene_time_" + suffix + "_native",
                "scene_time_" + suffix + "_reference", maximum=.002)
    compare("scene_time", "scene_time_seconds_13_native", "scene_time_seconds_25_native", minimum=.2)

    for variant in ("native", "reference", "off"):
        stage = scene("parallax_occlusion_" + variant, "parallax_occlusion", oblique=True)
        coordinates = node(stage, "UV", "texture_coordinate", outputs={"UV": P})
        separate = node(stage, "UVChannels", "separate_xyz", outputs={"x": F, "y": F})
        link(coordinates, "UV", separate, "vector", C)
        surface = emission(stage)
        if variant == "native":
            pom = node(stage, "Parallax", "parallax_occlusion", {"depth": (F, .2), "steps": (I, 16)},
                       {"vector": P})
            link(coordinates, "UV", pom, "vector", P)
            link(separate, "x", pom, "height")
            link(pom, "vector", surface, "color", C)
        elif variant == "reference":
            # h(u)=u, Vx/Vz=1/2, depth=.2: u_hit=(u-.1)/.9.
            numerator = math(stage, "Numerator", "subtract", (separate, "x"), .1)
            u = math(stage, "AnalyticIntersection", "divide", (numerator, "value"), .9)
            combine = node(stage, "AnalyticUV", "combine_xyz", outputs={"vector": V})
            link(u, "value", combine, "x")
            link(separate, "y", combine, "y")
            link(combine, "vector", surface, "color", C)
        else:
            link(coordinates, "UV", surface, "color", C)
        save(stage)
    compare("parallax_occlusion", "parallax_occlusion_native", "parallax_occlusion_reference", maximum=.004)
    compare("parallax_occlusion", "parallax_occlusion_native", "parallax_occlusion_off", minimum=.015)

    for variant in ("native", "off"):
        stage = scene("outline_" + variant, "outline", shape="outline")
        surface = emission(stage)
        outline = node(stage, "Outline", "outline", {"radius": (F, .04),
            "primary": (Sdf.ValueTypeNames.Bool, variant == "native"),
            "secondary": (Sdf.ValueTypeNames.Bool, False), "samples": (I, 8)}, {"line": F})
        link(outline, "line", surface, "strength")
        save(stage)
    compare("outline", "outline_native", "outline_off", minimum=.02)
    manifest["conditions"] += [{"feature": "outline", "case": "outline_native", "region": "24x24+36+36",
                                 "maximum_mean": .002},
                                {"feature": "outline", "case": "outline_off", "maximum_mean": .002}]

    # Pure transmission with IOR=1 removes interface reflection/refraction; a
    # one-unit slab must transmit the authored OpenPBR color at depth=1.
    for variant in ("native", "reference", "off"):
        stage = scene("openpbr_absorption_" + variant, "openpbr", shape="none")
        surface = emission(stage, color=(.2, .7, .95) if variant == "reference" else (1, 1, 1))
        plane(stage, z=-2)
        if variant != "reference":
            material = UsdShade.Material.Define(stage, "/World/GlassMaterial")
            glass = UsdShade.Shader.Define(stage, "/World/GlassMaterial/Surface")
            glass.CreateIdAttr("cycles:open_pbr_bsdf")
            for raw, type_name, value in [("transmission_weight", F, 1), ("specular_ior", F, 1),
                    ("specular_roughness", F, 0), ("transmission_depth", F, 1),
                    ("transmission_color", C, Gf.Vec3f(.2, .7, .95) if variant == "native" else Gf.Vec3f(1))]:
                glass.CreateInput(raw, type_name).Set(value)
            material.CreateSurfaceOutput("cycles").ConnectToSource(glass.CreateOutput("BSDF", T))
            cube = UsdGeom.Cube.Define(stage, "/World/Slab")
            cube.CreateSizeAttr(1)
            cube.AddScaleOp().Set((4, 4, 1))
            UsdShade.MaterialBindingAPI.Apply(cube.GetPrim()).Bind(material)
        save(stage)
    compare("openpbr", "openpbr_absorption_native", "openpbr_absorption_reference", maximum=.015,
            region="64x64+16+16")
    compare("openpbr", "openpbr_absorption_native", "openpbr_absorption_off", minimum=.08,
            region="64x64+16+16")

    for variant in ("white", "tinted", "scatter"):
        stage = scene("layered_" + variant, "layered", lit=True)
        layered = node(stage, "Surface", "layered_bsdf", {"base_color": (C, Gf.Vec3f(1)),
            "coat_tint": (C, Gf.Vec3f(.15, .7, 1) if variant != "white" else Gf.Vec3f(1)),
            "coat_roughness": (F, .2), "coat_scatter": (F, 1 if variant == "scatter" else 0)}, {"BSDF": T})
        terminal(stage, layered, "BSDF")
        save(stage)
    compare("layered", "layered_tinted", "layered_white", minimum=.05)
    compare("layered", "layered_tinted", "layered_scatter", minimum=.005)
    manifest["conditions"] += [{"feature": "layered", "case": "layered_white", "minimum_mean": .7,
                                 "maximum_mean": 1.15},
                                {"feature": "layered", "case": "layered_tinted", "red_less_than_blue_ratio": .7}]

    for variant in ("sparse", "dense", "reference"):
        stage = scene("glint_" + variant, "glint")
        light = UsdLux.RectLight.Define(stage, "/World/Key")
        light.CreateWidthAttr(1)
        light.CreateHeightAttr(1)
        light.CreateIntensityAttr(5)
        light.AddTranslateOp().Set((.5, .2, 3))
        values = {"color": (C, Gf.Vec3f(.7)), "roughness": (F, .25)}
        if variant != "reference":
            values.update({"density": (F, 3 if variant == "sparse" else 12),
                           "glint_roughness": (F, .15)})
        else:
            values["distribution"] = (Sdf.ValueTypeNames.String, "ggx")
        shader = node(stage, "Surface", "glint_bsdf" if variant != "reference" else "glossy_bsdf",
                      values, {"BSDF": T})
        terminal(stage, shader, "BSDF")
        save(stage)
    compare("glint", "glint_dense", "glint_reference", maximum=.02)
    compare("glint", "glint_sparse", "glint_dense", minimum=.005)

    for variant in ("bound", "reference", "shared_bound", "shared_reference"):
        stage = scene("dome_texture_" + variant, "dome_texture", shape="none")
        bound = "bound" in variant
        dome(stage, (.15, .3, .8), external=bound)
        if variant.startswith("shared"):
            dome(stage, (.7, .2, .05), name="OtherDome", external=bound)
        if bound:
            texture = node(stage, "DomeTexture", "dome_texture", outputs={"color": C})
            background = node(stage, "Background", "background_shader", {"strength": (F, 1)},
                              {"background": T})
            link(texture, "color", background, "color", C)
            terminal(stage, background, "background")
        save(stage)
    compare("dome_texture", "dome_texture_bound", "dome_texture_reference", maximum=.002)
    compare("dome_texture", "dome_texture_shared_bound", "dome_texture_shared_reference", maximum=.002)
    compare("dome_texture", "dome_texture_bound", "dome_texture_shared_bound", minimum=.05)

    for variant in ("masked", "unmasked", "reference"):
        stage = scene("dielectric_" + variant, "dielectric", shape="none")
        settings = stage.GetPrimAtPath("/Render/Settings")
        settings.CreateAttribute("cycles:integrator:dielectric_default_priority", I).Set(2)
        coordinates = node(stage, "Coordinates", "texture_coordinate", outputs={"UV": P})
        checker = node(stage, "Checker", "checker_texture", {"color1": (C, Gf.Vec3f(.05)),
            "color2": (C, Gf.Vec3f(1)), "scale": (F, 12)}, {"color": C})
        link(coordinates, "UV", checker, "vector", P)
        surface = emission(stage)
        link(checker, "color", surface, "color", C)
        plane(stage, z=-2)
        for name, radius, center, ior, priority in [("Outer", 1, (0, 0, 0), 1.5, 5),
                ("Inner", .65, (.25, 0, .05), 2.2, 8 if variant == "unmasked" else 1)]:
            material = UsdShade.Material.Define(stage, "/World/" + name + "Material")
            shader = UsdShade.Shader.Define(stage, str(material.GetPath()) + "/Surface")
            transparent = name == "Inner" and variant == "reference"
            shader.CreateIdAttr("cycles:transparent_bsdf" if transparent else "cycles:glass_bsdf")
            shader.CreateInput("color", C).Set(Gf.Vec3f(1))
            if not transparent:
                shader.CreateInput("IOR", F).Set(ior)
                shader.CreateInput("roughness", F).Set(0)
                shader.CreateInput("distribution", Sdf.ValueTypeNames.String).Set("ggx")
            material.CreateSurfaceOutput("cycles").ConnectToSource(shader.CreateOutput("BSDF", T))
            sphere = UsdGeom.Sphere.Define(stage, "/World/" + name)
            sphere.CreateRadiusAttr(radius)
            sphere.AddTranslateOp().Set(center)
            UsdGeom.PrimvarsAPI(sphere).CreatePrimvar("cycles:object:dielectric_priority", I,
                UsdGeom.Tokens.constant).Set(priority)
            UsdShade.MaterialBindingAPI.Apply(sphere.GetPrim()).Bind(material)
        save(stage)
    compare("dielectric", "dielectric_masked", "dielectric_reference", maximum=.025,
            region="64x64+16+16")
    compare("dielectric", "dielectric_masked", "dielectric_unmasked", minimum=.02,
            region="64x64+16+16")

    for suffix, type_name, value in [("negative", I, -1), ("float", F, 2.0),
                                     ("boolean", Sdf.ValueTypeNames.Bool, True),
                                     ("string", Sdf.ValueTypeNames.String, "2")]:
        stage = scene("dielectric_invalid_" + suffix, "dielectric")
        emission(stage)
        stage.GetPrimAtPath("/Render/Settings").CreateAttribute(
            "cycles:integrator:dielectric_default_priority", type_name).Set(value)
        save(stage)
        manifest["cases"][-1]["expected_error"] = "default dielectric priority requires a nonnegative integer"

    if features is not None:
        for key in ("cases", "comparisons", "conditions"):
            manifest[key] = [entry for entry in manifest[key] if entry["feature"] in features]
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--samples", type=int, default=128)
    parser.add_argument("--feature", action="append")
    args = parser.parse_args()
    result = build_fixtures(args.out_dir.resolve(), args.samples, args.catalog,
                            set(args.feature) if args.feature else None)
    print(json.dumps({"prepared_cases": len(result["cases"]),
                      "comparisons": len(result["comparisons"]), "rendered": False}))


if __name__ == "__main__":
    main()
