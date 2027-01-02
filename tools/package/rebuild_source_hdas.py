#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Rebuild all source HDAs in a fresh hython profile after native catalog export."""
from __future__ import annotations
import argparse
import importlib
import importlib.util
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import hda_provenance


def main() -> int:
    import hou
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-houdini", required=True)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    if hou.applicationVersionString() != args.expected_houdini:
        raise RuntimeError("Actual hython SDK differs from requested HDA generation SDK")
    generation_inputs = hda_provenance.source_inputs(ROOT)
    python_root = ROOT / "houdini/python3.11libs"
    sys.path.insert(0, str(python_root))
    import cycles_houdini
    if Path(cycles_houdini.__file__).resolve().parent != python_root / "cycles_houdini":
        raise RuntimeError("An installed package shadowed the source HDA generator")
    otls = ROOT / "houdini/otls"
    # Reject an installed preferred definition before any builder can edit it.
    for category in hou.nodeTypeCategories().values():
        for name, node_type in category.nodeTypes().items():
            if name.startswith("cycles::"):
                for definition in node_type.allInstalledDefinitions():
                    if not Path(definition.libraryFilePath()).resolve().is_relative_to(otls.resolve()):
                        raise RuntimeError("Use a fresh profile: foreign Cycles HDA loaded: " + definition.libraryFilePath())
    from cycles_houdini import node_catalog
    expected_catalog = ROOT / "src/hdCycles/resources/cycles_node_catalog.json"
    if node_catalog.package_catalog_path().resolve() != expected_catalog.resolve():
        raise RuntimeError("Source HDA generation resolved a different catalog than the native export")
    catalog = node_catalog.load_catalog()
    node_catalog.load_ui_annotations(catalog)
    builders = [
        ("shader_nodes", "build_cycles_shader_nodes_hda", "cycles_shader_nodes.hda"),
        ("material_builder", "build_cycles_material_builder_hda", "cycles_material_builder.hda"),
        ("material_target", "build_cycles_material_hda", "cycles_material.hda"),
        ("quick_material", "build_cycles_quick_material_hda", "cycles_quick_material.hda"),
        ("vop_quick_material", "build_cycles_vop_quick_material_hda", "cycles_vop_quick_material.hda"),
        ("render_setup", "build_cycles_render_setup_hda", "cycles_render_setup.hda"),
        ("render_output", "build_cycles_rop_hda", "cycles_rop.hda"),
        ("object_render_setup", "build_object_render_setup_hda", "cycles_object_render_setup.hda"),
        ("universal_light", "build_universal_light_hda", "cycles_universal_light.hda"),
        ("render_target_graph", "build_render_target_graph_hdas", "cycles_render_target_graph.hda"),
        ("direct_hdas", "build_direct_render_setup_hda", "cycles_direct_render_setup.hda"),
        ("direct_hdas", "build_direct_render_target_hda", "cycles_direct_render_target.hda"),
        ("direct_light", "build_direct_light_hda", "cycles_direct_light.hda"),
        ("hda_tools", "build_cycles_lookdev_hda", "cycles_lookdev_stage.hda"),
        ("hda_tools", "build_cycles_glass_material_hda", "cycles_glass_material.hda"),
        ("hda_tools", "build_cycles_native_sop_gallery_hda", "cycles_native_sop_gallery.hda"),
    ]
    for module, function, filename in builders:
        imported = importlib.import_module("cycles_houdini." + module)
        if Path(imported.__file__).resolve().parent != python_root / "cycles_houdini":
            raise RuntimeError("Foreign source module: " + module)
        getattr(imported, function)(otls / filename, hou_module=hou)
    for filename in ("build_solaris_hdas.py", "build_lookdev_hdas.py"):
        spec = importlib.util.spec_from_file_location("source_" + filename[:-3], ROOT / "tools/package" / filename)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if filename == "build_solaris_hdas.py":
            module.main()
        else:
            module.build_lookdev_hdas(otls)
    expected = {item[2] for item in builders} | {
        "lop_cycles_rendersettings.hda", "lop_cycles_geomsettings.hda",
        "lop_cycles_camerasettings.hda", "vop_cycles_materialbuilder.hda",
        *("lop_cycles_" + kind + ".hda" for kind in
          ("sunsky", "world", "cryptomatte", "water", "brushedmetal", "cameraglass")),
    }
    observed = {item.name for item in otls.glob("*.hda")}
    if observed != expected:
        raise RuntimeError("Source HDA inventory differs from rebuilt libraries: " +
                           repr({"missing": sorted(expected - observed), "extra": sorted(observed - expected)}))
    manifest = node_catalog.write_hda_manifest(catalog, otls / "cycles_shader_nodes.hda",
                                               ROOT / "houdini/config/cycles_shader_nodes_manifest.json")
    assets = []
    for path in sorted(otls.glob("*.hda")):
        definitions = hou.hda.definitionsInFile(str(path))
        if not definitions:
            raise RuntimeError("Generated HDA contains no definitions: " + str(path))
        if any(Path(item.libraryFilePath()).resolve() != path.resolve() for item in definitions):
            raise RuntimeError("Definition was resolved from a different HDA library: " + str(path))
        assets.append({"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                       "definitions": [item.nodeTypeName() for item in definitions]})
    generation = hda_provenance.make_lock(ROOT, hou.applicationVersionString(), assets, manifest, generation_inputs)
    generation_path = ROOT / "houdini" / hda_provenance.LOCK
    generation_path.write_text(json.dumps(generation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    report = {"schema": 1, "status": "generated_not_qualified", "houdini_version": hou.applicationVersionString(),
              "catalog_sha256": catalog.catalog_sha256, "shader_manifest": manifest, "assets": assets,
              "generation_lock": str(generation_path), "generation_lock_sha256": hda_provenance.digest(generation_path.read_bytes())}
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
