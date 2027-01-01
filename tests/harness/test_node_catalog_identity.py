# SPDX-License-Identifier: Apache-2.0
"""Host controls for semantic catalog identity; no native qualification claims."""
import json
from copy import deepcopy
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


@pytest.mark.parametrize("native_type,authoring_type,widget", [
    ("array_float", "float_array", "float_curve"),
    ("array_int", "int_array", "integer_array"),
    ("array_color", "color_array", "color_ramp"),
    ("array_vector", "vector_array", "vector_curve"),
])
def test_native_array_types_remain_authorable_without_changing_raw_reflection(
        native_type, authoring_type, widget, tmp_path):
    raw, identity, features = inputs()
    raw["nodes"][0]["inputs"][0].update(type=native_type, default=[])
    original = deepcopy(raw)
    payload = generator.make_catalog(raw, identity, features, {"exporter_sha256": "a" * 64})
    assert raw == original
    assert payload["provenance"]["raw_catalog_sha256"] == generator.digest(generator.canonical(original))
    assert payload["nodes"][0]["authorability"] == "exposed"
    assert payload["nodes"][0]["inputs"][0]["type"] == authoring_type
    annotations = generator.bind_ui_annotations(payload, {"schema": node_catalog.UI_ANNOTATION_SCHEMA,
        "sockets": {"synthetic_host_control.value": {"widget": widget}}})
    path, annotation_path = tmp_path / "catalog.json", tmp_path / "annotations.json"
    path.write_text(json.dumps(payload))
    annotation_path.write_text(json.dumps(annotations))
    node_catalog.load_ui_annotations(node_catalog.load_catalog(path), annotation_path)


@pytest.mark.parametrize("kind", ["excluded", "removed", "output"])
def test_generator_rejects_annotations_outside_exposed_inputs(kind):
    raw, identity, features = inputs()
    if kind == "excluded": raw["nodes"][0]["inputs"][0]["type"] = "array_node"
    elif kind == "removed": raw["nodes"][0]["inputs"] = []
    else:
        raw["nodes"][0]["outputs"] = raw["nodes"][0].pop("inputs")
        raw["nodes"][0]["inputs"] = []
        raw["nodes"][0]["outputs"][0]["direction"] = "output"
    payload = generator.make_catalog(raw, identity, features, {"exporter_sha256": "a" * 64})
    with pytest.raises(ValueError, match="non-authorable inputs"):
        generator.bind_ui_annotations(payload, {"sockets": {"synthetic_host_control.value": {"widget": "float_curve"}}})


def test_current_annotation_inventory_binds_after_native_type_adaptation(tmp_path):
    # Reuse retained catalog data as a host regression fixture, not a fresh
    # native reflection claim. All annotation keys must survive regeneration.
    current = json.loads((ROOT / "src/hdCycles/resources/cycles_node_catalog.json").read_bytes())
    raw = {"schema": "cycles_houdini.native_node_reflection.v1", "nodes": [
        {"runtime_type": n["runtime_type"], "inputs": n["inputs"], "outputs": n["outputs"]}
        for n in current["nodes"]]}
    payload = generator.make_catalog(raw, current["build_identity"], current["build_features"],
                                     {"exporter_sha256": "a" * 64})
    annotations = json.loads((ROOT / "src/hdCycles/resources/cycles_node_ui_annotations.json").read_bytes())
    bound = generator.bind_ui_annotations(payload, annotations)
    assert set(annotations["sockets"]) <= bound["sockets"].keys()
    path, annotation_path = tmp_path / "catalog.json", tmp_path / "annotations.json"
    path.write_text(json.dumps(payload))
    annotation_path.write_text(json.dumps(bound))
    node_catalog.load_ui_annotations(node_catalog.load_catalog(path), annotation_path)
