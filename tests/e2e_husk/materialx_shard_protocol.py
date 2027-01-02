#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Deterministic, fail-closed membership and evidence for corpus render shards.

This module does not dispatch renderers or acquire GPU leases. A dispatcher must
hold and supervise a fresh GPU lease for the entire shard before using it.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

CASES_PER_SHARD = 2
EXPECTED_RENDERABLES = 752
MAX_LEASE_SECONDS = 7000
RENDER_TIMEOUT_SECONDS = 300
IMAGE_TIMEOUT_SECONDS = 60
CLEANUP_SECONDS = 10
FIXED_ALLOWANCE_SECONDS = 600


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def backends(device: str) -> list[dict]:
    result = [{"backend": "CPU", "shading": "SVM"}, {"backend": "CPU", "shading": "OSL"}]
    if device not in ("CPU", "CUDA", "OPTIX", "HIP", "METAL"):
        raise ValueError("Unsupported device")
    if device != "CPU":
        result.append({"backend": device, "shading": "SVM"})
    if device == "OPTIX":
        result.append({"backend": "OPTIX", "shading": "OSL"})
    return result


def child_budget_seconds(device: str) -> int:
    """Worst-case sequential render, statistics, comparison and cleanup time."""
    count = len(backends(device))
    per_case = ((count + 1) * (RENDER_TIMEOUT_SECONDS + IMAGE_TIMEOUT_SECONDS + 2 * CLEANUP_SECONDS)
                + count * (IMAGE_TIMEOUT_SECONDS + CLEANUP_SECONDS))
    result = FIXED_ALLOWANCE_SECONDS + CASES_PER_SHARD * per_case
    if result >= MAX_LEASE_SECONDS:
        raise ValueError("Shard child deadlines exceed the lease budget")
    return result


def verify_original_inventory(inventory: dict, lock: dict) -> None:
    """Match the actual authoring inventory against the independent source lock."""
    actual = [item["id"] for item in inventory["renderables"]]
    expected = [item["id"] if isinstance(item, dict) else item for item in lock["renderables"]]
    if (len(expected) != EXPECTED_RENDERABLES or len(set(expected)) != EXPECTED_RENDERABLES or
            actual != expected or inventory["inventory_sha256"] != lock["inventory_sha256"]):
        raise ValueError("Authoring inventory differs from the original locked renderables")


def make_plan(inventory: dict, device: str, identity: dict) -> dict:
    renderables = inventory["renderables"]
    ids = [item["id"] if isinstance(item, dict) else item for item in renderables]
    if len(ids) != EXPECTED_RENDERABLES or len(set(ids)) != EXPECTED_RENDERABLES:
        raise ValueError("The original 752 distinct renderable identities are required")
    required = ("source_commit", "source_sha256", "authoring_sha256", "corpus_sha256",
                "renderer_sha256", "kernel_sha256", "sdk_sha256", "package_manifest_sha256")
    if any(not identity.get(key) for key in required):
        raise ValueError("Incomplete immutable source, authoring, corpus, package, kernel or SDK identity")
    matrix = backends(device)
    budget = child_budget_seconds(device)
    shards = []
    for offset in range(0, len(ids), CASES_PER_SHARD):
        case_ids = ids[offset:offset + CASES_PER_SHARD]
        runs = [f'{item}@{backend["backend"]}/{backend["shading"]}'
                for item in case_ids for backend in matrix]
        shards.append({"index": len(shards), "renderables": case_ids, "run_ids": runs})
    plan = {"schema": 1, "device": device, "inventory_sha256": inventory["inventory_sha256"],
            "renderables": ids, "backends": matrix, "identity": identity, "shards": shards,
            "child_budget_seconds": budget, "max_lease_seconds": MAX_LEASE_SECONDS}
    plan["plan_sha256"] = digest(plan)
    return plan


def validate_plan(plan: dict) -> None:
    body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    if plan.get("plan_sha256") != digest(body):
        raise ValueError("Shard plan was altered")
    canonical = make_plan({"renderables": plan["renderables"], "inventory_sha256": plan["inventory_sha256"]},
                          plan["device"], plan["identity"])
    if canonical != plan:
        raise ValueError("Shard plan is not the canonical complete inventory and backend matrix")


