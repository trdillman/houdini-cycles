# SPDX-License-Identifier: Apache-2.0
"""Native raw-HDA device menu and typed-control authoring (no render or GPU work)."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--generator", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    import hou
    from pxr import Sdf
    repo = args.repo_root.resolve()
    generator = args.generator.resolve()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(repo / "houdini/python3.11libs"))
    # Houdini startup may already have imported an installed package. Load the
    # exact reviewed bridge explicitly rather than inheriting that module cache.
    spec = importlib.util.spec_from_file_location(
        "device_menu_bridge_under_test", repo / "houdini/python3.11libs/cycles_houdini/render_settings_bridge.py")
    bridge = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = bridge
    spec.loader.exec_module(bridge)
    assert bridge.CYCLES_RENDER_SETTINGS_CONTROLS_VERSION == "11"
    expected = ("CPU", "CUDA", "OPTIX", "AUTO", "CUDA+CPU", "OPTIX+CPU", "HIP", "HIPRT", "METAL", "ONEAPI")
    assert bridge.CYCLES_DEVICE_TOKENS == expected
    hou.hipFile.clear(suppress_save_prompt=True)
    builder = runpy.run_path(str(generator))
    builder["build_rendersettings_hda"](out)
    library = out / "lop_cycles_rendersettings.hda"
    hou.hda.installFile(str(library), force_use_assets=True)
    paths = []
    for token in expected:
        node = hou.node("/stage").createNode("cycles::rendersettings::1.0")
        assert node.parm("cycles_device_type").parmTemplate().menuItems() == expected
        assert node.parm("cycles_device_type").evalAsString() == "OPTIX"
        node.parm("cycles_device_type").set(expected.index(token))
        node.parm("cycles_device_mask").set("0,2")
        node.parm("cycles_material_override").set("/materials/clay")
        node.parm("cycles_use_guiding").set(True)
        node.parm("cycles_guiding_training_samples").set(96)
        node.parm("cycles_denoising_temporal").set(True)
        node.parm("cycles_denoising_history_id").set(7)
        node.parm("cycles_denoise_aovs").set("diffuse_direct KeyLPE")
        prim = node.stage().GetPrimAtPath(node.evalParm("primpath"))
        assert not node.errors(), node.errors()
        assert prim.GetAttribute("cycles:device_type").Get() == token
        assert prim.GetAttribute("cycles:device_mask").Get() == "0,2"
        assert prim.GetAttribute("cycles:material_override").Get() == "/materials/clay"
        assert prim.GetAttribute("cycles:use_guiding").Get() is True
        assert prim.GetAttribute("cycles:guiding_training_samples").Get() == 96
        assert prim.GetAttribute("cycles:denoising_temporal").Get() is True
        assert prim.GetAttribute("cycles:denoising_history_id").Get() == 7
        aovs = prim.GetAttribute("cycles:denoise_aovs")
        assert aovs.GetTypeName() == Sdf.ValueTypeNames.StringArray
        assert list(aovs.Get()) == ["diffuse_direct", "KeyLPE"]
        paths.append((node.path(), token))
    scene = out / "device_menu_controls.hip"
    hou.hipFile.save(str(scene))
    hou.hipFile.load(str(scene), suppress_save_prompt=True, ignore_load_warnings=True)
    for path, token in paths:
        node = hou.node(path)
        assert node.parm("cycles_device_type").parmTemplate().menuItems() == expected
        assert node.parm("cycles_device_type").evalAsString() == token
        assert node.parm("cycles_device_mask").eval() == "0,2"
        assert node.parm("cycles_material_override").eval() == "/materials/clay"
        prim = node.stage().GetPrimAtPath(node.evalParm("primpath"))
        assert prim.GetAttribute("cycles:device_type").Get() == token
        assert prim.GetAttribute("cycles:denoise_aovs").GetTypeName() == Sdf.ValueTypeNames.StringArray
    receipt = {
        "houdini_version": hou.applicationVersionString(), "device_tokens": expected,
        "native_cooks": len(paths), "hip_save_reopen": True,
        "mask_material_override_guiding_temporal_string_array_preserved": True,
        "generator_sha256": hashlib.sha256(generator.read_bytes()).hexdigest(),
        "bridge_sha256": hashlib.sha256(Path(bridge.__file__).read_bytes()).hexdigest(),
        "hda_sha256": hashlib.sha256(library.read_bytes()).hexdigest(),
        "scope": "Native HDA menu and USD authoring only; no device availability or render qualification",
    }
    (out / "native_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
