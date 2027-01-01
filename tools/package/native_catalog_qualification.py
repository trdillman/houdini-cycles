# SPDX-License-Identifier: Apache-2.0
"""Recompute native reflection semantics without binding its audit executable hash."""
from __future__ import annotations
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import zipfile
from hda_provenance import LOCK as HDA_LOCK, SHADER_MANIFEST, validate_lock
from platform_layout import python_layout
from hda_catalog_binding import validate_shader_definitions, verify_catalog_hdas
from package_provenance import HOUDINI_CONFIG

ROOT = Path(__file__).resolve().parents[2]
CHECKS = {"semantic_identity", "native_reflection", "engine_identity", "build_features", "catalog_semantics",
          "generation_audit", "package_catalog", "ui_annotations", "discovery_catalog", "discovery_annotations",
          "generated_header", "exporter_unchanged", "source_and_package_unchanged", "native_build_provenance",
          "reflection_inputs_unchanged", "hda_generation"}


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
                    ("catalog_sha256", "raw_reflection_sha256", "stored_raw_reflection_sha256", "final_exporter_sha256", "generation_exporter_sha256", "hda_generation_lock_sha256"))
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
    lock_bytes = (directory / "hda_generation.json").read_bytes()
    lock = json.loads(lock_bytes)
    if hashlib.sha256(lock_bytes).hexdigest() != data["hda_generation_lock_sha256"]:
        errors.append("retained HDA generation lock hash differs")
    validate_lock(lock, ROOT, houdini_version=data["build"]["houdini_version"], catalog=catalog)
    validate_shader_definitions(lock, catalog)
    source_hdas = verify_catalog_hdas(ROOT, ROOT / "houdini", data["build"]["houdini_version"])
    if lock != source_hdas:
        errors.append("retained HDA generation lock differs from source-owned generation/assets")
    for retained, source in (("catalog.json", "cycles_node_catalog.json"), ("annotations.json", "cycles_node_ui_annotations.json")):
        expected = lock["inputs"]["src/hdCycles/resources/" + source]
        if hashlib.sha256((directory / retained).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != expected:
            errors.append("retained catalog input differs from HDA generation source: " + retained)
    if json.loads((directory / "shader_hda_manifest.json").read_bytes()) != lock["shader_manifest"]:
        errors.append("retained shader HDA manifest differs from generation lock")
    if release_zip is not None:
        with zipfile.ZipFile(release_zip) as archive:
            hpath = "cycles/runtime_stage/houdini/"
            if archive.read(hpath + HDA_LOCK) != lock_bytes:
                errors.append("HDA generation lock differs from release ZIP")
            validate_lock(lock, ROOT, lambda name: archive.read(hpath + name),
                          data["build"]["houdini_version"], catalog)
            libraries = {name.removeprefix(hpath + "otls/") for name in archive.namelist()
                         if name.startswith(hpath + "otls/") and name.endswith(".hda")}
            if libraries != set(lock["assets"]):
                errors.append("release ZIP HDA inventory differs from generation lock")
            for name, expected_hash in lock["inputs"].items():
                prefix = "houdini/python3.11libs/"
                if name.startswith(prefix):
                    relative = python_layout(data["build"]["python_version"]) + "/" + name.removeprefix(prefix)
                    if hashlib.sha256(archive.read(hpath + relative).replace(b"\r\n", b"\n")).hexdigest() != expected_hash:
                        errors.append("release ZIP HDA authoring input differs: " + name)
            for artifact, package_name in (("catalog.json", "cycles_node_catalog.json"), ("annotations.json", "cycles_node_ui_annotations.json")):
                value = (directory / artifact).read_bytes()
                discovery = [name for name in archive.namelist() if name.endswith("/resources/" + package_name)]
                if archive.read(HOUDINI_CONFIG + "/" + package_name) != value or len(discovery) != 1 or archive.read(discovery[0]) != value:
                    errors.append("native catalog/config/discovery bytes differ from release ZIP: " + package_name)
    return errors
