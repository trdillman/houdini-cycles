# SPDX-License-Identifier: Apache-2.0
"""Protocol-only controls; synthetic runs never qualify native images."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import materialx_shard_qualification as shards


def example():
    native = {"inventory_sha256": "n" * 64, "renderables": [{"id": f"original.mtlx#node_{index}"} for index in range(752)]}
    author = {"status": "pass", "source_commit": "1" * 40, "source_files_sha256": {"source.py": "2" * 64},
              "corpus": {"revision": "3" * 40}, "native_binary_sha256": {"husk": "4" * 64},
              "renderer_sha256": {"hdCycles.dll": "5" * 64}, "kernel_sha256": {"kernel.ptx.zst": "6" * 64},
              "package_manifest_sha256": "7" * 64, "device_requested": "OPTIX", "inventory": native,
              "runs": [], "expected_case_ids": [], "executed_case_ids": []}
    identity = {"source_commit": author["source_commit"], "source_sha256": shards.canonical_digest(author["source_files_sha256"]),
                "corpus_sha256": shards.canonical_digest(author["corpus"]), "sdk_sha256": shards.canonical_digest(author["native_binary_sha256"]),
                "authoring_sha256": "8" * 64, "renderer_sha256": author["renderer_sha256"],
                "kernel_sha256": author["kernel_sha256"], "package_manifest_sha256": author["package_manifest_sha256"]}
    matrix = shards.expected_backends("OPTIX")
    plan = {"schema": 1, "device": "OPTIX", "inventory_sha256": native["inventory_sha256"],
            "renderables": [item["id"] for item in native["renderables"]], "backends": matrix, "identity": identity,
            "child_budget_seconds": 4960, "max_lease_seconds": 7000, "shards": []}
    for index in range(376):
        cases = plan["renderables"][index * 2:index * 2 + 2]
        runs = [f'{case}@{entry["backend"]}/{entry["shading"]}' for case in cases for entry in matrix]
        plan["shards"].append({"index": index, "renderables": cases, "run_ids": runs})
    plan["plan_sha256"] = shards.canonical_digest(plan)
    receipts = []
    for item in plan["shards"]:
        index = item["index"]
        start = 100000 + index * 100
        lease_id, session = f"lease-{index}", f"session-{index}"
        lease = {"id": lease_id, "session": session, "owner_pid": 123, "scope_pid": 123,
                 "state": "active", "cls": "shared", "granted": start - 1, "max_seconds": 5080, "expires": start + 5079}
        execution = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}, "lease_id": lease_id,
                     "session": session, "worker_started": start, "worker_finished": start + 1,
                     "observations": [{"observed_at": start - 1, "lease": deepcopy(lease)},
                                      {"observed_at": start + 1, "lease": deepcopy(lease)}],
                     "release": {"returncode": 0, "observed_at": start + 2, "absent_from_active_queued_suspended": True}}
        runs = [{"id": identifier, "renderable_id": case, "backend": entry["backend"], "shading": entry["shading"], "status": "pass"}
                for case in item["renderables"] for entry in matrix
                for identifier in [f'{case}@{entry["backend"]}/{entry["shading"]}']]
        receipts.append({"index": index, "renderables": item["renderables"], "plan_sha256": plan["plan_sha256"],
                         "identity": identity, "status": "pass", "lease_id": lease_id, "execution": execution, "runs": runs})
    all_runs = [run for item in receipts for run in item["runs"]]
    data = dict(author, runs=all_runs, backends=matrix, shard_plan_sha256=plan["plan_sha256"],
                expected_case_ids=[run["id"] for run in all_runs], executed_case_ids=[run["id"] for run in all_runs])
    return data, plan, author, receipts, native


def check(arguments):
    return shards.protocol_errors(*arguments, "1" * 40)


def test_complete_protocol_replays_exact_752_by_four_native_membership():
    assert not check(example())


@pytest.mark.parametrize("mutation", ["missing_shard", "duplicate_ordinal", "foreign_package", "foreign_author", "altered_run",
                                     "reused_lease", "expired", "gap", "late_start", "cleanup", "release", "overlap", "nan"])
def test_partial_foreign_unleased_and_overlapping_protocols_fail(mutation):
    arguments = example()
    data, plan, author, receipts, native = arguments
    first = receipts[0]
    execution = first["execution"]
    if mutation == "missing_shard":
        receipts.pop()
    elif mutation == "duplicate_ordinal":
        receipts[1]["index"] = 0
    elif mutation == "foreign_package":
        data["package_manifest_sha256"] = "a" * 64
    elif mutation == "foreign_author":
        author["source_files_sha256"] = {"wrong.py": "b" * 64}
    elif mutation == "altered_run":
        data["runs"] = deepcopy(data["runs"])
        data["runs"][0]["shading"] = "wrong"
    elif mutation == "reused_lease":
        receipts[1]["lease_id"] = first["lease_id"]
    elif mutation == "expired":
        execution["observations"][-1]["lease"]["expires"] = execution["worker_started"]
    elif mutation == "gap":
        execution["worker_finished"] += 100
        execution["observations"][-1]["observed_at"] += 100
    elif mutation == "late_start":
        execution["observations"][0]["observed_at"] += 2
    elif mutation == "cleanup":
        execution["cleanup"]["errors"] = ["child survived"]
    elif mutation == "release":
        execution["release"]["absent_from_active_queued_suspended"] = False
    elif mutation == "overlap":
        execution["release"]["observed_at"] = receipts[1]["execution"]["worker_started"] + 1
    else:
        execution["worker_finished"] = float("nan")
    assert check(arguments)


def test_shard_seals_replay_after_relocation_and_reject_rehashed_missing_bytes(tmp_path):
    data, plan, author, receipts, native = example()
    author_bytes = json.dumps(author).encode()
    plan["identity"]["authoring_sha256"] = hashlib.sha256(author_bytes).hexdigest()
    plan["plan_sha256"] = shards.canonical_digest({key: value for key, value in plan.items() if key != "plan_sha256"})
    data["shard_plan_sha256"] = plan["plan_sha256"]
    (tmp_path / "frozen_authoring.json").write_bytes(author_bytes)
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    references = []
    for item in receipts:
        item["plan_sha256"] = plan["plan_sha256"]
        directory = tmp_path / "shards" / str(item["index"])
        directory.mkdir(parents=True)
        artifact = directory / "protocol-only.bin"
        artifact.write_bytes(b"Synthetic protocol evidence; never a native image")
        recorded = f"/original/packet/shards/{item['index']}/protocol-only.bin"
        item["artifact_sha256"] = {recorded: hashlib.sha256(artifact.read_bytes()).hexdigest()}
        for run in item["runs"]:
            render = {"image": recorded, "command": {"log_path": recorded}, "stats": {"command": {"log_path": recorded}}}
            run.update(karma=deepcopy(render), actual=deepcopy(render), difference={"command": {"log_path": recorded}})
        path = directory / "shard.json"
        path.write_text(json.dumps(item))
        references.append({"path": f"/original/packet/shards/{item['index']}/shard.json",
                           "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    data["shard_receipts"] = references
    assert not shards.artifact_errors(data, tmp_path, native, "1" * 40)
    (tmp_path / "shards/0/protocol-only.bin").write_bytes(b"changed")
    assert shards.artifact_errors(data, tmp_path, native, "1" * 40)
