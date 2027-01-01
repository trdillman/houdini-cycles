# SPDX-License-Identifier: Apache-2.0
"""Unsigned socket UI host controls; no native/runtime qualification."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import generate_hdcycles_node_catalog as generator
from cycles_houdini import node_catalog


@pytest.fixture
def unsigned_authoring(monkeypatch, tmp_path):
    current = json.loads((ROOT / "src/hdCycles/resources/cycles_node_catalog.json").read_bytes())
    raw = {"schema": "cycles_houdini.native_node_reflection.v1", "nodes": [
        {"runtime_type": n["runtime_type"], "inputs": n["inputs"], "outputs": n["outputs"]}
        for n in current["nodes"]]}
    payload = generator.make_catalog(raw, current["build_identity"], current["build_features"], {"exporter_sha256": "a" * 64})
    annotations = generator.bind_ui_annotations(payload, json.loads(
        (ROOT / "src/hdCycles/resources/cycles_node_ui_annotations.json").read_bytes()))
    catalog_path, annotation_path = tmp_path / "catalog.json", tmp_path / "annotations.json"
    catalog_path.write_text(json.dumps(payload)); annotation_path.write_text(json.dumps(annotations))
    catalog = node_catalog.load_catalog(catalog_path)
    ui = node_catalog.load_ui_annotations(catalog, annotation_path)
    monkeypatch.setattr(node_catalog, "load_catalog", lambda path=None: catalog)
    monkeypatch.setattr(node_catalog, "load_ui_annotations", lambda catalog, path=None: ui)
    spec = importlib.util.spec_from_file_location("cycles_houdini._uint_shader_authoring_control",
                                                ROOT / "houdini/python3.11libs/cycles_houdini/shader_nodes.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return catalog, module


@pytest.mark.parametrize("name", ["ambient_occlusion", "bevel", "raycast"])
def test_unsigned_native_nodes_are_authorable(unsigned_authoring, name):
    catalog, module = unsigned_authoring
    node = next(item for item in catalog.exposed_nodes if item.id == name)
    socket = next(item for item in node.inputs if item.name == "trace_set_mask")
    assert socket.type == "uint"
    parm = module._parm_spec(name, socket)
    assert parm["parm_type"] == "string" and parm["shader_type"] == "string"
    assert json.loads(parm["default"]) == str(socket.default)
    block = module._parm_block(parm)
    assert 'type string' in block and 'sidefx::shader_parmtype "string"' in block
    assert "4294967295" in block and "0xFFFFFFFF" in block


@pytest.mark.parametrize("value", [0, 2147483648, 4294967295])
def test_unsigned_defaults_are_exact_strings(unsigned_authoring, value):
    _, module = unsigned_authoring
    socket = node_catalog.CatalogSocket("mask", "Mask", "uint", "input", value, (), (), False)
    parm = module._parm_spec("synthetic_host_control", socket)
    assert json.loads(parm["default"]) == str(value)
