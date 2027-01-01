#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Houdini Cycles contributors
# SPDX-License-Identifier: Apache-2.0
"""Bind native MaterialX/USD filename resolution to pinned source asset bytes.

This complements the per-node source graph/literal contract. It does not prove
that a renderer sampled an image, or that a missing-image default is correct.
Missing files are accepted only as an explicitly captured original reference.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import json


class AssetContractError(RuntimeError):
    pass


def _key(path: str) -> str:
    return os.path.normcase(path.replace("/", os.sep).replace("\\", os.sep))


def load_asset_lock(path: Path) -> dict:
    lock = json.loads(Path(path).read_text(encoding="utf-8"))
    assets = {}
    for entry in lock["assets"]:
        key = _key(entry["path"])
        if key in assets:
            raise AssetContractError("Duplicate pinned asset path: " + entry["path"])
        assets[key] = entry
    return assets


def pin_file(path: str, corpus_root: Path, assets: dict) -> dict:
    resolved = Path(path)
    if not resolved.is_absolute() or not resolved.is_file():
        raise AssetContractError("Resolved asset is not an existing absolute file: " + path)
    resolved, root = resolved.resolve(), Path(corpus_root).resolve()
    if not resolved.is_relative_to(root):
        raise AssetContractError("Resolved asset is outside the pinned corpus: " + str(resolved))
    relative = resolved.relative_to(root).as_posix()
    entry = assets.get(_key(relative))
    if entry is None:
        raise AssetContractError("Resolved asset is absent from the pinned lock: " + relative)
    payload = resolved.read_bytes()
    blob = hashlib.sha1(b"blob " + str(len(payload)).encode("ascii") + b"\0" + payload).hexdigest()
    if len(payload) != entry["bytes"] or blob != entry["git_blob_sha1"]:
        raise AssetContractError("Resolved asset bytes differ from the pinned Git blob: " + relative)
    return {"path": str(resolved), "asset": entry["path"], "bytes": len(payload),
            "git_blob_sha1": blob, "sha256": hashlib.sha256(payload).hexdigest()}


def capture_materialx_assets(document, search_path, corpus_root: Path, lock_path: Path) -> list[dict]:
    """Capture native SDK resolution before relocating/normalizing a document.

    Use the source document and its real search path. This snapshots the native
    document and invokes MaterialX.flattenFilenames without changing the caller.
    Capture custom implementation libraries as well when they hold filename
    inputs, then verify their emitted copies with verify_materialx_assets.
    """
    import MaterialX as mx
    assets = load_asset_lock(lock_path)
    original = {element.getNamePath(): element for element in document.traverseTree()
                if isinstance(element, mx.ValueElement) and element.getType() == "filename" and
                element.hasValueString() and element.getValueString()}
    snapshot = mx.createDocument()
    snapshot.copyContentFrom(document)
    snapshot.setSourceUri(document.getSourceUri())
    if document.hasDataLibrary():
        snapshot.setDataLibrary(document.getDataLibrary())
    mx.flattenFilenames(snapshot, search_path)
    result = []
    for logical_path, source in original.items():
        flattened = snapshot.getDescendant(logical_path)
        canonical = flattened.getValueString()
        # The SDK leaves genuinely unresolved references relative. Never search
        # by basename or reinterpret a file relative to the relocated graph.
        path = Path(canonical)
        exists = path.is_absolute() and path.is_file()
        result.append({"logical_path": logical_path, "value": source.getValueString(),
                       "canonical_value": canonical, "source_uri": source.getActiveSourceUri(),
                       "original_missing": not exists,
                       "identity": pin_file(canonical, corpus_root, assets) if exists else None})
    return result


def verify_asset_binding(source_assets: list[dict], authored: str, resolved: str,
                         corpus_root: Path, assets: dict) -> dict:
    """Verify an observed native resolver result against captured originals."""
    if not authored:
        raise AssetContractError("Empty observed filename requires an explicit source contract")
    if resolved:
        observed = pin_file(resolved, corpus_root, assets)
        matches = [source for source in source_assets if not source["original_missing"] and
                   source.get("identity") and source["identity"]["asset"] == observed["asset"] and
                   source["identity"]["sha256"] == observed["sha256"]]
        if not matches:
            raise AssetContractError("Authored filename resolved to another source asset: " + authored)
        return {"authored": authored, "resolved": resolved, "original_missing": False,
                "identity": observed, "source_logical_paths": [item["logical_path"] for item in matches]}
    matches = [source for source in source_assets if source["original_missing"] and
               source.get("identity") is None and source.get("source_uri") and
               source["canonical_value"] == authored]
    if not matches:
        raise AssetContractError("Authored filename became unresolved without original missing provenance: " + authored)
    return {"authored": authored, "resolved": "", "original_missing": True, "identity": None,
            "source_logical_paths": [item["logical_path"] for item in matches],
            "source_uris": sorted({item["source_uri"] for item in matches})}


def verify_usd_assets(stage, source_assets: list[dict], corpus_root: Path, lock_path: Path) -> list[dict]:
    """Read actual Shader AssetPath values/resolvedPath from a native USD stage.

    Source graph/literal checks must independently establish each shader's
    original identity. This validates bytes; it does not infer graph membership.
    Environment or geometry assets are intentionally outside this shader API.
    """
    from pxr import Sdf, UsdShade
    assets, result = load_asset_lock(lock_path), []
    for prim in stage.Traverse():
        if not prim.IsA(UsdShade.Shader):
            continue
        for attribute in prim.GetAttributes():
            if attribute.GetTypeName() != Sdf.ValueTypeNames.Asset:
                continue
            value = attribute.Get()
            if value is None or not value.path:
                continue
            result.append(dict(verify_asset_binding(source_assets, value.path, value.resolvedPath,
                corpus_root, assets), usd_attribute=str(attribute.GetPath())))
    return result


def verify_materialx_assets(document, search_path, source_assets: list[dict], corpus_root: Path,
                            lock_path: Path) -> list[dict]:
    """Verify an emitted scoped library/normalized graph's filename contents."""
    observed = capture_materialx_assets(document, search_path, corpus_root, lock_path)
    assets, result = load_asset_lock(lock_path), []
    for value in observed:
        resolved = value["identity"]["path"] if value["identity"] else ""
        result.append(dict(verify_asset_binding(source_assets, value["canonical_value"], resolved,
            corpus_root, assets), materialx_path=value["logical_path"]))
    return result
