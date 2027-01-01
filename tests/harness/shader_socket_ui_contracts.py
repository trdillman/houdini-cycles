#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check native-reflected shader defaults and real Houdini parameter range behavior."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
from cycles_houdini import node_catalog, shader_nodes  # noqa: E402
if Path(node_catalog.__file__).resolve() != ROOT / "houdini/python3.11libs/cycles_houdini/node_catalog.py":
    raise RuntimeError("Use an isolated Houdini profile: an installed package shadowed the source UI contract")


def main() -> int:
    import hou

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reflection-json", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    raw_bytes = args.reflection_json.read_bytes()
    raw = json.loads(raw_bytes.decode("utf-8-sig"))
    if raw.get("schema") != "cycles_houdini.native_node_reflection.v1":
        raise ValueError("Use actual native NodeType reflection")
    spec = importlib.util.spec_from_file_location("native_catalog_generator", ROOT / "tools/generate_hdcycles_node_catalog.py")
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    native = {entry["runtime_type"]: entry for entry in raw["nodes"]}
    nodes = []
    for key in generator.NATIVE_SOCKET_UI_ANNOTATIONS:
        node_id, name = key.split(".", 1)
        source = native.get(node_id)
        if source is None or not any(socket["name"] == name for socket in source["inputs"]):
            raise ValueError("Required UI input is not in native reflection: " + key)
    # This is a UI contract context derived from actual reflection, not a release catalog.
    for node_id in {key.split(".", 1)[0] for key in generator.NATIVE_SOCKET_UI_ANNOTATIONS}:
        inputs = tuple(node_catalog.CatalogSocket(name=s["name"], label=s["label"], type=s["type"],
            direction=s["direction"], default=s["default"], enum_values=tuple(s["enum_values"]),
            flags=tuple(s["flags"]), linkable=s["linkable"]) for s in native[node_id]["inputs"])
        nodes.append(node_catalog.CatalogNode(node_id, node_id, node_id, "shader", "exposed", "", inputs, ()))
    raw_hash = hashlib.sha256(raw_bytes).hexdigest()
    context = node_catalog.NodeCatalog(node_catalog.SCHEMA, "", raw_hash, {}, (), {}, tuple(nodes))
    policy = {"schema": node_catalog.UI_ANNOTATION_SCHEMA, "catalog_sha256": raw_hash,
              "sockets": generator.NATIVE_SOCKET_UI_ANNOTATIONS}
    policy_file = out / "ui_contract_annotations.json"
    policy_file.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")
    annotations = node_catalog.load_ui_annotations(context, policy_file)
    shader_nodes.UI_ANNOTATIONS = annotations
    results = []
    for key in generator.NATIVE_SOCKET_UI_ANNOTATIONS:
        node_id, name = key.split(".", 1)
        node = next(node for node in context.nodes if node.id == node_id)
        socket = next(socket for socket in node.inputs if socket.name == name)
        parm_spec = shader_nodes._parm_spec(node_id, socket)
        group = hou.ParmTemplateGroup()
        group.setToDialogScript('{\nname "native_socket_ui_contract"\n' + shader_nodes._parm_block(parm_spec) + "\n}")
        obj = hou.node("/obj").createNode("subnet", "cycles_socket_ui_contract")
        try:
            obj.setParmTemplateGroup(group)
            template = obj.parmTemplateGroup().find(socket.authoring_name)
            if not template.help():
                raise RuntimeError(key + ": artist help was not retained")
            expected = socket.default if isinstance(socket.default, list) else [socket.default]
            observed = list(obj.parmTuple(socket.authoring_name).eval())
            if observed != expected:
                raise RuntimeError(key + ": native reflected default was changed")
            if name == "transmission_roughness":
                obj.parm(socket.authoring_name).set(-1)
                if obj.parm(socket.authoring_name).eval() != -1 or template.minValue() != -1:
                    raise RuntimeError("Follow-Roughness sentinel was clamped by the Houdini control")
            elif name in {"tt_roughness_scale", "trt_roughness_scale"}:
                obj.parm(socket.authoring_name).set(12)
                if obj.parm(socket.authoring_name).eval() != 12 or template.maxIsStrict():
                    raise RuntimeError("Hair variance control has an unintended unit-range clamp")
            elif name == "closure_weight":
                obj.parmTuple(socket.authoring_name).set((0.2, 0.5, 1.4))
                if abs(obj.parmTuple(socket.authoring_name).eval()[2] - 1.4) > 1e-6:
                    raise RuntimeError("HDR Hair surface weight was clamped")
            results.append({"socket": key, "native_default": socket.default,
                            "minimum": template.minValue(), "maximum": template.maxValue(),
                            "strict_minimum": template.minIsStrict(), "strict_maximum": template.maxIsStrict()})
        finally:
            obj.destroy()
    # A malformed range must not pass the same annotation loader used by the product.
    policy["sockets"]["principled_bsdf.transmission_roughness"] = {
        "widget": "scalar", "minimum": float("nan"), "maximum": 1}
    policy_file.write_text(json.dumps(policy) + "\n", encoding="utf-8")
    try:
        node_catalog.load_ui_annotations(context, policy_file)
    except node_catalog.CatalogError:
        pass
    else:
        raise RuntimeError("Nonfinite UI range was accepted")
    receipt = {"status": "pass", "qualification": "real Houdini parameter range contract",
               "native_reflection_sha256": raw_hash, "checks": results}
    (out / "shader_socket_ui_contracts.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
