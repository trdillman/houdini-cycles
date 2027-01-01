# SPDX-License-Identifier: Apache-2.0
"""Prepare, resume and strictly aggregate one complete locked corpus packet."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import uuid

from materialx_corpus_contract import author_timeout_seconds
from materialx_corpus_runtime import ROOT, command
from materialx_shard_protocol import validate_plan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("package-dir", "corpus-dir", "out-dir", "hython", "husk", "oiiotool"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--device", choices=("CPU", "CUDA", "OPTIX", "HIP", "METAL"), required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--resume", action="store_true", help="Reuse only complete, verified shard attempts")
    parser.add_argument("--max-relative-rms", type=float, default=.15)
    args = parser.parse_args()
    if not 0 < args.max_relative_rms <= .15:
        parser.error("Invalid comparison threshold")
    packet = args.out_dir.resolve()
    author, plan_file = packet / "frozen_authoring.json", packet / "plan.json"
    source = Path(__file__).resolve().parent
    common = []
    for field in ("package_dir", "corpus_dir", "hython", "husk", "oiiotool"):
        common.extend(["--" + field.replace("_", "-"), str(getattr(args, field).resolve(strict=True))])
    if packet.exists() and not args.resume:
        parser.error("Use a fresh packet directory or explicitly request resume")
    if not packet.exists():
        lock = json.loads((ROOT / "tests/fixtures/materialx/renderables_1_39_3.json").read_text(encoding="utf-8"))
        author_budget = author_timeout_seconds(len(lock["documents"])) + 1800
        temporary_log = packet.parent / (packet.name + ".campaign-prepare.log")
        if temporary_log.exists():
            parser.error("Use a fresh packet and preparation log")
        argv = [sys.executable, str(source / "materialx_shard_prepare.py"), *common,
                "--out-dir", str(packet), "--device", args.device,
                "--max-relative-rms", str(args.max_relative_rms)]
        result = command(argv, temporary_log, author_budget)
        if result["returncode"] != 0 or result["timed_out"] or result["cleanup"]["errors"]:
            raise RuntimeError("Native corpus preparation failed; preserve the attempt and its log")
        shutil.copy2(temporary_log, packet / "campaign-prepare.log")
    if not author.is_file() or not plan_file.is_file():
        raise RuntimeError("Incomplete preparation cannot be resumed as a frozen packet")
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    validate_plan(plan)
    if plan["device"] != args.device:
        raise RuntimeError("Resume device differs from the frozen packet")
    dispatch = packet / ("campaign-resume-" + uuid.uuid4().hex + ".log")
    argv = [sys.executable, str(source / "materialx_shard_resume.py"), *common,
            "--author", str(author), "--plan", str(plan_file), "--session", args.session,
            "--max-relative-rms", str(args.max_relative_rms)]
    deadline = len(plan["shards"]) * (plan["child_budget_seconds"] + 180) + 600
    result = command(argv, dispatch, deadline)
    if result["returncode"] != 0 or result["timed_out"] or result["cleanup"]["errors"]:
        raise RuntimeError("Shard execution stopped; completed verified attempts can be resumed")
    output = packet / "materialx_corpus_runtime.json"
    if output.exists():
        raise RuntimeError("A completed aggregate already exists; preserve it and run the independent consumer")
    argv = [sys.executable, str(source / "materialx_shard_aggregate.py"), "--author", str(author),
            "--plan", str(plan_file), "--package-dir", str(args.package_dir.resolve()),
            "--corpus-dir", str(args.corpus_dir.resolve()), "--shards-dir", str(packet / "shards"),
            "--output", str(output)]
    result = command(argv, packet / "campaign-aggregate.log", 3600)
    if result["returncode"] != 0 or result["timed_out"] or result["cleanup"]["errors"]:
        raise RuntimeError("Strict complete-corpus aggregate failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
