#!/usr/bin/env python3
"""Generate a Houdini package JSON for an existing staged Cycles delegate layout.

The package helper validates the artifact-local layout it is asked to advertise.
It does not inspect or certify whether a prior `cmake --install --prefix`
invocation fully remapped upstream absolute Hydra install destinations.
"""
from __future__ import annotations
import argparse
from collections import deque
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
import sys

PACKAGE_TOOL_DIR = Path(__file__).resolve().parent
if str(PACKAGE_TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_TOOL_DIR))

from validate_runtime_dll_closure import (
    default_entrypoints,
    dll_index,
    imported_dlls,
    is_system_import,
    validate as validate_runtime_dll_closure,
)


HYDRA_RUNTIME_CANDIDATES = (
    ("PXR_PLUGINPATH_NAME", ("hydra",)),
    ("PXR_PLUGINPATH_NAME", ("usd_plugins", "hydra")),
)
DLL_PATH_CANDIDATES = (
    ("PATH", ("bin",)),
    ("PATH", ()),
)
ARTIST_TOOLS_SOURCE = Path(__file__).resolve().parents[2] / "houdini"
SHADER_RESOURCES = ARTIST_TOOLS_SOURCE.parent / "src" / "hdCycles" / "resources"
DEPENDENCY_FAMILY_DLLS = {
    ("OpenImageIO", "bin"): ("OpenImageIO.dll", "OpenImageIO_Util.dll"),
    ("openexr", "bin"): ("OpenEXR.dll", "OpenEXRCore.dll", "OpenEXRUtil.dll", "Iex.dll", "IlmThread.dll"),
    ("imath", "bin"): ("imath.dll",),
    ("opencolorio", "bin"): ("OpenColorIO_2_5.dll",),
    ("tbb", "bin"): ("tbb12.dll",),
    ("aom", "bin"): ("aom.dll",),
    ("openjph", "bin"): ("openjph.0.25.dll",),
}
EXACT_HOUDINI_BUILDS = frozenset({"20.5.278", "21.0.440"})
DIRECT_PACKAGE_IDENTITY_SCHEMA = "cycles_houdini.direct_package_identity.v1"
DIRECT_PACKAGE_IDENTITY_NAME = "direct_package_identity.json"
REQUIRED_DIRECT_GPU_KERNELS = (
    "kernel_sm_89.cubin.zst",
    "kernel_optix.ptx.zst",
    "kernel_optix_shader_raytrace.ptx.zst",
)
ZSTD_FRAME_MAGIC = b"\x28\xb5\x2f\xfd"
DIRECT_HDA_NAMES = (
    "cycles_direct_render_setup.hda",
    "cycles_direct_render_target.hda",
    "cycles_direct_light.hda",
)
NODE_CATALOG_NAMES = (
    "cycles_node_catalog.json",
    "cycles_node_ui_annotations.json",
    "cycles_shader_nodes_manifest.json",
)
MIN_WINDOWS_DLL_BYTES = 1024
FORBIDDEN_PACKAGED_SCENE_PATH_MARKERS = (
    b"c:/users/",
    b"c:\\users\\",
    b"c:/tmp/",
    b"c:\\tmp\\",
    b"/worktrees/",
    b"\\worktrees\\",
    b".tmp/task",
    b"task206_portable",
    b"task207_structural_prefs",
)