def verify_render_artifacts(render: dict) -> None:
    """Require retained native image and log bytes, with clean bounded execution."""
    command = render["command"]
    if (render.get("pass") is not True or command.get("returncode") != 0 or
            command.get("timed_out") is not False or command.get("cleanup", {}).get("errors") != []):
        raise ValueError("Native render did not complete cleanly")
    for path, expected in ((render.get("image"), render.get("image_sha256")),
                           (command.get("log_path"), render.get("log_sha256"))):
        if not path or not expected or not Path(path).is_file() or file_sha(Path(path)) != expected:
            raise ValueError("Native render image or trace is missing or changed")


def verify_run_artifacts(runs: list[dict]) -> None:
    for run in runs:
        verify_render_artifacts(run["karma"])
        verify_render_artifacts(run["actual"])
        difference = run["difference"]
        diff_command = difference["command"]
        if (difference.get("valid") is not True or diff_command.get("returncode") not in (0, 1, 2) or
                diff_command.get("timed_out") is not False or
                diff_command.get("cleanup", {}).get("errors") != [] or
                not Path(diff_command["log_path"]).is_file()):
            raise ValueError("Native comparison evidence is missing or failed")


def seal_run_artifacts(runs: list[dict]) -> dict[str, str]:
    """Bind every render, statistics and comparison file to its actual bytes."""
    paths = set()
    for run in runs:
        for render in (run["karma"], run["actual"]):
            paths.add(render["image"])
            paths.add(render["command"]["log_path"])
            paths.add(render["stats"]["command"]["log_path"])
        paths.add(run["difference"]["command"]["log_path"])
    return {str(Path(path).resolve()): file_sha(Path(path)) for path in sorted(paths)}


def verify_artifact_seal(runs: list[dict], seal: dict[str, str]) -> None:
    if not seal or seal_run_artifacts(runs) != seal:
        raise ValueError("Retained native artifact set changed")


def validate_shard_runs(plan: dict, expected: dict, runs: list[dict]) -> None:
    triples = [(identifier, backend["backend"], backend["shading"])
               for identifier in expected["renderables"] for backend in plan["backends"]]
    observed = [(run.get("renderable_id"), run.get("backend"), run.get("shading")) for run in runs]
    if (observed != triples or [run.get("id") for run in runs] != expected["run_ids"] or
            any(run.get("status") != "pass" for run in runs)):
        raise ValueError("Shard run identities, renderable/backend triples or status differ from its exact matrix")


def validate_shards(plan: dict, shards: list[dict]) -> list[dict]:
    """Validate exact membership. Strict independent consumer must replay artifacts.

    Every shard must bind a distinct broker lease, including CPU-only shards if
    the dispatcher uses a lease for them. A CPU shard uses a unique execution ID.
    """
    validate_plan(plan)
    if len(shards) != len(plan["shards"]):
        raise ValueError("Missing or extra shards")
    by_index = {}
    execution_ids = set()
    all_runs = []
    for shard in shards:
        index = shard.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index in by_index or not 0 <= index < len(plan["shards"]):
            raise ValueError("Duplicate or invalid shard ordinal")
        expected = plan["shards"][index]
        if (shard.get("status") != "pass" or shard.get("plan_sha256") != plan["plan_sha256"] or
                shard.get("identity") != plan["identity"] or shard.get("renderables") != expected["renderables"]):
            raise ValueError("Shard failed or has mismatched immutable identity/membership")
        execution_id = shard.get("lease_id") if plan["device"] != "CPU" else shard.get("execution_id")
        if not execution_id or execution_id in execution_ids:
            raise ValueError("Every shard needs a fresh unique lease or CPU execution")
        execution_ids.add(execution_id)
        runs = shard.get("runs", [])
        validate_shard_runs(plan, expected, runs)
        by_index[index] = shard
        all_runs.extend(runs)
    ids = [run["id"] for run in all_runs]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate run identities")
    return [run for index in range(len(plan["shards"])) for run in by_index[index]["runs"]]
