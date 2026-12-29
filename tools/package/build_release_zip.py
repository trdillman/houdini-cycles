#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build a hash-manifested versioned release ZIP from a staged Houdini package."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def git_value(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Build versioned release ZIP for Cycles for Houdini")
    parser.add_argument("--package-dir", type=Path, default=repo_root / "dist" / "h21")
    parser.add_argument("--receipts-dir", type=Path, default=repo_root / "receipts")
    parser.add_argument("--out-dir", type=Path, default=repo_root / "dist" / "releases")
    parser.add_argument("--version", default="0.2.0")
    parser.add_argument("--houdini-version", default="h21.0")
    parser.add_argument("--platform", default="win64-optix")
    args = parser.parse_args()

    package_dir = args.package_dir.resolve()
    if not (package_dir / "cycles.json").is_file() or not (package_dir / "cycles").is_dir():
        print(f"ERROR: staged package incomplete at {package_dir}", file=sys.stderr)
        return 1

    git_head = git_value(repo_root, "rev-parse", "HEAD")
    short_sha = git_value(repo_root, "rev-parse", "--short", "HEAD")
    git_dirty = bool(git_value(repo_root, "status", "--porcelain"))

    files: list[tuple[Path, str]] = []
    files.append((package_dir / "cycles.json", "cycles.json"))
    for p in sorted((package_dir / "cycles").rglob("*")):
        if p.is_file():
            rel = p.relative_to(package_dir).as_posix()
            files.append((p, rel))

    receipts_included: list[str] = []
    if args.receipts_dir.is_dir():
        for name in ("gate_abi_audit.json", "gate_1.json", "gate_2.json", "gate_3.json", "gate_clean_install.json", "gate_4.json"):
            rp = args.receipts_dir / name
            if rp.is_file():
                files.append((rp, f"receipts/{name}"))
                receipts_included.append(name)

    entries: list[dict] = []
    sha_lines: list[str] = []
    for src, arcname in files:
        digest = sha256_file(src)
        entries.append({"path": arcname, "size_bytes": src.stat().st_size, "sha256": digest})
        sha_lines.append(f"{digest}  {arcname}")

    manifest = {
        "name": "cycles-for-houdini",
        "version": args.version,
        "houdini_version": args.houdini_version,
        "platform": args.platform,
        "git_head": git_head,
        "git_short_sha": short_sha,
        "git_dirty": git_dirty,
        "built_at_utc": datetime.now(timezone.utc).isoformat(),
        "receipts_included": receipts_included,
        "file_count": len(entries),
        "files": entries,
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    sums_bytes = ("\n".join(sha_lines) + "\n").encode("utf-8")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"cycles-for-houdini-{args.version}-{args.houdini_version}-{args.platform}-{short_sha}.zip"
    zip_path = args.out_dir / zip_name
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src, arcname in files:
            zf.write(src, arcname)
        zf.writestr("release_manifest.json", manifest_bytes)
        zf.writestr("SHA256SUMS.txt", sums_bytes)

    # Verify archive integrity by re-reading and comparing SHA-256 of every listed entry.
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            print(f"ERROR: corrupt entry in zip: {bad}", file=sys.stderr)
            return 1
        for entry in entries:
            h = hashlib.sha256(zf.read(entry["path"])).hexdigest().upper()
            if h != entry["sha256"]:
                print(f"ERROR: hash mismatch for {entry['path']}", file=sys.stderr)
                return 1

    zip_sha = sha256_file(zip_path)
    (args.out_dir / "release_manifest.json").write_bytes(manifest_bytes)
    (args.out_dir / "SHA256SUMS.txt").write_text(f"{zip_sha}  {zip_name}\n", encoding="utf-8")
    summary = {
        "status": "pass",
        "zip_path": str(zip_path.resolve()),
        "zip_size_bytes": zip_path.stat().st_size,
        "zip_sha256": zip_sha,
        "file_count": len(entries),
        "receipts_included": receipts_included,
        "git_head": git_head,
        "git_dirty": git_dirty,
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
