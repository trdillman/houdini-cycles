# SPDX-License-Identifier: Apache-2.0
"""Recompute native reflection semantics without binding its audit executable hash."""
from __future__ import annotations
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[2]
CHECKS = {"semantic_identity", "native_reflection", "engine_identity", "build_features", "catalog_semantics",
          "generation_audit", "package_catalog", "ui_annotations", "discovery_catalog", "discovery_annotations",
          "generated_header", "exporter_unchanged", "source_and_package_unchanged", "native_build_provenance",
          "reflection_inputs_unchanged"}


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def generator():
    path = ROOT / "tools/generate_hdcycles_node_catalog.py"
    spec = importlib.util.spec_from_file_location("qualification_native_catalog_generator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def receipt_valid(data: dict) -> bool:
    process = data.get("exporter_process", {})
    return (data.get("schema") == 1 and data.get("gate") == "native_node_catalog" and data.get("status") == "pass"
            and data.get("identity_schema") == "cycles_houdini.node_catalog_identity.v2" and set(data.get("checks", {})) == CHECKS
            and all(value is True for value in data["checks"].values())
            and all(isinstance(data.get(field), str) and re.fullmatch(r"[0-9a-fA-F]{64}", data[field]) for field in
                    ("catalog_sha256", "raw_reflection_sha256", "stored_raw_reflection_sha256", "final_exporter_sha256", "generation_exporter_sha256"))
            and data["raw_reflection_sha256"] == data["stored_raw_reflection_sha256"]
            and data.get("generation_exporter_role") == "generation_executable_not_final_binary"
            and type(data.get("registered_nodes")) is int and type(data.get("exposed_nodes")) is int
            and 0 < data["exposed_nodes"] <= data["registered_nodes"] and bool(data.get("build_identity"))
            and isinstance(data.get("build_features"), list) and bool(data.get("runtime_search_paths"))
            and bool(data.get("build")) and bool(re.fullmatch(r"[0-9a-fA-F]{64}", data.get("package_manifest_sha256", "")))
            and process.get("returncode") == 0 and process.get("timed_out") is False and process.get("cleanup", {}).get("errors") == [])


def artifact_errors(data: dict, directory: Path, release_zip: Path | None = None) -> list[str]:
    raw = json.loads((directory / "native_reflection.json").read_text(encoding="utf-8-sig"))
    catalog = json.loads((directory / "catalog.json").read_bytes())
    annotations = json.loads((directory / "annotations.json").read_bytes())
    semantic = lambda value: {key: item for key, item in value.items() if key not in {"catalog_sha256", "generation_audit"}}
    sha = lambda value: hashlib.sha256(canonical(value)).hexdigest()
    errors = []
    if (sha(raw) != data["raw_reflection_sha256"] or sha(raw) != catalog["provenance"]["raw_catalog_sha256"] or
            sha(semantic(catalog)) != data["catalog_sha256"] or catalog["catalog_sha256"] != data["catalog_sha256"]):
        errors.append("retained native reflection or semantic catalog hash differs")
    audit = catalog.get("generation_audit", {})
    if (audit.get("exporter_sha256") != data["generation_exporter_sha256"] or audit.get("exporter_role") != data["generation_exporter_role"]):
        errors.append("catalog generation executable audit differs")
    tool = generator()  # Reviewed source module; never execute code from the packet.
    expected = tool.make_catalog(raw, data["build_identity"], data["build_features"], {"exporter_sha256": data["final_exporter_sha256"]})
    if semantic(expected) != semantic(catalog) or expected["catalog_sha256"] != data["catalog_sha256"]:
        errors.append("native final reflection semantics differ from staged catalog")
    if len(catalog["nodes"]) != data["registered_nodes"] or sum(node["authorability"] == "exposed" for node in catalog["nodes"]) != data["exposed_nodes"]:
        errors.append("native catalog denominator differs")
    if tool.header(catalog, annotations) != (directory / "catalog_generated.h").read_text(encoding="utf-8"):
        errors.append("native generated catalog header differs")
    if release_zip is not None:
        with zipfile.ZipFile(release_zip) as archive:
            for artifact, package_name in (("catalog.json", "cycles_node_catalog.json"), ("annotations.json", "cycles_node_ui_annotations.json")):
                value = (directory / artifact).read_bytes()
                discovery = [name for name in archive.namelist() if name.endswith("/resources/" + package_name)]
                if archive.read("cycles/runtime_stage/config/" + package_name) != value or len(discovery) != 1 or archive.read(discovery[0]) != value:
                    errors.append("native catalog/config/discovery bytes differ from release ZIP: " + package_name)
    return errors
