#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Lock declaration bodies from verified official MaterialX library Git blobs."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import MaterialX as mx


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def element_sha256(element) -> str:
    fields = []
    def field(value):
        payload = str(value).encode("utf-8")
        fields.append(str(len(payload)).encode("ascii") + b":" + payload)
    def visit(value):
        attributes = sorted(value.getAttributeNames())
        children = value.getChildren()
        field(value.getCategory()); field(value.getName()); field(len(attributes))
        for name in attributes:
            field(name); field(value.getAttribute(name))
        field(len(children))
        for child in children:
            visit(child)
    visit(element)
    return hashlib.sha256(b"".join(fields)).hexdigest()


def build_lock(root: Path, manifest: dict) -> dict:
    assets, declarations, unit_scales, node_units = [], [], [], []
    for descriptor in manifest["assets"]:
        if not descriptor["path"].startswith("libraries/") or not descriptor["path"].endswith(".mtlx"):
            continue
        payload = (root / descriptor["path"]).read_bytes()
        blob = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
        if blob != descriptor["git_blob_sha1"] or len(payload) != descriptor["bytes"]:
            raise RuntimeError("Official library bytes differ from pinned Git descriptor: " + descriptor["path"])
        assets.append(dict(descriptor, sha256=hashlib.sha256(payload).hexdigest()))
    library = mx.createDocument()
    mx.loadLibraries(["libraries"], mx.FileSearchPath(str(root)), library)
    asset_paths = {asset["path"] for asset in assets}
    for element in library.getChildren():
        if element.getCategory() not in ("nodedef", "nodegraph", "implementation", "unitdef", "unittypedef", "typedef", "geompropdef"):
            continue
        source = Path(element.getActiveSourceUri())
        if not source.is_absolute():
            source = root / source
        relative = source.resolve().relative_to(root).as_posix()
        if relative not in asset_paths:
            raise RuntimeError("Actual native declaration came from an unpinned document: " + str(source))
        declarations.append({"category": element.getCategory(), "name": element.getName(),
            "node_def": element.getAttribute("nodedef"), "target": element.getAttribute("target"),
            "source_asset": relative, "semantic_sha256": element_sha256(element)})
        if element.getCategory() == "unitdef":
            unit_scales.append({"name": element.getName(), "unit_type": element.getAttribute("unittype"),
                "source_asset": relative, "semantic_sha256": element_sha256(element),
                "units": [{"name": child.getName(), "scale": child.getAttribute("scale")} for child in element.getChildren()]})
        elif element.getCategory() == "nodedef":
            node_units.extend({"identifier": element.getName(), "input": port.getName(), "unit": port.getUnit(),
                "unit_type": port.getUnitType(), "source_asset": relative}
                for port in element.getActiveInputs() if port.getUnit())
    return {"schema": 1, "revision": manifest["revision"], "materialx_version": manifest["materialx_version"],
            "identity_schema": "element_v1", "corpus_tree_sha256": manifest["tree_sha256"],
            "assets": assets, "declarations": declarations,
            "unit_scales": unit_scales, "node_units": node_units,
            "unit_scales_sha256": hashlib.sha256(canonical(unit_scales)).hexdigest(),
            "node_units_sha256": hashlib.sha256(canonical(node_units)).hexdigest(),
            "assets_sha256": hashlib.sha256(canonical(assets)).hexdigest(),
            "declarations_sha256": hashlib.sha256(canonical(declarations)).hexdigest()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if mx.getVersionString() != "1.39.3":
        raise RuntimeError("Reviewed library declaration lock requires native MaterialX 1.39.3")
    manifest = json.loads((Path(__file__).resolve().parents[2] /
        "tests/fixtures/materialx/official_1_39_3_manifest.json").read_text())
    lock = build_lock(args.corpus_dir.resolve(), manifest)
    args.output.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"assets": len(lock["assets"]), "declarations": len(lock["declarations"]),
                      "declarations_sha256": lock["declarations_sha256"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
