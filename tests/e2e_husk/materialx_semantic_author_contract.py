#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Prove native unit/color-space preservation and reject actual USD ablations."""
from __future__ import annotations
import argparse
import copy
import json
import os
from pathlib import Path
import re

import MaterialX as mx
from pxr import Sdf, Usd
import materialx_corpus_author as author


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    root, out = args.corpus_dir.resolve(), args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    library = mx.createDocument(); search = mx.FileSearchPath(str(root))
    mx.loadLibraries(["libraries"], search, library)
    os.environ["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(root / "libraries")
    # These two documents have no custom NodeDefs, so the exact shared empty
    # custom declaration scope does not risk cross-document cache collisions.
    scope = out / "empty_library"; scope.mkdir()
    os.environ["PXR_MTLX_PLUGIN_SEARCH_PATHS"] = str(scope)
    cases = [("unit", "stdlib/math/vector_math.mtlx", "rotate_vector2/out"),
             ("color_space", "stdlib/color_management/color_management.mtlx", None)]
    results = []
    for name, relative, selected in cases:
        source = root / "resources/Materials/TestSuite" / relative
        document = mx.createDocument(); mx.readFromXmlFile(document, str(source), search)
        document.setDataLibrary(library)
        if selected is None:
            selected = next(element.getNamePath() for element in document.traverseTree()
                            if element.getCategory() == "output" and element.getName() == "color_gamma22_out")
        item = author.author_selected_document(document, selected, source, out / name, root, library)
        contract = item["source_contract"]
        operand = next(value for value in contract["literals"] if
                       value.get("unit_conversion", {}).get("source_unit") == "radian") if name == "unit" else next(
                       value for value in contract["literals"] if value.get("color_space") == "gamma22")
        consumer = contract["authored_paths"][operand["to"]]
        baseline = Usd.Stage.Open(item["scene"])
        baseline_attr = baseline.GetPrimAtPath(consumer).GetAttribute("inputs:" + operand["input"])
        if name == "unit":
            if abs(baseline_attr.Get() - 90.00021) > .002 or operand["source_value"] != "1.5708":
                raise RuntimeError("Native radians operand did not become the independently expected ~90 degrees")
            if not operand["unit_conversion"].get("definitions"):
                raise RuntimeError("Original UnitDef evidence missing")
        elif baseline_attr.GetColorSpace() != "gamma22":
            raise RuntimeError("Native USD did not retain original gamma22 metadata")
        negative = out / (name + "_lost.usda")
        baseline.Flatten().Export(str(negative))
        stage = Usd.Stage.Open(str(negative))
        attribute = stage.GetPrimAtPath(consumer).GetAttribute("inputs:" + operand["input"])
        if name == "unit":
            attribute.Set(float(operand["source_value"]))
        else:
            attribute.ClearMetadata("colorSpace")
        stage.GetRootLayer().Save()
        observed = copy.deepcopy(item)
        actual = next(value for value in observed["expected_literals"] if value["to"] == consumer and value["input"] == operand["input"])
        actual.update(value=author.portable_value(attribute.Get()), color_space=attribute.GetColorSpace())
        mapping = {key: path.rsplit("/", 1)[-1] for key, path in contract["authored_paths"].items()}
        try:
            author.verify_source_contract(contract, observed, mapping)
        except RuntimeError as error:
            expected = "operand changed" if name == "unit" else "color space was lost"
            if expected not in str(error):
                raise
            results.append({"name": name, "status": "pass", "operand": operand,
                "baseline_scene_sha256": author.digest(Path(item["scene"])),
                "negative_scene_sha256": author.digest(negative), "lost_semantics_rejected": True,
                "diagnostic": str(error)})
        else:
            raise RuntimeError("Actual USD semantic ablation was incorrectly accepted")
    # The one legacy channel attribute lives inside a custom implementation.
    # Prove the native upgrader retained its scalar-to-color computation and
    # bind that whole upgraded implementation to the independent scope lock.
    channels = []
    documents = sorted((root / "resources/Materials/TestSuite").rglob("*.mtlx"))
    for source in documents:
        for match in re.finditer(r'\bchannels\s*=\s*[\'"]([^\'"]*)[\'"]', source.read_text(encoding="utf-8")):
            channels.append({"document": source.relative_to(root).as_posix(), "channels": match[1]})
    legacy = "resources/Materials/TestSuite/stdlib/upgrade/syntax_1_37.mtlx"
    if channels != [{"document": legacy, "channels": "rrr"}]:
        raise RuntimeError("Unexpected legacy channel inventory requires a reviewed preservation contract")
    original = mx.createDocument(); mx.readFromXmlFile(original, str(root / legacy), search)
    original.setDataLibrary(library)
    graph = original.getNodeGraph("NG_example_surface")
    converted = graph.getNode("swizzle")
    consumer = graph.getNode("dielectric_bsdf__layer_top").getInput("color0")
    if (converted is None or converted.getNodeDef().getName() != "ND_convert_float_color3" or
            converted.getInput("in").getConnectedNode().getName() != "F0" or
            converted.getInput("in").getType() != "float" or consumer.getConnectedNode() != converted):
        raise RuntimeError("Native legacy rrr upgrade lost its actual scalar-to-color computation")
    scope = author.prepare_document_scope(original, root / legacy, out / "legacy_channels", root)
    scope_lock = json.loads((Path(__file__).resolve().parents[1] / "fixtures/materialx/custom_scopes_1_39_3.json").read_text())
    locked = next(value["declarations"] for value in scope_lock["documents"] if value["id"] == legacy)
    fields = ("category", "name", "node_def", "target", "source_asset", "semantic_sha256")
    if [{key: value[key] for key in fields} for value in scope["declarations"]] != locked:
        raise RuntimeError("Native upgraded channel implementation differs from original locked source")
    channels[0].update(native_identifier=converted.getNodeDef().getName(), native_input="F0",
                       native_consumer=consumer.getNamePath(), scope_locked=True)
    component_checks = []
    for kind, constructor in (("color4", mx.Color4), ("vector4", mx.Vector4)):
        document = mx.createDocument(); document.setDataLibrary(library)
        value = document.addNode("constant", "original_value", kind)
        value.addInput("value", kind).setValue(constructor(.125, .25, .375, .75))
        document.addOutput("out", kind).setConnectedNode(value)
        source = out / (kind + ".mtlx"); mx.writeToXmlFile(document, str(source))
        item = author.author_selected_document(document, "out", source, out / kind, root, library)
        original_path = item["source_contract"]["authored_paths"]["original_value"]
        extraction = [node for node in item["expected_nodes"] if node["identifier"] == "ND_extract_" + kind]
        if len(extraction) != 1 or not any(edge["from"] == original_path and edge["to"] == extraction[0]["path"] and
                edge["input"] == "in" for edge in item["expected_edges"]):
            raise RuntimeError("Fourth component display is disconnected from the actual original output")
        index = next(literal for literal in item["expected_literals"] if literal["to"] == extraction[0]["path"] and literal["input"] == "index")
        if index["value"] != 3:
            raise RuntimeError("Fourth component display extracts a different channel")
        component_checks.append({"type": kind, "original_path": original_path, "fourth_component_node": extraction[0]["path"],
                                 "fourth_component_index": 3, "scene_sha256": item["scene_sha256"], "status": "pass"})
    receipt = {"status": "pass", "scope": "native_semantic_authoring_contract", "rendered": False,
        "materialx_version": mx.getVersionString(), "source_sha256": author.digest(Path(__file__)),
        "author_source_sha256": author.digest(Path(author.__file__)), "checks": results,
        "authored_channel_attributes": channels, "channel_audit_documents": len(documents)}
    receipt["four_component_displays"] = component_checks
    (out / "semantic_author_contract.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
