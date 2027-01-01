# SPDX-License-Identifier: Apache-2.0
"""Validate the actual generated shader definition inventory against reflection."""
from __future__ import annotations

import json
from pathlib import Path

from hda_provenance import verify_houdini_assets


def validate_shader_definitions(lock: dict, catalog: dict) -> None:
    # These are the two legacy public operator aliases in node_catalog.py.
    aliases = {"principled_bsdf": "cycles::principled_surface::1.0",
               "mix_closure": "cycles::mix_shader::1.0"}
    expected = {aliases.get(node["id"], "cycles::" + node["id"] + "::1.0")
                for node in catalog["nodes"] if node["authorability"] == "exposed"}
    # shader_nodes.py writes the synthetic output and editable builder into the
    # same library. Only the former belongs to shader_manifest.operator_count.
    expected.update(("cycles::material_output::1.0", "cycles::material_builder::1.0"))
    observed = set(lock["assets"]["cycles_shader_nodes.hda"]["definitions"])
    if observed != expected:
        raise ValueError("Generated shader HDA definition inventory differs from native catalog: " +
                         repr({"missing": sorted(expected - observed), "extra": sorted(observed - expected)}))


def verify_catalog_hdas(root: Path, houdini_root: Path, houdini_version: str) -> dict:
    lock = verify_houdini_assets(root, houdini_root, houdini_version)
    catalog = json.loads((root / "src/hdCycles/resources/cycles_node_catalog.json").read_bytes())
    validate_shader_definitions(lock, catalog)
    return lock
