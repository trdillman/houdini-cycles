# SPDX-License-Identifier: Apache-2.0
"""Host controls for semantic catalog identity; no native qualification claims."""
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import generate_hdcycles_node_catalog as generator
import verify_hdcycles_node_catalog as verifier
from cycles_houdini import node_catalog


def inputs():
    socket = {"name": "value", "label": "Value", "type": "float", "direction": "input",
              "default": .5, "enum_values": [], "flags": ["LINKABLE"], "linkable": True}
    raw = {"schema": "cycles_houdini.native_node_reflection.v1", "nodes": [
        {"runtime_type": "synthetic_host_control", "inputs": [socket], "outputs": []}]}
    identity = {"cycles_commit": "1" * 40, "source_tree_sha256": "2" * 64,
                "renderer_extensions_sha256": "3" * 64}
    return raw, identity, ["WITH_CYCLES_OSL=ON"]


def make(exporter="a" * 64):
    raw, identity, features = inputs()
    return generator.make_catalog(raw, identity, features, {"exporter_sha256": exporter})


def test_relinked_exporter_changes_audit_without_hash_header_cycle():
    generation, rebuilt = make(), make("b" * 64)
    assert generation["generation_audit"] != rebuilt["generation_audit"]
    assert generation["catalog_sha256"] == rebuilt["catalog_sha256"]
    assert generator.header(generation, {}) == generator.header(rebuilt, {})
    raw, identity, features = inputs()
    assert all(verifier.verify_reflection(raw, generation, identity, features, "b" * 64).values())


@pytest.mark.parametrize("change", ["default", "flags", "socket", "node", "engine", "extensions", "features", "commit"])
def test_semantic_changes_change_identity(change):
    raw, identity, features = inputs()
    if change == "default": raw["nodes"][0]["inputs"][0]["default"] = .75
    elif change == "flags": raw["nodes"][0]["inputs"][0]["flags"] = []
    elif change == "socket": raw["nodes"][0]["inputs"][0]["name"] = "changed"
    elif change == "node": raw["nodes"][0]["runtime_type"] = "changed"
    elif change == "engine": identity["source_tree_sha256"] = "4" * 64
    elif change == "extensions": identity["renderer_extensions_sha256"] = "4" * 64
    elif change == "features": features = ["WITH_CYCLES_OSL=OFF"]
    else: identity["cycles_commit"] = "4" * 40
    changed = generator.make_catalog(raw, identity, features, {"exporter_sha256": "a" * 64})
    assert changed["catalog_sha256"] != make()["catalog_sha256"]
    assert not all(verifier.verify_reflection(raw, make(), identity, features, "a" * 64).values())


def test_loader_uses_same_semantic_projection_and_rejects_tampering(tmp_path):
    payload = make()
    assert payload["catalog_sha256"] == node_catalog.catalog_payload_sha256(payload)
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(payload))
    assert node_catalog.load_catalog(path).catalog_sha256 == payload["catalog_sha256"]
    payload["generation_audit"]["exporter_sha256"] = "b" * 64
    path.write_text(json.dumps(payload))
    assert node_catalog.load_catalog(path).catalog_sha256 == payload["catalog_sha256"]
    payload["nodes"][0]["inputs"][0]["default"] = .75
    path.write_text(json.dumps(payload))
    with pytest.raises(node_catalog.CatalogError, match="catalog_sha256 mismatch"):
        node_catalog.load_catalog(path)


def test_final_verifier_rejects_legacy_and_invalid_audit():
    payload = make()
    payload.pop("catalog_identity_schema")
    with pytest.raises(ValueError, match="semantic v2"):
        verifier.verify_reflection(inputs()[0], payload, inputs()[1], inputs()[2], "b" * 64)
    payload = make()
    payload["generation_audit"]["exporter_role"] = "final_binary"
    assert not verifier.verify_reflection(inputs()[0], payload, inputs()[1], inputs()[2], "b" * 64)["generation_audit"]


def test_generation_repository_stamp_does_not_enter_semantic_identity():
    raw, identity, features = inputs()
    other = generator.make_catalog(raw, identity, features,
        {"exporter_sha256": "a" * 64, "renderer_git_head": "9" * 40})
    assert other["catalog_sha256"] == make()["catalog_sha256"]
    assert other["provenance"]["raw_catalog_sha256"] == generator.digest(generator.canonical(raw))


def test_existing_bootstrap_catalog_stays_readable():
    catalog = node_catalog.load_catalog(ROOT / "src/hdCycles/resources/cycles_node_catalog.json")
    assert catalog.nodes


def test_unknown_identity_schema_cannot_change_hash_projection():
    payload = make()
    payload["catalog_identity_schema"] = "unsupported"
    with pytest.raises(node_catalog.CatalogError, match="unsupported catalog identity schema"):
        node_catalog.catalog_payload_sha256(payload)
