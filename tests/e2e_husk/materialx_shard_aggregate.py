# SPDX-License-Identifier: Apache-2.0
"""Assemble a complete original-compatible corpus receipt from all shards."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from materialx_shard_protocol import (validate_plan, validate_shards, verify_artifact_seal,
                                      verify_original_inventory, verify_run_artifacts)
from materialx_shard_worker import verify_inputs
from texture_runtime import sha

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from materialx_corpus_qualification import artifact_errors, contract_errors
from materialx_shard_qualification import artifact_errors as shard_artifact_errors
from materialx_source_evidence import DEPENDENCIES, source_errors


def verify_execution(execution: dict, shard: dict, plan: dict) -> None:
    if (execution.get("returncode") != 0 or execution.get("timed_out") is not False or
            execution.get("cleanup", {}).get("errors") != []):
        raise ValueError("Shard process did not complete cleanly")
    if plan["device"] == "CPU":
        return
    observations = execution.get("observations", [])
    start, finish = execution["worker_started"], execution["worker_finished"]
    times = [item["observed_at"] for item in observations]
    owner = observations[0]["lease"].get("owner_pid") if observations else None
    if (not observations or execution.get("lease_id") != shard["lease_id"] or
            not isinstance(owner, int) or owner <= 0 or
            not 0 <= finish - start <= plan["child_budget_seconds"] or
            times[0] > start or times[-1] < finish or
            any(not 0 <= b - a <= 40 for a, b in zip(times, times[1:])) or
            any(item["lease"].get("id") != shard["lease_id"] or item["lease"].get("state") != "active" or
                item["lease"].get("cls") != "shared" or
                item["lease"].get("owner_pid") != owner or item["lease"].get("scope_pid") != owner or
                item["lease"].get("session") != execution["session"] or
                item["lease"]["granted"] + item["lease"]["max_seconds"] <= item["observed_at"] or
                (item["lease"].get("expires") is not None and item["lease"]["expires"] <= item["observed_at"])
                for item in observations) or
            execution.get("release", {}).get("returncode") != 0 or
            execution.get("release", {}).get("observed_at", 0) < finish or
            execution.get("release", {}).get("absent_from_active_queued_suspended") is not True):
        raise ValueError("GPU shard lacks active shared-lease supervision evidence")


def aggregate(args) -> None:
    author_path = args.author.resolve()
    packet = author_path.parent
    if (args.plan.resolve() != packet / "plan.json" or args.shards_dir.resolve() != packet / "shards" or
            args.output.resolve().parent != packet):
        raise ValueError("Authoring, plan, shards and aggregate must share one retained packet root")
    author = json.loads(author_path.read_text(encoding="utf-8"))
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    validate_plan(plan)
    lock_path = Path(__file__).resolve().parents[2] / "tests/fixtures/materialx/renderables_1_39_3.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    verify_original_inventory(author["inventory"], lock)
    if (author.get("status") != "pass" or plan["inventory_sha256"] != lock["inventory_sha256"] or
            plan["renderables"] != [item["id"] for item in author["inventory"]["renderables"]]):
        raise ValueError("Authoring and plan do not match the locked complete inventory")
    retained = (list(author["authored_sha256"]) + list(author["control_artifact_sha256"]) +
                [item["path"] for item in author["definition_source_artifacts"]] +
                [item["path"] for item in author["source_dependency_artifacts"]])
    if any(not Path(path).resolve().is_relative_to(packet) for path in retained):
        raise ValueError("Authoring evidence must be retained inside the packet root")
    verify_inputs(author, plan, args.package_dir.resolve(), args.corpus_dir.resolve(), author_path)
    paths = sorted(args.shards_dir.resolve().glob("*/shard.json"))
    shards = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    runs = validate_shards(plan, shards)
    for shard in shards:
        if any(not Path(path).resolve().is_relative_to(packet) for path in shard.get("artifact_sha256", {})):
            raise ValueError("Shard evidence must be retained inside the packet root")
        verify_run_artifacts(shard["runs"])
        verify_artifact_seal(shard["runs"], shard.get("artifact_sha256", {}))
        verify_execution(shard["execution"], shard, plan)
    expected = [case for item in plan["shards"] for case in item["run_ids"]]
    result = dict(author)
    result.update(status="pass", backends=plan["backends"], runs=runs, expected_case_ids=expected,
                  executed_case_ids=[run["id"] for run in runs], artifact_stable=True,
                  shard_plan_sha256=plan["plan_sha256"],
                  shard_receipts=[{"path": str(path), "sha256": sha(path)} for path in paths])
    scopes = json.loads((ROOT / "tests/fixtures/materialx/custom_scopes_1_39_3.json").read_text(encoding="utf-8"))
    library = json.loads((ROOT / "tests/fixtures/materialx/library_declarations_1_39_3.json").read_text(encoding="utf-8"))
    errors = (contract_errors(result, scopes, library) + artifact_errors(result, packet, library) +
              shard_artifact_errors(result, packet, lock, plan["identity"]["source_commit"]) +
              source_errors(result, packet, {relative: (ROOT / relative).read_bytes() for relative in DEPENDENCIES}))
    if errors:
        raise ValueError("Independent full-corpus replay failed: " + "; ".join(errors[:10]))
    verify_inputs(author, plan, args.package_dir.resolve(), args.corpus_dir.resolve(), author_path)
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("author", "plan", "package-dir", "corpus-dir", "shards-dir", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    aggregate(parser.parse_args())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
