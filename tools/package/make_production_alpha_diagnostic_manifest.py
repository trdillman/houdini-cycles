#!/usr/bin/env python3
"""Write a fail-closed hash manifest for a Production Alpha diagnostic package."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path


DIRECT_PACKAGE_IDENTITY_SCHEMA = "cycles_houdini.direct_package_identity.v1"
EXACT_HOUDINI_BUILDS = frozenset({"20.5.278", "21.0.440"})
IDENTITY_EXCLUDED_RUNTIME_DIRECTORY_NAMES = frozenset({"backup", "__pycache__"})
IDENTITY_EXCLUDED_RUNTIME_SUFFIXES = frozenset({".pyc", ".pyo"})


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if result.returncode:
        raise SystemExit(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def resolve_exact_git_commit(repo: Path, commit: str, label: str) -> str:
    """Resolve only the supplied commit object, never a tag/tree/blob indirection."""
    if len(commit) != 40 or any(char not in "0123456789abcdefABCDEF" for char in commit):
        raise SystemExit(f"direct manifest requires a full {label} commit")
    try:
        resolved = git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}")
        object_type = git(repo, "cat-file", "-t", commit)
    except SystemExit as error:
        raise SystemExit(f"direct manifest requires a {label} commit object") from error
    if object_type != "commit":
        raise SystemExit(f"direct manifest requires a {label} commit object")
    if resolved.casefold() != commit.casefold():
        raise SystemExit(f"direct manifest {label} commit did not resolve exactly")
    return resolved


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def inventory(root: Path, excluded: set[Path]) -> list[dict[str, object]]:
    files: list[dict[str, object]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.resolve() in excluded:
            continue
        if not is_within(path, root):
            raise SystemExit(f"package file resolves outside package root: {path}")
        files.append(
            {
                "path": path.relative_to(root).as_posix(),
                "bytes": path.stat().st_size,
                "sha256": sha256(path),
            }
        )
    return files


def is_identity_shipping_file(path: Path, runtime: Path) -> bool:
    relative = path.relative_to(runtime)
    return (
        path.is_file()
        and path.suffix.casefold() not in IDENTITY_EXCLUDED_RUNTIME_SUFFIXES
        and not any(
            part.casefold() in IDENTITY_EXCLUDED_RUNTIME_DIRECTORY_NAMES
            for part in relative.parts[:-1]
        )
    )


def shipping_runtime_file_records(runtime: Path) -> list[dict[str, str]]:
    return [
        {"path": path.relative_to(runtime).as_posix(), "sha256": sha256(path)}
        for path in sorted(runtime.rglob("*"))
        if is_identity_shipping_file(path, runtime)
    ]


def _validate_identity_record(
    runtime: Path, record: object, label: str
) -> None:
    if not isinstance(record, dict):
        raise SystemExit(f"direct package identity {label} record is invalid")
    relative = record.get("path")
    expected_hash = record.get("sha256")
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise SystemExit(f"direct package identity {label} path is invalid")
    path = (runtime / relative).resolve()
    if not is_within(path, runtime) or not path.is_file():
        raise SystemExit(f"direct package identity {label} path is missing or escapes runtime")
    if sha256(path) != expected_hash:
        raise SystemExit(f"direct package identity {label} hash mismatch")


def _validate_identity_commit(
    identity: dict[str, object], key: str, expected_commit: str
) -> None:
    record = identity.get(key)
    if not isinstance(record, dict) or record.get("selected_commit") != expected_commit:
        raise SystemExit(f"direct package identity {key} commit does not match selected commit")


def _validate_identity_descriptor(
    package_root: Path, identity: dict[str, object], descriptor: Path
) -> None:
    record = identity.get("package_descriptor")
    if not isinstance(record, dict):
        raise SystemExit("direct package identity has no package descriptor")
    relative = record.get("path")
    expected_hash = record.get("sha256")
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise SystemExit("direct package identity descriptor path is invalid")
    identified = (package_root / relative).resolve()
    if identified != descriptor.resolve() or not is_within(identified, package_root):
        raise SystemExit("direct package identity descriptor does not match package JSON")
    if sha256(descriptor) != expected_hash:
        raise SystemExit("direct package identity package descriptor hash mismatch")


def load_direct_package_identity(
    package_root: Path,
    runtime: Path,
    identity_path: Path,
    houdini_build: str,
    control_commit: str,
    renderer_commit: str,
    descriptor: Path,
) -> dict[str, object]:
    """Load and validate an exact-build direct package identity record."""
    identity_path = identity_path.resolve()
    if not is_within(identity_path, package_root) or not identity_path.is_file():
        raise SystemExit("direct package identity must be a file within package root")
    try:
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit(f"direct package identity is unreadable: {error}") from error
    if not isinstance(identity, dict) or identity.get("schema") != DIRECT_PACKAGE_IDENTITY_SCHEMA:
        raise SystemExit("direct package identity has an unsupported schema")
    houdini = identity.get("houdini")
    if not isinstance(houdini, dict):
        raise SystemExit("direct package identity has no Houdini identity")
    identity_build = houdini.get("build")
    hdk_abi = houdini.get("hdk_abi")
    if houdini_build not in EXACT_HOUDINI_BUILDS:
        raise SystemExit(f"direct manifest requires an exact supported Houdini build, got {houdini_build!r}")
    if identity_build != houdini_build:
        raise SystemExit("direct package identity does not match requested Houdini build")
    if hdk_abi != houdini_build:
        raise SystemExit("direct package identity HDK ABI does not match requested Houdini build")
    _validate_identity_commit(identity, "control", control_commit)
    _validate_identity_commit(identity, "renderer", renderer_commit)
    _validate_identity_descriptor(package_root, identity, descriptor)
    for key, expected_names in (
        (
            "direct_hdas",
            (
                "cycles_direct_render_setup.hda",
                "cycles_direct_render_target.hda",
                "cycles_direct_light.hda",
            ),
        ),
        (
            "node_catalog",
            (
                "cycles_node_catalog.json",
                "cycles_node_ui_annotations.json",
                "cycles_shader_nodes_manifest.json",
            ),
        ),
    ):
        records = identity.get(key)
        if not isinstance(records, dict):
            raise SystemExit(f"direct package identity has no {key}")
        for name in expected_names:
            if name not in records:
                raise SystemExit(f"direct package identity is missing {key} {name}")
            _validate_identity_record(runtime, records[name], f"{key}.{name}")
    for key in ("scripts", "artist_assets", "runtime_dlls"):
        records = identity.get(key)
        if not isinstance(records, list) or not records:
            raise SystemExit(f"direct package identity has no {key}")
        for index, record in enumerate(records):
            _validate_identity_record(runtime, record, f"{key}[{index}]")
    runtime_dll_paths = {
        str(record.get("path", ""))
        for record in identity["runtime_dlls"]
        if isinstance(record, dict)
    }
    if "houdini/dso/cycles_houdini_rop.dll" not in runtime_dll_paths:
        raise SystemExit(
            "direct package identity runtime DLLs do not include cycles_houdini_rop.dll"
        )
    if any(path.endswith("/hdCycles.dll") for path in runtime_dll_paths):
        raise SystemExit("direct package identity must not include compatibility hdCycles.dll")
    shipping_files = identity.get("shipping_files")
    if not isinstance(shipping_files, list) or not shipping_files:
        raise SystemExit("direct package identity has no shipping_files")
    declared_paths: set[str] = set()
    for index, record in enumerate(shipping_files):
        _validate_identity_record(runtime, record, f"shipping_files[{index}]")
        assert isinstance(record, dict)
        relative = record["path"]
        assert isinstance(relative, str)
        if relative in declared_paths:
            raise SystemExit("direct package identity shipping runtime files are duplicated")
        declared_paths.add(relative)
    actual_paths = {
        record["path"] for record in shipping_runtime_file_records(runtime)
    }
    if declared_paths != actual_paths:
        raise SystemExit(
            "direct package identity shipping runtime file inventory does not match payload"
        )
    return identity


def build_manifest(args: argparse.Namespace) -> dict[str, object]:
    package_root = args.package_root.resolve()
    runtime_relative = Path(getattr(args, "runtime_relative", "runtime_stage"))
    package_json_name = getattr(args, "package_json_name", "cycles_houdini.json")
    runtime = (package_root / runtime_relative).resolve()
    package_json = (package_root / package_json_name).resolve()
    if (
        runtime_relative.is_absolute()
        or Path(package_json_name).is_absolute()
        or not is_within(runtime, package_root)
        or not is_within(package_json, package_root)
    ):
        raise SystemExit("package paths must remain within package root")
    manifest_path = args.output.resolve()
    if manifest_path != (package_root / "package_manifest.json").resolve():
        raise SystemExit("manifest output must be package-root package_manifest.json")
    direct_identity_path = getattr(args, "direct_package_identity", None)
    is_direct = direct_identity_path is not None
    renderer_binary = (
        runtime / "houdini" / "dso" / "cycles_houdini_rop.dll"
        if is_direct
        else runtime / "hydra" / "hdCycles.dll"
    )
    discovery = runtime / "hydra" / "hdCyclesDiscovery.dll"
    artist_root = runtime / "houdini"
    required = (runtime, package_json, renderer_binary, artist_root)
    if not is_direct:
        required += (discovery,)
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise SystemExit(f"required package paths are missing: {missing}")
    if sha256(renderer_binary) != args.renderer_dll_sha256.upper():
        raise SystemExit("renderer DLL hash does not match the selected renderer DLL")
    control_commit = resolve_exact_git_commit(
        args.control_repo, args.control_commit, "control"
    )
    renderer_commit = resolve_exact_git_commit(
        args.renderer_repo, args.renderer_commit, "renderer"
    )
    if git(args.control_repo, "merge-base", "--is-ancestor", control_commit, "HEAD"):
        raise SystemExit("selected control commit is not an ancestor of the task checkout")

    direct_identity = None
    if direct_identity_path is not None:
        direct_identity = load_direct_package_identity(
            package_root,
            runtime,
            direct_identity_path,
            args.houdini_build,
            control_commit,
            renderer_commit,
            package_json,
        )

    files = inventory(package_root, {manifest_path})
    artist_prefix = f"{runtime_relative.as_posix().rstrip('/')}/houdini/"
    release_candidate = getattr(args, "release_candidate", False)
    manifest = {
        "schema_version": 1,
        "task": (
            "PRODUCTION-ALPHA-RELEASE-CANDIDATE-001"
            if release_candidate
            else "PRODUCTION-ALPHA-DIAGNOSTIC-PACKAGE-001"
        ),
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "claim": (
            "Production Alpha release candidate; Tyler Tier-0 acceptance pending"
            if release_candidate
            else "diagnostic package; not Production Alpha acceptance"
        ),
        "control": {
            "selected_commit": control_commit,
            "package_generation_head": git(args.control_repo, "rev-parse", "HEAD"),
        },
        "renderer": (
            {
                "selected_commit": renderer_commit,
                "direct_dso_path": renderer_binary.relative_to(runtime).as_posix(),
                "direct_dso_sha256": sha256(renderer_binary),
            }
            if is_direct
            else {
                "selected_commit": renderer_commit,
                "hdCycles_sha256": sha256(renderer_binary),
                "hdCyclesDiscovery_sha256": sha256(discovery),
            }
        ),
        "houdini_build": args.houdini_build,
        "runtime_stage": {"path": runtime_relative.as_posix()},
        "package_json": {
            "path": package_json.relative_to(package_root).as_posix(),
            "sha256": sha256(package_json),
        },
        "artist_tool_files": [
            item for item in files if str(item["path"]).startswith(artist_prefix)
        ],
        "files": files,
    }
    if direct_identity is not None:
        manifest.update(
            {
                "package_kind": "direct_exact_build",
                "hdk_abi": direct_identity["houdini"]["hdk_abi"],
                "direct_package_identity": direct_identity,
            }
        )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-root", type=Path, required=True)
    parser.add_argument("--control-repo", type=Path, required=True)
    parser.add_argument("--control-commit", required=True)
    parser.add_argument("--renderer-repo", type=Path, required=True)
    parser.add_argument("--renderer-commit", required=True)
    parser.add_argument("--renderer-dll-sha256", required=True)
    parser.add_argument("--houdini-build", required=True)
    parser.add_argument(
        "--direct-package-identity",
        type=Path,
        help=(
            "Hash-bound direct package identity inside --package-root. When set, "
            "the full Houdini build and HDK ABI must match exactly."
        ),
    )
    parser.add_argument("--package-json-name", default="cycles_houdini.json")
    parser.add_argument("--runtime-relative", default="runtime_stage")
    parser.add_argument("--release-candidate", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = build_manifest(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(
        f"PASS: manifested {len(manifest['files'])} package files at {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
