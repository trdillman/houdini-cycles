# SPDX-License-Identifier: Apache-2.0
"""Observe candidate identity inside a gate, before and after its real checks."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from package_provenance import verify_staged_package
from platform_layout import plugin_paths
from qualification import digest


def observe(package: Path) -> dict:
    manifest, _, contents = verify_staged_package(ROOT, package)
    build = manifest["build"]
    return {"git_head": build["source"]["git_head"], "git_dirty": build["source"]["git_dirty"],
            "build": build, "package_manifest_sha256": hashlib.sha256(contents).hexdigest(),
            "plugins_sha256": {name: digest(package / name) for name in plugin_paths(build["platform"]).values()}}


def run_identified_gate(main: Callable[[], int], default_receipt: str, receipt_option: str = "--receipt") -> int:
    if any(option in sys.argv[1:] for option in ("--help", "-h")):
        return main()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--package-dir", type=Path, default=ROOT / "dist/h21")
    parser.add_argument(receipt_option, dest="receipt", type=Path, default=ROOT / "receipts" / default_receipt)
    args, _ = parser.parse_known_args()
    before, result, code = None, {}, 1
    try:
        before = observe(args.package_dir.resolve())
        code = main()
        result = json.loads(args.receipt.read_bytes())
        after = observe(args.package_dir.resolve())
        result.update(before, source_and_artifacts_unchanged=(before == after))
        if before != after or before["git_dirty"] or code != 0:
            result["status"] = "fail"
    except Exception as error:
        result.update(status="fail", identity_error=str(error), source_and_artifacts_unchanged=False)
        if before is not None:
            result.update(before)
        code = 1
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0 if code == 0 and result.get("status") == "pass" else 1
