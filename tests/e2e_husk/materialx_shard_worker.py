# SPDX-License-Identifier: Apache-2.0
"""Render the exact native cases assigned by a frozen MaterialX shard plan."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys

from gate2_causal_ablations import make_env
from texture_runtime import identities, sha
from materialx_corpus_runtime import CHECKS, image_diff, render, verify_translation
from materialx_shard_lease import active_lease, broker
from materialx_shard_protocol import digest, seal_run_artifacts, validate_plan, verify_original_inventory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from package_provenance import verify_staged_package


def verify_executable_roles(author: dict, selected: dict[str, Path] | None) -> None:
    recorded_roles = author["native_binary_roles"]
    if set(recorded_roles) != {"hython", "husk", "oiiotool"}:
        raise RuntimeError("Native SDK executable roles are incomplete")
    for role, recorded in recorded_roles.items():
        actual_path = Path(recorded).resolve()
        if (str(actual_path) not in author["native_binary_sha256"] or
                (selected is not None and selected[role].resolve() != actual_path)):
            raise RuntimeError("Selected native SDK executable differs from frozen role: " + role)


def verify_source_commit(author: dict, identity: dict, manifest: dict) -> None:
    if author["source_commit"] != identity["source_commit"] or author["source_commit"] != manifest["build"]["source"]["git_head"]:
        raise RuntimeError("Frozen source commit differs from the staged build")


def verify_inputs(author: dict, plan: dict, package: Path, corpus: Path, author_file: Path,
                  executable_roles: dict[str, Path] | None = None) -> None:
    """Recheck the actual immutable input bytes, not merely receipt strings."""
    identity = plan["identity"]
    manifest, _, raw_manifest = verify_staged_package(ROOT, package)
    verify_source_commit(author, identity, manifest)
    if manifest["build"] != author["package_build"]:
        raise RuntimeError("Staged package build provenance changed")
    actual = {"source_commit": author["source_commit"], "source_sha256": digest(author["source_files_sha256"]),
              "authoring_sha256": sha(author_file), "corpus_sha256": digest(author["corpus"]),
              "renderer_sha256": identities(package), "kernel_sha256": identities(package, True),
              "sdk_sha256": digest(author["native_binary_sha256"]),
              "package_manifest_sha256": hashlib.sha256(raw_manifest).hexdigest()}
    if actual != identity:
        raise RuntimeError("Authoring, renderer, or kernel identity changed")
    verify_executable_roles(author, executable_roles)
    for path, expected in {**author["authored_sha256"], **author["control_artifact_sha256"], **author["native_binary_sha256"],
                           **author["source_files_sha256"]}.items():
        if not Path(path).is_file() or sha(Path(path)) != expected:
            raise RuntimeError("Frozen source, authoring, or SDK file changed: " + path)
    for asset in author["corpus"]["assets"]:
        source = (corpus / asset["path"]).resolve()
        if not source.is_relative_to(corpus.resolve()) or not source.is_file() or sha(source) != asset["sha256"]:
            raise RuntimeError("Frozen official corpus changed: " + asset["path"])


def execute(args) -> None:
    author_file = args.author.resolve()
    author = json.loads(author_file.read_text(encoding="utf-8"))
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    validate_plan(plan)
    lock_path = Path(__file__).resolve().parents[2] / "tests/fixtures/materialx/renderables_1_39_3.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    verify_original_inventory(author["inventory"], lock)
    if ([entry["id"] for entry in author["inventory"]["renderables"]] != plan["renderables"] or
            plan["inventory_sha256"] != lock["inventory_sha256"]):
        raise RuntimeError("Shard plan differs from the independent original inventory")
    item = plan["shards"][args.index]
    if item["index"] != args.index or author.get("status") != "pass":
        raise RuntimeError("Authoring or shard ordinal is invalid")
    if plan["device"] != "CPU":
        session = os.environ["MATERIALX_SHARD_LEASE_SESSION"]
        pid = int(os.environ["MATERIALX_SHARD_LEASE_OWNER_PID"])
        active = active_lease(broker("status", "--json"), session, pid)
        if active["id"] != os.environ["MATERIALX_SHARD_LEASE_ID"]:
            raise RuntimeError("The supervised shard lease does not match")
    roles = {name: getattr(args, name) for name in ("hython", "husk", "oiiotool")}
    verify_inputs(author, plan, args.package_dir, args.corpus_dir, author_file, roles)
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    records = {entry["id"]: entry for entry in author["inventory"]["renderables"]}
    result = {"index": args.index, "plan_sha256": plan["plan_sha256"], "identity": plan["identity"],
              "renderables": item["renderables"], "lease_id": os.environ.get("MATERIALX_SHARD_LEASE_ID"),
              "execution_id": args.execution_id, "status": "fail", "runs": []}
    for identifier in item["renderables"]:
        element = records[identifier]
        case_dir = out / hashlib.sha256(identifier.encode()).hexdigest()[:20]
        case_dir.mkdir()
        scope = element["custom_library"]
        if element.get("authoring_process_scope_verified") is not True or sha(Path(scope["path"])) != scope["sha256"]:
            raise RuntimeError("Custom MaterialX declaration scope changed")
        env = make_env(args.package_dir, out / "preferences/karma", device="CPU")
        env.update(PXR_MTLX_PLUGIN_SEARCH_PATHS=scope["directory"],
                   PXR_MTLX_STDLIB_SEARCH_PATHS=str(args.corpus_dir / "libraries"))
        reference = element.get("karma_reference", element)
        reference_scene = Path(reference["scene"])
        if sha(reference_scene) != reference["scene_sha256"]:
            raise RuntimeError("Karma reference changed")
        karma = render(args, reference_scene, case_dir / "karma.exr", env, "CPU", "SVM", karma=True)
        karma["reference_lowering"] = reference.get("lowering")
        if not karma["pass"] or "Unhandled node type" in Path(karma["command"]["log_path"]).read_text(encoding="utf-8", errors="replace"):
            raise RuntimeError("Native Karma reference failed")
        for entry in plan["backends"]:
            backend, shading = entry["backend"], entry["shading"]
            env = make_env(args.package_dir, out / ("preferences/" + backend + "_" + shading), device=backend)
            env.update(CYCLES_USE_OSL="1" if shading == "OSL" else "0",
                       CYCLES_OPTIX_OSL="1" if backend == "OPTIX" and shading == "OSL" else "0",
                       HDCYCLES_MATERIAL_DIAGNOSTICS="1", PXR_MTLX_PLUGIN_SEARCH_PATHS=scope["directory"],
                       PXR_MTLX_STDLIB_SEARCH_PATHS=str(args.corpus_dir / "libraries"))
            actual = render(args, Path(element["scene"]), case_dir / (backend + "_" + shading + ".exr"),
                            env, backend, shading)
            if "Unhandled node type" in Path(actual["command"]["log_path"]).read_text(encoding="utf-8", errors="replace"):
                raise RuntimeError("Native renderer reported an unhandled node type")
            evidence = verify_translation(element, actual)
            difference = image_diff(args, Path(actual["image"]), Path(karma["image"]),
                                    case_dir / (backend + "_" + shading + ".diff.log")) if actual["pass"] else {}
            scale = max(.05, max(abs(v) for v in karma["stats"]["avg"][:3]))
            relative = difference.get("rms", math.inf) / scale
            checks = [actual["attested"] and actual["command"]["returncode"] == 0 and not actual["command"]["timed_out"] and not actual["command"]["cleanup"]["errors"],
                      actual.get("stats", {}).get("finite", False), actual["translated"] and not actual["failures"],
                      evidence["pass"], difference.get("valid", False) and relative <= args.max_relative_rms]
            run = {"id": identifier + "@" + backend + "/" + shading, "renderable_id": identifier,
                   "backend": backend, "shading": shading, "karma": karma, "actual": actual,
                   "translation_evidence": evidence, "expected_nodes": element["expected_nodes"],
                   "difference": difference, "relative_rms": relative if math.isfinite(relative) else None,
                   "reference_scale": scale, "max_relative_rms": args.max_relative_rms,
                   "checks": [{"name": name, "status": "pass" if passed else "fail"} for name, passed in zip(CHECKS, checks)],
                   "status": "pass" if all(checks) else "fail"}
            result["runs"].append(run)
            if run["status"] != "pass":
                raise RuntimeError("Native corpus case failed: " + run["id"])
    verify_inputs(author, plan, args.package_dir, args.corpus_dir, author_file, roles)
    result["artifact_sha256"] = seal_run_artifacts(result["runs"])
    result["status"] = "pass"
    (out / "worker.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("author", "plan", "package-dir", "corpus-dir", "out-dir", "hython", "husk", "oiiotool"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--index", required=True, type=int)
    parser.add_argument("--execution-id", default="")
    parser.add_argument("--timeout-seconds", type=int, default=300, choices=[300])
    parser.add_argument("--max-relative-rms", type=float, default=.15)
    args = parser.parse_args()
    if not 0 < args.max_relative_rms <= .15 or args.index < 0:
        parser.error("Invalid comparison threshold or shard ordinal")
    execute(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
