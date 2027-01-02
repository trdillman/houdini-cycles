#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Record reviewed native declarations for every pinned official corpus document."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/e2e_husk"))
import MaterialX as mx
from materialx_corpus_author import canonical, prepare_document_scope


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True)
    parser.add_argument("--scratch-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.corpus_dir.resolve()
    if mx.getVersionString() != "1.39.3":
        raise RuntimeError("The reviewed scope lock requires native MaterialX 1.39.3")
    library = mx.createDocument()
    search = mx.FileSearchPath(str(root)); mx.loadLibraries(["libraries"], search, library)
    documents = []
    for source in sorted((root / "resources/Materials/TestSuite").rglob("*.mtlx")):
        identifier = source.relative_to(root).as_posix()
        document = mx.createDocument(); mx.readFromXmlFile(document, str(source), search)
        document.setDataLibrary(library)
        scope = prepare_document_scope(document, source,
            args.scratch_dir / hashlib.sha256(identifier.encode()).hexdigest()[:20], root)
        keys = ("category", "name", "node_def", "target", "source_asset", "semantic_sha256")
        documents.append({"id": identifier, "declarations": [
            {key: declaration[key] for key in keys} for declaration in scope["declarations"]]})
    lock = {"schema": 1, "materialx_version": mx.getVersionString(),
            "revision": "3b79bd735036dc96942836a9d076b6af3bd8fbdf", "identity_schema": "element_v1",
            "documents": documents, "scopes_sha256": hashlib.sha256(canonical(documents)).hexdigest()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"documents": len(documents), "scopes_sha256": lock["scopes_sha256"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
