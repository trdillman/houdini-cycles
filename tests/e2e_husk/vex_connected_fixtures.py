#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Author connected VEX controls whose upstream operands change between renders."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from houdini_shader_fixtures import build_fixtures


def build_connected_fixtures(destination: Path, samples: int = 64) -> dict:
    from pxr import Gf, Sdf, Usd, UsdShade

    authored = build_fixtures(destination / "templates", samples,
                              {"principled_base", "classic_base"})
    templates = {case["id"]: case for case in authored["cases"]}
    result = {"schema": "cycles_houdini.vex_connected_controls.v1", "cases": [], "comparisons": []}
    for group, template, parameter, operands in (
            ("principled_rough", "principled_base", "rough", (0.1, 0.75)),
            ("classic_rough", "classic_base", "refr_rough", (0.05, 0.65)),
            ("principled_color", "principled_base", "basecolor", ((0.75, 0.08, 0.03), (0.02, 0.15, 0.8))),
            ("principled_normal", "principled_base", "baseN", ((0.0, 0.0, 1.0), (0.5, 0.0, 1.0)))):
        ids = []
        for index, operand in enumerate(operands):
            name = group + "_" + str(index)
            path = destination / (name + ".usda")
            stage = Usd.Stage.Open(templates[template]["path"])
            stage.GetRootLayer().Export(str(path))
            stage = Usd.Stage.Open(str(path))
            root = UsdShade.Shader(stage.GetPrimAtPath("/World/Material/Surface"))
            vector = isinstance(operand, tuple)
            type_ = Sdf.ValueTypeNames.Color3f if vector else Sdf.ValueTypeNames.Float
            value = Gf.Vec3f(*operand) if vector else operand
            source = UsdShade.Shader.Define(stage, "/World/Material/Operand")
            source.CreateIdAttr("ND_constant_color3" if vector else "ND_constant_float")
            source.CreateInput("value", type_).Set(value)
            source.CreateOutput("out", type_)
            # Different, unchanged fallback in both scenes makes a discarded
            # connection fail the paired operand image comparison.
            root.CreateInput(parameter, type_).Set(Gf.Vec3f(0.937) if vector else 0.937)
            root.GetInput(parameter).ConnectToSource(source.GetOutput("out"))
            stage.GetRootLayer().Save()
            reopened = Usd.Stage.Open(str(path))
            actual = UsdShade.Shader(reopened.GetPrimAtPath(root.GetPath())).GetInput(parameter)
            if actual.GetAttr().GetConnections() != [source.GetOutput("out").GetAttr().GetPath()]:
                raise RuntimeError("Connected VEX operand was lost on save/reopen")
            result["cases"].append({"id": name, "kind": templates[template]["kind"],
                                    "path": str(path.resolve()), "parameter": parameter,
                                    "operand": operand, "fallback": 0.937})
            ids.append(name)
        result["comparisons"].append({"a": ids[0], "b": ids[1], "minimum_rms": 0.001})
    (destination / "manifest.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=64)
    args = parser.parse_args()
    result = build_connected_fixtures(args.out_dir, args.samples)
    print(json.dumps({"authored_cases": len(result["cases"]), "comparisons": len(result["comparisons"])}))
