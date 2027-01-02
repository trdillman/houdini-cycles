#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Author real native/MaterialX pattern graphs; generation is not qualification."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def build(out: Path, samples: int, catalog_path: Path | None = None) -> dict:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdRender, UsdShade
    out.mkdir(parents=True, exist_ok=True)
    catalog = ({n["runtime_type"]: n for n in json.loads(catalog_path.read_text())["nodes"]}
               if catalog_path else None)
    manifest = dict(cases=[], comparisons=[], conditions=[], samples=samples, rendered=False)
    F, C, V, P, S = (Sdf.ValueTypeNames.Float, Sdf.ValueTypeNames.Color3f,
                      Sdf.ValueTypeNames.Vector3f, Sdf.ValueTypeNames.Point3f, Sdf.ValueTypeNames.String)

    def shader(stage, name, kind, values=None, outputs=None, materialx=False):
        node = UsdShade.Shader.Define(stage, "/World/Material/" + name)
        node.CreateIdAttr(kind if materialx else "cycles:" + kind)
        if catalog is not None and not materialx:
            if kind not in catalog:
                raise ValueError("Actual native catalog has no " + kind)
            for direction, keys in (("inputs", values or {}), ("outputs", outputs or {})):
                unknown = set(keys) - {s["name"] for s in catalog[kind][direction]}
                if unknown:
                    raise ValueError(f"Unregistered native {kind} {direction}: {unknown}")
        for key, (type_name, value) in (values or {}).items():
            node.CreateInput(key, type_name).Set(value)
        for key, type_name in (outputs or {}).items():
            node.CreateOutput(key, type_name)
        return node

    def connect(source, output, target, input_name, type_name):
        if catalog is not None:
            identifier = target.GetIdAttr().Get()
            if identifier.startswith("cycles:"):
                kind = identifier.removeprefix("cycles:")
                if input_name not in {s["name"] for s in catalog[kind]["inputs"]}:
                    raise ValueError(f"Unregistered native {kind} input: {input_name}")
        target.CreateInput(input_name, type_name).ConnectToSource(source.GetOutput(output))

    def scene(name):
        path = out / (name + ".usda")
        stage = Usd.Stage.CreateNew(str(path))
        world = UsdGeom.Xform.Define(stage, "/World")
        stage.SetDefaultPrim(world.GetPrim())
        UsdGeom.SetStageMetersPerUnit(stage, 1)
        camera = UsdGeom.Camera.Define(stage, "/World/Camera")
        camera.CreateProjectionAttr("orthographic")
        camera.CreateHorizontalApertureAttr(24); camera.CreateVerticalApertureAttr(24)
        camera.AddTranslateOp().Set(Gf.Vec3d(0, 0, 4))
        plane = UsdGeom.Mesh.Define(stage, "/World/Plane")
        plane.CreatePointsAttr([(-2, -2, .37), (2, -2, .37), (2, 2, .37), (-2, 2, .37)])
        plane.CreateFaceVertexCountsAttr([4]); plane.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
        plane.CreateSubdivisionSchemeAttr("none")
        material = UsdShade.Material.Define(stage, "/World/Material")
        UsdShade.MaterialBindingAPI.Apply(plane.GetPrim()).Bind(material)
        settings = UsdRender.Settings.Define(stage, "/Render/Settings")
        settings.CreateCameraRel().SetTargets([camera.GetPath()])
        settings.CreateResolutionAttr(Gf.Vec2i(64, 64))
        for key, type_name, value in [("samples", Sdf.ValueTypeNames.Int, samples),
                ("seed", Sdf.ValueTypeNames.Int, 17), ("use_adaptive_sampling", Sdf.ValueTypeNames.Bool, False),
                ("use_denoising", Sdf.ValueTypeNames.Bool, False)]:
            settings.GetPrim().CreateAttribute("cycles:" + key, type_name).Set(value)
        color = UsdRender.Var.Define(stage, "/Render/Color")
        color.CreateDataTypeAttr("color4f"); color.CreateSourceNameAttr("color")
        color.GetPrim().CreateAttribute("driver:parameters:aov:husk:name", Sdf.ValueTypeNames.String).Set("C")
        product = UsdRender.Product.Define(stage, "/Render/Beauty")
        product.CreateProductNameAttr(name + ".exr")
        product.CreateOrderedVarsRel().SetTargets([color.GetPath()])
        settings.CreateProductsRel().SetTargets([product.GetPath()])
        stage.SetMetadata("renderSettingsPrimPath", str(settings.GetPath()))
        return stage, material

    def native_case(name, kind, values, output, output_type=V, encode=False):
        stage, material = scene(name)
        coordinates = shader(stage, "Coordinates", "geometry", outputs={"position": P})
        pattern = shader(stage, "Pattern", kind, values, {output: output_type})
        connect(coordinates, "position", pattern, "vector" if kind == "mx_hextile" else "position", P)
        surface = shader(stage, "Surface", "emission", {"strength": (F, 1)}, {"emission": Sdf.ValueTypeNames.Token})
        source, socket = pattern, output
        if encode:
            scaled = shader(stage, "ScalePattern", "vector_math", {"math_type": (S, "scale"),
                            "scale": (F, .25)}, {"vector": V})
            connect(pattern, output, scaled, "vector1", V)
            added = shader(stage, "Encode", "vector_math", {"math_type": (S, "add"),
                           "vector2": (V, Gf.Vec3f(.5))}, {"vector": V})
            connect(scaled, "vector", added, "vector1", V)
            source, socket = added, "vector"
        connect(source, socket, surface, "strength" if output_type == F else "color", F if output_type == F else C)
        material.CreateSurfaceOutput("cycles").ConnectToSource(surface.GetOutput("emission"))
        stage.GetRootLayer().Save()
        manifest["cases"].append(dict(id=name, path=str(stage.GetRootLayer().realPath), expected_nodes=[kind]))

    for name, values in {
        "noise_perlin3": {"noise_type": (S, "perlin"), "dimensions": (S, "3D")},
        "noise_perlin2": {"noise_type": (S, "perlin"), "dimensions": (S, "2D")},
        "noise_fractal1": {"noise_type": (S, "fractal"), "octaves": (F, 1)},
        "noise_fractal5": {"noise_type": (S, "fractal"), "octaves": (F, 5)},
        "noise_cell": {"noise_type": (S, "cell")},
        "noise_worley0": {"noise_type": (S, "worley"), "jitter": (F, 0)},
        "noise_worley1": {"noise_type": (S, "worley"), "jitter": (F, 1)},
    }.items():
        native_case(name, "mx_noise", values, "vector", encode=True)
    for coverage in (0, 1):
        native_case("flake_coverage" + str(coverage), "mx_flake", {"coverage": (F, coverage)}, "presence", F)
    for size in (.11, .23):
        native_case("flake_size" + str(size), "mx_flake", {"size": (F, size), "coverage": (F, 1)}, "rand", F)
    for mode in ("materialx", "karma"):
        for seed in (0, 7):
            native_case(f"hex_{mode}{seed}", "mx_hextile", {"mode": (S, mode), "seed": (F, seed)}, "coord1", P, True)

    # An independent frontend route: the actual MaterialX translator must create mx_noise.
    stage, material = scene("noise_materialx")
    position = shader(stage, "Position", "ND_position_vector3", {"space": (S, "world")}, {"out": V}, True)
    noise = shader(stage, "Noise", "ND_noise3d_color3", outputs={"out": C}, materialx=True)
    connect(position, "out", noise, "position", V)
    scaled = shader(stage, "ScalePattern", "ND_multiply_color3", {"in2": (C, Gf.Vec3f(.25))}, {"out": C}, True)
    connect(noise, "out", scaled, "in1", C)
    add = shader(stage, "Encode", "ND_add_color3", {"in2": (C, Gf.Vec3f(.5))}, {"out": C}, True)
    connect(scaled, "out", add, "in1", C)
    surface = shader(stage, "Surface", "ND_standard_surface_surfaceshader", {
        "base": (F, 0), "specular": (F, 0), "emission": (F, 1)}, {"out": Sdf.ValueTypeNames.Token}, True)
    connect(add, "out", surface, "emission_color", C)
    for context in ("", "mtlx"):
        material.CreateSurfaceOutput(context).ConnectToSource(surface.GetOutput("out"))
    stage.GetRootLayer().Save()
    manifest["cases"].append(dict(id="noise_materialx", path=str(stage.GetRootLayer().realPath), expected_nodes=[]))
    # Karma's default beauty is C; the Cycles product binds Hydra's color AOV.
    # Keep the identical material/geometry graph and let native husk author its own default product.
    native_path = out / "noise_materialx_karma.usda"
    native = Usd.Stage.CreateNew(str(native_path))
    native.GetRootLayer().TransferContent(stage.GetRootLayer())
    native.GetPrimAtPath("/Render/Settings").RemoveProperty("products")
    native.GetRootLayer().Save()
    manifest["native_karma_reference"] = str(native_path)

    for a, b, low, high in [
        ("noise_perlin3", "noise_materialx", None, .003),
        ("noise_perlin3", "noise_perlin2", .0025, None),
        ("noise_fractal1", "noise_fractal5", .0025, None),
        ("noise_worley0", "noise_worley1", .0025, None),
        ("flake_size0.11", "flake_size0.23", .03, None),
        ("hex_materialx0", "hex_materialx7", .02, None),
        ("hex_karma0", "hex_karma7", .02, None)]:
        manifest["comparisons"].append(dict(actual=a, reference=b, minimum_rms=low, maximum_rms=high))
    manifest["conditions"] = [dict(case="flake_coverage0", maximum_mean=.0001),
                               dict(case="flake_coverage1", minimum_mean=.99),
                               dict(case="noise_cell", minimum_stddev=.05)]
    (out / "mx_pattern_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--samples", type=int, default=16)
    args = parser.parse_args()
    result = build(args.out_dir.resolve(), args.samples, args.catalog)
    print(json.dumps(dict(prepared_cases=len(result["cases"]), rendered=False)))
