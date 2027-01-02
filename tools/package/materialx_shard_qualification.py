# SPDX-License-Identifier: Apache-2.0
"""Replay complete corpus shard membership and retained execution boundaries.

This complements the corpus source/EXR readers. Protocol acceptance alone never
qualifies images, MaterialX translation, or a native backend.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def clean(command):
    return (type(command.get("returncode")) is int and command["returncode"] == 0 and
            command.get("timed_out") is False and command.get("cleanup", {}).get("errors") == [])


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def expected_backends(device):
    if device not in {"CPU", "CUDA", "OPTIX", "HIP", "METAL"}:
        raise ValueError("undeclared native corpus device")
    result = [{"backend": "CPU", "shading": "SVM"}, {"backend": "CPU", "shading": "OSL"}]
    if device != "CPU":
        result.append({"backend": device, "shading": "SVM"})
    if device == "OPTIX":
        result.append({"backend": device, "shading": "OSL"})
    return result


def execution_interval(execution, shard, budget, maximum):
    if not clean(execution):
        raise ValueError("shard worker timed out, crashed or left cleanup errors")
    observations = execution["observations"]
    start, finish = execution["worker_started"], execution["worker_finished"]
    if (not finite(start) or not finite(finish) or not 0 <= finish - start <= budget or not observations or
            execution.get("lease_id") != shard["lease_id"] or not execution.get("session")):
        raise ValueError("GPU shard execution lacks bounded lease coverage")
    times = [item["observed_at"] for item in observations]
    if (any(not finite(value) for value in times) or not 0 <= start - times[0] <= 40 or
            not 0 <= times[-1] - finish <= 40 or any(not 0 <= b - a <= 40 for a, b in zip(times, times[1:]))):
        raise ValueError("GPU shard lease observations do not cover its entire execution")
    owner = observations[0]["lease"]["owner_pid"]
    if type(owner) is not int or owner <= 0:
        raise ValueError("GPU lease owner is invalid")
    for observation in observations:
        lease, at = observation["lease"], observation["observed_at"]
        granted, duration, expires = lease["granted"], lease["max_seconds"], lease.get("expires")
        if (lease.get("id") != shard["lease_id"] or lease.get("session") != execution["session"] or
                lease.get("state") != "active" or lease.get("cls") != "shared" or
                lease.get("owner_pid") != owner or lease.get("scope_pid") != owner or
                not finite(granted) or not finite(duration) or not 0 < duration <= maximum or
                not granted <= at < granted + duration or
                (expires is not None and (not finite(expires) or at >= expires))):
            raise ValueError("GPU shard observation has an expired, foreign or unscoped lease")
    release = execution["release"]
    if (type(release.get("returncode")) is not int or release["returncode"] != 0 or
            not finite(release.get("observed_at")) or not 0 <= release["observed_at"] - finish <= 120 or
            release.get("absent_from_active_queued_suspended") is not True):
        raise ValueError("GPU shard did not release its own supervised lease")
    return start, release["observed_at"]


def protocol_errors(data, plan, author, shards, native, head):
    """Independent source-locked protocol replay; no process/tool execution."""
    try:
        _protocol_errors(data, plan, author, shards, native, head)
        return []
    except (KeyError, TypeError, ValueError, IndexError) as error:
        return ["corpus shard protocol is incomplete or inconsistent: " + str(error)]


def _protocol_errors(data, plan, author, shards, native, head):
    identifiers = [item["id"] for item in native["renderables"]]
    matrix = expected_backends(data["device_requested"])
    count = len(matrix)
    budget = 600 + 2 * ((count + 1) * (300 + 60 + 20) + count * (60 + 10))
    if (len(identifiers) != 752 or len(set(identifiers)) != 752 or plan.get("schema") != 1 or
            plan.get("device") != data["device_requested"] or plan.get("renderables") != identifiers or
            plan.get("inventory_sha256") != native["inventory_sha256"] or plan.get("backends") != matrix or
            plan.get("child_budget_seconds") != budget or plan.get("max_lease_seconds") != 7000 or
            plan.get("plan_sha256") != canonical_digest({key: value for key, value in plan.items() if key != "plan_sha256"}) or
            data.get("shard_plan_sha256") != plan["plan_sha256"]):
        raise ValueError("plan differs from the independent complete corpus/backend/budget contract")
    identity = plan["identity"]
    if (identity["source_commit"] != head or author.get("source_commit") != head or
            identity["source_sha256"] != canonical_digest(author["source_files_sha256"]) or
            identity["corpus_sha256"] != canonical_digest(author["corpus"]) or
            identity["sdk_sha256"] != canonical_digest(author["native_binary_sha256"]) or
            identity["renderer_sha256"] != data["renderer_sha256"] or
            identity["kernel_sha256"] != data["kernel_sha256"] or
            identity["package_manifest_sha256"] != data["package_manifest_sha256"] or
            author.get("status") != "pass"):
        raise ValueError("frozen author/source/package/SDK/kernel identity differs")
    replaced = {"status", "runs", "expected_case_ids", "executed_case_ids", "backends", "artifact_stable"}
    if any(data.get(key) != value for key, value in author.items() if key not in replaced):
        raise ValueError("aggregate changed frozen authoring provenance or source evidence")
    if len(shards) != 376 or len(plan["shards"]) != 376:
        raise ValueError("all 376 two-case shards must be retained")
    by_index, execution_ids, intervals = {}, set(), []
    for shard in shards:
        index = shard["index"]
        if type(index) is not int or not 0 <= index < 376 or index in by_index:
            raise ValueError("invalid or duplicate shard ordinal")
        cases = identifiers[index * 2:index * 2 + 2]
        expected_runs = [f'{case}@{entry["backend"]}/{entry["shading"]}' for case in cases for entry in matrix]
        triples = [(case, entry["backend"], entry["shading"]) for case in cases for entry in matrix]
        expected = {"index": index, "renderables": cases, "run_ids": expected_runs}
        if (plan["shards"][index] != expected or shard.get("plan_sha256") != plan["plan_sha256"] or
                shard.get("identity") != identity or shard.get("renderables") != cases or shard.get("status") != "pass" or
                [run["id"] for run in shard["runs"]] != expected_runs or
                [(run["renderable_id"], run["backend"], run["shading"]) for run in shard["runs"]] != triples or
                any(run.get("status") != "pass" for run in shard["runs"])):
            raise ValueError("shard membership or backend run identity differs")
        key = "execution_id" if plan["device"] == "CPU" else "lease_id"
        execution_id = shard.get(key)
        if not isinstance(execution_id, str) or not execution_id or execution_id in execution_ids:
            raise ValueError("a shard reused or omitted its execution/lease identity")
        execution_ids.add(execution_id)
        if not clean(shard["execution"]):
            raise ValueError("shard process did not finish normally")
        if plan["device"] != "CPU":
            intervals.append(execution_interval(shard["execution"], shard, budget, 7000))
        by_index[index] = shard
    ordered_runs = [run for index in range(376) for run in by_index[index]["runs"]]
    expected = [run["id"] for run in ordered_runs]
    if (data["runs"] != ordered_runs or data["expected_case_ids"] != expected or data["executed_case_ids"] != expected):
        raise ValueError("aggregate substituted or omitted actual shard run evidence")
    intervals.sort()
    if any(first[1] > second[0] for first, second in zip(intervals, intervals[1:])):
        raise ValueError("corpus campaign overlapped its own GPU shard leases")


def artifact_errors(data, directory, native, head):
    try:
        root = Path(directory).resolve()
        plan = json.loads((root / "plan.json").read_bytes())
        author_path = root / "frozen_authoring.json"
        author = json.loads(author_path.read_bytes())
        hashes = {}
        def digest(path):
            if path not in hashes:
                state = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        state.update(block)
                hashes[path] = state.hexdigest()
            return hashes[path]
        def shard_path(recorded):
            text = str(recorded).replace("\\", "/")
            if "/shards/" not in text:
                raise ValueError("shard artifact lacks the retained packet-relative identity")
            path = root / "shards" / text.split("/shards/", 1)[1]
            if not path.resolve().is_relative_to(root / "shards"):
                raise ValueError("shard artifact escaped packet")
            return path
        if digest(author_path) != plan["identity"]["authoring_sha256"]:
            raise ValueError("frozen native authoring bytes changed")
        references = data["shard_receipts"]
        paths = [shard_path(item["path"]) for item in references]
        if (len(paths) != 376 or len(set(paths)) != len(paths) or
                any(path.name != "shard.json" or digest(path) != item["sha256"] for path, item in zip(paths, references))):
            raise ValueError("retained shard receipt bytes differ or are incomplete")
        shards = [json.loads(path.read_bytes()) for path in paths]
        errors = protocol_errors(data, plan, author, shards, native, head)
        if errors:
            return errors
        for shard in shards:
            expected = set()
            for run in shard["runs"]:
                for render in (run["karma"], run["actual"]):
                    expected.update((render["image"], render["command"]["log_path"], render["stats"]["command"]["log_path"]))
                expected.add(run["difference"]["command"]["log_path"])
            seal = shard["artifact_sha256"]
            if set(seal) != expected or not seal or any(digest(shard_path(path)) != value for path, value in seal.items()):
                raise ValueError("shard retained artifact seal differs from its actual render/statistics/comparison bytes")
        return []
    except (OSError, KeyError, TypeError, ValueError, IndexError) as error:
        return ["corpus retained shard evidence is missing or malformed: " + str(error)]
