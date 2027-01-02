# SPDX-License-Identifier: Apache-2.0
"""Bind generated HDA libraries to their reviewed authoring inputs, not a Git label.

The lock records generation only. Native artist and render gates still qualify
the resulting assets. Text hashes normalize checkout line endings for workers.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable

SCHEMA = "cycles_houdini.source_hda_generation.v1"
LOCK = "config/cycles_hda_generation.json"
SHADER_MANIFEST = "config/cycles_shader_nodes_manifest.json"
HDA_FILES = tuple(sorted((
    "cycles_shader_nodes.hda", "cycles_material_builder.hda", "cycles_material.hda",
    "cycles_quick_material.hda", "cycles_vop_quick_material.hda", "cycles_render_setup.hda",
    "cycles_rop.hda", "cycles_object_render_setup.hda", "cycles_universal_light.hda",
    "cycles_render_target_graph.hda", "cycles_direct_render_setup.hda",
    "cycles_direct_render_target.hda", "cycles_direct_light.hda", "cycles_lookdev_stage.hda",
    "cycles_glass_material.hda", "cycles_native_sop_gallery.hda",
    "lop_cycles_rendersettings.hda", "lop_cycles_geomsettings.hda",
    "lop_cycles_camerasettings.hda", "vop_cycles_materialbuilder.hda",
    *("lop_cycles_" + kind + ".hda" for kind in
      ("sunsky", "world", "cryptomatte", "water", "brushedmetal", "cameraglass")),
)))
INPUT_FILES = (
    "tools/package/rebuild_source_hdas.py", "tools/package/build_solaris_hdas.py",
    "tools/package/build_lookdev_hdas.py", "tools/package/hda_provenance.py",
    "src/hdCycles/resources/cycles_node_catalog.json",
    "src/hdCycles/resources/cycles_node_ui_annotations.json",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_inputs(root: Path) -> dict[str, str]:
    paths = set(INPUT_FILES)
    paths.update(path.relative_to(root).as_posix() for path in
                 (root / "houdini/python3.11libs/cycles_houdini").rglob("*.py"))
    return {name: digest((root / name).read_bytes().replace(b"\r\n", b"\n")) for name in sorted(paths)}


def make_lock(root: Path, houdini_version: str, assets: list[dict], shader_manifest: dict,
              inputs: dict[str, str]) -> dict:
    if source_inputs(root) != inputs:
        raise ValueError("HDA generation inputs changed while Houdini was rebuilding libraries")
    payload = {"schema": SCHEMA, "status": "generated_not_qualified",
               "houdini_version": houdini_version, "inputs": inputs,
               "catalog_sha256": shader_manifest["catalog_sha256"],
               "shader_manifest": shader_manifest,
               "assets": {Path(item["path"]).name: {"sha256": item["sha256"],
                          "definitions": sorted(item["definitions"])} for item in assets}}
    validate_lock(payload, root, lambda name: (root / "houdini" / name).read_bytes(), houdini_version)
    return payload


def validate_lock(payload: dict, root: Path, read_asset: Callable[[str], bytes] | None = None,
                  houdini_version: str | None = None, catalog: dict | None = None) -> None:
    if payload.get("schema") != SCHEMA or payload.get("status") != "generated_not_qualified":
        raise ValueError("Missing source HDA generation identity; rebuild all source HDAs")
    if houdini_version is not None and payload.get("houdini_version") != houdini_version:
        raise ValueError("HDA generation Houdini SDK differs from the native build")
    if payload.get("inputs") != source_inputs(root):
        raise ValueError("HDA generation inputs differ; rebuild all source HDAs")
    if catalog is None:
        catalog = json.loads((root / "src/hdCycles/resources/cycles_node_catalog.json").read_bytes())
    manifest = payload.get("shader_manifest", {})
    assets = payload.get("assets", {})
    if set(assets) != set(HDA_FILES):
        raise ValueError("HDA generation library inventory differs from the required 26 libraries")
    expected_count = 1 + sum(node["authorability"] == "exposed" for node in catalog["nodes"])
    if (manifest.get("schema") != "cycles_houdini.shader_nodes_hda.v1"
            or payload.get("catalog_sha256") != catalog["catalog_sha256"]
            or manifest.get("catalog_sha256") != catalog["catalog_sha256"]
            or manifest.get("cycles_commit") != catalog["cycles_commit"]
            or manifest.get("operator_count") != expected_count
            or manifest.get("hda_sha256") != assets["cycles_shader_nodes.hda"].get("sha256")):
        raise ValueError("Shader-node HDA/catalog generation binding differs")
    for name, item in assets.items():
        sha = item.get("sha256", "")
        definitions = item.get("definitions", [])
        if (not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha)
                or not definitions or not all(isinstance(value, str) and value for value in definitions)
                or len(definitions) != len(set(definitions))):
            raise ValueError("Invalid generated HDA definition identity: " + name)
        if read_asset is not None and digest(read_asset("otls/" + name)) != sha:
            raise ValueError("Generated HDA library differs: " + name)
    if read_asset is not None and json.loads(read_asset(SHADER_MANIFEST)) != manifest:
        raise ValueError("Shader-node HDA manifest differs from its generation lock")


def verify_houdini_assets(root: Path, houdini_root: Path, houdini_version: str) -> dict:
    payload = json.loads((houdini_root / LOCK).read_bytes())
    observed = {path.name for path in (houdini_root / "otls").glob("*.hda")}
    if observed != set(HDA_FILES):
        raise ValueError("Packaged HDA library inventory differs from the generation lock")
    validate_lock(payload, root, lambda name: (houdini_root / name).read_bytes(), houdini_version)
    return payload
