#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Native regression for named outputs behind MaterialX graph interfaces."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path

import MaterialX as mx
from pxr import Gf, Sdf, Usd
from materialx_corpus_author import (author_selected_document, digest, enrich_scene_evidence,
    portable_value, prepare_document_scope, resolve_source, verify_source_contract, SOURCE_FILE_SHA256)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    root, out = args.corpus_dir.resolve(), args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("Use a fresh output directory")
    source = root / "resources/Materials/TestSuite/stdlib/nodegraphs/nodegraph_nodegraph.mtlx"
    library = mx.createDocument(); mx.loadLibraries(["libraries"], mx.FileSearchPath(str(root)), library)
    document = mx.createDocument(); mx.readFromXmlFile(document, str(source)); document.setDataLibrary(library)
    scope = prepare_document_scope(document, source, out, root)
    os.environ["PXR_MTLX_PLUGIN_SEARCH_PATHS"] = scope["directory"]
    os.environ["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(root / "libraries")
    receipt = {"status": "fail", "rendered": False, "complete_corpus": False,
        "source": str(source), "source_sha256": digest(source),
        "source_file_sha256": SOURCE_FILE_SHA256, "cases": [], "errors": []}
    try:
        for suffix, expected in (("", "nd_graph_out_image"), ("2", "nd_graph_out_image2")):
            original = mx.createDocument(); mx.readFromXmlFile(original, str(source)); original.setDataLibrary(library)
            target = "nd_graph_graph/multiply" + suffix
            upstream, output, _ = resolve_source(original.getDescendant(target + "/in1"))
            if upstream.getNamePath() != "upstream_graph_instance" or output != expected:
                raise RuntimeError("Explicit source interface lost its named output")
            case = author_selected_document(original, "nd_graph_graph/nd_graph_graph_out" + suffix,
                source, out / ("case" + (suffix or "1")), root, library)
            enrich_scene_evidence(case, library, scope, root)
            paths = case["source_contract"]["authored_paths"]
            stage = Usd.Stage.Open(case["scene"])
            port = stage.GetPrimAtPath(paths[target]).GetAttribute("inputs:in1")
            connection = port.GetConnections()
            correct = Sdf.Path(paths["upstream_graph_instance"] + ".outputs:" + expected)
            if connection != [correct]:
                raise RuntimeError("Actual saved USD selected a different source output")
            negative = out / ("wrong_output" + (suffix or "1") + ".usda")
            stage.Flatten().Export(str(negative))
            edited = Usd.Stage.Open(str(negative))
            attribute = edited.GetPrimAtPath(paths[target]).GetAttribute("inputs:in1")
            attribute.SetConnections([Sdf.Path(paths["upstream_graph_instance"] + ".outputs:out")])
            edited.GetRootLayer().Save(); edited.GetRootLayer().Reload(True)
            observed = edited.GetPrimAtPath(paths[target]).GetAttribute("inputs:in1").GetConnections()
            actual = copy.deepcopy(case)
            actual["expected_edges"] = [edge for edge in actual["expected_edges"]
                if edge["to"] != paths[target] or edge["input"] != "in1"]
            actual["expected_edges"] += [{"from": str(path.GetPrimPath()), "output": path.name.split(":", 1)[1],
                "to": paths[target], "input": "in1"} for path in observed]
            rejected = False
            try:
                verify_source_contract(case["source_contract"], actual,
                    {logical: path.rsplit("/", 1)[-1] for logical, path in paths.items()})
            except RuntimeError:
                rejected = True
            if not rejected:
                raise RuntimeError("Actual USD wrong-output ablation escaped its source guard")
            receipt["cases"].append({"selected_output": expected, "actual_connection": str(correct),
                "native": case, "wrong_output_scene": str(negative),
                "wrong_output_sha256": digest(negative), "wrong_output_rejected": rejected})
        # A Document is also an interface scope. Its original input and active
        # color space must survive lowering to the real surface input.
        top_source = root / "resources/Materials/TestSuite/stdlib/nodegraphs/top_level_input.mtlx"
        original = mx.createDocument(); mx.readFromXmlFile(original, str(top_source)); original.setDataLibrary(library)
        top_scope = prepare_document_scope(original, top_source, out / "document_scope", root)
        os.environ["PXR_MTLX_PLUGIN_SEARCH_PATHS"] = top_scope["directory"]
        case = author_selected_document(original, "surfacematerial", top_source, out / "document_case", root, library)
        enrich_scene_evidence(case, library, top_scope, root)
        contract = case["source_contract"]
        path = contract["authored_paths"]["surface_unlit"]
        negative = out / "wrong_document_input.usda"
        Usd.Stage.Open(case["scene"]).Flatten().Export(str(negative))
        stage = Usd.Stage.Open(str(negative))
        attribute = stage.GetPrimAtPath(path).GetAttribute("inputs:emission_color")
        if portable_value(attribute.Get()) != [0.0, 0.0, 1.0] or attribute.GetColorSpace() != "lin_rec709":
            raise RuntimeError("Document input value or active color space changed")
        attribute.Set(Gf.Vec3f(1, 0, 0)); stage.GetRootLayer().Save(); stage.GetRootLayer().Reload(True)
        actual = copy.deepcopy(case)
        for literal in actual["expected_literals"]:
            if literal["to"] == path and literal["input"] == "emission_color":
                literal["value"] = portable_value(stage.GetPrimAtPath(path).GetAttribute("inputs:emission_color").Get())
        rejected = False
        try:
            verify_source_contract(contract, actual,
                {logical: path.rsplit("/", 1)[-1] for logical, path in contract["authored_paths"].items()})
        except RuntimeError:
            rejected = True
        if not rejected:
            raise RuntimeError("Actual USD document-input edit escaped the source guard")
        receipt["cases"].append({"source": str(top_source), "source_sha256": digest(top_source),
            "native": case, "wrong_value_scene": str(negative), "wrong_value_sha256": digest(negative),
            "wrong_value_rejected": rejected})
        receipt["status"] = "pass"
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        receipt["errors"].append(str(error))
    (out / "interface_author_contract.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"status": receipt["status"], "cases": len(receipt["cases"])}))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
