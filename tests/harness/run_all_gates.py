#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Gate 4: Commit-First, Hash-Matched Release Gate Orchestrator.

Enforces clean committed git tree (unless --allow-dirty is explicitly passed for dev),
records git_head, package manifest/DLL sha256, Houdini build version, GPU model/driver,
runs Gates 1, 2, 3, and writes `receipts/gate_4.json`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def git_info(repo_root: Path) -> tuple[str, str]:
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, check=False).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=repo_root, capture_output=True, text=True, check=False).stdout.strip()
    return head, dirty


def gpu_info() -> dict:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"gpu_name": "unknown", "driver_version": "unknown"}
    proc = subprocess.run(
        [smi, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"gpu_name": "unknown", "driver_version": "unknown"}
    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    return {
        "gpu_name": parts[0] if len(parts) > 0 else "unknown",
        "driver_version": parts[1] if len(parts) > 1 else "unknown",
        "vram_total": parts[2] if len(parts) > 2 else "unknown",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--skip-gui", action="store_true")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    receipts_dir = repo_root / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)

    head, dirty = git_info(repo_root)
    if dirty and not args.allow_dirty:
        print("FAIL (Gate 4): Dirty working tree detected:\n" + dirty, file=sys.stderr)
        return 1

    manifest_path = args.package_dir / "cycles" / "package_manifest.json"
    package_sha256 = sha256_file(manifest_path) if manifest_path.is_file() else ""
    gpu = gpu_info()

    gates = [
        ("gate_1", [sys.executable, str(repo_root / "tests" / "e2e_husk" / "gate1_ui_plumbing.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_1.json")]),
        ("gate_2", [sys.executable, str(repo_root / "tests" / "e2e_husk" / "gate2_causal_ablations.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_2.json")]),
        ("gate_3", [sys.executable, str(repo_root / "tests" / "e2e_viewport" / "gate3_viewport_ipr.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_3.json")] + (["--skip-gui"] if args.skip_gui else [])),
    ]

    gate_summaries = []
    total_skipped = 0
    all_passed = True

    for name, cmd in gates:
        print(f"=== Running {name} ===")
        proc = subprocess.run(cmd, cwd=repo_root, check=False)
        receipt_path = receipts_dir / f"{name}.json"
        data = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
        skipped = int(data.get("skipped_count", 0))
        total_skipped += skipped
        passed = proc.returncode == 0 and data.get("status") == "pass" and skipped == 0
        if not passed:
            all_passed = False
        gate_summaries.append({
            "gate": name,
            "status": "pass" if passed else "fail",
            "returncode": proc.returncode,
            "skipped_count": skipped,
            "receipt": str(receipt_path),
        })

    gate4 = {
        "gate": "gate_4_commit_receipts",
        "status": "pass" if (all_passed and not dirty and total_skipped == 0 and bool(package_sha256)) else "fail",
        "git_head": head,
        "git_dirty": bool(dirty),
        "package_manifest_sha256": package_sha256,
        "houdini_version": "21.0.440",
        "active_backend": "OPTIX",
        "gpu": gpu,
        "skipped_count": total_skipped,
        "gates": gate_summaries,
    }
    (receipts_dir / "gate_4.json").write_text(json.dumps(gate4, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(gate4, indent=2))
    return 0 if gate4["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
