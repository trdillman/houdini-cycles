#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare a staged semantic catalog with reflection from the final native build."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools/package"))
sys.path.insert(0, str(ROOT / "tests/harness"))
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
import generate_hdcycles_node_catalog as generator
from cycles_houdini import node_catalog
from package_provenance import DISCOVERY_RESOURCES, verify_build, verify_staged_package
from runtime_command import run_logged_command
from native_runtime_environment import configure_native_runtime
from hda_provenance import LOCK as HDA_LOCK, SHADER_MANIFEST
from hda_catalog_binding import verify_catalog_hdas


def verify_reflection(raw: dict, stored: dict, identity: dict, features: list[str],
                      final_exporter_sha256: str) -> dict[str, bool]:
    if stored.get("catalog_identity_schema") != generator.IDENTITY_SCHEMA:
        raise ValueError("Regenerate the catalog with the semantic v2 identity before qualification")
    expected = generator.make_catalog(raw, identity, features,
                                      {"exporter_sha256": final_exporter_sha256})
    audit = stored.get("generation_audit", {})
    # The generation and final executable hashes may differ after relinking.
    # Their independently observed audit hashes are not a semantic identity.
    return {
        "semantic_identity": stored.get("catalog_sha256") == node_catalog.catalog_payload_sha256(stored)
            == expected["catalog_sha256"],
        "native_reflection": stored.get("provenance", {}).get("raw_catalog_sha256")
            == generator.digest(generator.canonical(raw)),
        "engine_identity": stored.get("build_identity") == identity,
        "build_features": stored.get("build_features") == features,
        "catalog_semantics": generator.semantic_payload(stored) == generator.semantic_payload(expected),
        "generation_audit": audit.get("exporter_role") == "generation_executable_not_final_binary"
            and isinstance(audit.get("exporter_sha256"), str)
            and len(audit["exporter_sha256"]) == 64
            and all(c in "0123456789abcdef" for c in audit["exporter_sha256"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("package-dir", "native-build-dir", "out-dir"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {"schema": 1, "gate": "native_node_catalog", "status": "fail", "checks": {}}
    try:
        package, _, package_bytes = verify_staged_package(ROOT, args.package_dir)
        build, _ = verify_build(ROOT, args.native_build_dir)
        if build != package["build"]:
            raise ValueError("native reflection build differs from the staged package")
        report.update(build=build, package_manifest_sha256=generator.digest(package_bytes))
        cache = args.native_build_dir / "CMakeCache.txt"
        entries = {line.split("=", 1)[0].split(":", 1)[0]: line.split("=", 1)[1]
                   for line in cache.read_text(encoding="utf-8").splitlines()
                   if "=" in line and not line.startswith(("#", "//"))}
        engine = Path(entries["HOUDINI_CYCLES_ENGINE_SOURCE_DIR"]).resolve()
        exporter_path = args.native_build_dir / "generated/qualification" / build["configuration"] / "export_cycles_node_catalog.path"
        exporter = Path(exporter_path.read_text(encoding="utf-8").strip()).resolve()
        before_exporter = generator.digest(exporter.read_bytes())
        env = os.environ.copy()
        report["runtime_search_paths"] = configure_native_runtime(env, args.native_build_dir, build["configuration"],
                                                                  package_directory=args.package_dir)
        process = run_logged_command([str(exporter)], out / "native_reflection.json", timeout=120, cwd=ROOT, env=env)
        report["exporter_process"] = process.receipt()
        if process.returncode != 0 or process.timed_out or process.cleanup["errors"]:
            raise ValueError("final native reflection exporter failed or timed out")
        raw = json.loads((out / "native_reflection.json").read_text(encoding="utf-8-sig"))
        source_catalog = ROOT / "src/hdCycles/resources/cycles_node_catalog.json"
        staged_catalog = args.package_dir / "cycles/runtime_stage/config/cycles_node_catalog.json"
        stored = json.loads(staged_catalog.read_bytes())
        annotations_path = args.package_dir / "cycles/runtime_stage/config/cycles_node_ui_annotations.json"
        annotations = json.loads(annotations_path.read_bytes())
        catalog = node_catalog.load_catalog(staged_catalog)
        node_catalog.load_ui_annotations(catalog, annotations_path)
        identity, features = generator.reflection_identity(ROOT, engine, cache)
        checks = verify_reflection(raw, stored, identity, features, before_exporter)
        checks["package_catalog"] = source_catalog.read_bytes() == staged_catalog.read_bytes()
        checks["ui_annotations"] = (ROOT / "src/hdCycles/resources/cycles_node_ui_annotations.json").read_bytes() == annotations_path.read_bytes()
        discovery = args.package_dir / DISCOVERY_RESOURCES
        checks["discovery_catalog"] = (discovery / "cycles_node_catalog.json").read_bytes() == staged_catalog.read_bytes()
        checks["discovery_annotations"] = (discovery / "cycles_node_ui_annotations.json").read_bytes() == annotations_path.read_bytes()
        source_hdas = verify_catalog_hdas(ROOT, ROOT / "houdini", build["houdini_version"])
        hpath = args.package_dir / "cycles/runtime_stage/houdini"
        staged_hdas = verify_catalog_hdas(ROOT, hpath, build["houdini_version"])
        checks["hda_generation"] = source_hdas == staged_hdas
        report["hda_generation_lock_sha256"] = generator.digest((hpath / HDA_LOCK).read_bytes())
        (out / "hda_generation.json").write_bytes((hpath / HDA_LOCK).read_bytes())
        (out / "shader_hda_manifest.json").write_bytes((hpath / SHADER_MANIFEST).read_bytes())
        actual_header = (ROOT / "src/hdCycles/cycles_node_catalog_generated.h").read_text(encoding="utf-8")
        checks["generated_header"] = actual_header == generator.header(stored, annotations)
        checks["exporter_unchanged"] = before_exporter == generator.digest(exporter.read_bytes())
        after_package, _, after_bytes = verify_staged_package(ROOT, args.package_dir)
        checks["source_and_package_unchanged"] = package == after_package and package_bytes == after_bytes
        checks["native_build_provenance"] = verify_build(ROOT, args.native_build_dir)[0] == build
        checks["reflection_inputs_unchanged"] = generator.reflection_identity(ROOT, engine, cache) == (identity, features)
        report.update(checks=checks, identity_schema=stored["catalog_identity_schema"],
            catalog_sha256=stored["catalog_sha256"], raw_reflection_sha256=generator.digest(generator.canonical(raw)),
            stored_raw_reflection_sha256=stored["provenance"]["raw_catalog_sha256"],
            final_exporter_sha256=before_exporter,
            generation_exporter_sha256=stored["generation_audit"]["exporter_sha256"],
            generation_exporter_role=stored["generation_audit"]["exporter_role"],
            build_identity=identity, build_features=features,
            registered_nodes=len(catalog.nodes), exposed_nodes=len(catalog.exposed_nodes))
        (out / "catalog.json").write_bytes(staged_catalog.read_bytes())
        (out / "annotations.json").write_bytes(annotations_path.read_bytes())
        (out / "catalog_generated.h").write_text(actual_header, encoding="utf-8")
        report["status"] = "pass" if checks and all(checks.values()) else "fail"
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        report["error"] = str(error)
    (out / "native_catalog.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
