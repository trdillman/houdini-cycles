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
    if manifest.is_file():
        provider = json.loads(manifest.read_text(encoding="utf-8"))
        if provider.get("commit") != COMMIT or provider.get("repository") != REPOSITORY:
            raise SystemExit("Existing provider has a different source identity")
        for entry in provider["files"]:
            path = destination / entry["path"]
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise SystemExit(f"Provider file changed: {path}")
        print(f"Verified official DLSS headers {COMMIT} at {destination}")
        return
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit("Use an empty destination; existing files are never replaced")
    destination.mkdir(parents=True, exist_ok=True)
    tree = json.loads(fetch(f"https://api.github.com/repos/NVIDIA/DLSS/git/trees/{COMMIT}?recursive=1"))
    if tree.get("truncated"):
        raise SystemExit("Incomplete official SDK tree")
    entries = []
    for entry in tree["tree"]:
        name = entry["path"]
        if entry["type"] != "blob" or not (name.startswith("include/") or name in {"README.md", "LICENSE.txt"}):
            continue
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise SystemExit("Invalid SDK source path")
        data = fetch(f"https://raw.githubusercontent.com/NVIDIA/DLSS/{COMMIT}/{name}")
        git_blob = b"blob " + str(len(data)).encode() + b"\0" + data
        if hashlib.sha1(git_blob).hexdigest() != entry["sha"]:
            raise SystemExit(f"Official Git blob mismatch: {name}")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        entries.append({"path": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
    required = {"include/nvsdk_ngx.h", "include/nvsdk_ngx_standalone_cuda.h", "include/nvsdk_ngx_loader.h"}
    if not required.issubset({entry["path"] for entry in entries}):
        raise SystemExit("Official SDK lacks the header-only CUDA provider")
    manifest.write_text(json.dumps({"repository": REPOSITORY, "commit": COMMIT, "files": entries}, indent=2) + "\n", encoding="utf-8")
    print(f"Fetched official DLSS headers {COMMIT} at {destination}; no feature DLLs copied")

if __name__ == "__main__":
    main()
