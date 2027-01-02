#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage a self-contained, build-identified native Houdini package."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from platform_layout import normalize_platform, plugin_paths, python_layout
from hda_catalog_binding import verify_catalog_hdas

from package_provenance import (
    HYDRA_RESOURCES,
    DISCOVERY_RESOURCES,
    HOUDINI_CONFIG,
    CATALOG_FILES,
    PACKAGE_MANIFEST,
    PLUGINS,
    SCHEMA_VERSION,
    STAGE,
    ProvenanceError,
    file_identity,
    git,
    relative_file,
    require_current_sources,
    require_matching_file,
    staged_paths,
    verify_build,
)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def reject_ngx_runtime(paths) -> None:
    """Public packages use the installed driver; SDK/NGX binaries are not approved."""
    for path in paths:
        name = path.name.lower()
        if "nvngx" in name or name.startswith("libnvidia-ngx"):
            raise ProvenanceError(f"NGX runtime redistribution is not approved for this package: {path}")


def cmake_paths(build_dir: Path) -> dict[str, Path]:
    paths = {}
    for line in (build_dir / "CMakeCache.txt").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and value and not value.endswith("-NOTFOUND"):
            paths[key.partition(":")[0]] = Path(value)
    return paths


def stage_houdini_assets(repo_root: Path, houdini_dir: Path, python_version: str = "3.11") -> None:
    dirs = {"otls", "python3.11libs", "toolbar", "python_panels", "config", "desktop",
            "help", "scenes", "viewer_states", "husdplugins"}
    descriptors = {"UsdRenderers.json", "MainMenuCommon.xml", "OPmenu.xml", "NetworkViewMenu.xml"}
    names = git(repo_root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "houdini")
    for name in names.split(b"\0"):
        if name:
            path = Path(os.fsdecode(name))
            relative = path.relative_to("houdini")
            if "__pycache__" in relative.parts or relative.suffix in {".pyc", ".pyo"}:
                continue
            if relative.parts[0] in dirs or relative.as_posix() in descriptors:
                source = repo_root / path
                if source.is_file():
                    target = Path(python_layout(python_version), *relative.parts[1:]) if relative.parts[0] == "python3.11libs" else relative
                    copy_file(source, houdini_dir / target)


def stage_catalog_config(repo_root: Path, payload: Path) -> None:
    """Publish the verified native catalog in Houdini's artist config directory.

    Sdr discovery retains its own identical resource copy. Source authoring uses
    src/hdCycles/resources; packaged node_catalog resolves hpath/config first.
    """
    for name in CATALOG_FILES:
        source = repo_root / "src/hdCycles/resources" / name
        discovery = payload / DISCOVERY_RESOURCES / name
        require_matching_file(discovery, file_identity(source))
        target = payload / HOUDINI_CONFIG / name
        copy_file(discovery, target)
        require_matching_file(target, file_identity(discovery))


def stage_runtime(
    repo_root: Path,
    out_dir: Path,
    deps_provider: Path,
    runtime_bin_source: Path,
    precompiled_root: Path | None,
    osl_root: Path,
    platform: str = "windows",
    engine_source_dir: Path | None = None,
) -> None:
    bin_dir = out_dir / STAGE / "bin"
    platform = normalize_platform(platform)
    patterns = {"windows": ("*.dll",), "linux": ("*.so", "*.so.*"),
                "macos": ("*.dylib",)}[platform]
    runtime_libraries = sorted({path for pattern in patterns for path in runtime_bin_source.glob(pattern)})
    reject_ngx_runtime(runtime_libraries)
    if not runtime_libraries:
        raise ProvenanceError(f"Runtime dependency directory contains no {platform} shared libraries: {runtime_bin_source}")
    for library in runtime_libraries:
        copy_file(library, bin_dir / library.name)

    if platform != "windows":
        # Copy each native dependency provider's runtime names, including versioned
        # SONAME files. Resolve symlinks into payload bytes for the ZIP manifest.
        for root in (deps_provider, osl_root):
            for directory in (root / "lib", root / "lib64", *root.glob("*/lib"), *root.glob("*/lib64")):
                for pattern in patterns:
                    for library in sorted(directory.glob(pattern)):
                        copy_file(library, bin_dir / library.name)
        for name in ("oslc", "oslinfo"):
            source = osl_root / "bin" / name
            if source.is_file():
                copy_file(source, bin_dir / name)

    if platform == "windows":
        # Prefer the DLLs from the configured shader provider over copies in the
        # supporting transitive runtime bundle.
        shader_dependencies = {
            "OpenImageIO": ("OpenImageIO.dll", "OpenImageIO_Util.dll"),
            "openexr": ("OpenEXR.dll", "OpenEXRCore.dll", "OpenEXRUtil.dll", "Iex.dll", "IlmThread.dll"),
            "imath": ("imath.dll",),
            "openjph": ("openjph.0.25.dll",),
            "aom": ("aom.dll",),
        }
        for library, names in shader_dependencies.items():
            for name in names:
                dll = deps_provider / library / "bin" / name
                if dll.is_file():
                    copy_file(dll, bin_dir / name)

        if precompiled_root is not None:
            epoxy = precompiled_root / "epoxy" / "bin" / "epoxy-0.dll"
            if epoxy.is_file():
                copy_file(epoxy, bin_dir / epoxy.name)

        for name in ("oslexec.dll", "oslquery.dll", "oslnoise.dll", "oslcomp.dll", "oslc.exe", "oslinfo.exe"):
            source = osl_root / "bin" / name
            if source.is_file():
                copy_file(source, bin_dir / name)

    engine_shaders = (engine_source_dir or repo_root / "third_party/cycles") / "src/kernel/osl/shaders"
    for headers in (osl_root / "share" / "OSL" / "shaders", engine_shaders):
        for header in sorted(headers.glob("*.h")):
            for target in (f"{STAGE}/osl", f"{STAGE}/shader", f"{HYDRA_RESOURCES}/shader"):
                copy_file(header, out_dir / target / header.name)


