#!/usr/bin/env python3
"""Fail-closed H21 direct-candidate preflight and package driver.

This keeps the recurring release seam deterministic: source identity, build
flags, embedded GPU kernels, dependency closure inputs, and generated Direct
HDAs are all checked before make_houdini_package.py may emit a bundle.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Iterable

# The direct DSO, at the same relative path in the build tree and in the
# install root. The install root is prepared by copying a previous revision's
# root and dropping the rebuilt DSO in, so these two must be the same file.
DIRECT_DSO_RELATIVE = "houdini/dso/cycles_houdini_rop.dll"


EXPECTED_CACHE = {
    "WITH_CYCLES_STANDALONE": "OFF",
    "WITH_CYCLES_CUDA_BINARIES": "ON",
    "WITH_CYCLES_DEVICE_CUDA": "ON",
    "WITH_CYCLES_DEVICE_OPTIX": "ON",
}
REQUIRED_KERNELS = (
    "kernel_sm_89.cubin.zst",
    "kernel_optix.ptx.zst",
    "kernel_optix_shader_raytrace.ptx.zst",
)
DEPENDENCY_DLLS = (
    "OpenImageIO/bin/OpenImageIO.dll",
    "OpenImageIO/bin/OpenImageIO_Util.dll",
    "openexr/bin/OpenEXR.dll",
    "openexr/bin/OpenEXRCore.dll",
    "openexr/bin/OpenEXRUtil.dll",
    "openexr/bin/Iex.dll",
    "openexr/bin/IlmThread.dll",
    "imath/bin/imath.dll",
    "opencolorio/bin/OpenColorIO_2_5.dll",
    "tbb/bin/tbb12.dll",
    "aom/bin/aom.dll",
    "openjph/bin/openjph.0.25.dll",
)
TRANSITIVE_DLLS = (
    "bz2.dll",
    "Imath-3_2.dll",
    "libexpat.dll",
    "liblzma.dll",
    "yaml-cpp.dll",
    "z.dll",
)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _cache_values(cache_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in cache_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line or line.startswith(("#", "//")) or "=" not in line:
            continue
        key_type, value = line.split("=", 1)
        key = key_type.split(":", 1)[0]
        values[key] = value
    return values


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _check_dso_is_current(build_dir: Path, install_root: Path) -> list[str]:
    """Require the install root to carry the DSO this build tree produced.

    Presence is not currency. The install root is prepared by copying a
    previous revision's root and replacing the DSO, so a copy that silently
    did not happen leaves the *previous* revision's binary in place -- and
    every other check here still passes. The bundle would then ship a manifest
    naming this renderer commit over a binary built from a different one,
    which is exactly the kind of false provenance the rest of this preflight
    exists to prevent.
    """
    built = build_dir / Path(DIRECT_DSO_RELATIVE)
    installed = install_root / Path(DIRECT_DSO_RELATIVE)
    if not built.is_file():
        return [f"missing built DSO, so the install root cannot be checked against it: {built}"]
    if not installed.is_file():
        # Already reported as missing by the presence check.
        return []
    built_sha = _sha256(built)
    installed_sha = _sha256(installed)
    if built_sha != installed_sha:
        return [
            f"install root carries a stale DSO: {installed} is {installed_sha} "
            f"({installed.stat().st_size} bytes) but this build tree produced "
            f"{built_sha} ({built.stat().st_size} bytes) -- stage the rebuilt DSO "
            "before packaging"
        ]
    return []


def _missing_files(root: Path, relative_paths: Iterable[str]) -> list[str]:
    missing: list[str] = []
    for relative in relative_paths:
        path = root / Path(relative)
        if not path.is_file() or path.stat().st_size <= 0:
            missing.append(str(path))
    return missing


def _run_hda_probe(control_repo: Path, hython: Path, report_root: Path) -> dict:
    report_root.mkdir(parents=True, exist_ok=True)
    report = report_root / "direct_hda_discovery.json"
    prefs = report_root / "prefs" / "houdini__HVER__"
    prefs.mkdir(parents=True, exist_ok=True)
    artist_root = control_repo / "tools" / "houdini" / "artist_tools"
    env = os.environ.copy()
    python_root = str(artist_root / "scripts" / "python")
    env["PYTHONPATH"] = os.pathsep.join(
        item for item in (python_root, env.get("PYTHONPATH", "")) if item
    )
    env["HOUDINI_USER_PREF_DIR"] = str(prefs)
    env["HOUDINI_NO_ENV_FILE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    command = [
        str(hython),
        str(control_repo / "tools" / "render_test" / "direct_hdas_discovery_hython.py"),
        "--setup-hda",
        str(artist_root / "otls" / "cycles_direct_render_setup.hda"),
        "--target-hda",
        str(artist_root / "otls" / "cycles_direct_render_target.hda"),
        "--report",
        str(report),
    ]
    completed = subprocess.run(
        command,
        cwd=control_repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    payload = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
    if completed.returncode != 0 or payload.get("ok") is not True:
        detail = payload.get("error") or completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(f"Direct HDA discovery failed: {detail}")
    return payload


def _validate_inputs(args: argparse.Namespace) -> dict:
    control_repo = args.control_repo.resolve()
    renderer_repo = args.renderer_repo.resolve()
    install_root = args.install_root.resolve()
    build_dir = args.build_dir.resolve()
    dependency_root = args.dependency_root.resolve()
    hython = args.houdini_bin_dir.resolve() / "hython.exe"
    errors: list[str] = []

    control_commit = _git(control_repo, "rev-parse", "HEAD")
    renderer_commit = _git(renderer_repo, "rev-parse", "HEAD")
    for label, repo in (("control", control_repo), ("renderer", renderer_repo)):
        status = _git(repo, "status", "--porcelain=v1", "--untracked-files=all")
        if status:
            errors.append(f"{label} repository is not clean: {status.splitlines()[0]}")

    cache_path = build_dir / "CMakeCache.txt"
    if not cache_path.is_file():
        errors.append(f"missing CMake cache: {cache_path}")
        cache = {}
    else:
        cache = _cache_values(cache_path)
        for key, expected in EXPECTED_CACHE.items():
            if cache.get(key) != expected:
                errors.append(f"{key} must be {expected}, found {cache.get(key)!r}")
        arch = [item for item in cache.get("CYCLES_CUDA_BINARIES_ARCH", "").split(";") if item]
        if arch != ["sm_89"]:
            errors.append(f"CYCLES_CUDA_BINARIES_ARCH must be exactly ['sm_89'], found {arch!r}")

    errors.extend(
        _missing_files(
            install_root,
            (
                DIRECT_DSO_RELATIVE,
                *(f"hdCycles/resources/lib/{name}" for name in REQUIRED_KERNELS),
            ),
        )
    )
    errors.extend(_check_dso_is_current(build_dir, install_root))
    errors.extend(_missing_files(dependency_root, DEPENDENCY_DLLS))
    errors.extend(_missing_files(install_root / "bin", TRANSITIVE_DLLS))
    if not hython.is_file():
        errors.append(f"missing package-bound hython: {hython}")

    if errors:
        raise RuntimeError("H21 direct-candidate preflight failed:\n- " + "\n- ".join(errors))

    hda = _run_hda_probe(control_repo, hython, args.report.parent / "hda_probe")
    return {
        "control_commit": control_commit,
        "renderer_commit": renderer_commit,
        "cmake": {key: cache.get(key) for key in (*EXPECTED_CACHE, "CYCLES_CUDA_BINARIES_ARCH")},
        "hda_probe": hda,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control-repo", type=Path, required=True)
    parser.add_argument("--renderer-repo", type=Path, required=True)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--install-root", type=Path, required=True)
    parser.add_argument("--dependency-root", type=Path, required=True)
    parser.add_argument("--dependency-label", required=True)
    parser.add_argument("--houdini-bin-dir", type=Path, required=True)
    parser.add_argument("--portable-bundle-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    try:
        if args.portable_bundle_dir.exists():
            raise RuntimeError(f"portable bundle destination already exists: {args.portable_bundle_dir}")
        payload = _validate_inputs(args)
        package_script = args.control_repo / "tools" / "package" / "make_houdini_package.py"
        command = [
            sys.executable,
            str(package_script),
            "--install-root", str(args.install_root),
            "--houdini-version", "21.0.440",
            "--exact-direct-package",
            "--hdk-abi", "21.0.440",
            "--control-repo", str(args.control_repo),
            "--control-commit", payload["control_commit"],
            "--renderer-repo", str(args.renderer_repo),
            "--renderer-commit", payload["renderer_commit"],
            "--cycles-kernel-source-root", str(args.renderer_repo / "src"),
            "--houdini-bin-dir", str(args.houdini_bin_dir),
            "--portable-bundle-dir", str(args.portable_bundle_dir),
            "--portable-prune-paired-debug-dlls",
            "--portable-prune-standalone-cli",
            "--include-artist-tools",
            "--stage-oiio-openexr-family",
            "--dependency-family-root", str(args.dependency_root),
            "--dependency-family-label", args.dependency_label,
        ]
        subprocess.run(command, cwd=args.control_repo, check=True)
        payload.update(
            {
                "ok": True,
                "package_root": str(args.portable_bundle_dir.resolve()),
            }
        )
    except Exception as exc:
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(payload["error"], file=sys.stderr)
        return 1

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"H21_DIRECT_CANDIDATE_PASSED: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
