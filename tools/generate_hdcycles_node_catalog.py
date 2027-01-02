#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Blender Foundation
# SPDX-License-Identifier: Apache-2.0
"""Bind native NodeType reflection to the package's discovery and authoring catalogs.

Build export_cycles_node_catalog against the final renderer, capture its stdout, and pass that
JSON here. No source parser or hand-maintained node list substitutes for native reflection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


SCHEMA = "cycles_houdini.node_catalog.v1"
IDENTITY_SCHEMA = "cycles_houdini.node_catalog_identity.v2"
AUTHORABLE = {
    "boolean", "closure", "color", "color_array", "enum", "float", "float_array",
    "int", "int_array", "uint", "normal", "point", "string", "transform", "vector", "vector_array",
}
# SocketType::type_name in native Cycles spells arrays "array_<type>".
# The authoring schema uses "<type>_array". Keep the native reflection intact
# for its raw hash and adapt only types already supported by both front ends.
NATIVE_AUTHORING_TYPES = {
    "array_float": "float_array", "array_int": "int_array",
    "array_color": "color_array", "array_vector": "vector_array",
}

# Keys are native NodeType identifiers and raw socket names, never display labels.
# Apply only when the exact runtime reflection contains the socket.
NATIVE_SOCKET_UI_ANNOTATIONS = {
    "principled_bsdf.transmission_roughness": {
        "widget": "scalar", "minimum": -1, "maximum": 1,
        "strict_minimum": True, "strict_maximum": True,
        "help": "Independent refraction roughness. Negative values (default -1) follow Roughness. Zero gives smooth transmission; reflection keeps Roughness.",
    },
    "principled_hair_bsdf.tt_roughness_scale": {
        "widget": "scalar", "minimum": 0.0001, "maximum": 8,
        "strict_minimum": True, "strict_maximum": False,
        "help": "Chiang TT longitudinal variance multiplier (default 0.25). Larger values widen transmitted highlights. The native kernel accepts up to 10000. Ignored by the Huang model.",
    },
    "principled_hair_bsdf.trt_roughness_scale": {
        "widget": "scalar", "minimum": 0.0001, "maximum": 8,
        "strict_minimum": True, "strict_maximum": False,
        "help": "Chiang TRT and residual longitudinal variance multiplier (default 4). Larger values widen internal-reflection highlights. The native kernel accepts up to 10000. Ignored by Huang.",
    },
    "principled_hair_bsdf.closure_weight": {
        "widget": "color", "minimum": 0, "maximum": 4,
        "strict_minimum": True, "strict_maximum": False,
        "help": "Per-channel surface weight (default white). Multiplies the Hair closure independently of absorption Tint. HDR values above one are retained.",
    },
    "principled_hair_bsdf.random": {
        "widget": "scalar", "minimum": 0, "maximum": 1,
        "strict_minimum": False, "strict_maximum": False,
        "help": "Linked random value controls melanin and roughness randomization. Unconnected uses native per-curve random. Karma Hair custom Hair ID and seed are translated through real White Noise graph nodes.",
    },
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def source_digest(root: Path, files: list[Path]) -> str:
    bound = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
        bound.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        bound.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return bound.hexdigest()


def semantic_payload(payload: dict[str, Any]) -> dict[str, Any]:
    # The generator executable links the generated header. Its bytes and the
    # renderer repository stamp must never enter the identity embedded there.
    return {key: value for key, value in payload.items()
            if key not in {"catalog_sha256", "generation_audit"}}


def reflection_identity(root: Path, engine: Path, cache: Path) -> tuple[dict, list[str]]:
    commit = subprocess.check_output(["git", "-C", str(engine), "rev-parse", "HEAD"], text=True).strip()
    engine_files = [p for p in (engine / "src").rglob("*") if p.is_file()]
    extensions = [root / "src/hdCycles" / name for name in (
        "dome_texture.h", "dome_texture.cpp", "graph_util.h", "outline.h", "outline.cpp",
        "parallax_occlusion.h", "parallax_occlusion.cpp")]
    identity = {"cycles_commit": commit, "source_tree_sha256": source_digest(engine, engine_files),
                "renderer_extensions_sha256": source_digest(root, extensions)}
    features = sorted(line.split(":", 1)[0] + "=" + line.split("=", 1)[1]
                      for line in cache.read_text(encoding="utf-8").splitlines()
                      if re.match(r"WITH_CYCLES_[A-Z0-9_]+:BOOL=", line))
    return identity, features


def authoring_name(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and not name.startswith("_cyclesx_"):
        return name
    return "_cyclesx_" + name.encode("utf-8").hex()


def make_catalog(raw: dict[str, Any], identity: dict[str, Any], features: list[str],
                 provenance: dict[str, Any]) -> dict[str, Any]:
    if raw.get("schema") != "cycles_houdini.native_node_reflection.v1":
        raise ValueError("input must come from the native NodeType reflection exporter")
    nodes = []
    seen = set()
    for entry in sorted(raw["nodes"], key=lambda n: n["runtime_type"]):
        name = entry["runtime_type"]
        if name in seen or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError(f"invalid or duplicate runtime type: {name}")
        seen.add(name)
        sockets = {direction: [dict(socket, type=NATIVE_AUTHORING_TYPES.get(socket["type"], socket["type"]))
                               for socket in entry[direction]] for direction in ("inputs", "outputs")}
        unsupported = sorted({s["type"] for d in ("inputs", "outputs") for s in sockets[d]
                              if s["type"] not in AUTHORABLE})
        # Conversion and output internals are produced by ShaderGraph, not user-authored.
        reason = ("unsupported socket types: " + ", ".join(unsupported)) if unsupported else ""
        if name == "output" or name.startswith("convert_") or name in {"proxy", "bump_proxy"}:
            reason = "internal ShaderGraph node"
        for direction in ("inputs", "outputs"):
            socket_names = set()
            for socket in sockets[direction]:
                if socket["name"] in socket_names or socket["direction"] != direction[:-1]:
                    raise ValueError(f"invalid {direction} on {name}")
                socket_names.add(socket["name"])
        nodes.append({
            "id": name, "runtime_type": name,
            "display_label": name.replace("_", " ").title(), "category": "shader",
            "authorability": "excluded" if reason else "exposed", "reason": reason,
            "inputs": sockets["inputs"], "outputs": sockets["outputs"],
        })
    if not nodes:
        raise ValueError("native reflection returned no shader nodes")
    exporter_sha = provenance["exporter_sha256"]
    if not re.fullmatch(r"[0-9a-fA-F]{64}", exporter_sha):
        raise ValueError("generation exporter SHA256 is missing or malformed")
    payload = {"schema": SCHEMA, "catalog_identity_schema": IDENTITY_SCHEMA,
               "cycles_commit": identity["cycles_commit"],
               "build_identity": identity, "build_features": sorted(features),
               "provenance": {"raw_catalog_sha256": digest(canonical(raw)),
                              "exporter_cycles_commit": identity["cycles_commit"],
                              "exporter_build_features": sorted(features),
                              "source_tree_sha256": identity["source_tree_sha256"]},
               "generation_audit": {"exporter_sha256": exporter_sha.lower(),
                   "exporter_role": "generation_executable_not_final_binary"}, "nodes": nodes}
    payload["catalog_sha256"] = digest(canonical(semantic_payload(payload)))
    return payload


def bind_ui_annotations(catalog: dict[str, Any], annotations: dict[str, Any]) -> dict[str, Any]:
    # Match load_ui_annotations: an existing socket on an excluded node is not
    # authorable. Reject stale annotations here, before writing generated files.
    known = {n["id"] + "." + s["name"] for n in catalog["nodes"]
             if n["authorability"] == "exposed" for s in n["inputs"]}
    bound = dict(annotations, sockets={key: dict(value) for key, value in annotations["sockets"].items()})
    for key, annotation in NATIVE_SOCKET_UI_ANNOTATIONS.items():
        if key in known:
            bound["sockets"][key] = dict(annotation)
    unknown = set(bound["sockets"]) - known
    if unknown:
        raise ValueError(f"UI annotations reference removed or non-authorable inputs: {sorted(unknown)}")
    bound["catalog_sha256"] = catalog["catalog_sha256"]
    return bound


def header(catalog: dict[str, Any], annotations: dict[str, Any]) -> str:
    quote = lambda v: json.dumps(v, ensure_ascii=True)
    out = ["// Generated by tools/generate_hdcycles_node_catalog.py; do not edit.", "#pragma once",
           "", "namespace hdcycles_catalog {",
           "struct CatalogSocket { const char *raw_name; const char *authoring_name; const char *label; const char *direction; const char *type; const char *default_json; const char *enum_json; const char *flags; const char *widget; bool linkable; };",
           "struct CatalogNode { const char *id; const char *runtime_type; const char *label; unsigned int socket_offset; unsigned int socket_count; };",
           f'inline constexpr const char kCatalogSha256[] = {quote(catalog["catalog_sha256"])};',
           f'inline constexpr const char kCyclesCommit[] = {quote(catalog["cycles_commit"])};']
    nodes = [n for n in catalog["nodes"] if n["authorability"] == "exposed"]
    out += [f"inline constexpr unsigned int kCatalogNodeCount = {len(nodes)};",
            f"inline constexpr unsigned int kExposedNodeCount = {len(nodes)};",
            f'inline constexpr unsigned int kRegisteredNodeCount = {len(catalog["nodes"])};',
            "inline constexpr CatalogSocket kCatalogSockets[] = {"]
    records = []
    offset = 0
    for node in nodes:
        sockets = node["inputs"] + node["outputs"]
        for socket in sockets:
            widget = annotations.get("sockets", {}).get(node["id"] + "." + socket["name"], {}).get("widget", "")
            fields = [socket["name"], authoring_name(socket["name"]), socket["label"],
                      socket["direction"], socket["type"],
                      canonical(socket["default"]).decode(), canonical(socket["enum_values"]).decode(),
                      ",".join(socket["flags"]), widget]
            out.append("  {" + ", ".join(quote(v) for v in fields) + ", " +
                       ("true" if socket["linkable"] else "false") + "},")
        records.append("  {" + ", ".join(quote(node[k]) for k in ("id", "runtime_type", "display_label")) +
                       f", {offset}, {len(sockets)}" + "},")
        offset += len(sockets)
    return "\n".join(out + ["};", "inline constexpr CatalogNode kCatalogNodes[] = {"] + records +
                     ["};", "} // namespace hdcycles_catalog", ""])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reflection-json", type=Path, required=True)
    parser.add_argument("--exporter", type=Path, required=True)
    parser.add_argument("--engine-source", type=Path, required=True)
    parser.add_argument("--build-cache", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    engine = args.engine_source.resolve()
    root = args.repo_root.resolve()
    # Re-run the named executable and compare semantic output: a stale JSON from another
    # exporter or renderer build must never silently acquire the new build identity.
    exporter_sha256 = digest(args.exporter.read_bytes())
    emitted = subprocess.check_output([str(args.exporter.resolve())], text=True, encoding="utf-8", timeout=120)
    if digest(args.exporter.read_bytes()) != exporter_sha256:
        raise ValueError("native exporter changed during catalog generation")
    raw = json.loads(args.reflection_json.read_text(encoding="utf-8-sig"))
    if raw != json.loads(emitted):
        raise ValueError("reflection JSON differs from the current native exporter output")
    identity, features = reflection_identity(root, engine, args.build_cache)
    commit = identity["cycles_commit"]
    provenance = {"exporter_sha256": exporter_sha256}
    catalog = make_catalog(raw, identity, features, provenance)
    resources = root / "src/hdCycles/resources"
    annotations_path = resources / "cycles_node_ui_annotations.json"
    annotations = json.loads(annotations_path.read_text(encoding="utf-8"))
    annotations = bind_ui_annotations(catalog, annotations)
    serialized = json.dumps(catalog, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    (resources / "cycles_node_catalog.json").write_text(serialized, encoding="utf-8")
    annotations_path.write_text(json.dumps(annotations, indent=2) + "\n", encoding="utf-8")
    (root / "src/hdCycles/cycles_node_catalog_generated.h").write_text(header(catalog, annotations), encoding="utf-8")
    print(json.dumps({"catalog_sha256": catalog["catalog_sha256"], "cycles_commit": commit,
                      "exposed_nodes": sum(n["authorability"] == "exposed" for n in catalog["nodes"]),
                      "registered_nodes": len(catalog["nodes"])}))


if __name__ == "__main__":
    main()
