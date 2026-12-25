#!/usr/bin/env python3
"""Build a deterministic, hash-manifested Cycles for Houdini installer ZIP."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
import zipfile
from pathlib import Path


ZIP_TIMESTAMP = (2026, 1, 1, 0, 0, 0)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def verified_package_files(package_root: Path) -> list[tuple[str, Path]]:
    manifest_path = package_root / "package_manifest.json"
    required = (
        package_root / "cycles_houdini.json",
        package_root / "cycles_houdini",
        manifest_path,
    )
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise SystemExit(f"required package paths are missing: {missing}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise SystemExit("package_manifest.json has no files array")

    files: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for entry in entries:
        relative = str(entry.get("path", ""))
        path = package_root / relative
        if (
            not relative
            or relative in seen
            or Path(relative).is_absolute()
            or ".." in Path(relative).parts
            or not path.is_file()
        ):
            raise SystemExit(f"invalid package manifest path: {relative!r}")
        try:
            path.resolve().relative_to(package_root.resolve())
        except ValueError:
            raise SystemExit(f"package manifest path escapes package root: {relative}")
        if path.stat().st_size != entry.get("bytes") or sha256(path) != str(
            entry.get("sha256", "")
        ).upper():
            raise SystemExit(f"package manifest mismatch: {relative}")
        seen.add(relative)
        files.append((relative, path))

    actual = {
        path.relative_to(package_root).as_posix()
        for path in package_root.rglob("*")
        if path.is_file() and path != manifest_path
    }
    if actual != seen:
        missing_from_manifest = sorted(actual - seen)
        missing_from_package = sorted(seen - actual)
        raise SystemExit(
            "package manifest inventory mismatch: "
            f"unmanifested={missing_from_manifest}, missing={missing_from_package}"
        )
    files.append(("package_manifest.json", manifest_path))
    return sorted(files)


def write_member(archive: zipfile.ZipFile, name: str, source: Path | bytes) -> None:
    info = zipfile.ZipInfo(name, ZIP_TIMESTAMP)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    with archive.open(info, "w") as target:
        if isinstance(source, bytes):
            target.write(source)
        else:
            with source.open("rb") as handle:
                shutil.copyfileobj(handle, target, length=1024 * 1024)


def build_installer(
    package_root: Path,
    guide: Path,
    install_script: Path,
    output: Path,
) -> None:
    package_root = package_root.resolve()
    guide = guide.resolve()
    install_script = install_script.resolve()
    output = output.resolve()
    if output.exists():
        raise SystemExit(f"refusing to overwrite existing archive: {output}")
    if not guide.is_file():
        raise SystemExit(f"install guide is missing: {guide}")
    if not install_script.is_file():
        raise SystemExit(f"install script is missing: {install_script}")

    payload = verified_package_files(package_root)
    payload.append(("README.md", guide))
    payload.append(("install_cycles_houdini.ps1", install_script))
    payload.sort()
    manifest = "".join(
        f"{sha256(path)}  {name}\n" for name, path in payload
    ).encode("utf-8")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=f"{output.stem}.", suffix=".tmp", dir=output.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
    try:
        with zipfile.ZipFile(
            temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            for name, path in payload:
                write_member(archive, name, path)
            write_member(archive, "MANIFEST.sha256", manifest)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)

    output.with_suffix(output.suffix + ".sha256").write_text(
        f"{sha256(output)}  {output.name}\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-root", type=Path, required=True)
    parser.add_argument("--install-guide", type=Path, required=True)
    parser.add_argument("--install-script", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build_installer(
        args.package_root,
        args.install_guide,
        args.install_script,
        args.output,
    )
    print(f"PASS: {args.output} ({args.output.stat().st_size} bytes, {sha256(args.output)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
