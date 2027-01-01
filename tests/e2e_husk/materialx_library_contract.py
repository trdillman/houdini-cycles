# SPDX-License-Identifier: Apache-2.0
"""Replay standard-library provenance against independently pinned declarations."""
from __future__ import annotations
import hashlib
import json


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def library_identity_verified(identity: dict, category: tuple, lock: dict) -> bool:
    """A receipt's expected hash is insufficient without the source-owned body."""
    path = identity.get("source_uri", "").replace("\\", "/")
    documents = {asset["path"]: asset for asset in lock["assets"]}
    matches = [declaration for declaration in lock["declarations"]
               if declaration["category"] in category and declaration["name"] == identity.get("name") and
               declaration["semantic_sha256"] == identity.get("semantic_sha256") and
               path.endswith("/" + declaration["source_asset"]) and
               documents[declaration["source_asset"]]["sha256"] == identity.get("document_sha256")]
    return len(matches) == 1


def verify_library_declarations(elements: list, corpus: dict, lock: dict) -> None:
    if (lock.get("revision") != corpus.get("revision") or lock.get("materialx_version") != corpus.get("materialx_version") or
            lock.get("corpus_tree_sha256") != corpus.get("tree_sha256") or lock.get("identity_schema") != "element_v1" or
            hashlib.sha256(canonical(lock["assets"])).hexdigest() != lock.get("assets_sha256") or
            hashlib.sha256(canonical(lock["declarations"])).hexdigest() != lock.get("declarations_sha256")):
        raise RuntimeError("Independent official library declaration lock is invalid")
    actual = {asset["path"]: asset for asset in corpus["assets"]}
    for asset in lock["assets"]:
        if actual.get(asset["path"]) != asset:
            raise RuntimeError("Actual standard-library bytes differ from pinned declaration source: " + asset["path"])
    for element in elements:
        for node in element["expected_nodes"]:
            if node.get("custom_definition"):
                continue  # Checked separately against the original per-document declaration lock.
            if not library_identity_verified(node.get("expected_definition", {}), ("nodedef",), lock):
                raise RuntimeError("Expected NodeDef is not an independently locked official body: " + node["identifier"])
            for implementation in node.get("expected_implementations", []):
                if not library_identity_verified(implementation, ("nodegraph", "implementation"), lock):
                    raise RuntimeError("Expected implementation is not an independently locked official body: " + implementation.get("name", ""))
