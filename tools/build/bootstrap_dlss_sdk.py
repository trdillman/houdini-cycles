# SPDX-License-Identifier: Apache-2.0
"""Fetch the pinned official NGX header provider; never stage SDK feature DLLs."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

COMMIT = "9981c6350dc58c0ce21f024fd65e31e851c31689"
REPOSITORY = "https://github.com/NVIDIA/DLSS"
LOCK_PATH = Path(__file__).with_name("dlss-provider-lock.json")


def provider_lock() -> dict:
    """The reviewed source lock, never the destination manifest, owns identity."""
    locked = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    if locked["commit"] != COMMIT or locked["repository"] != REPOSITORY:
        raise SystemExit("DLSS source lock does not match the bootstrap pin")
    return locked


def verify_provider(destination: Path, locked: dict) -> None:
    manifest = destination / "provider.json"
    if json.loads(manifest.read_text(encoding="utf-8")) != locked:
        raise SystemExit("Existing provider manifest differs from the reviewed source lock")
    expected = {entry["path"] for entry in locked["files"]} | {"provider.json"}
    actual = set()
    for path in destination.rglob("*"):
        if path.is_symlink():
            raise SystemExit(f"Provider must not contain symbolic links: {path}")
        if path.is_file():
            actual.add(path.relative_to(destination).as_posix())
    if actual != expected:
        raise SystemExit("Provider file inventory differs from the reviewed source lock")
    for entry in locked["files"]:
        path = destination / entry["path"]
        data = path.read_bytes()
        if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise SystemExit(f"Provider file changed: {path}")

def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Houdini-Cycles-provider-bootstrap"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    destination = args.destination.resolve()
    manifest = destination / "provider.json"
    locked = provider_lock()
    if manifest.is_file():
        verify_provider(destination, locked)
        print(f"Verified official DLSS headers {COMMIT} at {destination}")
        return
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit("Use an empty destination; existing files are never replaced")
    destination.mkdir(parents=True, exist_ok=True)
    tree = json.loads(fetch(f"https://api.github.com/repos/NVIDIA/DLSS/git/trees/{COMMIT}?recursive=1"))
    if tree.get("truncated"):
        raise SystemExit("Incomplete official SDK tree")
    entries = []
    approved = {entry["path"]: entry for entry in locked["files"]}
    for entry in tree["tree"]:
        name = entry["path"]
        if entry["type"] != "blob" or not (name.startswith("include/") or name in {"README.md", "LICENSE.txt"}):
            continue
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise SystemExit("Invalid SDK source path")
        data = fetch(f"https://raw.githubusercontent.com/NVIDIA/DLSS/{COMMIT}/{name}")
        identity = {"path": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        if approved.get(name) != identity:
            raise SystemExit(f"Official SDK file differs from the reviewed source lock: {name}")
        git_blob = b"blob " + str(len(data)).encode() + b"\0" + data
        if hashlib.sha1(git_blob).hexdigest() != entry["sha"]:
            raise SystemExit(f"Official Git blob mismatch: {name}")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        entries.append(identity)
    required = {"include/nvsdk_ngx.h", "include/nvsdk_ngx_standalone_cuda.h", "include/nvsdk_ngx_loader.h"}
    if not required.issubset({entry["path"] for entry in entries}):
        raise SystemExit("Official SDK lacks the header-only CUDA provider")
    if sorted(entries, key=lambda entry: entry["path"]) != locked["files"]:
        raise SystemExit("Official SDK inventory differs from the reviewed source lock")
    manifest.write_text(json.dumps(locked, indent=2) + "\n", encoding="utf-8")
    verify_provider(destination, locked)
    print(f"Fetched official DLSS headers {COMMIT} at {destination}; no feature DLLs copied")

if __name__ == "__main__":
    main()
