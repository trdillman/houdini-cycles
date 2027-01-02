#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Create literal color witnesses using an independent native OCIO processor."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from houdini_shader_fixtures import build_fixtures


def build_fixtures_with_ocio(destination: Path, samples: int) -> dict:
    import PyOpenColorIO as ocio
    from pxr import Gf, Sdf, Usd, UsdShade

    destination.mkdir(parents=True, exist_ok=True)
    config = ocio.Config.CreateRaw()
    config.setMajorVersion(2)
    linear = ocio.ColorSpace(ocio.REFERENCE_SPACE_SCENE)
    linear.setName("literal_linear")
    linear.addAlias("lin_rec709")
    config.addColorSpace(linear)
    config.setRole(ocio.ROLE_SCENE_LINEAR, "literal_linear")
    config.setRole(ocio.ROLE_DEFAULT, "literal_linear")
    gamma = ocio.ColorSpace(ocio.REFERENCE_SPACE_SCENE)
    gamma.setName("g22_rec709")
    gamma.setTransform(ocio.ExponentTransform(value=[2.2, 2.2, 2.2, 1.0]),
                       ocio.COLORSPACE_DIR_TO_REFERENCE)
    config.addColorSpace(gamma)
    profile = destination / "literal.ocio"
    profile.write_text(config.serialize(), encoding="utf-8")
    # Reopen the actual bytes which each fresh renderer process will consume.
    config = ocio.Config.CreateFromFile(str(profile))
    operand = [0.2, 0.5, 0.8]
    canonical = list(config.getProcessor("g22_rec709", ocio.ROLE_SCENE_LINEAR)
                     .getDefaultCPUProcessor().applyRGB(operand))
    if max(abs(a - b) for a, b in zip(operand, canonical)) < 0.1:
        raise RuntimeError("Native OCIO canonical operand did not change")
    templates = build_fixtures(destination / "templates", samples, {"principled_base"})
    template = templates["cases"][0]["path"]
    manifest = {"schema": "cycles_houdini.materialx_literal_colors.v1", "cases": [],
                "ocio_config": str(profile.resolve()),
                "ocio_config_sha256": hashlib.sha256(profile.read_bytes()).hexdigest(),
                "ocio_config_cache_id": config.getCacheID(), "original_rgb": operand,
                "canonical_rgb": canonical, "canonical_source": "g22_rec709",
                "canonical_target": ocio.ROLE_SCENE_LINEAR}
    library = destination / "libraries" / "literal_colors.mtlx"
    library.parent.mkdir()
    shutil.copyfile(Path(__file__).resolve().parents[1] / "fixtures/materialx_trace/literal_colors.mtlx", library)
    manifest.update(library_dir=str(library.parent.resolve()),
                    library_sha256=hashlib.sha256(library.read_bytes()).hexdigest())
    for name, rgb, space, alpha in (
            ("gamma3", operand, "gamma22", None),
            ("canonical3", canonical, "raw", None),
            ("linear3", operand, "lin_rec709", None),
            ("raw3", operand, "raw", None),
            ("gamma4", operand, "gamma22", 0.37),
            ("canonical4", canonical, "raw", 0.37),
            ("alpha4", operand, "gamma22", 0.81),
            ("library_default3", operand, "gamma22", None)):
        path = destination / (name + ".usda")
        template_stage = Usd.Stage.Open(template)
        template_stage.GetRootLayer().Export(str(path))
        stage = Usd.Stage.Open(str(path))
        stage.RemovePrim("/World/Material/Surface")
        material = UsdShade.Material(stage.GetPrimAtPath("/World/Material"))
        material.GetPrim().RemoveProperty("outputs:vex:surface")
        root = UsdShade.Shader.Define(stage, "/World/Material/Surface")
        root.CreateIdAttr("ND_standard_surface_surfaceshader")
        root.CreateInput("base", Sdf.ValueTypeNames.Float).Set(0.0)
        root.CreateInput("specular", Sdf.ValueTypeNames.Float).Set(0.0)
        root.CreateInput("emission", Sdf.ValueTypeNames.Float).Set(1.0)
        source = UsdShade.Shader.Define(stage, "/World/Material/Constant")
        four = alpha is not None
        type_ = Sdf.ValueTypeNames.Color4f if four else Sdf.ValueTypeNames.Color3f
        source.CreateIdAttr("ND_constant_color4" if four else "ND_constant_color3")
        value = source.CreateInput("value", type_)
        value.Set(Gf.Vec4f(*rgb, alpha) if four else Gf.Vec3f(*rgb))
        expected_value = list(value.Get())
        value.GetAttr().SetColorSpace(space)
        source.CreateOutput("out", type_)
        library_default = name == "library_default3"
        if library_default:
            source.CreateIdAttr("ND_hdcycles_literal_color3_default")
            source.GetPrim().RemoveProperty("inputs:value")
        output = source.GetOutput("out")
        if four:
            converted = UsdShade.Shader.Define(stage, "/World/Material/RGB")
            converted.CreateIdAttr("ND_convert_color4_color3")
            converted.CreateInput("in", type_).ConnectToSource(output)
            output = converted.CreateOutput("out", Sdf.ValueTypeNames.Color3f)
            extract = UsdShade.Shader.Define(stage, "/World/Material/Alpha")
            extract.CreateIdAttr("ND_extract_color4")
            extract.CreateInput("in", type_).ConnectToSource(source.GetOutput("out"))
            extract.CreateInput("index", Sdf.ValueTypeNames.Int).Set(3)
            extracted = extract.CreateOutput("out", Sdf.ValueTypeNames.Float)
            opacity = UsdShade.Shader.Define(stage, "/World/Material/Opacity")
            opacity.CreateIdAttr("ND_convert_float_color3")
            opacity.CreateInput("in", Sdf.ValueTypeNames.Float).ConnectToSource(extracted)
            root.CreateInput("opacity", Sdf.ValueTypeNames.Color3f).ConnectToSource(
                opacity.CreateOutput("out", Sdf.ValueTypeNames.Color3f))
        root.CreateInput("emission_color", Sdf.ValueTypeNames.Color3f).ConnectToSource(output)
        material.CreateSurfaceOutput("mtlx").ConnectToSource(root.CreateOutput("out", Sdf.ValueTypeNames.Token))
        stage.GetRootLayer().Save()
        stage.GetRootLayer().Reload()
        actual = UsdShade.Shader(stage.GetPrimAtPath(source.GetPath())).GetInput("value")
        if library_default and actual:
            raise RuntimeError("Library default was replaced by an authored value")
        if not library_default and (actual.GetAttr().GetColorSpace() != space or list(actual.Get()) != expected_value):
            raise RuntimeError("Literal metadata or operand was lost on actual saved USD reload")
        manifest["cases"].append({"id": name, "path": str(path.resolve()), "space": space,
                                  "rgb": rgb, "alpha": alpha,
                                  "library_default": library_default,
                                  "constant_identifier": "ND_hdcycles_literal_color3_default" if library_default else
                                      "ND_constant_color4" if four else "ND_constant_color3"})
    manifest["comparisons"] = [
        {"a": "gamma3", "b": "canonical3", "maximum_rms": 0.0002},
        {"a": "linear3", "b": "raw3", "maximum_rms": 0.0002},
        {"a": "gamma4", "b": "canonical4", "maximum_rms": 0.0002},
        {"a": "gamma3", "b": "linear3", "minimum_rms": 0.005},
        {"a": "gamma4", "b": "alpha4", "minimum_rms": 0.005},
        {"a": "library_default3", "b": "canonical3", "maximum_rms": 0.0002}]
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=32)
    args = parser.parse_args()
    manifest = build_fixtures_with_ocio(args.out_dir, args.samples)
    print(json.dumps({"authored_cases": len(manifest["cases"]), "comparisons": len(manifest["comparisons"])}))
