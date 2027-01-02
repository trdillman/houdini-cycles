# SPDX-License-Identifier: Apache-2.0
"""Replay standard-library provenance against independently pinned declarations."""
from __future__ import annotations
import hashlib
import json
import math
import re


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
    for field in ("unit_scales", "node_units"):
        if hashlib.sha256(canonical(lock[field])).hexdigest() != lock.get(field + "_sha256"):
            raise RuntimeError("Independent standard-library unit lock is invalid")
    for element in elements:
        for node in element["expected_nodes"]:
            if node.get("custom_definition"):
                continue  # Checked separately against the original per-document declaration lock.
            if not library_identity_verified(node.get("expected_definition", {}), ("nodedef",), lock):
                raise RuntimeError("Expected NodeDef is not an independently locked official body: " + node["identifier"])
            for implementation in node.get("expected_implementations", []):
                if not library_identity_verified(implementation, ("nodegraph", "implementation"), lock):
                    raise RuntimeError("Expected implementation is not an independently locked official body: " + implementation.get("name", ""))
        verify_unit_operands(element, lock)


def verify_unit_operands(element: dict, lock: dict) -> None:
    source = element.get("source_contract", {})
    identifiers = {node["logical_path"]: node["identifier"] for node in source.get("nodes", [])}
    for operand in source.get("literals", []):
        conversion = operand.get("unit_conversion")
        if conversion is None:
            continue
        kind = operand["type"]
        if kind not in ("float", "vector2", "vector3", "vector4"):
            if (conversion.get("applies") is not False or conversion.get("reason") != "MaterialX_non_numeric_unit_type" or
                    conversion.get("ratio") != 1.0 or operand.get("source_value") != operand["value"]):
                raise RuntimeError("Original nonnumeric unit decision changed")
            continue
        target = next((entry["unit"] for entry in lock["node_units"] if
            entry["identifier"] == identifiers.get(operand["to"]) and entry["input"] == operand["input"]),
            "meter" if conversion.get("unit_type") == "distance" else "")
        scales = {unit["name"]: float(unit["scale"]) for definition in lock["unit_scales"]
                  if definition["unit_type"] == conversion.get("unit_type") for unit in definition["units"]}
        if (not target or conversion.get("target_unit") != target or conversion.get("source_unit") not in scales or
                conversion.get("applies") is not True or source.get("target_distance_unit") != "meter"):
            raise RuntimeError("Original unit target differs from independently locked NodeDef/scene semantics")
        expected_ratio = scales[conversion["source_unit"]] / scales[target]
        close = lambda first, second: math.isfinite(first) and abs(first - second) <= 2e-6 * max(1, abs(first), abs(second))
        if (not close(conversion.get("ratio", math.inf), expected_ratio) or
                not close(conversion.get("source_scale", math.inf), scales[conversion["source_unit"]]) or
                not close(conversion.get("target_scale", math.inf), scales[target])):
            raise RuntimeError("Original unit ratio differs from independently locked UnitDef scales")
        definitions = conversion.get("definitions", [])
        if not definitions or any(not library_identity_verified(value, ("unitdef", "unittypedef"), lock) for value in definitions):
            raise RuntimeError("Original UnitDef provenance is not independently locked")
        raw = [float(value) for value in re.split(r"[\s,;{}]+", operand["source_value"].strip()) if value]
        canonical_value = [float(value) for value in re.split(r"[\s,;{}]+", operand["value"].strip()) if value]
        if len(raw) != len(canonical_value) or not all(close(value * expected_ratio, actual) for value, actual in zip(raw, canonical_value)):
            raise RuntimeError("Original operand lost its explicit unit conversion")
