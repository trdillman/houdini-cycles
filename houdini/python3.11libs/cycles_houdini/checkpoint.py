"""Prepare content-bound, single-frame husk checkpoint renders.

SPDX-License-Identifier: Apache-2.0
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable

_EXECUTION_PROPERTIES = {"cycles:time_limit", "houdini:timelimit"}


def _flatten_for_identity(stage: Any) -> bytes:
    from pxr import Usd

    flattened = stage.Flatten(addSourceFileComment=False)
    snapshot = Usd.Stage.Open(flattened)
    for prim in snapshot.TraverseAll():
        for prop in list(prim.GetAuthoredProperties()):
            name = prop.GetName()
            if name.startswith("cycles:checkpoint_") or name in _EXECUTION_PROPERTIES:
                prim.RemoveProperty(name)
    return flattened.ExportToString().encode("utf-8")


def _hash_stable_file(path: Path) -> str:
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"Checkpoint input changed while being hashed: {path}")
    return digest.hexdigest()


def scene_identity(stage: Any, frame: float, *, settings_path: str = "", extra_dependencies: Iterable[Path] = ()) -> tuple[str, dict[str, Any]]:
    """Hash composed USD values, frame and resolved external asset contents.

    Call this for every launch, including resume. The native adapter additionally
    binds raw film to the compiled build identity and exact film/pass layout.
    Input layers must stay fixed during a render. Declare dependencies hidden
    inside custom shaders/procedurals with ``extra_dependencies``.
    """
    from pxr import UsdUtils

    frame = float(frame)
    if not math.isfinite(frame):
        raise ValueError("Checkpoint frame must be finite")
    _, assets, unresolved = UsdUtils.ComputeAllDependencies(stage.GetRootLayer().identifier)
    dependencies: set[Path] = set()
    missing: list[str] = []
    for asset in [*assets, *unresolved]:
        value = str(asset)
        if "<UDIM>" in value:
            pattern = value.replace("<UDIM>", "[0-9][0-9][0-9][0-9]")
            candidate = Path(pattern)
            matches = list(candidate.parent.glob(candidate.name))
            if not matches:
                missing.append(value)
            dependencies.update(path.resolve() for path in matches if path.is_file())
        else:
            candidate = Path(value)
            if candidate.is_file():
                dependencies.add(candidate.resolve())
            else:
                missing.append(value)
    for dependency in extra_dependencies:
        candidate = Path(dependency).resolve(strict=True)
        if not candidate.is_file():
            raise ValueError(f"Checkpoint dependency is not a file: {candidate}")
        dependencies.add(candidate)
    if missing:
        raise ValueError("Cannot bind checkpoint to unresolved assets: " + ", ".join(sorted(set(missing))))
    manifest = {
        "schema": 1,
        "frame": format(frame, ".17g"),
        "settings": settings_path,
        "composed_usd_sha256": hashlib.sha256(_flatten_for_identity(stage)).hexdigest(),
        "dependencies": [
            {"path": str(path), "sha256": _hash_stable_file(path)}
            for path in sorted(dependencies, key=lambda path: str(path))
        ],
    }
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest(), manifest


def prepare_render(
    source: Path,
    output_layer: Path,
    settings_path: str,
    checkpoint_file: Path,
    *,
    frame: float = 1,
    resume: bool = False,
    interval: float = 60,
    max_payload_mb: int = 8192,
    time_limit: float | None = None,
    extra_dependencies: Iterable[Path] = (),
) -> dict[str, Any]:
    from pxr import Sdf, Usd, UsdRender

    if not math.isfinite(interval) or interval < 0:
        raise ValueError("Checkpoint interval must be finite and nonnegative")
    if isinstance(max_payload_mb, bool) or not isinstance(max_payload_mb, int) or not 1 <= max_payload_mb <= 262144:
        raise ValueError("Checkpoint memory budget must be between 1 and 262144 MiB")
    if time_limit is not None and (not math.isfinite(time_limit) or time_limit < 0):
        raise ValueError("Render time limit must be finite and nonnegative")
    source = Path(source).resolve(strict=True)
    output_layer = Path(output_layer).resolve()
    checkpoint_file = Path(checkpoint_file).resolve()
    manifest_file = output_layer.with_suffix(output_layer.suffix + ".inputs.json")
    if output_layer == source or checkpoint_file == source or manifest_file == source:
        raise ValueError("Prepared render layer must not overwrite the input USD")
    if len({output_layer, checkpoint_file, manifest_file}) != 3:
        raise ValueError("Checkpoint, render layer, and manifest must use different paths")
    stage = Usd.Stage.Open(str(source))
    if stage is None:
        raise ValueError(f"Cannot open USD stage: {source}")
    prim = stage.GetPrimAtPath(settings_path)
    if not prim or not prim.IsA(UsdRender.Settings):
        raise ValueError(f"Not a RenderSettings prim: {settings_path}")
    identity, manifest = scene_identity(stage, frame, settings_path=settings_path,
                                        extra_dependencies=extra_dependencies)
    prepared = stage.Flatten(addSourceFileComment=False)
    render_stage = Usd.Stage.Open(prepared)
    settings = render_stage.GetPrimAtPath(settings_path)
    for name, value, type_name in (
        ("cycles:scene_frame", float(frame), Sdf.ValueTypeNames.Double),
        ("cycles:scene_fps", stage.GetTimeCodesPerSecond(), Sdf.ValueTypeNames.Double),
        ("cycles:checkpoint_file", str(Path(checkpoint_file).resolve()), Sdf.ValueTypeNames.String),
        ("cycles:checkpoint_identity", identity, Sdf.ValueTypeNames.String),
        ("cycles:checkpoint_resume", bool(resume), Sdf.ValueTypeNames.Bool),
        ("cycles:checkpoint_interval", float(interval), Sdf.ValueTypeNames.Double),
        ("cycles:checkpoint_max_mb", int(max_payload_mb), Sdf.ValueTypeNames.Int),
    ):
        settings.CreateAttribute(name, type_name, custom=True).Set(value)
    if time_limit is not None:
        settings.CreateAttribute("cycles:time_limit", Sdf.ValueTypeNames.Double, custom=True).Set(time_limit)
    output_layer.parent.mkdir(parents=True, exist_ok=True)
    if not prepared.Export(str(output_layer)):
        raise RuntimeError(f"Cannot write prepared render layer: {output_layer}")
    receipt = {"identity": identity, "input": str(source), "render_layer": str(output_layer),
               "settings": settings_path, "checkpoint": str(Path(checkpoint_file).resolve()),
               "resume": bool(resume), "manifest": manifest}
    manifest_file.write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt
