# SPDX-License-Identifier: Apache-2.0
"""Author and freeze the entire official MaterialX corpus before any shards."""
from __future__ import annotations

import argparse
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys

from gate2_causal_ablations import make_env
from materialx_corpus_contract import author_timeout_seconds
from materialx_corpus_runtime import (ROOT, command, controls, retain_library_sources,
                                     verified_corpus, verify_document_scopes)
from materialx_library_contract import verify_library_declarations
from materialx_shard_protocol import digest, make_plan, verify_original_inventory
from texture_runtime import identities, sha

sys.path.insert(0, str(ROOT / "tools/package"))
from package_provenance import verify_staged_package
from materialx_source_evidence import retain_sources


def prepare(args) -> None:
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    source_files = sorted(list((ROOT / "tests/e2e_husk").glob("*.py")) +
                          list((ROOT / "tests/harness").glob("*.py")) +
                          list((ROOT / "tests/fixtures/materialx").glob("*.json")))
    source_hashes = {str(path.resolve()): sha(path) for path in source_files}
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, text=True).strip():
        raise RuntimeError("Source checkout must be clean before freezing the authoring phase")
    author_source = ROOT / "tests/e2e_husk/materialx_corpus_author.py"
    contract_source = ROOT / "tests/e2e_husk/materialx_corpus_contract.py"
    receipt = {"schema": 1, "gate": "materialx_official_corpus", "status": "fail", "device_requested": args.device,
               "runs": [], "expected_case_ids": [], "executed_case_ids": [], "controls": [], "errors": [],
               "source_commit": commit, "source_files_sha256": source_hashes,
               "renderer_sha256": identities(args.package_dir), "kernel_sha256": identities(args.package_dir, True),
               "native_binary_sha256": {str(p): sha(p) for p in (args.hython, args.husk, args.oiiotool)},
               "native_binary_roles": {name: str(getattr(args, name)) for name in ("hython", "husk", "oiiotool")},
               "gate_sha256": sha(ROOT / "tests/e2e_husk/materialx_corpus_runtime.py"),
               "author_source_sha256": sha(author_source), "contract_source_sha256": sha(contract_source)}
    dependencies = tuple("tests/e2e_husk/" + name for name in (
        "materialx_corpus_author.py", "materialx_corpus_contract.py", "materialx_asset_contract.py",
        "materialx_numeric_contract.py", "materialx_adapter_causality.py")) + ("tests/harness/runtime_command.py",)
    receipt["source_file_sha256"] = {name: sha(ROOT / name) for name in dependencies}
    receipt["source_dependency_artifacts"] = retain_sources(ROOT, out, receipt["source_file_sha256"])
    package_manifest, _, package_bytes = verify_staged_package(ROOT, args.package_dir)
    if package_manifest["build"]["source"]["git_head"] != commit:
        raise RuntimeError("Frozen author source differs from staged build")
    receipt["package_manifest_sha256"] = hashlib.sha256(package_bytes).hexdigest()
    receipt["package_build"] = package_manifest["build"]
    if not receipt["renderer_sha256"] or not receipt["kernel_sha256"]:
        raise RuntimeError("Packaged renderer or kernel identity missing")
    receipt["corpus"] = verified_corpus(args)
    lock = json.loads((ROOT / "tests/fixtures/materialx/renderables_1_39_3.json").read_text(encoding="utf-8"))
    author_dir = out / "authoring"
    env = os.environ.copy()
    env["PATH"] = str(args.hython.parent) + os.pathsep + env.get("PATH", "")
    env.pop("PXR_MTLX_PLUGIN_SEARCH_PATHS", None)
    env["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(args.corpus_dir / "libraries")
    process = command([args.hython, author_source, "--corpus-dir", args.corpus_dir, "--out-dir", author_dir],
                      out / "authoring.log", author_timeout_seconds(len(lock["documents"])), env)
    receipt["authoring_command"] = process
    authored = json.loads((author_dir / "authoring.json").read_text(encoding="utf-8"))
    receipt.update(sdk=authored["sdk"], inventory=authored["inventory"], authoring_processes=authored["authoring_processes"])
    receipt["native_binary_sha256"].update(authored["sdk"]["native_binary_sha256"])
    receipt["authored_sha256"] = {str(path): sha(path) for path in sorted(author_dir.rglob("*"))
                                  if path.is_file() and (path.suffix in (".usda", ".mtlx") or
                                      path.name in ("authoring.json", "document_authoring.json"))}
    verify_original_inventory(receipt["inventory"], lock)
    if (authored["identities"] != {key: lock[key] for key in ("documents", "renderables")} or
            authored["sdk"]["materialx_version"] != receipt["corpus"]["materialx_version"] or
            process["returncode"] != 0 or process["timed_out"] or process["cleanup"]["errors"] or
            authored.get("source_stable") is not True or authored.get("author_source_sha256") != receipt["author_source_sha256"] or
            authored.get("source_file_sha256") != receipt["source_file_sha256"] or
            authored.get("contract_source_sha256") != receipt["contract_source_sha256"] or
            any(item["status"] != "pass" for item in receipt["inventory"]["documents"] + receipt["inventory"]["renderables"])):
        raise RuntimeError("Full native corpus authoring failed")
    scope_path = ROOT / "tests/fixtures/materialx/custom_scopes_1_39_3.json"
    scope = json.loads(scope_path.read_text(encoding="utf-8"))
    verify_document_scopes(authored, scope)
    receipt.update(scope_lock_sha256=sha(scope_path), scopes_sha256=scope["scopes_sha256"])
    library_path = ROOT / "tests/fixtures/materialx/library_declarations_1_39_3.json"
    library = json.loads(library_path.read_text(encoding="utf-8"))
    verify_library_declarations(receipt["inventory"]["renderables"], receipt["corpus"], library)
    receipt.update(definition_source_artifacts=retain_library_sources(args.corpus_dir, out, library),
                   library_lock_sha256=sha(library_path), library_declarations_sha256=library["declarations_sha256"],
                   library_declarations_verified=True)
    env = make_env(args.package_dir, out / "preferences/control", device="CPU")
    env.update(CYCLES_USE_OSL="0", HDCYCLES_MATERIAL_DIAGNOSTICS="1", PXR_MTLX_STDLIB_SEARCH_PATHS=str(args.corpus_dir / "libraries"))
    env.pop("PXR_MTLX_PLUGIN_SEARCH_PATHS", None)
    receipt["controls"] = controls(args, out, env)
    if ([control.get("name") for control in receipt["controls"]] != ["parameter_causality", "invalid_nodedef_rejected"] or
            any(control["status"] != "pass" for control in receipt["controls"])):
        raise RuntimeError("Native corpus CPU controls failed")
    receipt["control_artifact_sha256"] = {str(path): sha(path) for path in out.glob("control_*") if path.is_file()}
    if any(sha(Path(path)) != value for path, value in source_hashes.items()):
        raise RuntimeError("Source changed during native authoring")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() != commit:
        raise RuntimeError("Source commit changed during native authoring")
    receipt["status"] = "pass"
    author_file = out / "frozen_authoring.json"
    author_file.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    identity = {"source_commit": commit, "source_sha256": digest(source_hashes), "authoring_sha256": sha(author_file),
                "corpus_sha256": digest(receipt["corpus"]), "renderer_sha256": receipt["renderer_sha256"],
                "kernel_sha256": receipt["kernel_sha256"], "sdk_sha256": digest(receipt["native_binary_sha256"]),
                "package_manifest_sha256": receipt["package_manifest_sha256"]}
    plan = make_plan(receipt["inventory"], args.device, identity)
    (out / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("package-dir", "corpus-dir", "out-dir", "hython", "husk", "oiiotool"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--device", choices=("CPU", "CUDA", "OPTIX", "HIP", "METAL"), required=True)
    parser.add_argument("--timeout-seconds", type=int, choices=[300], default=300)
    parser.add_argument("--max-relative-rms", type=float, default=.15)
    args = parser.parse_args()
    for field in ("package_dir", "corpus_dir", "hython", "husk", "oiiotool"):
        setattr(args, field, getattr(args, field).resolve(strict=True))
    prepare(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
