# SPDX-License-Identifier: Apache-2.0
"""Run one bounded shard with a fresh GPU lease or bounded CPU process."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import uuid

from materialx_shard_lease import run_leased_shard
from materialx_shard_protocol import child_budget_seconds, validate_plan
from materialx_corpus_runtime import command


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("author", "plan", "package-dir", "corpus-dir", "out-dir", "hython", "husk", "oiiotool"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--index", required=True, type=int)
    parser.add_argument("--session", required=True)
    parser.add_argument("--max-relative-rms", type=float, default=.15)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    validate_plan(plan)
    if args.index < 0 or args.index >= len(plan["shards"]) or not 0 < args.max_relative_rms <= .15:
        parser.error("Invalid shard ordinal or comparison threshold")
    out = args.out_dir.resolve()
    packet = args.author.resolve().parent
    if args.plan.resolve() != packet / "plan.json" or out.parent != packet / "shards":
        parser.error("Plan and shard attempt must reside in the frozen authoring packet root")
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        parser.error("Each shard attempt requires a fresh output directory")
    log = out.parent / (out.name + ".worker.log")
    if log.exists():
        parser.error("Each shard attempt requires a fresh worker log")
    execution_id = uuid.uuid4().hex
    argv = [sys.executable, str(Path(__file__).with_name("materialx_shard_worker.py"))]
    for field in ("author", "plan", "package_dir", "corpus_dir", "out_dir", "hython", "husk", "oiiotool"):
        argv.extend(["--" + field.replace("_", "-"), str(getattr(args, field).resolve())])
    argv.extend(["--index", str(args.index), "--execution-id", execution_id,
                 "--max-relative-rms", str(args.max_relative_rms)])
    budget = child_budget_seconds(plan["device"]) + 120
    if budget >= plan["max_lease_seconds"]:
        raise RuntimeError("Shard safety margin exceeds the lease limit")
    if plan["device"] == "CPU":
        result = command(argv, log, budget)
        if result["returncode"] != 0 or result["timed_out"] or result["cleanup"]["errors"]:
            raise RuntimeError("CPU shard worker failed")
    else:
        result = run_leased_shard(argv, log, budget, args.session)
    path = out / "shard.json"
    shard = json.loads((out / "worker.json").read_text(encoding="utf-8"))
    if shard.get("status") != "pass" or (plan["device"] != "CPU" and shard.get("lease_id") != result["lease_id"]):
        raise RuntimeError("Shard result differs from its supervised execution")
    shard["execution"] = result
    temporary = out / "shard.json.tmp"
    temporary.write_text(json.dumps(shard, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
