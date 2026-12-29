#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compile Cycles standard .osl shaders into .oso using the matching OSL/OIIO provider PATH."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def patch_ninja(ninja_path: Path, prov: Path, hfs_bin: Path) -> int:
    text = ninja_path.read_text(encoding="utf-8")
    hfs_short = hfs_bin.as_posix().replace(
        "C:/Program Files/Side Effects Software/Houdini 21.0.440/bin",
        "C:/PROGRA~1/SIDEEF~1/HOUDIN~1.440/bin",
    )
    prefix = ";".join([
        (prov / "osl" / "bin").as_posix(),
        (prov / "OpenImageIO" / "bin").as_posix(),
        (prov / "openexr" / "bin").as_posix(),
        (prov / "imath" / "bin").as_posix(),
        hfs_short,
    ])
    old_unquoted = (
        f'cmake.exe" -E env PATH={(prov / "osl" / "bin").as_posix()};'
        f'{(prov / "OpenImageIO" / "bin").as_posix()};'
        f'{(prov / "openexr" / "bin").as_posix()};'
        f'{(prov / "imath" / "bin").as_posix()};'
        f'{hfs_bin.as_posix()};'
    )
    fixed = f'cmake.exe" -E env PATH={prefix};'
    if old_unquoted in text:
        text = text.replace(old_unquoted, fixed)
        ninja_path.write_text(text, encoding="utf-8")
        print(f"Replaced spaced HFS path with 8.3 short path in {ninja_path}")
        return 0
    needle = 'cmake.exe" -E env PATH=C:/Users/Tyler/Downloads/cycles_houdini_agent_ops_package_v2/upstream/cycles/lib/legacy/windows_x64/'
    replacement = f'{fixed}C:/Users/Tyler/Downloads/cycles_houdini_agent_ops_package_v2/upstream/cycles/lib/legacy/windows_x64/'
    if prefix in text:
        print(f"build.ninja already patched with provider PATH: {ninja_path}")
        return 0
    count = text.count(needle)
    if count == 0:
        print(f"No legacy PATH entries found to patch in {ninja_path}")
        return 0
    ninja_path.write_text(text.replace(needle, replacement), encoding="utf-8")
    print(f"Patched {count} OSL rule PATH entries in {ninja_path}")
    return 0


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    prov = Path(
        os.environ.get(
            "HC_DEPS_PROVIDER",
            r"C:\Users\Tyler\Downloads\cycles_houdini_agent_ops_package_v2\gpu010_deps\blender-v5.1-release-osl-oiio-openexr-provider",
        )
    )
    hfs_bin = Path(
        os.environ.get(
            "HOUDINI_BIN",
            r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin",
        )
    )
    if "--patch-ninja" in sys.argv:
        return patch_ninja(repo_root / "build" / "win-h21-optix" / "build.ninja", prov, hfs_bin)
    src_dir = repo_root / "third_party" / "cycles" / "src" / "kernel" / "osl" / "shaders"
    out_dir = repo_root / "build" / "win-h21-optix" / "third_party" / "cycles" / "src" / "kernel" / "osl" / "shaders"
    out_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["PATH"] = ";".join([
        str(prov / "osl" / "bin"),
        str(prov / "OpenImageIO" / "bin"),
        str(prov / "openexr" / "bin"),
        str(prov / "imath" / "bin"),
        str(hfs_bin),
        env.get("PATH", ""),
    ])
    oslc = prov / "osl" / "bin" / "oslc.exe"
    osl_files = sorted(src_dir.glob("*.osl"))
    failed = 0
    for osl in osl_files:
        oso = out_dir / (osl.stem + ".oso")
        proc = subprocess.run(
            [
                str(oslc),
                "-q",
                "-O2",
                f"-I{src_dir}",
                f"-I{prov / 'osl' / 'share' / 'OSL' / 'shaders'}",
                "-o",
                str(oso),
                str(osl),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            print(f"FAIL: {osl.name}: {proc.stderr or proc.stdout}", file=sys.stderr)
            failed += 1
    print(f"Compiled {len(osl_files) - failed}/{len(osl_files)} Cycles OSL shaders into {out_dir}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