def stage_plugin_descriptors(out_dir: Path, platform: str = "windows", usd_version: int = 2505) -> None:
    suffix = Path(plugin_paths(platform)["hdCycles"]).suffix
    for relative in (f"{STAGE}/hdCycles", f"{STAGE}/sdrCycles"):
        write_json(out_dir / relative / "plugInfo.json", {"Includes": ["*/resources/"]})

    for name, types, relative in (
        ("hdCycles", {
            "HdCyclesPlugin": {"bases": ["HdRendererPlugin"], "displayName": "Cycles", "priority": 0},
            "HdCyclesSceneIndexPlugin": {"bases": ["HdSceneIndexPlugin"], "loadWithRenderer": "Cycles", "priority": 0},
        }, HYDRA_RESOURCES),
        ("sdrCycles", {
            "SdrCyclesDiscoveryPlugin": {"bases": ["SdrDiscoveryPlugin" if usd_version >= 2605 else "NdrDiscoveryPlugin"]},
        }, f"{STAGE}/sdrCycles/sdrCycles/resources"),
    ):
        write_json(out_dir / relative / "plugInfo.json", {"Plugins": [{
            "Info": {"Types": types},
            "LibraryPath": f"../{name}{suffix}",
            "Name": name,
            "ResourcePath": "resources",
            "Root": "..",
            "Type": "library",
        }]})


def stage_package_descriptor(repo_root: Path, out_dir: Path, build: dict) -> None:
    descriptor = json.loads((repo_root / "houdini/packages/cycles.json").read_text(encoding="utf-8"))
    version = build["houdini_version"]
    if not version or any(char not in "0123456789." for char in version):
        raise ProvenanceError("Build receipt lacks an exact Houdini SDK version")
    descriptor["enable"] = f"$HOUDINI_VERSION == '{version}'"
    platform = normalize_platform(build.get("platform", "windows"))
    python_dir = python_layout(build.get("python_version", "3.11"))
    for entry in descriptor.get("env", []):
        if "PYTHONPATH" in entry:
            entry["PYTHONPATH"]["value"] = f"$HOUDINI_PACKAGE_PATH/{STAGE}/houdini/{python_dir}"
        if "CYCLES_OSL_PATH" in entry and platform != "windows":
            entry["CYCLES_OSL_PATH"]["value"] = entry["CYCLES_OSL_PATH"]["value"].replace(";", ":")
        if "HOUDINI_MENU_PATH" in entry and platform != "windows":
            entry["HOUDINI_MENU_PATH"] = entry["HOUDINI_MENU_PATH"].replace(";", ":")
    if platform != "windows":
        variable = "DYLD_LIBRARY_PATH" if platform == "macos" else "LD_LIBRARY_PATH"
        descriptor.setdefault("env", []).append({variable: {"method": "prepend", "value": f"$HOUDINI_PACKAGE_PATH/{STAGE}/bin"}})
    write_json(out_dir / "cycles.json", descriptor)


