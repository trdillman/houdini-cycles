#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build a versioned release ZIP from a verified staged Houdini package."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import zipfile

from platform_layout import normalize_platform, plugin_paths
from qualification import parity_errors

from package_provenance import (
    PACKAGE_MANIFEST,
    ProvenanceError,
    require_current_sources,
    sha256_file,
    sha256_stream,
    verify_staged_package,
    write_if_changed,
)


def matching_receipts(directory: Path, git_head: str, package_sha256: str) -> dict[str, bytes]:
    receipts = {}
    for name in ("gate_abi_audit.json", "gate_1.json", "gate_2.json", "gate_3.json", "gate_parity.json"):
        path = directory / name
        if not path.is_file():
            continue
        contents = path.read_bytes()
        try:
            receipt = json.loads(contents)
        except ValueError:
            continue
        if (
            isinstance(receipt, dict)
            and receipt.get("git_head") == git_head
            and str(receipt.get("package_manifest_sha256", "")).upper() == package_sha256
        ):
            receipts[name] = contents
    return receipts


def build_release(args: argparse.Namespace) -> dict:
    package, paths, package_bytes = verify_staged_package(args.repo_root, args.package_dir)
    build = package["build"]
    recorded_version = build["project_version"]
    if args.version is not None and args.version != recorded_version:
        raise ProvenanceError(f"Release version {args.version!r} conflicts with recorded project version {recorded_version}")
    args.version = recorded_version
    source = build["source"]
    native_platform = normalize_platform(build.get("platform", "windows"))
    platform = args.platform or {"windows": "win64", "linux": "linux", "macos": "macos"}[native_platform]
    accepted_prefixes = {"windows": ("win64", "windows"), "linux": ("linux",), "macos": ("macos", "darwin")}[native_platform]
    if not platform.lower().startswith(accepted_prefixes):
        raise ProvenanceError(f"Release platform {platform!r} conflicts with recorded build platform {native_platform}")
    sdk_version = build["houdini_version"]
    houdini_version = args.houdini_version or "h" + ".".join(sdk_version.split(".")[:2])
    requested_version = houdini_version.removeprefix("h")
    if requested_version not in {sdk_version, ".".join(sdk_version.split(".")[:2])}:
        raise ProvenanceError(f"Release Houdini version {houdini_version!r} conflicts with recorded SDK {sdk_version}")
    git_head = source["git_head"]
    short_sha = git_head[:12]
    package_sha256 = hashlib.sha256(package_bytes).hexdigest().upper()
    receipts = matching_receipts(args.receipts_dir, git_head, package_sha256)
    parity = json.loads(receipts["gate_parity.json"]) if "gate_parity.json" in receipts else None
    if parity is not None:
        plugins = {name: sha256_file(args.package_dir / name) for name in plugin_paths(native_platform).values()}
        errors = parity_errors(parity, git_head, package_sha256, plugins)
        if errors:
            raise ProvenanceError("Invalid parity qualification: " + "; ".join(errors))
    if getattr(args, "require_qualification", False) and parity is None:
        raise ProvenanceError("The release gate requires a passing, hash-matched parity qualification")

    entries = [{"path": relative, **package["files"][relative]} for relative in paths if relative != PACKAGE_MANIFEST]
    entries.append({"path": PACKAGE_MANIFEST, "size_bytes": len(package_bytes), "sha256": package_sha256})
    entries.extend({
        "path": f"receipts/{name}",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest().upper(),
    } for name, data in receipts.items())
    manifest = {
        "name": "cycles-for-houdini",
        "version": args.version,
        "houdini_version": houdini_version,
        "platform": platform,
        "git_head": git_head,
        "git_short_sha": short_sha,
        "git_dirty": source["git_dirty"],
        "build": build,
        "package_manifest_sha256": package_sha256,
        "built_at_utc": datetime.now(timezone.utc).isoformat(),
        "receipts_included": list(receipts),
        "qualification": {"scope": "native asset/backend", "status": "pass" if parity else "not_run",
                          "parity_receipt_sha256": hashlib.sha256(receipts["gate_parity.json"]).hexdigest() if parity else None,
                          "full_platform_matrix": "separate qualification.json required"},
        "file_count": len(entries),
        "files": entries,
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    sums_bytes = "".join(f"{entry['sha256']}  {entry['path']}\n" for entry in entries).encode("utf-8")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"cycles-for-houdini-{args.version}-{houdini_version}-{platform}-{short_sha}.zip"
    zip_path = args.out_dir / zip_name
    with NamedTemporaryFile(dir=args.out_dir, suffix=".tmp", delete=False) as stream:
        pending = Path(stream.name)
    try:
        with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for relative, path in paths.items():
                if relative != PACKAGE_MANIFEST:
                    archive.write(path, relative)
            archive.writestr(PACKAGE_MANIFEST, package_bytes)
            for name, data in receipts.items():
                archive.writestr(f"receipts/{name}", data)
            archive.writestr("release_manifest.json", manifest_bytes)
            archive.writestr("SHA256SUMS.txt", sums_bytes)

        with zipfile.ZipFile(pending) as archive:
            if archive.read("release_manifest.json") != manifest_bytes or archive.read("SHA256SUMS.txt") != sums_bytes:
                raise ProvenanceError("Release ZIP metadata differs from the verified manifest")
            for entry in entries:
                with archive.open(entry["path"]) as member:
                    if sha256_stream(member) != entry["sha256"]:
                        raise ProvenanceError(f"Release ZIP hash mismatch for {entry['path']}")
        require_current_sources(args.repo_root, build)
        zip_sha = sha256_file(pending)
        pending.replace(zip_path)
    finally:
        pending.unlink(missing_ok=True)

    write_if_changed(args.out_dir / "release_manifest.json", manifest_bytes)
    write_if_changed(args.out_dir / "SHA256SUMS.txt", f"{zip_sha}  {zip_name}\n".encode("utf-8"))
    return {
        "status": "pass",
        "zip_path": str(zip_path.resolve()),
        "zip_size_bytes": zip_path.stat().st_size,
        "zip_sha256": zip_sha,
        "file_count": len(entries),
        "receipts_included": list(receipts),
        "git_head": git_head,
        "git_dirty": source["git_dirty"],
        "engine_git_head": build["engine"]["git_head"],
        "engine_git_dirty": build["engine"]["git_dirty"],
        "package_manifest_sha256": package_sha256,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--package-dir", type=Path)
    parser.add_argument("--receipts-dir", type=Path)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--version", help="Default: recorded native project version; must match if provided")
    parser.add_argument("--houdini-version", help="Default: recorded SDK major.minor")
    parser.add_argument("--platform", help="Default: recorded native build platform")
    parser.add_argument("--require-qualification", action="store_true", help="Require complete native parity evidence before packaging")
    args = parser.parse_args()
    args.package_dir = args.package_dir or args.repo_root / "dist" / "h21"
    args.receipts_dir = args.receipts_dir or args.repo_root / "receipts"
    args.out_dir = args.out_dir or args.repo_root / "dist" / "releases"
    try:
        summary = build_release(args)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
