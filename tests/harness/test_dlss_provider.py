# SPDX-License-Identifier: Apache-2.0
"""Provider integrity checks only; no NGX/CUDA calls or downloaded test inputs."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("bootstrap_dlss_sdk", ROOT / "tools/build/bootstrap_dlss_sdk.py")
sdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk)


@pytest.fixture
def provider(tmp_path, monkeypatch):
    data = {name: ("test header " + name).encode() for name in (
        "LICENSE.txt", "README.md", "include/nvsdk_ngx.h",
        "include/nvsdk_ngx_loader.h", "include/nvsdk_ngx_standalone_cuda.h")}
    locked = {"repository": sdk.REPOSITORY, "commit": sdk.COMMIT, "files": [
        {"path": name, "sha256": hashlib.sha256(value).hexdigest(), "bytes": len(value)}
        for name, value in sorted(data.items())]}
    lock = tmp_path / "source-lock.json"
    lock.write_text(json.dumps(locked), encoding="utf-8")
    monkeypatch.setattr(sdk, "LOCK_PATH", lock)
    destination = tmp_path / "provider"
    destination.mkdir()
    for name, value in data.items():
        target = destination / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(value)
    manifest = destination / "provider.json"
    manifest.write_text(json.dumps(locked), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["bootstrap_dlss_sdk", "--destination", str(destination)])
    return destination, locked, data


def test_valid_provider_verifies_offline(provider, monkeypatch):
    monkeypatch.setattr(sdk, "fetch", lambda url: pytest.fail("Verified provider must work offline"))
    sdk.main()


@pytest.mark.parametrize("mutation", ["empty", "rewritten_hash", "extra_dll", "missing", "bytes"])
def test_destination_manifest_cannot_redefine_approved_provider(provider, mutation):
    destination, locked, _ = provider
    forged = copy.deepcopy(locked)
    if mutation == "empty":
        forged["files"] = []
    elif mutation == "rewritten_hash":
        target = destination / forged["files"][0]["path"]
        target.write_bytes(b"changed SDK")
        forged["files"][0].update(sha256=hashlib.sha256(target.read_bytes()).hexdigest(), bytes=target.stat().st_size)
    elif mutation == "extra_dll":
        (destination / "nvngx_dlssd.dll").write_bytes(b"not authorized for staging")
    elif mutation == "missing":
        (destination / "include/nvsdk_ngx.h").unlink()
    elif mutation == "bytes":
        (destination / "include/nvsdk_ngx.h").write_bytes(b"changed SDK")
    (destination / "provider.json").write_text(json.dumps(forged), encoding="utf-8")
    with pytest.raises(SystemExit):
        sdk.main()


@pytest.mark.parametrize("mutation", [None, "altered_blob", "missing", "truncated"])
def test_fresh_fetch_must_match_source_lock(provider, monkeypatch, tmp_path, mutation):
    _, _, data = provider
    destination = tmp_path / "fresh"
    monkeypatch.setattr(sys, "argv", ["bootstrap_dlss_sdk", "--destination", str(destination)])
    entries = [{"path": name, "type": "blob", "sha": hashlib.sha1(
        b"blob " + str(len(value)).encode() + b"\0" + value).hexdigest()}
        for name, value in data.items()]
    if mutation == "missing":
        entries = entries[1:]

    def fetch(url):
        if "/git/trees/" in url:
            return json.dumps({"tree": entries, "truncated": mutation == "truncated"}).encode()
        name = url.split(sdk.COMMIT + "/", 1)[1]
        return b"altered" if mutation == "altered_blob" else data[name]

    monkeypatch.setattr(sdk, "fetch", fetch)
    if mutation:
        with pytest.raises(SystemExit):
            sdk.main()
        assert not (destination / "provider.json").exists()
    else:
        sdk.main()
        sdk.verify_provider(destination, sdk.provider_lock())


def test_source_lock_pins_complete_official_inventory():
    locked = json.loads((ROOT / "tools/build/dlss-provider-lock.json").read_text())
    assert locked["commit"] == sdk.COMMIT and locked["repository"] == sdk.REPOSITORY
    assert len(locked["files"]) == 25
    assert all(entry["path"].startswith("include/") or entry["path"] in {"README.md", "LICENSE.txt"}
               for entry in locked["files"])
    assert all(len(entry["sha256"]) == 64 and entry["bytes"] > 0 for entry in locked["files"])
