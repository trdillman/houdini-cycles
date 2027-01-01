#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fetch immutable official MaterialX libraries/resources with Git blob verification."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import time
import urllib.request

REPOSITORY = "AcademySoftwareFoundation/MaterialX"
REVISION = "3b79bd735036dc96942836a9d076b6af3bd8fbdf"
VERSION = "1.39.3"
PREFIXES = ("libraries/", "resources/Materials/TestSuite/", "resources/Geometry/",
            "resources/Images/", "resources/Lights/")


def request(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "houdini-cycles-qualification"})
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return response.read()
        except (OSError, TimeoutError) as error:
            last = error
            if attempt < 3:
                time.sleep(1 + attempt)
    raise RuntimeError("Official source download failed: " + url) from last


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def download_asset(url: str, partial: Path, expected_size: int) -> bytes:
    """Keep received bytes across interrupted large public-asset transfers."""
    partial.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for attempt in range(8):
        offset = partial.stat().st_size if partial.is_file() else 0
        if offset == expected_size:
            return partial.read_bytes()
        headers = {"User-Agent": "houdini-cycles-qualification"}
        if offset:
            headers["Range"] = "bytes=" + str(offset) + "-"
        try:
            started = time.monotonic()
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=25) as response:
                append = offset > 0 and response.status == 206
                if append and not response.headers.get("Content-Range", "").startswith("bytes " + str(offset) + "-"):
                    raise RuntimeError("Unexpected upstream Content-Range")
                with partial.open("ab" if append else "wb") as destination:
                    while True:
                        block = response.read(64 * 1024)
                        if not block:
                            break
                        destination.write(block)
                        if destination.tell() > expected_size:
                            raise RuntimeError("Official asset exceeded its locked byte size")
                        if time.monotonic() - started > 120:
                            raise TimeoutError("Asset transfer attempt exceeded 120 seconds")
            if partial.stat().st_size != expected_size:
                raise OSError("Incomplete upstream asset transfer")
            return partial.read_bytes()
        except (OSError, TimeoutError) as error:
            last = error
            if attempt < 7:
                time.sleep(1)
    raise RuntimeError("Official asset transfer failed: " + url) from last


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    root = args.out_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    tree = json.loads(request(f"https://api.github.com/repos/{REPOSITORY}/git/trees/{REVISION}?recursive=1"))
    if tree.get("truncated"):
        raise RuntimeError("Official repository inventory was truncated")
    blobs = [item for item in tree["tree"] if item["type"] == "blob" and
             (item["path"].startswith(PREFIXES) or item["path"] == "LICENSE")]
    if not blobs:
        raise RuntimeError("Official source inventory is empty")
    print(json.dumps({"official_files": len(blobs), "official_bytes": sum(b["size"] for b in blobs)}), flush=True)
    (root / "official_git_inventory.json").write_text(json.dumps(blobs, indent=2) + "\n", encoding="utf-8")
    blobs.sort(key=lambda b: (0 if b["path"].startswith("resources/Materials/TestSuite/") else
                             1 if b["path"].startswith("libraries/") else 2, b["size"], b["path"]))

    def fetch(item: dict) -> dict:
        relative = Path(item["path"])
        destination = root / relative
        if not destination.resolve().is_relative_to(root):
            raise RuntimeError("Unexpected upstream path")
        payload = destination.read_bytes() if destination.is_file() else b""
        def git_sha(data: bytes) -> str:
            return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if git_sha(payload) != item["sha"]:
            url = f"https://raw.githubusercontent.com/{REPOSITORY}/{REVISION}/{item['path']}"
            payload = download_asset(url, root / ".downloads" / (item["sha"] + ".part"), item["size"])
            if git_sha(payload) != item["sha"]:
                raise RuntimeError("Official Git blob mismatch: " + item["path"])
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
        return {"path": item["path"], "git_blob_sha1": item["sha"],
                "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}

    with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 12))) as pool:
        assets = sorted(pool.map(fetch, blobs), key=lambda item: item["path"])
    descriptors = [{k: a[k] for k in ("path", "git_blob_sha1", "bytes")} for a in assets]
    manifest = {"schema": 1, "repository": "https://github.com/" + REPOSITORY,
                "revision": REVISION, "materialx_version": VERSION,
                "git_tree_sha1": tree["sha"], "assets": assets,
                "tree_sha256": hashlib.sha256(canonical(descriptors)).hexdigest()}
    (root / "official_corpus_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"files": len(assets), "bytes": sum(a["bytes"] for a in assets),
                      "manifest": str(root / "official_corpus_manifest.json")}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
