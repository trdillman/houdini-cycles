#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Author temporary Cycles HDA ramp sidecars through the real HUSD plugin.

This is an SDK authoring/sampling fixture, not a renderer or packaged HDA gate.
The temporary surface container lets Material Library author all ramp types in
one shader; its shader identifier is never submitted to a renderer.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]


def author(output: Path) -> None:
    import hou
    from pxr import UsdShade

    # Use the production DialogScript generator without loading a catalog that
    # may be undergoing native regeneration in this build.
    tree = ast.parse((ROOT / "houdini/python3.11libs/cycles_houdini/shader_nodes.py").read_text())
    functions = {"_number_text", "_parm_block", "_operator_name", "_dialog_script"}
    namespace = {"json": json, "Any": object}
    exec(compile(ast.Module(body=[node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in functions], type_ignores=[]),
        "<production Cycles DialogScript generator>", "exec"), namespace)
    parms = [dict(name=name, label=name, parm_type=kind, shader_type=shader_type,
                  size=1, default='"2"', runtime_name=name, menu=(), ui=None)
             for name, kind, shader_type in (
                 ("float_curve", "ramp_flt", "floatarray"),
                 ("color_curve", "ramp_rgb", "colorarray"),
                 ("vector_curve", "ramp_rgb", "vectorarray"))]
    parms.append(dict(name="fac", label="Factor", parm_type="float", shader_type="float",
                      size=1, default="0.5", runtime_name="fac", menu=(), ui=None))
    spec = dict(type="cycles::ramp_authoring_probe::1.0",
                shader="cycles_ramp_authoring_probe", label="Owned Cycles Ramp Authoring Probe",
                shadertype="surface", inputs=(("floata", "float_curve", "Float"),
                    ("colora", "color_curve", "Color"), ("vectora", "vector_curve", "Vector"),
                    ("float", "fac", "Factor")),
                outputs=(("surface", "surface", "Surface"),), parms=parms)
    hou.hipFile.clear(suppress_save_prompt=True)
    source = hou.node("/mat").createNode("usdpreviewsurface", "definition_source")
    hda = output / "ramp_authoring_probe.hda"
    source.type().definition().copyToHDAFile(str(hda), spec["type"], spec["label"])
    definition = next(item for item in hou.hda.definitionsInFile(str(hda))
                      if item.nodeTypeName() == spec["type"])
    definition.sections()["DialogScript"].setContents(namespace["_dialog_script"](spec))
    hou.hda.installFile(str(hda), change_oplibraries_file=False, force_use_assets=True)
    library = hou.node("/stage").createNode("materiallibrary", "ramp_authoring_probe")
    node = library.createNode(spec["type"], "ramps")
    if Path(node.type().definition().libraryFilePath()).resolve() != hda.resolve():
        raise RuntimeError("Temporary HDA did not resolve to the owned definition")
    source_spec = dict(type="cycles::ramp_authoring_source::1.0", shader="cycles_value",
                       label="Owned Ramp Connection Probe", shadertype="generic",
                       inputs=(("float", "operand", "Operand"),),
                       outputs=(("float", "value", "Value"),), parms=[dict(name="operand",
                           label="Value", parm_type="float", shader_type="float", size=1,
                           default="0.375", runtime_name="operand", menu=(), ui=None)])
    source.type().definition().copyToHDAFile(str(hda), source_spec["type"], source_spec["label"])
    source_definition = next(item for item in hou.hda.definitionsInFile(str(hda))
                             if item.nodeTypeName() == source_spec["type"])
    source_definition.sections()["DialogScript"].setContents(namespace["_dialog_script"](source_spec))
    hou.hda.reloadFile(str(hda))
    upstream = library.createNode(source_spec["type"], "factor_source")
    upstream.parm("operand").set(.625)
    node.setInput(3, upstream, 0)
    cases = [(name, (basis,) * 3) for name, basis in (
        ("constant", hou.rampBasis.Constant), ("linear", hou.rampBasis.Linear),
        ("catmullrom", hou.rampBasis.CatmullRom), ("bspline", hou.rampBasis.BSpline),
        ("monotonecubic", hou.rampBasis.MonotoneCubic),
        ("bezier", hou.rampBasis.Bezier), ("hermite", hou.rampBasis.Hermite))]
    cases.append(("mixed", (hou.rampBasis.Constant, hou.rampBasis.CatmullRom, hou.rampBasis.Linear)))
    cases.append(("mixed_green_edit", cases[-1][1]))
    references = []
    for name, bases in cases:
        node.parm("float_curve").set(hou.Ramp(bases, (.15, .5, .85), (0, .7, 1)))
        middle = (.5, .9 if name == "mixed_green_edit" else .25, 0)
        for socket in ("color_curve", "vector_curve"):
            node.parm(socket).set(hou.Ramp(bases, (.15, .5, .85),
                ((0, 1, -1), middle, (1, 0, 1))))
        stage = library.stage()
        if stage is None or library.errors() or node.errors():
            raise RuntimeError(f"Native ramp authoring failed: {library.errors()} {node.errors()}")
        shader = next(UsdShade.Shader(prim) for prim in stage.Traverse()
                      if prim.IsA(UsdShade.Shader) and prim.HasAttribute("inputs:float_curve"))
        connected = shader.GetInput("fac").GetConnectedSource()
        if not connected or connected[1] != "value" or connected[0].GetInput("operand").Get() != .625:
            raise RuntimeError("Cycles ramp translator changed ordinary shader input connections")
        material = UsdShade.Material(shader.GetPrim().GetParent())
        if not material.GetSurfaceOutput("cycles").HasConnectedSource():
            raise RuntimeError("Cycles surface terminal connection was not preserved")
        for socket in ("float_curve", "color_curve", "vector_curve"):
            basis_attr = shader.GetInput(socket + "_basis").GetAttr()
            if str(basis_attr.GetTypeName()) != "token[]" or len(basis_attr.Get()) != 3:
                raise RuntimeError("Cycles HUSD plugin did not retain per-knot basis")
            if basis_attr.GetCustomData().get("rampbasisisarray") is not True:
                raise RuntimeError("Cycles ramp basis metadata lost its array identity")
        stage.Flatten().Export(str(output / (name + ".usda")))
        references.append(dict(name=name, reference={socket:
            [node.parm(socket).evalAsRamp().lookup(index / 255) for index in range(256)]
            for socket in ("float_curve", "color_curve", "vector_curve")}))
    (output / "ramp_cases.json").write_text(json.dumps(dict(houdini=hou.applicationVersionString(),
        cases=references), indent=2))
    print(f"Real HUSD authored {len(cases)} per-knot ramp cases using {hda}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hython", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--python-version", default="3.11")
    parser.add_argument("--inside-hython", action="store_true")
    args = parser.parse_args()
    output = args.out_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.inside_hython:
        if f"{sys.version_info.major}.{sys.version_info.minor}" != args.python_version:
            raise RuntimeError("Ramp fixture Python ABI differs from configured Houdini SDK")
        author(output)
        return 0
    if not args.hython or not args.hython.is_file():
        parser.error("--hython must be the configured Houdini SDK executable")
    sys.path.insert(0, str(ROOT / "tests/harness"))
    sys.path.insert(0, str(ROOT / "tools/package"))
    from runtime_command import run_logged_command
    from stage_monorepo_package import stage_houdini_assets

    # Exercise the real staging whitelist and Python ABI layout before Houdini
    # discovers the plugin. No global HDA library or SDK files are modified.
    payload = output / "houdini-payload"
    stage_houdini_assets(ROOT, payload, args.python_version)
    staged = {}
    for relative in ("husdplugins/shadertranslators/cycles.py",
                     f"python{args.python_version}libs/cycles_houdini/usd_shader_translator.py"):
        source = ROOT / "houdini" / relative.replace(f"python{args.python_version}libs/", "python3.11libs/")
        target = payload / relative
        if not target.is_file() or target.read_bytes() != source.read_bytes():
            raise RuntimeError(f"Cycles ramp translator staging lost {relative}")
        staged[relative] = hashlib.sha256(target.read_bytes()).hexdigest()
    (output / "staged_translator_files.json").write_text(json.dumps(staged, indent=2))

    env = dict(os.environ)
    for name in ("HOUDINI_PATH", "HOUDINI_OTLSCAN_PATH", "HOUDINI_DSO_PATH", "HOUDINI_SCRIPT_PATH",
                 "HSITE", "PYTHONPATH", "PXR_PLUGINPATH_NAME", "CYCLES_HOUDINI_ROOT"):
        env.pop(name, None)
    packages = output / "empty-packages"
    packages.mkdir(exist_ok=True)
    env.update(HOUDINI_NO_ENV_FILE="1", HOUDINI_USER_PREF_DIR=str(output / "profile__HVER__"),
               HOUDINI_PACKAGE_DIR=str(packages), HOUDINI_PATH=str(payload) + os.pathsep + "&",
               TEMP=str(output), TMP=str(output))
    result = run_logged_command([args.hython, Path(__file__).resolve(), "--inside-hython", "--out-dir", output,
                                "--python-version", args.python_version],
                                output / "authoring.log", timeout=90, env=env)
    (output / "authoring_command.json").write_text(json.dumps(asdict(result), indent=2))
    if result.returncode or result.timed_out or result.cleanup["errors"]:
        print((output / "authoring.log").read_text(errors="replace"), file=sys.stderr)
        return 1
    print((output / "authoring.log").read_text(errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
