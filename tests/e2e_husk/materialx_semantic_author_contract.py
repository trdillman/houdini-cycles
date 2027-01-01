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
        Sdf.Layer.FindOrOpen(item["scene"]).Export(str(negative))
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
    # The original pinned XML has no authored legacy channels attributes. Any
    # upgraded channel computations are covered by original native graph edges.
    channels = []
    documents = sorted((root / "resources/Materials/TestSuite").rglob("*.mtlx"))
    for source in documents:
        for match in re.finditer(r'\bchannels\s*=\s*[\'"]([^\'"]*)[\'"]', source.read_text(encoding="utf-8")):
            channels.append({"document": source.relative_to(root).as_posix(), "channels": match[1]})
    if channels:
        raise RuntimeError("Authored channel semantics require an explicit native preservation contract")
    receipt = {"status": "pass", "scope": "native_semantic_authoring_contract", "rendered": False,
        "materialx_version": mx.getVersionString(), "source_sha256": author.digest(Path(__file__)),
        "author_source_sha256": author.digest(Path(author.__file__)), "checks": results,
        "authored_channel_attributes": channels, "channel_audit_documents": len(documents)}
    (out / "semantic_author_contract.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
