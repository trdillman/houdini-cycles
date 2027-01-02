#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage pinned official Ptex 2.4 headers for Houdini's Ptex::v2_4 runtime.

The Houdini install is never modified. No binary is downloaded or built. The
SDK's Ptex_sidefx library must be linked and qualified by the native image tests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

REVISION = "4aa2c35f9f25f025014fbbbf41cef669881b4172"
REPOSITORY = "https://github.com/wdas/ptex.git"
HEADERS = ("PtexExports.h", "PtexHalf.h", "PtexInt.h", "PtexPlatform.h",
           "Ptexture.h", "PtexUtils.h")


def git(source: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(source), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    base = Path(__file__).resolve().parents[2] / "build" / "deps"
    parser.add_argument("--source", type=Path, default=base / "ptex-src")
    parser.add_argument("--prefix", type=Path, default=base / "ptex-2.4.3")
    args = parser.parse_args()
    source, prefix = args.source.resolve(), args.prefix.resolve()
    if not source.exists():
        source.mkdir(parents=True)
        git(source, "init", "--quiet")
        git(source, "remote", "add", "origin", REPOSITORY)
        git(source, "fetch", "--depth=1", "origin", REVISION)
        git(source, "checkout", "--detach", REVISION)
    if git(source, "rev-parse", "HEAD") != REVISION:
        raise RuntimeError(f"Ptex source must be pinned at {REVISION}")
    # Do not accept modified headers just because the HEAD is correct.
    if git(source, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("Ptex source has tracked changes")
    include = prefix / "include"
    include.mkdir(parents=True, exist_ok=True)
    for name in HEADERS:
        shutil.copyfile(source / "src" / "ptex" / name, include / name)
    version = (source / "src/ptex/PtexVersion.h.in").read_text()
    version = version.replace("@PTEX_MAJOR_VERSION@", "2").replace("@PTEX_MINOR_VERSION@", "4")
    (include / "PtexVersion.h").write_text(version, encoding="utf-8", newline="\n")
    license_dir = prefix / "share" / "licenses" / "ptex"
    license_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / "LICENSE", license_dir / "LICENSE")
    files = {p.relative_to(prefix).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in [*(include / name for name in (*HEADERS, "PtexVersion.h")),
                       license_dir / "LICENSE"]}
    (prefix / "ptex-headers.json").write_text(json.dumps({"repository": REPOSITORY,
        "revision": REVISION, "version": "2.4.3", "abi_namespace": "Ptex::v2_4",
        "files": files}, indent=2) + "\n", encoding="utf-8")
    print(f"PTEX_INCLUDE_DIR={include}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
