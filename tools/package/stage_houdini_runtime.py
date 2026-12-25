#!/usr/bin/env python3
"""Stage a source-backed HdCycles runtime and record binary provenance."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

REQUIRED_DIRS = (
    ("usd_plugins/hydra", ("usd_plugins", "hydra")),
    ("bin", ("bin",)),
)
UNSAFE_STAGE_NAMES = {"", "bin", "lib", "usd_plugins", "hydra", "houdini20.5"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def require_dir(root: Path, parts: tuple[str, ...]) -> Path:
    target = root.joinpath(*parts)
    if not target.is_dir():
        raise SystemExit(f"required staged-runtime directory missing: {target}")
    return target


def resolve_artifacts_root(explicit_root: Path | None = None) -> Path:
    raw_root = explicit_root or os.environ.get("ARTIFACTS_ROOT")
    if not raw_root:
        raise SystemExit(
            "approved artifacts root is required; pass --artifacts-root or set ARTIFACTS_ROOT"
        )
    resolved = Path(raw_root).resolve()
    if resolved.name.casefold() != "artifacts":
        raise SystemExit(f"approved artifacts root must name the artifacts directory: {resolved}")
    return resolved


def ensure_safe_stage_root(destination: Path, artifacts_root: Path) -> None:
    resolved = destination.resolve()
    approved_root = resolve_artifacts_root(artifacts_root)
    if normalized_path(resolved) == normalized_path(approved_root) or not path_contains(
        approved_root, resolved
    ):
        raise SystemExit(
            f"stage root must be a child of the approved artifacts root: "
            f"{resolved} not under {approved_root}"
        )
    if resolved.name.lower() in UNSAFE_STAGE_NAMES:
        raise SystemExit(f"stage root points at a runtime subdirectory, not a package stage: {resolved}")
    if len(resolved.parts) < 4:
        raise SystemExit(f"stage root is too shallow to reset safely: {resolved}")


def copy_tree(
    source: Path,
    destination: Path,
    artifacts_root: Path,
) -> list[dict[str, object]]:
    ensure_safe_stage_root(destination, artifacts_root)
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination)
    copied: list[dict[str, object]] = []
    for file_path in sorted(destination.rglob("*")):
        if file_path.is_file():
            copied.append(
                {
                    "path": str(file_path),
                    "relative_path": file_path.relative_to(destination).as_posix(),
                    "size": file_path.stat().st_size,
                    "sha256": sha256(file_path),
                }
            )
    return copied


def load_lock(path: Path) -> dict[str, object]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SystemExit(f"approved runtime dependency lock missing: {path}") from exc


def find_runtime_set(lock: dict[str, object], runtime_set_id: str) -> dict[str, object]:
    for item in lock.get("approved_runtime_sets", []):
        if isinstance(item, dict) and item.get("id") == runtime_set_id:
            return item
    raise SystemExit(f"runtime set is not approved in dependency lock: {runtime_set_id}")


def normalized_path(path: Path) -> str:
    return str(path.resolve()).casefold()


def path_contains(parent: Path, child: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def reject_overlapping_runtime_roots(install_root: Path, stage_root: Path) -> None:
    if normalized_path(install_root) == normalized_path(stage_root):
        raise SystemExit(f"stage root must differ from install root: {stage_root}")
    if path_contains(install_root, stage_root):
        raise SystemExit(f"stage root must not be inside install root: {stage_root}")
    if path_contains(stage_root, install_root):
        raise SystemExit(f"install root must not be inside stage root: {install_root}")


def require_approved_install_root(install_root: Path, runtime_set: dict[str, object]) -> None:
    approved = runtime_set.get("stage_root")
    if not isinstance(approved, str) or not approved:
        raise SystemExit("approved runtime set is missing stage_root")
    approved_root = Path(approved).resolve()
    if normalized_path(install_root) != normalized_path(approved_root):
        raise SystemExit(
            "install root does not match approved runtime stage_root: "
            f"{install_root} != {approved_root}"
        )


def safe_relative_path(value: object, name: str) -> Path:
    if not isinstance(value, str) or not value:
        raise SystemExit(f"approved runtime binary is missing relative_path: {name}")
    relative = Path(value.replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts:
        raise SystemExit(f"approved runtime binary has unsafe relative_path: {value}")
    if relative.name != name:
        raise SystemExit(f"approved runtime binary relative_path does not match name: {value} != {name}")
    return relative


def find_runtime_binary(install_root: Path, name: str, relative_path: object) -> Path:
    relative = safe_relative_path(relative_path, name)
    binary = install_root.joinpath(*relative.parts)
    if not binary.is_file():
        raise SystemExit(f"approved runtime binary missing from exact location: {relative.as_posix()}")
    return binary


def validate_approved_binaries(
    install_root: Path,
    runtime_set: dict[str, object],
) -> list[dict[str, object]]:
    binaries = runtime_set.get("binaries")
    if not isinstance(binaries, list) or not binaries:
        raise SystemExit("approved runtime set is missing binaries")

    approved: list[dict[str, object]] = []
    for item in binaries:
        if not isinstance(item, dict):
            raise SystemExit("approved runtime binaries must be objects")
        name = item.get("name")
        expected_hash = item.get("sha256")
        if not isinstance(name, str) or not name:
            raise SystemExit("approved runtime binary is missing name")
        if not isinstance(expected_hash, str) or not expected_hash:
            raise SystemExit(f"approved runtime binary is missing sha256: {name}")
        binary = find_runtime_binary(install_root, name, item.get("relative_path"))
        actual_hash = sha256(binary)
        if actual_hash.casefold() != expected_hash.casefold():
            raise SystemExit(
                f"approved runtime binary hash mismatch: {name} "
                f"expected {expected_hash} actual {actual_hash}"
            )
        approved.append(
            {
                "name": name,
                "source_path": str(binary),
                "relative_path": binary.relative_to(install_root).as_posix(),
                "size": binary.stat().st_size,
                "sha256": actual_hash,
            }
        )
    if not any(binary["name"] == "hdCycles.dll" for binary in approved):
        raise SystemExit("approved runtime set must include hdCycles.dll")
    return approved


def validate_copied_binaries(stage_root: Path, approved_binaries: list[dict[str, object]]) -> None:
    for binary in approved_binaries:
        staged = stage_root / str(binary["relative_path"])
        if not staged.is_file():
            raise SystemExit(f"approved runtime binary missing after staging: {staged}")
        actual_hash = sha256(staged)
        if actual_hash.casefold() != str(binary["sha256"]).casefold():
            raise SystemExit(
                f"staged runtime binary hash mismatch: {binary['name']} "
                f"expected {binary['sha256']} actual {actual_hash}"
            )


def write_package_json(stage_root: Path, houdini_version: str, output: Path) -> None:
    package = {
        "path": str(stage_root),
        "env": [
            {
                "PXR_PLUGINPATH_NAME": {
                    "method": "append",
                    "value": str(stage_root / "usd_plugins" / "hydra"),
                }
            },
            {"PATH": {"method": "append", "value": str(stage_root / "bin")}},
        ],
    }
    if houdini_version:
        package["hpath"] = str(stage_root / f"houdini{houdini_version}")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(package, indent=2), encoding="utf-8")


def stage_runtime(
    install_root: Path,
    stage_root: Path,
    runtime_set_id: str,
    dependency_lock: Path,
    manifest_json: Path,
    package_json: Path,
    artifacts_root: Path | None = None,
) -> dict[str, object]:
    install_root = install_root.resolve()
    stage_root = stage_root.resolve()
    reject_overlapping_runtime_roots(install_root, stage_root)
    lock = load_lock(dependency_lock.resolve())
    runtime_set = find_runtime_set(lock, runtime_set_id)
    require_approved_install_root(install_root, runtime_set)
    approved_binaries = validate_approved_binaries(install_root, runtime_set)

    for _, parts in REQUIRED_DIRS:
        require_dir(install_root, parts)

    approved_artifacts_root = resolve_artifacts_root(artifacts_root)
    copied = copy_tree(install_root, stage_root, approved_artifacts_root)
    for _, parts in REQUIRED_DIRS:
        require_dir(stage_root, parts)
    validate_copied_binaries(stage_root, approved_binaries)

    houdini_version = str(lock.get("houdini_version", ""))
    write_package_json(stage_root, houdini_version, package_json.resolve())

    manifest = {
        "schema_version": 1,
        "runtime_set_id": runtime_set_id,
        "houdini_version": houdini_version,
        "renderer": lock.get("renderer", "HdCyclesPlugin"),
        "source_branch": runtime_set.get("source_branch"),
        "source_commit": runtime_set.get("source_commit"),
        "install_root": str(install_root),
        "stage_root": str(stage_root),
        "artifacts_root": str(approved_artifacts_root),
        "package_json": str(package_json.resolve()),
        "dependency_lock": str(dependency_lock.resolve()),
        "approved_binaries": approved_binaries,
        "copied": copied,
    }
    manifest_json.parent.mkdir(parents=True, exist_ok=True)
    manifest_json.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--stage-root", required=True)
    parser.add_argument(
        "--artifacts-root",
        help="Approved artifact tree containing the stage root; defaults to ARTIFACTS_ROOT",
    )
    parser.add_argument("--runtime-set-id", required=True)
    parser.add_argument(
        "--dependency-lock",
        default="tools/package/approved_runtime_dependencies.json",
    )
    parser.add_argument("--manifest-json", required=True)
    parser.add_argument("--package-json", required=True)
    args = parser.parse_args()

    manifest = stage_runtime(
        Path(args.install_root),
        Path(args.stage_root),
        args.runtime_set_id,
        Path(args.dependency_lock),
        Path(args.manifest_json),
        Path(args.package_json),
        Path(args.artifacts_root) if args.artifacts_root else None,
    )
    print(f"staged runtime ready: {manifest['stage_root']}")
    print(f"wrote manifest: {args.manifest_json}")
    print(f"wrote package: {args.package_json}")
    print(f"copied files: {len(manifest['copied'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
