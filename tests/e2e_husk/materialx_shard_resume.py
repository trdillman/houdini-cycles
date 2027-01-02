# SPDX-License-Identifier: Apache-2.0
"""Resume a frozen corpus packet, serially running only unfinished shards."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import time
import uuid

from materialx_corpus_runtime import command
from materialx_shard_aggregate import verify_execution
from materialx_shard_protocol import validate_plan, validate_shard_runs, verify_artifact_seal, verify_run_artifacts
from materialx_shard_worker import verify_inputs


@contextmanager
def coordinator_lock(packet: Path):
    lock = packet / ".shard-coordinator.lock"
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise RuntimeError(f"Another coordinator or a stale lock exists at {lock}; inspect its owner before recovery") from error
    metadata = lock / "owner.json"
    metadata.write_text(json.dumps({"pid": os.getpid(), "created": time.time()}) + "\n", encoding="utf-8")
    try:
        yield
    finally:
        metadata.unlink()
        lock.rmdir()


def remaining(plan: dict, shards: list[dict]) -> list[int]:
    validate_plan(plan)
    completed, leases = set(), set()
    for shard in shards:
        index = shard.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(plan["shards"]) or index in completed:
            raise ValueError("Duplicate or invalid completed shard")
        expected = plan["shards"][index]
        if (shard.get("status") != "pass" or shard.get("plan_sha256") != plan["plan_sha256"] or
                shard.get("identity") != plan["identity"] or shard.get("renderables") != expected["renderables"]):
            raise ValueError("Existing shard is not a complete matching successful attempt")
        validate_shard_runs(plan, expected, shard.get("runs", []))
        execution_id = shard.get("execution_id") if plan["device"] == "CPU" else shard.get("lease_id")
        if not execution_id or execution_id in leases:
            raise ValueError("Completed shards require unique executions")
        verify_execution(shard["execution"], shard, plan)
        verify_run_artifacts(shard["runs"])
        verify_artifact_seal(shard["runs"], shard.get("artifact_sha256", {}))
        completed.add(index)
        leases.add(execution_id)
    return [item["index"] for item in plan["shards"] if item["index"] not in completed]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("author", "plan", "package-dir", "corpus-dir", "hython", "husk", "oiiotool"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--session", required=True)
    parser.add_argument("--max-relative-rms", type=float, default=.15)
    args = parser.parse_args()
    packet = args.author.resolve().parent
    if args.plan.resolve() != packet / "plan.json":
        parser.error("Plan and authoring must share a packet root")
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    author = json.loads(args.author.read_text(encoding="utf-8"))
    roles = {name: getattr(args, name) for name in ("hython", "husk", "oiiotool")}
    shards_dir = packet / "shards"
    shards_dir.mkdir(exist_ok=True)
    with coordinator_lock(packet):
        verify_inputs(author, plan, args.package_dir, args.corpus_dir, args.author.resolve(), roles)
        shards = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(shards_dir.glob("*/shard.json"))]
        for index in remaining(plan, shards):
            attempt = f"{index:04d}-{uuid.uuid4().hex}"
            argv = [sys.executable, str(Path(__file__).with_name("materialx_shard_run.py"))]
            for field in ("author", "plan", "package_dir", "corpus_dir", "hython", "husk", "oiiotool"):
                argv.extend(["--" + field.replace("_", "-"), str(getattr(args, field).resolve())])
            argv.extend(["--out-dir", str(shards_dir / attempt), "--index", str(index), "--session", args.session,
                         "--max-relative-rms", str(args.max_relative_rms)])
            result = command(argv, shards_dir / (attempt + ".dispatch.log"), plan["child_budget_seconds"] + 180)
            if result["returncode"] != 0 or result["timed_out"] or result["cleanup"]["errors"]:
                raise RuntimeError("Shard dispatch failed; completed attempts remain available for resume")
        verify_inputs(author, plan, args.package_dir, args.corpus_dir, args.author.resolve(), roles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
