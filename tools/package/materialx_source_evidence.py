# SPDX-License-Identifier: Apache-2.0
"""Preserve actual helper bytes and replay original typed MaterialX operands."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPENDENCIES = tuple("tests/e2e_husk/" + name for name in (
    "materialx_corpus_author.py", "materialx_corpus_contract.py", "materialx_asset_contract.py",
    "materialx_numeric_contract.py", "materialx_adapter_causality.py")) + ("tests/harness/runtime_command.py",)


def retain_sources(source_root, output, hashes):
    if set(hashes) != set(DEPENDENCIES):
        raise ValueError("exactly six native MaterialX authoring dependencies must be frozen")
    records = []
    for relative in DEPENDENCIES:
        content = (Path(source_root) / relative).read_bytes()
        observed = hashlib.sha256(content).hexdigest()
        if hashes[relative] != observed:
            raise ValueError("native MaterialX source changed before retention: " + relative)
        target = Path(output) / "source_dependencies" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        records.append({"source_path": relative, "path": str(target.resolve()), "sha256": observed})
    return records


def source_errors(data, directory, expected_blobs):
    try:
        hashes = data["source_file_sha256"]
        records = data["source_dependency_artifacts"]
        if (set(hashes) != set(DEPENDENCIES) or set(expected_blobs) != set(DEPENDENCIES) or
                len(records) != 6 or {item["source_path"] for item in records} != set(DEPENDENCIES) or
                data["author_source_sha256"] != hashes[DEPENDENCIES[0]] or
                data["contract_source_sha256"] != hashes[DEPENDENCIES[1]]):
            raise ValueError("native MaterialX source/helper denominator or parent identity differs")
        for record in records:
            relative = record["source_path"]
            raw = (Path(directory) / "source_dependencies" / relative).read_bytes()
            if (hashlib.sha256(raw).hexdigest() != hashes[relative] or record["sha256"] != hashes[relative] or
                    raw.replace(b"\r\n", b"\n") != expected_blobs[relative].replace(b"\r\n", b"\n")):
                raise ValueError("retained actual native helper bytes differ from qualifying Git source: " + relative)
        parent = json.loads((Path(directory) / "authoring/authoring.json").read_bytes())
        def same_source(record):
            return (record.get("source_stable") is True and record.get("source_file_sha256") == hashes and
                    record.get("author_source_sha256") == hashes[DEPENDENCIES[0]] and
                    record.get("contract_source_sha256") == hashes[DEPENDENCIES[1]])
        processes = data["authoring_processes"]
        if (not same_source(parent) or not processes or parent["authoring_processes"] != processes or
                [item["document"] for item in processes] != [item["id"] for item in data["inventory"]["documents"]]):
            raise ValueError("parent/fresh-document authoring helper snapshots differ")
        root = Path(directory).resolve()
        for process in processes:
            recorded = process["receipt"].replace("\\", "/")
            if "/authoring/" not in recorded:
                raise ValueError("fresh-document source snapshot has no retained packet path")
            path = root / "authoring" / recorded.split("/authoring/", 1)[1]
            if not path.resolve().is_relative_to(root / "authoring"):
                raise ValueError("fresh-document source snapshot escaped packet")
            raw = path.read_bytes()
            child = json.loads(raw)
            if (hashlib.sha256(raw).hexdigest() != process["receipt_sha256"] or not same_source(child) or
                    child.get("status") != "pass" or child.get("isolated_process") is not True or
                    child.get("document") != process["document"]):
                raise ValueError("fresh-document native helper source evidence differs")
        return []
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as error:
        return ["MaterialX native helper source evidence is missing or foreign: " + str(error)]


def literal_checker():
    """Load only the reviewed pure function and its reviewed numeric policy."""
    path = ROOT / "tests/e2e_husk/materialx_numeric_contract.py"
    spec = importlib.util.spec_from_file_location("reviewed_materialx_numeric_contract", path)
    numeric = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(numeric)
    author = ROOT / "tests/e2e_husk/materialx_corpus_author.py"
    tree = ast.parse(author.read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "verify_literal")
    namespace = {"json": json, "verify_numeric_interpretation": numeric.verify_numeric_interpretation}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(author), "exec"), namespace)
    return namespace["verify_literal"]


def literal_errors(element, verify):
    try:
        source = element["source_contract"]
        paths = source["authored_paths"]
        for operand in source.get("literals", []):
            if operand["to"] not in paths:
                raise ValueError("original typed operand has no retained native node")
            matches = [item for item in element["expected_literals"] if
                       item["to"] == paths[operand["to"]] and item["input"] == operand["input"]]
            if len(matches) != 1:
                raise ValueError("original typed operand disappeared or was aliased")
            verify(operand, matches[0])
            if operand.get("color_space") and matches[0].get("color_space") != operand["color_space"]:
                raise ValueError("original literal color space changed")
        return []
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        return ["original MaterialX typed USD operand replay failed: " + str(error)]
