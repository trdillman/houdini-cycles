# SPDX-License-Identifier: Apache-2.0
"""Native socket UI host controls; no native/runtime qualification."""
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


@pytest.mark.parametrize("name,socket_name,parm_type,shader_type", [
    ("rgb_curves", "curves", "ramp_rgb", "colorarray"),
    ("vector_curves", "curves", "ramp_rgb", "vectorarray"),
    ("float_curve", "curve", "ramp_flt", "floatarray"),
    ("rgb_ramp", "ramp", "ramp_rgb", "colorarray"),
    ("rgb_ramp", "ramp_alpha", "ramp_flt", "floatarray"),
])
def test_native_curve_tables_keep_real_socket_types(unsigned_authoring, name, socket_name, parm_type, shader_type):
    catalog, module = unsigned_authoring
    node = next(item for item in catalog.exposed_nodes if item.id == name)
    socket = next(item for item in node.inputs if item.name == socket_name)
    parm = module._parm_spec(name, socket)
    assert parm["parm_type"] == parm_type and parm["shader_type"] == shader_type
    assert parm["runtime_name"] == socket_name


def test_image_udim_tiles_keep_integer_multiparm(unsigned_authoring):
    catalog, module = unsigned_authoring
    node = next(item for item in catalog.exposed_nodes if item.id == "image_texture")
    socket = next(item for item in node.inputs if item.name == "tiles")
    parm = module._parm_spec(node.id, socket)
    assert parm["parm_type"] == "multiparm_int" and parm["shader_type"] == "intarray"
    block = module._parm_block(parm)
    assert 'name "tiles_item#"' in block and 'cycles::array_type "int"' in block


def test_native_transform_default_uses_houdini_row_vectors(unsigned_authoring):
    _, module = unsigned_authoring
    # Cycles' column-vector transform: a quarter turn about Z, followed by translation.
    raw = [[0, -1, 0, 3], [1, 0, 0, 4], [0, 0, 1, 5]]
    socket = node_catalog.CatalogSocket("ob_tfm", "Object Transform", "transform", "input", raw, (), (), False)
    parm = module._parm_spec("texture_coordinate", socket)
    assert parm["size"] == 16 and parm["shader_type"] == "matrix4f"
    assert [float(item) for item in parm["default"].split()] == [
        0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 3, 4, 5, 1]


@pytest.mark.parametrize("flag", ["LINK_TEXTURE_GENERATED", "LINK_TEXTURE_NORMAL", "LINK_TEXTURE_UV",
    "LINK_TEXTURE_INCOMING", "LINK_INCOMING", "LINK_NORMAL", "LINK_POSITION", "LINK_TANGENT"])
def test_automatic_input_hides_fallback_but_keeps_connection_pin(unsigned_authoring, flag):
    _, module = unsigned_authoring
    socket = node_catalog.CatalogSocket("direction", "Direction", "normal", "input", [0, 0, 0],
                                       (), ("LINKABLE", flag), True)
    parm = module._parm_spec("raycast", socket)
    assert parm["automatic_input"] and "Connection-only" in parm["help"]
    assert "Combine XYZ" in parm["help"]
    block = module._parm_block(parm)
    assert "\n        invisible\n" in block
    assert "cycles::automatic_input" in block
    spec = dict(type="cycles::raycast::1.0", shader="cycles_raycast", label="Raycast", shadertype="generic",
                inputs=(("normal", "direction", "Direction"),), outputs=(), parms=(parm,))
    assert 'input normal direction "Direction"' in module._dialog_script(spec)
    assert "Combine XYZ" in module._node_help(spec)


def test_actual_raycast_auto_input_keeps_editable_length_and_trace_mask(unsigned_authoring):
    _, module = unsigned_authoring
    spec = next(spec for spec in module.NODE_SPECS if spec["type"] == "cycles::raycast::1.0")
    parms = {parm["runtime_name"]: parm for parm in spec["parms"]}
    assert parms["direction"]["automatic_input"] == "Geometry / Normal (surface shading normal)"
    assert parms["position"]["automatic_input"] == "Geometry / Position (world-space shading position)"
    for name in ("length", "only_local", "trace_set_mask"):
        assert not parms[name]["automatic_input"]
        assert "\n        invisible\n" not in module._parm_block(parms[name])


def test_backend_specific_osl_input_does_not_hide_svm_fallback(unsigned_authoring):
    _, module = unsigned_authoring
    socket = node_catalog.CatalogSocket("normal", "Normal", "normal", "input", [0, 0, 0],
                                       (), ("LINKABLE", "LINK_NORMAL", "OSL_INTERNAL"), True)
    parm = module._parm_spec("backend_specific_contract", socket)
    assert not parm["automatic_input"]
    assert "\n        invisible\n" not in module._parm_block(parm)
