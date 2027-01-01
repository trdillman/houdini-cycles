#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Exercise actual USD geometry-default connectivity and reject a severed edge.

This native authoring regression does not qualify a rendered image or backend.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path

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
    library = mx.createDocument()
    search = mx.FileSearchPath(str(root)); mx.loadLibraries(["libraries"], search, library)
    source = root / "resources/Materials/TestSuite/stdlib/defaultgeomprop/defaultgeomprop.mtlx"
    baseline = out / "baseline"; baseline.mkdir()
    if author.author_document(source, root, baseline, library, search) != 0:
        raise RuntimeError("Actual native geometric-default authoring failed")
    authored = json.loads((baseline / "document_authoring.json").read_text())
    if len(authored["renderables"]) != 1:
        raise RuntimeError("Unexpected original native defaultgeomprop denominator")
    element = authored["renderables"][0]
    contract = element["source_contract"]
    geometry = contract["geometric_defaults"]
    if (contract["geometric_defaults_verified"] is not True or len(geometry) != 1 or
            geometry[0]["identifier"] != "ND_texcoord_vector2" or geometry[0]["index"] != "0"):
        raise RuntimeError("Original UV0 computation was not retained")
    negative = out / "disconnected.usda"
    Sdf.Layer.FindOrOpen(element["scene"]).Export(str(negative))
    stage = Usd.Stage.Open(str(negative))
    consumer = contract["authored_paths"][geometry[0]["to"]]
    attribute = stage.GetPrimAtPath(consumer).GetAttribute("inputs:" + geometry[0]["input"])
    attribute.SetConnections([])
    if attribute.GetConnections():
        raise RuntimeError("Could not sever the actual composed UV0 edge")
    stage.RemovePrim("/World"); stage.RemovePrim("/Render")
    stage.GetRootLayer().Save()
    observed = author.scene_from_material(negative, element["usd_material_path"].rsplit("/", 1)[-1],
                                         out / "negative_scene.usda", root)
    mapping = {key: path.rsplit("/", 1)[-1] for key, path in contract["authored_paths"].items()}
    try:
        author.verify_source_contract(contract, observed, mapping)
    except RuntimeError as error:
        if "Original geometric default computation was lost" not in str(error):
            raise
        receipt = {"status": "pass", "scope": "native_authoring_contract", "rendered": False,
                   "materialx_version": mx.getVersionString(), "original_geometric_defaults": geometry,
                   "baseline_scene_sha256": element["scene_sha256"], "severed_edge_rejected": True,
                   "diagnostic": str(error)}
        (out / "native_author_contract.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt))
        return 0
    raise RuntimeError("Severed original UV0 edge was incorrectly accepted")


if __name__ == "__main__":
    raise SystemExit(main())
