#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Materialize and verify the pinned Cycles engine for a Houdini build."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


CYCLES_REPO = "https://github.com/blender/cycles.git"
CYCLES_REVISION = "b3f6262640f1a2f2d10b55b6ffccbf310ce0f981"
PATCH = Path(__file__).resolve().with_name("cycles-h21.patch")
MANIFEST = PATCH.with_name("cycles-patches.json")


def patches() -> list[Path]:
    root = PATCH.parents[2]
    names = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise RuntimeError("Cycles patch manifest must be a nonempty list of paths")
    result = [(root / name).resolve() for name in names]
    for path in result:
        if not path.is_relative_to(root) or not path.is_file():
            raise RuntimeError(f"Cycles patch is missing or outside repository: {path}")
    return result


def git(checkout: Path, *args: str, environment: dict[str, str] | None = None) -> str:
    result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True, env=environment)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Git exited with status {result.returncode}")
    return result.stdout


def verify(checkout: Path) -> None:
    if not (checkout / "CMakeLists.txt").is_file():
        raise RuntimeError(f"Cycles engine is missing at {checkout}. Run tools/build/bootstrap_cycles.py.")
    if Path(git(checkout, "rev-parse", "--show-toplevel").strip()).resolve() != checkout:
        raise RuntimeError(f"{checkout} must be its own Cycles Git checkout.")
    actual_revision = git(checkout, "rev-parse", "HEAD").strip()
    if actual_revision != CYCLES_REVISION:
        raise RuntimeError(f"Cycles HEAD is {actual_revision}. The build requires {CYCLES_REVISION}.")

    diff_options = (
        "-c", "diff.mnemonicPrefix=false", "diff", "--no-color", "--no-ext-diff",
        "--no-textconv", "--no-renames", "--full-index", "--binary", "--src-prefix=a/",
        "--dst-prefix=b/",
    )
    actual_patch = git(checkout, *diff_options, "HEAD")
    # Apply the declared layers to an isolated index. This verifies their exact
    # combined tree without modifying the checkout or accepting undeclared edits.
    with TemporaryDirectory(prefix="cycles-verify-") as name:
        environment = os.environ.copy()
        environment["GIT_INDEX_FILE"] = str(Path(name) / "index")
        git(checkout, "read-tree", "HEAD", environment=environment)
        for patch in patches():
            git(checkout, "apply", "--cached", "--", str(patch), environment=environment)
        expected_patch = git(checkout, *diff_options, "--cached", "HEAD", environment=environment)
    untracked = git(checkout, "ls-files", "--others", "--exclude-standard")
    if actual_patch != expected_patch or untracked:
        raise RuntimeError(f"{checkout} differs from the pinned Cycles source and patches. Use a fresh checkout.")


def bootstrap(checkout: Path, repository: str) -> None:
    checkout.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="cycles-bootstrap-", dir=checkout.parent) as temp_name:
        temporary = Path(temp_name) / "cycles"
        temporary.mkdir()
        git(temporary, "init", "--quiet")
        git(temporary, "config", "core.autocrlf", "false")
        git(temporary, "remote", "add", "origin", repository)
        git(temporary, "fetch", "--quiet", "--no-tags", "--depth=1", "origin", CYCLES_REVISION)
        git(temporary, "checkout", "--quiet", "--detach", CYCLES_REVISION)
        for patch in patches():
            git(temporary, "apply", "--intent-to-add", "--", str(patch))
        verify(temporary)
        if checkout.exists():
            raise RuntimeError(f"{checkout} was created during bootstrap. Verify it before retrying.")
        temporary.rename(checkout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", default=CYCLES_REPO, help="Cycles Git remote or local mirror")
    parser.add_argument("--destination", type=Path, default=PATCH.parents[2] / "third_party" / "cycles")
    parser.add_argument("--check", action="store_true", help="verify the checkout without changing it")
    args = parser.parse_args()
    checkout = args.destination.resolve()
    try:
        if args.check or checkout.exists():
            verify(checkout)
        else:
            repository_path = Path(args.repository)
            repository = str(repository_path.resolve()) if repository_path.exists() else args.repository
            bootstrap(checkout, repository)
    except (OSError, RuntimeError) as error:
        print(f"Cycles bootstrap: {error}", file=sys.stderr)
        return 1
    print(f"Verified Cycles {CYCLES_REVISION} with {len(patches())} declared patches at {checkout}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