def stage(
    repo_root: Path,
    build_dir: Path,
    out_dir: Path,
    deps_provider: Path | None = None,
    runtime_bin_source: Path | None = None,
) -> dict:
    repo_root, build_dir, out_dir = repo_root.resolve(), build_dir.resolve(), out_dir.resolve()
    build, compiled_entries = verify_build(repo_root, build_dir)
    source_hdas = verify_catalog_hdas(repo_root, repo_root / "houdini", build["houdini_version"])
    paths = cmake_paths(build_dir)
    platform = normalize_platform(build.get("platform", "windows"))
    python_version = build.get("python_version", "3.11")
    python_layout(python_version)
    deps_provider = deps_provider or paths.get("HOUDINI_CYCLES_SHADER_DEPS_DIR")
    if deps_provider is None and (oiio_root := paths.get("OPENIMAGEIO_ROOT_DIR")) is not None:
        deps_provider = oiio_root.parent
    if deps_provider is None or not deps_provider.is_dir():
        raise ProvenanceError("Set HOUDINI_CYCLES_SHADER_DEPS_DIR when configuring or pass --deps-provider.")
    runtime_bin_source = runtime_bin_source or paths.get("HOUDINI_CYCLES_RUNTIME_BIN_DIR")
    if runtime_bin_source is None or not runtime_bin_source.is_dir():
        raise ProvenanceError("Set HOUDINI_CYCLES_RUNTIME_BIN_DIR when configuring or pass --runtime-bin-source.")
    osl_root = paths.get("OSL_ROOT_DIR", deps_provider / "osl")
    precompiled_root = paths.get("CYCLES_PRECOMPILED_LIBRARIES_DIR")
    inputs = (repo_root, build_dir, deps_provider, runtime_bin_source, osl_root, precompiled_root)
    if any(path is not None and path.resolve().is_relative_to(out_dir) for path in inputs):
        raise ProvenanceError(f"Cannot stage over a package input directory: {out_dir}")

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".cycles-stage-", dir=out_dir.parent) as temp_dir:
        payload = Path(temp_dir) / "payload"
        for relative, artifact in compiled_entries.items():
            target = relative_file(payload, relative)
            copy_file(relative_file(build_dir, artifact["build_path"]), target)
            require_matching_file(target, artifact)

        stage_plugin_descriptors(payload, platform, build.get("usd_version", 2505))
        stage_houdini_assets(repo_root, payload / STAGE / "houdini", python_version)
        stage_catalog_config(repo_root, payload)
        if verify_catalog_hdas(repo_root, payload / STAGE / "houdini", build["houdini_version"]) != source_hdas:
            raise ProvenanceError("Source HDA generation identity changed while staging")
        stage_runtime(repo_root, payload, deps_provider, runtime_bin_source, precompiled_root, osl_root, platform, Path(build["engine_source_dir"]) if "engine_source_dir" in build else None)
        stage_package_descriptor(repo_root, payload, build)
        notices = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.txt")
        for name in notices:
            copy_file(repo_root / name, payload / "cycles" / name)
        license_files = git(repo_root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "docs/licenses")
        for name in license_files.split(b"\0"):
            if name:
                source = repo_root / Path(os.fsdecode(name))
                if source.is_file():
                    copy_file(source, payload / "cycles/licenses" / source.relative_to(repo_root / "docs/licenses"))

        payload_files = staged_paths(payload)
        reject_ngx_runtime(payload_files.values())
        files = {relative: file_identity(path) for relative, path in payload_files.items()}
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "build": build,
            "files": files,
            "cycles_json_sha256": files["cycles.json"]["sha256"],
            "license_sha256": files["cycles/LICENSE"]["sha256"],
            "notice_sha256": files["cycles/NOTICE"]["sha256"],
            "third_party_notices_sha256": files["cycles/THIRD_PARTY_NOTICES.txt"]["sha256"],
            **{f"{name}_binary_sha256": files[path]["sha256"] for name, path in plugin_paths(platform).items()},
            **({f"{name}_dll_sha256": files[path]["sha256"] for name, path in PLUGINS.items()} if platform == "windows" else {}),
            "staged_runtime_libraries": sorted(path.name for path in (payload / STAGE / "bin").glob("*")),
            "staged_kernels": [Path(path).name for path in compiled_entries if path.startswith(f"{STAGE}/lib/")],
            "staged_dep_dlls": sorted(path.name for path in (payload / STAGE / "bin").glob("*.dll")),
        }
        write_json(payload / PACKAGE_MANIFEST, manifest)
        require_current_sources(repo_root, build)

        backup = Path(temp_dir) / "previous"
        if out_dir.exists():
            out_dir.rename(backup)
        try:
            payload.rename(out_dir)
        except OSError:
            if backup.exists():
                backup.rename(out_dir)
            raise
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--deps-provider", type=Path)
    parser.add_argument("--runtime-bin-source", type=Path)
    args = parser.parse_args()
    try:
        manifest = stage(args.repo_root, args.build_dir, args.out_dir, args.deps_provider, args.runtime_bin_source)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