def path_contains(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def reject_overlapping_portable_roots(install_root: Path, bundle_dir: Path) -> None:
    install_root = install_root.resolve()
    bundle_dir = bundle_dir.resolve()
    if path_contains(install_root, bundle_dir) or path_contains(bundle_dir, install_root):
        raise SystemExit(
            "portable bundle directory must not overlap install root: "
            f"install_root={install_root}, bundle_dir={bundle_dir}"
        )


def add_env(env: list[dict[str, dict[str, str]]], name: str, value: Path | str, method: str) -> None:
    env.append({name: {"method": method, "value": str(value)}})


def append_env(env: list[dict[str, dict[str, str]]], name: str, value: Path | str) -> None:
    add_env(env, name, value, "append")


def prepend_env(env: list[dict[str, dict[str, str]]], name: str, value: Path | str) -> None:
    add_env(env, name, value, "prepend")


def set_env(env: list[dict[str, dict[str, str]]], name: str, value: Path | str) -> None:
    add_env(env, name, value, "set")


def staged_runtime_paths(install_root: Path, *, require_hydra: bool = True) -> dict[str, Path]:
    paths: dict[str, Path] = {"install root": install_root}
    if require_hydra:
        hydra_root = next(
            (
                install_root.joinpath(*parts)
                for _, parts in HYDRA_RUNTIME_CANDIDATES
                if (install_root.joinpath(*parts) / "hdCycles.dll").is_file()
            ),
            next(
                (
                    install_root.joinpath(*parts)
                    for _, parts in HYDRA_RUNTIME_CANDIDATES
                    if install_root.joinpath(*parts).is_dir()
                ),
                install_root / "usd_plugins" / "hydra",
            ),
        )
        paths["PXR_PLUGINPATH_NAME"] = hydra_root
    dll_root = next(
        (
            install_root.joinpath(*parts)
            for _, parts in DLL_PATH_CANDIDATES
            if any(install_root.joinpath(*parts).glob("*.dll"))
        ),
        install_root / "bin",
    )
    paths["PATH"] = dll_root
    return paths


def validate_staged_runtime(
    install_root: Path, *, require_hydra: bool = True
) -> dict[str, Path]:
    paths = staged_runtime_paths(install_root, require_hydra=require_hydra)
    missing = [(label, path) for label, path in paths.items() if not path.is_dir()]
    bin_root = paths["PATH"]
    if not missing and not any(bin_root.glob("*.dll")):
        missing.append(("PATH dependency DLL payload", bin_root / "*.dll"))
    hydra_root = paths.get("PXR_PLUGINPATH_NAME")
    if (
        require_hydra
        and not missing
        and hydra_root is not None
        and not (hydra_root / "hdCycles.dll").is_file()
    ):
        missing.append(("PXR_PLUGINPATH_NAME hdCycles.dll", hydra_root / "hdCycles.dll"))
    if missing:
        hydra_candidates = ", ".join(str(install_root.joinpath(*parts)) for _, parts in HYDRA_RUNTIME_CANDIDATES)
        dll_candidates = ", ".join(str(install_root.joinpath(*parts)) for _, parts in DLL_PATH_CANDIDATES)
        lines = [
            "staged runtime is not ready; required paths are missing:",
            *[f"- {label}: {path}" for label, path in missing],
            "Expected contract: --install-root points at an existing artifact-local "
            "staged runtime containing a non-empty DLL PATH payload"
            + (
                " and package-local hydra/hdCycles.dll or usd_plugins/hydra/hdCycles.dll."
                if require_hydra
                else "."
            ),
            *([f"Hydra candidates: {hydra_candidates}"] if require_hydra else []),
            f"PATH candidates: {dll_candidates}",
            "Next action: build or restage the runtime into an artifact-local staging "
            "root, then rerun this helper. Do not use the repo-local ./install tree "
            "unless those required paths really exist.",
        ]
        raise SystemExit("\n".join(lines))
    return paths


def validate_direct_gpu_kernels(install_root: Path) -> list[Path]:
    """Require install-to-render CUDA/OptiX kernels for the supported RTX architecture."""
    lib_root = install_root / "lib"
    invalid: list[str] = []
    kernels: list[Path] = []
    for name in REQUIRED_DIRECT_GPU_KERNELS:
        path = lib_root / name
        if not path.is_file():
            invalid.append(f"missing: {path}")
            continue
        with path.open("rb") as handle:
            magic = handle.read(len(ZSTD_FRAME_MAGIC))
        if magic != ZSTD_FRAME_MAGIC:
            invalid.append(f"invalid zstd payload: {path}")
            continue
        kernels.append(path)
    if invalid:
        raise SystemExit(
            "exact direct package requires prebuilt CUDA/OptiX kernels so first render does "
            "not require nvcc, MSVC, or an OptiX SDK:\n- " + "\n- ".join(invalid)
        )
    return kernels


def stage_direct_gpu_kernels(install_root: Path) -> list[Path]:
    """Promote CMake-installed GPU kernels into the direct runtime lookup root."""
    source_root = install_root / "hdCycles" / "resources" / "lib"
    destination_root = install_root / "lib"
    if all((destination_root / name).is_file() for name in REQUIRED_DIRECT_GPU_KERNELS):
        return validate_direct_gpu_kernels(install_root)
    missing = [
        source_root / name
        for name in REQUIRED_DIRECT_GPU_KERNELS
        if not (source_root / name).is_file()
    ]
    if missing:
        raise SystemExit(
            "CMake install is missing required prebuilt CUDA/OptiX kernels:\n- "
            + "\n- ".join(str(path) for path in missing)
        )
    destination_root.mkdir(parents=True, exist_ok=True)
    for name in REQUIRED_DIRECT_GPU_KERNELS:
        shutil.copy2(source_root / name, destination_root / name)
    return validate_direct_gpu_kernels(install_root)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def require_exact_direct_houdini_identity(houdini_build: str, hdk_abi: str) -> None:
    """Reject series-only and cross-build direct package requests."""
    if houdini_build not in EXACT_HOUDINI_BUILDS:
        supported = ", ".join(sorted(EXACT_HOUDINI_BUILDS))
        raise SystemExit(
            "exact direct package requires an exact supported Houdini build "
            f"({supported}), got {houdini_build!r}"
        )
    if hdk_abi != houdini_build:
        raise SystemExit(
            "exact direct package HDK ABI must match its Houdini build: "
            f"houdini_build={houdini_build!r}, hdk_abi={hdk_abi!r}"
        )


def resolve_exact_git_commit(repo: Path, commit: str, label: str) -> str:
    if len(commit) != 40 or any(char not in "0123456789abcdefABCDEF" for char in commit):
        raise SystemExit(f"exact direct package requires a full {label} commit")
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", f"{commit}^{{commit}}"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        raise SystemExit(f"exact direct package requires a {label} commit object")
    resolved = result.stdout.strip()
    object_type = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-t", commit],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if object_type.returncode or object_type.stdout.strip() != "commit":
        raise SystemExit(f"exact direct package requires a {label} commit object")
    if resolved.casefold() != commit.casefold():
        raise SystemExit(f"exact direct package {label} commit did not resolve exactly")
    return resolved


def _hash_record(path: Path, root: Path) -> dict[str, str]:
    return {"path": path.relative_to(root).as_posix(), "sha256": sha256(path)}


def _required_hash_records(root: Path, relative_paths: tuple[Path, ...]) -> dict[str, dict[str, str]]:
    records: dict[str, dict[str, str]] = {}
    for relative_path in relative_paths:
        path = root / relative_path
        if not path.is_file():
            raise SystemExit(f"exact direct package payload is missing: {relative_path.as_posix()}")
        records[path.name] = _hash_record(path, root)
    return records


def _hash_file_tree(root: Path, relative_root: Path) -> list[dict[str, str]]:
    path = root / relative_root
    if not path.is_dir():
        raise SystemExit(f"exact direct package payload is missing: {relative_root.as_posix()}")
    return [_hash_record(item, root) for item in sorted(path.rglob("*")) if item.is_file()]


IDENTITY_EXCLUDED_RUNTIME_DIRECTORY_NAMES = frozenset({"backup", "__pycache__"})
IDENTITY_EXCLUDED_RUNTIME_SUFFIXES = frozenset({".pyc", ".pyo"})


def is_identity_shipping_file(path: Path, runtime_root: Path) -> bool:
    """Return whether a staged file is payload rather than a copied cache/backup."""
    relative = path.relative_to(runtime_root)
    return (
        path.is_file()
        and path.suffix.casefold() not in IDENTITY_EXCLUDED_RUNTIME_SUFFIXES
        and not any(
            part.casefold() in IDENTITY_EXCLUDED_RUNTIME_DIRECTORY_NAMES
            for part in relative.parts[:-1]
        )
    )


def shipping_runtime_file_records(runtime_root: Path) -> list[dict[str, str]]:
    """Hash every shipping runtime file under the explicit cache/backup policy."""
    return [
        _hash_record(path, runtime_root)
        for path in sorted(runtime_root.rglob("*"))
        if is_identity_shipping_file(path, runtime_root)
    ]


def write_direct_package_identity(
    package_root: Path,
    runtime_root: Path,
    houdini_build: str,
    hdk_abi: str,
    hydra_root: Path | None,
    control_commit: str,
    renderer_commit: str,
    descriptor: Path,
    runtime_closure_report: Path,
) -> Path:
    """Write hash-bound identity for one portable direct package build."""
    if hydra_root is not None:
        discovery = hydra_root / "hdCyclesDiscovery.dll"
        if not discovery.is_file():
            raise SystemExit(
                "compatibility package payload is missing: "
                f"{discovery.relative_to(runtime_root).as_posix()}"
            )
    hpath_root = runtime_root / "houdini"
    direct_hdas = _required_hash_records(
        runtime_root,
        tuple(Path("houdini") / "otls" / name for name in DIRECT_HDA_NAMES),
    )
    node_catalog = _required_hash_records(
        runtime_root,
        tuple(Path("houdini") / "config" / name for name in NODE_CATALOG_NAMES),
    )
    scripts = _hash_file_tree(runtime_root, Path("houdini") / "scripts")
    artist_assets = [
        _hash_record(path, runtime_root)
        for path in sorted(hpath_root.rglob("*"))
        if path.is_file()
        and not path.is_relative_to(hpath_root / "scripts")
        and not path.is_relative_to(hpath_root / "otls")
    ]
    runtime_dlls = [
        _hash_record(path, runtime_root)
        for path in sorted(runtime_root.rglob("*.dll"))
    ]
    if not runtime_dlls:
        raise SystemExit("exact direct package requires at least one runtime DLL")
    identity = {
        "schema": DIRECT_PACKAGE_IDENTITY_SCHEMA,
        "houdini": {"build": houdini_build, "hdk_abi": hdk_abi},
        "control": {"selected_commit": control_commit},
        "renderer": {"selected_commit": renderer_commit},
        "package_descriptor": {
            "path": descriptor.relative_to(package_root).as_posix(),
            "sha256": sha256(descriptor),
        },
        "runtime_dll_closure": {
            "path": runtime_closure_report.relative_to(package_root).as_posix(),
            "sha256": sha256(runtime_closure_report),
            "status": "PASS",
        },
        "direct_hdas": direct_hdas,
        "node_catalog": node_catalog,
        "scripts": scripts,
        "artist_assets": artist_assets,
        "runtime_dlls": runtime_dlls,
        "shipping_files": shipping_runtime_file_records(runtime_root),
    }
    identity_path = package_root / DIRECT_PACKAGE_IDENTITY_NAME
    identity_path.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
    return identity_path


def paired_debug_runtime_dlls(runtime_root: Path) -> list[Path]:
    dlls = {path.name.lower(): path for path in runtime_root.glob("*.dll")}
    debug: list[Path] = []
    for name, path in dlls.items():
        release_name: str | None = None
        if "-gyd-" in name:
            release_name = name.replace("-gyd-", "-")
        elif name.endswith("_debug.dll"):
            release_name = f"{name[:-10]}.dll"
        elif name.endswith("_d.dll"):
            release_name = f"{name[:-6]}.dll"
        elif "_d_" in name:
            prefix, version = name.rsplit("_d_", 1)
            if version.endswith(".dll") and all(part.isdigit() for part in version[:-4].split("_")):
                release_name = f"{prefix}_{version}"
        elif name == "pi_win_proxy_loaderd.dll":
            release_name = "pi_win_proxy_loader.dll"
        elif name.startswith("sycl") and name.endswith("d.dll") and name[4:-5].isdigit():
            release_name = f"{name[:-5]}.dll"
        if release_name in dlls:
            debug.append(path)
    return sorted(debug, key=lambda item: item.name.lower())


def dependency_family_sources(dependency_root: Path) -> list[tuple[Path, str]]:
    records: list[tuple[Path, str]] = []
    missing: list[Path] = []
    invalid: list[str] = []
    for parts, names in DEPENDENCY_FAMILY_DLLS.items():
        directory = dependency_root.joinpath(*parts)
        for name in names:
            source = directory / name
            if source.is_file():
                size = source.stat().st_size
                with source.open("rb") as handle:
                    magic = handle.read(2)
                if size < MIN_WINDOWS_DLL_BYTES or magic != b"MZ":
                    invalid.append(f"{source} (bytes={size}, magic={magic!r})")
                else:
                    records.append((source, name))
            else:
                missing.append(source)
    if missing or invalid:
        lines = [
            "dependency family root is incomplete; required DLLs are missing or invalid:",
            *[f"- {path}" for path in missing],
            *[f"- {details}" for details in invalid],
            "Expected one coherent Cycles dependency root containing the complete OIIO runtime family.",
            "Each staged DLL must be a non-placeholder Windows PE payload.",
        ]
        raise SystemExit("\n".join(lines))
    return records


def stage_dependency_family(
    install_root: Path,
    dependency_root: Path,
    manifest_path: Path,
    dependency_family_label: str,
) -> Path:
    """Copy the coherent OIIO ABI family and its transitive runtimes into install_root/bin."""
    bin_root = install_root / "bin"
    bin_root.mkdir(parents=True, exist_ok=True)
    staged: list[dict[str, str | int]] = []
    for source, name in dependency_family_sources(dependency_root):
        destination = bin_root / name
        shutil.copy2(source, destination)
        staged.append(
            {
                "name": name,
                "source": source.relative_to(dependency_root).as_posix(),
                "destination": destination.relative_to(install_root).as_posix(),
                "bytes": destination.stat().st_size,
                "sha256": sha256(destination),
            }
        )
    manifest = {
        "schema": "hdcycles.dependency_family_manifest.v2",
        "claim": f"{dependency_family_label} dependency family staged atomically",
        "install_root": ".",
        "dependency_root": "<external-dependency-root>",
        "dlls": staged,
        "limitations": [
            "Dependency staging only proves the package carries one requested ABI family.",
            "Runtime plugin loading, renderer discovery, viewport pixels, and render correctness require separate probes.",
        ],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest_path


def stage_emitted_path_runtime_closure(
    install_root: Path, houdini_bin_dir: Path, manifest_path: Path
) -> Path:
    """Copy every non-host transitive runtime into the package-emitted bin PATH."""
    install_root = install_root.resolve()
    houdini_bin_dir = houdini_bin_dir.resolve()
    bin_root = install_root / "bin"
    bin_root.mkdir(parents=True, exist_ok=True)
    entrypoints = default_entrypoints(install_root)
    if not entrypoints:
        raise SystemExit("runtime closure staging requires at least one plugin DLL entrypoint")

    runtime_dirs = [
        install_root / "houdini" / "dso",
        install_root / "usd_plugins" / "hydra",
        install_root / "hydra",
        bin_root,
    ]
    runtime_dlls = dll_index(runtime_dirs)
    source_dlls = dll_index([install_root])
    host_dlls = dll_index([houdini_bin_dir])
    queue: deque[Path] = deque(entrypoints)
    visited: set[str] = set()
    copied: list[dict[str, str | int]] = []
    host_provided: set[str] = set()
    missing: list[dict[str, str]] = []

    while queue:
        current = queue.popleft().resolve()
        key = str(current).casefold()
        if key in visited:
            continue
        visited.add(key)
        try:
            imports = imported_dlls(current)
        except ValueError as exc:
            raise SystemExit(f"runtime closure staging could not parse {current}: {exc}") from exc
        for name in imports:
            lower = name.casefold()
            if is_system_import(lower):
                continue
            if lower in runtime_dlls:
                queue.append(runtime_dlls[lower])
                continue
            if lower in host_dlls:
                host_provided.add(name)
                continue
            source = source_dlls.get(lower)
            if source is None:
                missing.append({"image": current.name, "name": name})
                continue
            destination = bin_root / source.name
            shutil.copy2(source, destination)
            runtime_dlls[lower] = destination.resolve()
            queue.append(destination)
            copied.append(
                {
                    "name": destination.name,
                    "source": source.relative_to(install_root).as_posix(),
                    "destination": destination.relative_to(install_root).as_posix(),
                    "bytes": destination.stat().st_size,
                    "sha256": sha256(destination),
                }
            )

    if missing:
        details = "\n".join(
            f"- {record['image']} -> {record['name']}" for record in missing
        )
        raise SystemExit(
            "runtime closure staging could not resolve dependencies on the emitted package PATH:\n"
            + details
        )

    manifest = {
        "schema": "cycles_houdini.runtime_search_path_manifest.v1",
        "emitted_path": "bin",
        "entrypoints": [path.relative_to(install_root).as_posix() for path in entrypoints],
        "copied": copied,
        "host_provided": sorted(host_provided, key=str.casefold),
        "status": "PASS",
        "limitations": [
            "This proves offline import closure staging only; live Houdini discovery and rendering are separate gates."
        ],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def require_optional_output(output: str | None) -> Path:
    if not output:
        raise SystemExit("--output is required unless --check-only is used")
    return Path(output)


def portable_runtime_value(name: str, relative_path: str = "") -> str:
    root = f"$HOUDINI_PACKAGE_PATH/{name}/runtime_stage"
    return f"{root}/{relative_path}" if relative_path else root


def package_runtime_value(
    path: Path,
    install_root: Path,
    portable_name: str | None,
) -> str:
    if portable_name is None:
        return str(path)
    relative_path = _houdini_root_relative_path(path, install_root)
    return portable_runtime_value(
        portable_name,
        "" if relative_path == "." else relative_path,
    )


def _houdini_root_relative_path(path: Path, install_root: Path) -> str:
    return path.relative_to(install_root).as_posix()


def rewrite_usd_renderers_config(hpath_root: Path, install_root: Path, hydra_root: Path) -> Path:
    """Patch copied SceneViewer renderer metadata for the actual staged DLL layout."""
    renderer_config_path = hpath_root / "UsdRenderers.json"
    renderer_config = json.loads(renderer_config_path.read_text(encoding="utf-8"))
    hdcycles_dll = "$CYCLES_HOUDINI_ROOT/" + _houdini_root_relative_path(
        hydra_root / "hdCycles.dll",
        install_root,
    )
    for config in renderer_config.values():
        if isinstance(config, dict) and "preloadlibraries" in config:
            config["preloadlibraries"] = [hdcycles_dll]
    renderer_config_path.write_text(json.dumps(renderer_config, indent=2) + "\n", encoding="utf-8")
    return renderer_config_path


def validate_artist_tools_shader_catalog(artist_tools_root: Path) -> dict[str, object]:
    """Fail closed when catalog, annotations, manifest, and HDA do not agree."""
    source_layout = artist_tools_root == ARTIST_TOOLS_SOURCE
    python_root = artist_tools_root / ("python3.11libs" if source_layout else "scripts/python")
    resources = SHADER_RESOURCES if source_layout else artist_tools_root / "config"
    if str(python_root) not in sys.path:
        sys.path.insert(0, str(python_root))
    try:
        from cycles_houdini import node_catalog

        catalog = node_catalog.load_catalog(resources / "cycles_node_catalog.json")
        node_catalog.load_ui_annotations(
            catalog, resources / "cycles_node_ui_annotations.json"
        )
        manifest = node_catalog.validate_hda_manifest(
            catalog,
            artist_tools_root / "otls" / "cycles_shader_nodes.hda",
            artist_tools_root / "config" / "cycles_shader_nodes_manifest.json",
        )
    except (ImportError, OSError, ValueError) as error:
        raise SystemExit(f"artist shader-node payload validation failed: {error}") from error
    return {
        "catalog_sha256": catalog.catalog_sha256,
        "hda_sha256": manifest["hda_sha256"],
        "operator_count": manifest["operator_count"],
    }


def install_artist_tools_payload(install_root: Path, hydra_root: Path | None) -> Path:
    """Copy package-local Houdini shelf/scripts into the staged runtime."""
    if not ARTIST_TOOLS_SOURCE.is_dir():
        raise SystemExit(f"artist tools payload is missing: {ARTIST_TOOLS_SOURCE}")
    validate_artist_tools_shader_catalog(ARTIST_TOOLS_SOURCE)
    validate_packaged_scene_portability(ARTIST_TOOLS_SOURCE / "scenes")
    hpath_root = install_root / "houdini"
    # Houdini 20.5 loads NetworkViewMenu.xml and OPmenu.xml from the hpath root.
    # Remove the Houdini 21-style package-owned locations before overlaying the
    # current payload so a reused qualified runtime cannot retain shadow copies.
    (hpath_root / "config" / "Menus" / "NetworkViewMenu.xml").unlink(
        missing_ok=True
    )
    (hpath_root / "config" / "Menus" / "OPmenu.xml").unlink(missing_ok=True)
    # The legacy descriptor publishes scripts/python. Keep one source tree
    # and adapt the on-disk layout only at this packaging boundary.
    ignore = shutil.ignore_patterns("backup", "__pycache__", "*.pyc", "*.pyo")
    shutil.copytree(
        ARTIST_TOOLS_SOURCE,
        hpath_root,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("packages", "python3.11libs", "backup", "__pycache__", "*.pyc", "*.pyo"),
    )
    shutil.copytree(ARTIST_TOOLS_SOURCE / "python3.11libs", hpath_root / "scripts" / "python",
                    dirs_exist_ok=True, ignore=ignore)
    for name in ("cycles_node_catalog.json", "cycles_node_ui_annotations.json"):
        shutil.copy2(SHADER_RESOURCES / name, hpath_root / "config" / name)
    validate_artist_tools_shader_catalog(hpath_root)
    if hydra_root is None:
        (hpath_root / "UsdRenderers.json").unlink(missing_ok=True)
    else:
        rewrite_usd_renderers_config(hpath_root, install_root, hydra_root)
    return hpath_root


def validate_packaged_scene_portability(scenes_root: Path) -> None:
    """Fail closed when a shipping demo scene embeds a build-machine path."""
    leaked: list[str] = []
    for scene in sorted(scenes_root.glob("*.hip")):
        payload = scene.read_bytes().lower()
        markers = [
            marker.decode("ascii")
            for marker in FORBIDDEN_PACKAGED_SCENE_PATH_MARKERS
            if marker in payload
        ]
        if markers:
            leaked.append(f"{scene.name}: {', '.join(markers)}")
    if leaked:
        raise SystemExit(
            "packaged Houdini scenes retain machine-local paths: " + "; ".join(leaked)
        )


def staged_hpath_root(install_root: Path, houdini_version: str) -> Path | None:
    candidates: list[Path] = []
    if houdini_version:
        candidates.append(install_root / f"houdini{houdini_version}")
    candidates.append(install_root / "houdini")
    return next((candidate for candidate in candidates if candidate.is_dir()), None)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Generate Houdini package JSON from an existing artifact-local staged "
            "layout. This helper validates the provided layout; it does not prove "
            "that CMake install rules were fully prefix-clean for Hydra."
        )
    )
    parser.add_argument(
        "--install-root",
        required=True,
        help=(
            "Artifact-local staged root containing hydra/hdCycles.dll or "
            "usd_plugins/hydra/hdCycles.dll plus a DLL PATH payload. "
            "This helper packages the layout it finds there."
        ),
    )
    parser.add_argument("--houdini-version", default="")
    parser.add_argument(
        "--exact-direct-package",
        action="store_true",
        help=(
            "Require one full Houdini build/HDK ABI and emit a hash-bound direct "
            "package identity in a portable bundle."
        ),
    )
    parser.add_argument(
        "--hdk-abi",
        default="",
        help="Exact HDK ABI for --exact-direct-package; it must equal --houdini-version.",
    )
    parser.add_argument("--control-repo", type=Path)
    parser.add_argument("--control-commit")
    parser.add_argument("--renderer-repo", type=Path)
    parser.add_argument("--renderer-commit")
    parser.add_argument(
        "--cycles-kernel-source-root",
        type=Path,
        help=(
            "Cycles src directory to copy into an exact portable package as "
            "runtime_stage/source. It must contain kernel/device/cuda/kernel.cu."
        ),
    )
    parser.add_argument(
        "--houdini-bin-dir",
        help=(
            "Exact Houdini bin directory used as the host-owned DLL provider. "
            "Required for --exact-direct-package runtime-closure validation."
        ),
    )
    parser.add_argument("--name", default="cycles_houdini")
    parser.add_argument(
        "--output",
        default=None,
        help="Output path for the generated Houdini package JSON.",
    )
    parser.add_argument(
        "--portable-bundle-dir",
        help=(
            "Create a self-contained Houdini package-directory payload at this "
            "new or empty directory. The runtime is copied to "
            "<dir>/<name>/runtime_stage and <dir>/<name>.json uses "
            "$HOUDINI_PACKAGE_PATH-relative paths. This cannot be combined "
            "with --output."
        ),
    )
    parser.add_argument(
        "--portable-prune-paired-debug-dlls",
        action="store_true",
        help=(
            "When creating a portable bundle, omit only debug-named runtime DLLs "
            "that have a matching release-named DLL in the same PATH directory."
        ),
    )
    parser.add_argument(
        "--portable-prune-standalone-cli",
        action="store_true",
        help=(
            "When creating a portable bundle, omit cycles.exe; Houdini direct mode "
            "loads the native render DSO. Exact direct packages always omit it."
        ),
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate staged-runtime readiness without writing package JSON.",
    )
    parser.add_argument(
        "--include-artist-tools",
        action="store_true",
        help=(
            "Copy the package-local Houdini shelf and Python tools into the staged "
            "runtime and advertise them through hpath. This adds the direct product "
            "controls plus labelled Solaris Compatibility tools; it does not by "
            "itself prove renderer or IPR behavior."
        ),
    )
    parser.add_argument(
        "--stage-oiio-openexr-family",
        action="store_true",
        help=(
            "Stage a coherent OIIO/OpenEXR/Imath plus transitive runtime family into "
            "install-root/bin before writing the package JSON."
        ),
    )
    parser.add_argument(
        "--dependency-family-root",
        help=(
            "Cycles dependency root containing OpenImageIO/bin, openexr/bin, "
            "imath/bin, opencolorio/bin, tbb/bin, aom/bin, and openjph/bin. "
            "Required with --stage-oiio-openexr-family."
        ),
    )
    parser.add_argument(
        "--dependency-family-label",
        default="Cycles OIIO/OpenEXR/Imath/OSL",
        help="Short manifest label for the dependency ABI family being staged.",
    )
    parser.add_argument(
        "--dependency-family-manifest",
        help=(
            "Path for the dependency family source/hash manifest. Defaults to "
            "<install-root>/dependency_family_manifest.json when staging is enabled."
        ),
    )
    args = parser.parse_args()

    if args.portable_bundle_dir and args.output:
        raise SystemExit("--portable-bundle-dir cannot be combined with --output")
    if args.portable_prune_paired_debug_dlls and not args.portable_bundle_dir:
        raise SystemExit("--portable-prune-paired-debug-dlls requires --portable-bundle-dir")
    if args.portable_prune_standalone_cli and not args.portable_bundle_dir:
        raise SystemExit("--portable-prune-standalone-cli requires --portable-bundle-dir")
    if args.exact_direct_package:
        require_exact_direct_houdini_identity(args.houdini_version, args.hdk_abi)
        if not args.portable_bundle_dir:
            raise SystemExit("--exact-direct-package requires --portable-bundle-dir")
        if not args.include_artist_tools:
            raise SystemExit("--exact-direct-package requires --include-artist-tools")
        if not args.houdini_bin_dir:
            raise SystemExit("--exact-direct-package requires --houdini-bin-dir")
        if not args.cycles_kernel_source_root:
            raise SystemExit(
                "--exact-direct-package requires --cycles-kernel-source-root so CUDA "
                "rendering does not depend on a source checkout"
            )
        kernel_source_root = args.cycles_kernel_source_root.resolve()
        kernel_entry = kernel_source_root / "kernel" / "device" / "cuda" / "kernel.cu"
        if not kernel_entry.is_file():
            raise SystemExit(
                "--cycles-kernel-source-root must contain kernel/device/cuda/kernel.cu: "
                f"{kernel_source_root}"
            )
        if not args.stage_oiio_openexr_family or not args.dependency_family_root:
            raise SystemExit(
                "--exact-direct-package requires --stage-oiio-openexr-family and "
                "--dependency-family-root so same-name dependency ABI drift cannot be hidden"
            )
        if not all(
            (
                args.control_repo,
                args.control_commit,
                args.renderer_repo,
                args.renderer_commit,
            )
        ):
            raise SystemExit(
                "--exact-direct-package requires --control-repo, --control-commit, "
                "--renderer-repo, and --renderer-commit"
            )
        control_commit = resolve_exact_git_commit(
            args.control_repo.resolve(), args.control_commit, "control"
        )
        renderer_commit = resolve_exact_git_commit(
            args.renderer_repo.resolve(), args.renderer_commit, "renderer"
        )
    else:
        control_commit = ""
        renderer_commit = ""

    portable_name: str | None = None
    if args.portable_bundle_dir:
        portable_name = args.name
        if (
            not portable_name
            or portable_name in {".", ".."}
            or Path(portable_name).is_absolute()
            or "/" in portable_name
            or "\\" in portable_name
        ):
            raise SystemExit("portable package name must be one non-traversing path segment")

    install_root = Path(args.install_root).resolve()
    if args.portable_bundle_dir:
        reject_overlapping_portable_roots(
            install_root, Path(args.portable_bundle_dir).resolve()
        )
    if args.stage_oiio_openexr_family:
        if not args.dependency_family_root:
            raise SystemExit("--dependency-family-root is required with --stage-oiio-openexr-family")
        dependency_root = Path(args.dependency_family_root).resolve()
        dependency_family_sources(dependency_root)
        if not args.check_only:
            manifest_path = (
                Path(args.dependency_family_manifest).resolve()
                if args.dependency_family_manifest
                else install_root / "dependency_family_manifest.json"
            )
            stage_dependency_family(
                install_root,
                dependency_root,
                manifest_path,
                args.dependency_family_label,
            )
    if args.exact_direct_package and not args.check_only:
        stage_emitted_path_runtime_closure(
            install_root,
            Path(args.houdini_bin_dir),
            install_root / "runtime_search_path_manifest.json",
        )
    paths = validate_staged_runtime(
        install_root, require_hydra=not args.exact_direct_package
    )
    usd_plugin_root = paths.get("PXR_PLUGINPATH_NAME")
    if args.exact_direct_package:
        direct_dso = install_root / "houdini" / "dso" / "cycles_houdini_rop.dll"
        if not direct_dso.is_file():
            raise SystemExit(
                "exact direct package is missing native ROP DSO: "
                "houdini/dso/cycles_houdini_rop.dll"
            )
        if args.check_only:
            validate_direct_gpu_kernels(install_root)
        else:
            stage_direct_gpu_kernels(install_root)

    if args.check_only:
        print(f"staged runtime ready: {install_root}")
        return 0

    artist_hpath_root = install_artist_tools_payload(install_root, usd_plugin_root) if args.include_artist_tools else None
    if args.exact_direct_package and artist_hpath_root is not None:
        # The HDK DSO owns cycles::rop::2.0 in direct packages. Shipping the
        # older HDA under the same identity shadows the native device menu and
        # creates a second, contradictory settings surface.
        (artist_hpath_root / "otls" / "cycles_rop.hda").unlink(missing_ok=True)
    existing_hpath_root = staged_hpath_root(install_root, args.houdini_version)
    effective_hpath_root = artist_hpath_root or existing_hpath_root
    if effective_hpath_root is not None:
        validate_packaged_scene_portability(effective_hpath_root / "scenes")
    portable_stage_has_artist_tools = bool(
        artist_hpath_root
        or (
            existing_hpath_root
            and (
                existing_hpath_root
                / "scripts"
                / "python"
                / "cycles_houdini"
                / "artist_tools.py"
            ).is_file()
        )
    )

    if args.portable_bundle_dir:
        bundle_dir = Path(args.portable_bundle_dir).resolve()
        if bundle_dir.exists() and any(bundle_dir.iterdir()):
            raise SystemExit(f"portable bundle directory must be new or empty: {bundle_dir}")
        bundle_dir.mkdir(parents=True, exist_ok=True)
        copied_install_root = bundle_dir / portable_name / "runtime_stage"
        shutil.copytree(
            install_root,
            copied_install_root,
            ignore=shutil.ignore_patterns("backup", "__pycache__", "*.pyc", "*.pyo"),
        )
        install_root = copied_install_root
        if args.cycles_kernel_source_root:
            packaged_source_root = install_root / "source"
            if packaged_source_root.exists():
                source_kernel = (
                    args.cycles_kernel_source_root.resolve()
                    / "kernel"
                    / "device"
                    / "cuda"
                    / "kernel.cu"
                )
                packaged_kernel = (
                    packaged_source_root / "kernel" / "device" / "cuda" / "kernel.cu"
                )
                if not packaged_kernel.is_file() or sha256(packaged_kernel) != sha256(source_kernel):
                    raise SystemExit(
                        "portable runtime contains a conflicting kernel source directory: "
                        f"{packaged_source_root}"
                    )
                print(f"reused matching CMake-installed kernel source: {packaged_source_root}")
            else:
                shutil.copytree(
                    args.cycles_kernel_source_root.resolve(),
                    packaged_source_root,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
                )
        paths = validate_staged_runtime(
            install_root, require_hydra=not args.exact_direct_package
        )
        if args.portable_prune_paired_debug_dlls:
            pruned = paired_debug_runtime_dlls(paths["PATH"])
            for path in pruned:
                path.unlink()
            print(f"pruned paired debug runtime DLLs: {len(pruned)}")
            for path in pruned:
                print(f"- {path.name}")
        if args.portable_prune_standalone_cli or args.exact_direct_package:
            cli_candidates = {
                install_root / "cycles.exe",
                install_root / "bin" / "cycles.exe",
                paths["PATH"] / "cycles.exe",
            }
            for cli in sorted(cli_candidates):
                if cli.is_file():
                    cli.unlink()
                    print(
                        "pruned standalone Cycles CLI: "
                        f"{cli.relative_to(install_root).as_posix()}"
                    )
        usd_plugin_root = paths.get("PXR_PLUGINPATH_NAME")
        artist_hpath_root = (
            staged_hpath_root(install_root, args.houdini_version)
            if portable_stage_has_artist_tools
            else None
        )

    bin_root = paths["PATH"]
    lib_root = install_root / "lib"
    env: list[dict[str, dict[str, str]]] = []
    set_env(env, "CYCLES_HOUDINI_ROOT", portable_runtime_value(portable_name) if portable_name else install_root)
    kernel_source_root = install_root / "source"
    if kernel_source_root.is_dir():
        set_env(
            env,
            "CYCLES_KERNEL_PATH",
            package_runtime_value(kernel_source_root, install_root, portable_name),
        )
    if usd_plugin_root is not None:
        append_env(
            env,
            "PXR_PLUGINPATH_NAME",
            package_runtime_value(usd_plugin_root, install_root, portable_name),
        )
    prepend_env(env, "PATH", package_runtime_value(bin_root, install_root, portable_name))
    if lib_root.is_dir():
        prepend_env(
            env,
            "LD_LIBRARY_PATH",
            package_runtime_value(lib_root, install_root, portable_name),
        )

    if artist_hpath_root is not None:
        set_env(
            env,
            "HOUDINI_MENU_PATH",
            f"{package_runtime_value(artist_hpath_root, install_root, portable_name)};&",
        )
        set_env(env, "HDCYCLES_IPR_DEFAULT_SAMPLES", "32")
        set_env(env, "HDCYCLES_IPR_MAX_SAMPLES_PER_UPDATE", "4")
        set_env(env, "HDCYCLES_IPR_DISPLAY_EXPOSURE_STOPS", "-2")
        set_env(env, "HDCYCLES_IPR_ENABLE_EXTRA_AOVS", "0")
        set_env(env, "HDCYCLES_IPR_CYCLES_DISPLAY_DRIVER", "1")
        set_env(env, "HDCYCLES_GPU_DIAGNOSTICS", "1")
        set_env(env, "HDCYCLES_RENDER_BUFFER_RESOURCE_MODE", "viewport_color_hgi")
        set_env(env, "HDCYCLES_RENDER_BUFFER_CPU_MAP_POLICY", "preserve_until_display_upload")
        artist_python_root = artist_hpath_root / "scripts" / "python"
        if artist_python_root.is_dir():
            prepend_env(
                env,
                "PYTHONPATH",
                package_runtime_value(artist_python_root, install_root, portable_name),
            )

    package = {
        "env": env,
        "path": portable_runtime_value(portable_name) if portable_name else str(install_root),
        "enable": (
            f"$HOUDINI_VERSION == '{args.houdini_version}'"
            if args.exact_direct_package
            else True
        ),
    }
    hpath_root = staged_hpath_root(install_root, args.houdini_version)
    if hpath_root is not None:
        package["hpath"] = package_runtime_value(hpath_root, install_root, portable_name)
    elif artist_hpath_root and artist_hpath_root.is_dir():
        package["hpath"] = package_runtime_value(artist_hpath_root, install_root, portable_name)

    out = (
        Path(args.portable_bundle_dir).resolve() / f"{portable_name}.json"
        if args.portable_bundle_dir
        else require_optional_output(args.output)
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(package, indent=2), encoding="utf-8")
    if args.exact_direct_package:
        closure_report = out.parent / "runtime_dll_closure.json"
        closure = validate_runtime_dll_closure(
            out,
            Path(args.houdini_bin_dir).resolve(),
            closure_report,
        )
        if closure["status"] != "PASS":
            raise SystemExit(
                "exact direct package runtime DLL closure failed: "
                + json.dumps(
                    {
                        "missing": closure["missing"],
                        "parse_errors": closure["parse_errors"],
                    },
                    sort_keys=True,
                )
            )
        identity_path = write_direct_package_identity(
            out.parent,
            install_root,
            args.houdini_version,
            args.hdk_abi,
            usd_plugin_root,
            control_commit,
            renderer_commit,
            out,
            closure_report,
        )
        print(f"wrote: {identity_path}")
    print(f"wrote: {out}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
