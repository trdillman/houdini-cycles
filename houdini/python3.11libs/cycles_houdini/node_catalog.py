"""Validated access to the exact-build Cycles shader-node catalog."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any


SCHEMA = "cycles_houdini.node_catalog.v1"
UI_ANNOTATION_SCHEMA = "cycles_houdini.node_ui_annotations.v1"
HDA_MANIFEST_SCHEMA = "cycles_houdini.shader_nodes_hda.v1"
AUTHORABLE_SOCKET_TYPES = {
    "boolean",
    "closure",
    "color",
    "color_array",
    "enum",
    "float",
    "float_array",
    "int",
    "int_array",
    "uint",
    "normal",
    "point",
    "string",
    "transform",
    "vector",
    "vector_array",
}
_SAFE_AUTHORING_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ENCODED_NAME_PREFIX = "_cyclesx_"
_OPERATOR_TYPE_OVERRIDES = {
    "principled_bsdf": "cycles::principled_surface::1.0",
    "mix_closure": "cycles::mix_shader::1.0",
}
_OPERATOR_LABEL_OVERRIDES = {
    "principled_bsdf": "Cycles Principled Surface",
    "mix_closure": "Cycles Mix Shader",
}


class CatalogError(ValueError):
    """Raised when a catalog cannot be used for Houdini authoring."""


@dataclass(frozen=True)
class CatalogSocket:
    name: str
    label: str
    type: str
    direction: str
    default: Any
    enum_values: tuple[dict[str, Any], ...]
    flags: tuple[str, ...]
    linkable: bool

    @property
    def authoring_name(self) -> str:
        return encode_authoring_name(self.name)


@dataclass(frozen=True)
class CatalogNode:
    id: str
    runtime_type: str
    display_label: str
    category: str
    authorability: str
    reason: str
    inputs: tuple[CatalogSocket, ...]
    outputs: tuple[CatalogSocket, ...]


@dataclass(frozen=True)
class OperatorSpec:
    node_id: str
    runtime_type: str
    type_name: str
    label: str
    shader_id: str
    category: str
    inputs: tuple[CatalogSocket, ...]
    outputs: tuple[CatalogSocket, ...]
    synthetic: bool = False


@dataclass(frozen=True)
class UiSocketAnnotation:
    widget: str
    minimum: float | None = None
    maximum: float | None = None
    strict_minimum: bool = False
    strict_maximum: bool = False
    help: str = ""


@dataclass(frozen=True)
class UiAnnotations:
    catalog_sha256: str
    sockets: dict[tuple[str, str], UiSocketAnnotation]

    def socket(self, node_id: str, socket_name: str) -> UiSocketAnnotation:
        try:
            return self.sockets[(node_id, socket_name)]
        except KeyError as error:
            raise CatalogError(f"missing UI annotation for {node_id}.{socket_name}") from error


@dataclass(frozen=True)
class NodeCatalog:
    schema: str
    cycles_commit: str
    catalog_sha256: str
    build_identity: dict[str, Any]
    build_features: tuple[str, ...]
    provenance: dict[str, Any]
    nodes: tuple[CatalogNode, ...]

    @property
    def exposed_nodes(self) -> tuple[CatalogNode, ...]:
        return tuple(node for node in self.nodes if node.authorability == "exposed")

    @property
    def excluded_nodes(self) -> tuple[CatalogNode, ...]:
        return tuple(node for node in self.nodes if node.authorability == "excluded")


def _discovery_resources() -> Path:
    from cycles_houdini.package_paths import houdini_root

    hpath = houdini_root()
    if (hpath / "config" / "cycles_node_catalog.json").is_file():
        return hpath / "config"
    root = hpath.parent
    staged = root / "hdCycles" / "hdCyclesDiscovery" / "resources"
    return staged if staged.is_dir() else root / "src" / "hdCycles" / "resources"


def package_catalog_path() -> Path:
    return _discovery_resources() / "cycles_node_catalog.json"


def package_ui_annotations_path() -> Path:
    return _discovery_resources() / "cycles_node_ui_annotations.json"


def encode_authoring_name(runtime_name: str) -> str:
    if _SAFE_AUTHORING_NAME.fullmatch(runtime_name) and not runtime_name.startswith(
        _ENCODED_NAME_PREFIX
    ):
        return runtime_name
    return _ENCODED_NAME_PREFIX + runtime_name.encode("utf-8").hex()


def decode_authoring_name(authoring_name: str) -> str:
    if not authoring_name.startswith(_ENCODED_NAME_PREFIX):
        return authoring_name
    encoded = authoring_name[len(_ENCODED_NAME_PREFIX) :]
    try:
        return bytes.fromhex(encoded).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as error:
        raise CatalogError(f"invalid encoded Cycles socket name: {authoring_name}") from error


def _operator_type_name(node_id: str) -> str:
    return _OPERATOR_TYPE_OVERRIDES.get(node_id, f"cycles::{node_id}::1.0")


def build_operator_specs(catalog: NodeCatalog) -> tuple[OperatorSpec, ...]:
    specs = [
        OperatorSpec(
            node_id=node.id,
            runtime_type=node.runtime_type,
            type_name=_operator_type_name(node.id),
            label=_OPERATOR_LABEL_OVERRIDES.get(node.id, f"Cycles {node.display_label}"),
            shader_id=f"cycles_{node.runtime_type}",
            category=node.category,
            inputs=node.inputs,
            outputs=node.outputs,
        )
        for node in catalog.exposed_nodes
    ]
    specs.append(
        OperatorSpec(
            node_id="material_output",
            runtime_type="material_output",
            type_name="cycles::material_output::1.0",
            label="Cycles Material Output",
            shader_id="cycles_material_output",
            category="shader",
            inputs=(
                CatalogSocket("fac", "Internal Mix", "float", "input", 0.0, (), (), True),
                CatalogSocket("Closure1", "Surface", "closure", "input", None, (), (), True),
                CatalogSocket(
                    "Closure2", "Secondary Surface", "closure", "input", None, (), (), True
                ),
            ),
            outputs=(
                CatalogSocket("Closure", "Surface", "closure", "output", None, (), (), True),
            ),
            synthetic=True,
        )
    )
    type_names = [spec.type_name for spec in specs]
    if len(type_names) != len(set(type_names)):
        raise CatalogError("generated Cycles operator type names are not unique")
    return tuple(specs)


def load_ui_annotations(
    catalog: NodeCatalog, path: Path | str | None = None
) -> UiAnnotations:
    annotation_path = Path(path) if path is not None else package_ui_annotations_path()
    try:
        payload = json.loads(annotation_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CatalogError(f"unable to read Cycles node UI annotations {annotation_path}: {error}") from error
    if not isinstance(payload, dict) or payload.get("schema") != UI_ANNOTATION_SCHEMA:
        raise CatalogError(f"unsupported Cycles node UI annotation schema in {annotation_path}")
    if payload.get("catalog_sha256") != catalog.catalog_sha256:
        raise CatalogError(
            f"UI annotations in {annotation_path} do not match catalog {catalog.catalog_sha256}"
        )
    known_inputs = {
        (node.id, socket.name): socket
        for node in catalog.exposed_nodes
        for socket in node.inputs
    }
    allowed_widgets = {
        "asset",
        "color_curve",
        "color_ramp",
        "float_curve",
        "integer_array",
        "transform",
        "vector_curve",
        "scalar",
        "color",
    }
    sockets: dict[tuple[str, str], UiSocketAnnotation] = {}
    raw_sockets = payload.get("sockets")
    if not isinstance(raw_sockets, dict):
        raise CatalogError(f"UI annotations in {annotation_path} are missing sockets")
    for qualified_name, raw_annotation in raw_sockets.items():
        if not isinstance(qualified_name, str) or "." not in qualified_name:
            raise CatalogError(f"invalid UI annotation socket key: {qualified_name!r}")
        node_id, socket_name = qualified_name.split(".", 1)
        key = (node_id, socket_name)
        if key not in known_inputs:
            raise CatalogError(f"UI annotation references unknown input {qualified_name}")
        if not isinstance(raw_annotation, dict) or raw_annotation.get("widget") not in allowed_widgets:
            raise CatalogError(f"invalid UI annotation for {qualified_name}")
        widget = raw_annotation["widget"]
        if widget == "scalar" and known_inputs[key].type not in {"float", "int"}:
            raise CatalogError(f"scalar UI annotation requires a numeric input: {qualified_name}")
        if widget == "color" and known_inputs[key].type != "color":
            raise CatalogError(f"color UI annotation requires a color input: {qualified_name}")
        minimum, maximum = raw_annotation.get("minimum"), raw_annotation.get("maximum")
        if (minimum is None) != (maximum is None):
            raise CatalogError(f"UI range needs both endpoints: {qualified_name}")
        if minimum is not None:
            if known_inputs[key].type not in {"float", "int", "color", "vector", "normal", "point"}:
                raise CatalogError(f"UI range requires a numeric input: {qualified_name}")
            if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                   for value in (minimum, maximum)) or minimum > maximum:
                raise CatalogError(f"invalid UI range for {qualified_name}")
        strict_minimum = raw_annotation.get("strict_minimum", False)
        strict_maximum = raw_annotation.get("strict_maximum", False)
        help_text = raw_annotation.get("help", "")
        if not isinstance(strict_minimum, bool) or not isinstance(strict_maximum, bool) or not isinstance(help_text, str):
            raise CatalogError(f"invalid UI range flags or help for {qualified_name}")
        if (strict_minimum or strict_maximum) and minimum is None:
            raise CatalogError(f"strict UI limits require a range: {qualified_name}")
        sockets[key] = UiSocketAnnotation(widget=widget, minimum=minimum, maximum=maximum,
            strict_minimum=strict_minimum, strict_maximum=strict_maximum, help=help_text)
    return UiAnnotations(catalog_sha256=catalog.catalog_sha256, sockets=sockets)


def catalog_payload_sha256(payload: dict[str, Any]) -> str:
    excluded = {"catalog_sha256"}
    identity_schema = payload.get("catalog_identity_schema")
    if identity_schema == "cycles_houdini.node_catalog_identity.v2":
        excluded.add("generation_audit")
    elif identity_schema is not None:
        raise CatalogError("unsupported catalog identity schema: " + str(identity_schema))
    # Legacy catalogs remain readable while bootstrapping the new exporter.
    # Final native qualification separately requires the semantic v2 identity.
    bound_payload = {key: value for key, value in payload.items() if key not in excluded}
    canonical = json.dumps(
        bound_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _socket_from_json(value: dict[str, Any]) -> CatalogSocket:
    return CatalogSocket(
        name=value["name"],
        label=value["label"],
        type=value["type"],
        direction=value["direction"],
        default=value.get("default"),
        enum_values=tuple(value.get("enum_values", ())),
        flags=tuple(value.get("flags", ())),
        linkable=bool(value.get("linkable", False)),
    )


def _node_from_json(value: dict[str, Any]) -> CatalogNode:
    return CatalogNode(
        id=value["id"],
        runtime_type=value["runtime_type"],
        display_label=value["display_label"],
        category=value["category"],
        authorability=value["authorability"],
        reason=value.get("reason", ""),
        inputs=tuple(_socket_from_json(socket) for socket in value.get("inputs", ())),
        outputs=tuple(_socket_from_json(socket) for socket in value.get("outputs", ())),
    )


def _validate_for_authoring(catalog: NodeCatalog) -> None:
    node_ids = [node.id for node in catalog.nodes]
    runtime_types = [node.runtime_type for node in catalog.nodes]
    if len(node_ids) != len(set(node_ids)):
        raise CatalogError("catalog node IDs are not unique")
    if len(runtime_types) != len(set(runtime_types)):
        raise CatalogError("catalog runtime types are not unique")
    if catalog.build_identity.get("cycles_commit") != catalog.cycles_commit:
        raise CatalogError("catalog build identity does not match cycles_commit")
    for node in catalog.nodes:
        if node.authorability not in {"exposed", "excluded"}:
            raise CatalogError(f"invalid authorability for node {node.id}: {node.authorability}")
        if node.authorability == "excluded" and not node.reason:
            raise CatalogError(f"excluded node {node.id} has no reason")
        for direction, sockets in (("input", node.inputs), ("output", node.outputs)):
            names = [socket.name for socket in sockets]
            if len(names) != len(set(names)):
                raise CatalogError(f"duplicate {direction} socket on node {node.id}")
            for socket in sockets:
                if socket.direction != direction:
                    raise CatalogError(
                        f"socket direction mismatch on {node.id}.{socket.name}: {socket.direction}"
                    )
                if (
                    node.authorability == "exposed"
                    and socket.type not in AUTHORABLE_SOCKET_TYPES
                ):
                    raise CatalogError(
                        f"unsupported exposed socket type {socket.type} on {node.id}.{socket.name}"
                    )


def load_catalog(path: Path | str | None = None) -> NodeCatalog:
    catalog_path = Path(path) if path is not None else package_catalog_path()
    try:
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CatalogError(f"unable to read Cycles node catalog {catalog_path}: {error}") from error
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise CatalogError(f"unsupported Cycles node catalog schema in {catalog_path}")
    expected_hash = payload.get("catalog_sha256")
    actual_hash = catalog_payload_sha256(payload)
    if expected_hash != actual_hash:
        raise CatalogError(
            f"catalog_sha256 mismatch in {catalog_path}: expected {expected_hash}, got {actual_hash}"
        )
    catalog = NodeCatalog(
        schema=payload["schema"],
        cycles_commit=payload["cycles_commit"],
        catalog_sha256=payload["catalog_sha256"],
        build_identity=dict(payload["build_identity"]),
        build_features=tuple(payload.get("build_features", ())),
        provenance=dict(payload["provenance"]),
        nodes=tuple(_node_from_json(node) for node in payload["nodes"]),
    )
    _validate_for_authoring(catalog)
    return catalog


def write_hda_manifest(
    catalog: NodeCatalog, hda_path: Path | str, manifest_path: Path | str
) -> dict[str, Any]:
    hda = Path(hda_path)
    manifest = Path(manifest_path)
    if not hda.is_file():
        raise CatalogError(f"shader-node HDA does not exist: {hda}")
    payload: dict[str, Any] = {
        "schema": HDA_MANIFEST_SCHEMA,
        "catalog_sha256": catalog.catalog_sha256,
        "cycles_commit": catalog.cycles_commit,
        "operator_count": len(build_operator_specs(catalog)),
        "hda_sha256": _sha256_file(hda),
    }
    manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary = manifest.with_name(manifest.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(manifest)
    return payload


def validate_hda_manifest(
    catalog: NodeCatalog, hda_path: Path | str, manifest_path: Path | str
) -> dict[str, Any]:
    hda = Path(hda_path)
    manifest = Path(manifest_path)
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CatalogError(f"unable to read shader-node HDA manifest {manifest}: {error}") from error
    if not isinstance(payload, dict) or payload.get("schema") != HDA_MANIFEST_SCHEMA:
        raise CatalogError(f"unsupported shader-node HDA manifest schema in {manifest}")
    if payload.get("catalog_sha256") != catalog.catalog_sha256:
        raise CatalogError("shader-node HDA manifest catalog SHA-256 mismatch")
    if payload.get("cycles_commit") != catalog.cycles_commit:
        raise CatalogError("shader-node HDA manifest Cycles commit mismatch")
    expected_count = len(build_operator_specs(catalog))
    if payload.get("operator_count") != expected_count:
        raise CatalogError(
            f"shader-node HDA manifest operator count mismatch: expected {expected_count}, "
            f"got {payload.get('operator_count')}"
        )
    actual_hda_hash = _sha256_file(hda)
    if payload.get("hda_sha256") != actual_hda_hash:
        raise CatalogError(
            f"shader-node HDA SHA-256 mismatch: expected {payload.get('hda_sha256')}, "
            f"got {actual_hda_hash}"
        )
    return payload
