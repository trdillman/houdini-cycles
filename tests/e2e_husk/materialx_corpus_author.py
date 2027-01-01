#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Native MaterialX discovery and UsdMtlx conversion for the official corpus gate."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import sys
import traceback

AUTHOR_SOURCE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
CONTRACT_SOURCE_SHA256 = hashlib.sha256(Path(__file__).with_name("materialx_corpus_contract.py").read_bytes()).hexdigest()
SOURCE_FILES = tuple("tests/e2e_husk/" + name for name in (
    "materialx_corpus_author.py", "materialx_corpus_contract.py", "materialx_asset_contract.py",
    "materialx_numeric_contract.py", "materialx_adapter_causality.py")) + ("tests/harness/runtime_command.py",)
SOURCE_FILE_SHA256 = {name: hashlib.sha256((Path(__file__).resolve().parents[2] / name).read_bytes()).hexdigest()
                      for name in SOURCE_FILES}

import MaterialX as mx
from MaterialX import PyMaterialXGenShader as gs
from pxr import Gf, Sdf, Sdr, Usd, UsdGeom, UsdLux, UsdRender, UsdShade, Vt

from materialx_corpus_contract import AUTHOR_DOCUMENT_TIMEOUT_SECONDS
from materialx_numeric_contract import POLICY as NUMERIC_POLICY, numeric_values, verify_numeric_interpretation

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
from runtime_command import run_logged_command


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def element_descriptor(element) -> dict:
    return {"category": element.getCategory(), "name": element.getName(),
            "attributes": {name: element.getAttribute(name) for name in sorted(element.getAttributeNames())},
            "children": [element_descriptor(child) for child in element.getChildren()]}


def element_semantic_sha256(element) -> str:
    fields = []
    def field(value):
        data = str(value).encode("utf-8")
        fields.append(str(len(data)).encode("ascii") + b":" + data)
    def visit(value):
        attributes = sorted(value.getAttributeNames())
        children = value.getChildren()
        field(value.getCategory()); field(value.getName()); field(len(attributes))
        for name in attributes:
            field(name); field(value.getAttribute(name))
        field(len(children))
        for child in children:
            visit(child)
    visit(element)
    return hashlib.sha256(b"".join(fields)).hexdigest()


def prepare_document_scope(content, source: Path, directory: Path, root: Path) -> dict:
    """Export only this source document's custom library into an isolated scope."""
    scope = directory / "libraries"
    scope.mkdir(parents=True, exist_ok=True)
    from materialx_asset_contract import capture_materialx_assets, verify_materialx_assets
    asset_lock = Path(__file__).resolve().parents[1] / "fixtures/materialx/official_1_39_3_manifest.json"
    original_search = mx.FileSearchPath(str(source.parent)); original_search.append(str(root)); original_search.append(str(root / "resources"))
    source_assets = capture_materialx_assets(content, original_search, root, asset_lock)
    library = mx.createDocument()
    for name in content.getAttributeNames():
        library.setAttribute(name, content.getAttribute(name))
    declarations = []
    def origin_of(child):
        uri = child.getActiveSourceUri() or str(source)
        return (Path(uri) if Path(uri).is_absolute() else source.parent / uri).resolve()
    definitions = {child.getName() for child in content.getChildren() if child.getCategory() == "nodedef" and
                   not origin_of(child).is_relative_to(root / "libraries")}
    for child in content.getChildren():
        category = child.getCategory()
        if category not in ("nodedef", "implementation", "typedef", "unitdef", "unittypedef", "targetdef", "geompropdef", "nodegraph"):
            continue
        if category == "nodegraph" and child.getNodeDefString() not in definitions:
            continue
        if origin_of(child).is_relative_to(root / "libraries"):
            continue
        if category == "implementation" and child.getNodeDefString() not in definitions:
            continue
        clone = library.addChildOfCategory(category, child.getName())
        clone.copyContentFrom(child)
        clone.setSourceUri("")
        # Included implementations may reference adjacent external source files.
        origin = origin_of(child)
        if clone.hasAttribute("file") and clone.getAttribute("file"):
            external = Path(clone.getAttribute("file"))
            if not external.is_absolute():
                clone.setAttribute("file", (origin.parent / external).resolve().as_posix())
        declarations.append({"category": category, "name": child.getName(), "source_uri": str(origin),
                             "source_asset": origin.relative_to(root).as_posix(),
                             "node_def": child.getAttribute("nodedef"), "target": child.getAttribute("target"),
                             "semantic_sha256": element_semantic_sha256(child)})
    search = mx.FileSearchPath(str(source.parent)); search.append(str(root)); search.append(str(root / "resources"))
    mx.flattenFilenames(library, search)
    for declaration in declarations:
        declaration["emitted_semantic_sha256"] = element_semantic_sha256(library.getChild(declaration["name"]))
    path = scope / "corpus_definitions.mtlx"
    mx.writeToXmlFile(library, str(path))
    emitted = mx.createDocument(); mx.readFromXmlFile(emitted, str(path))
    bindings = verify_materialx_assets(emitted, mx.FileSearchPath(str(scope)), source_assets, root, asset_lock)
    return {"directory": str(scope), "path": str(path), "sha256": digest(path),
            "source_document": str(source), "source_document_sha256": digest(source),
            "declarations": declarations,
            "asset_contract": {"source_assets": source_assets, "bindings": bindings, "verified": True},
            "declarations_sha256": hashlib.sha256(canonical(declarations)).hexdigest()}


def read_obj(path: Path) -> tuple:
    positions, texcoords, normals, counts, indices, uv, ns = [], [], [], [], [], [], []
    for line in path.read_text(encoding="utf-8", errors="strict").splitlines():
        tokens = line.split()
        if not tokens or tokens[0].startswith("#"):
            continue
        if tokens[0] == "v":
            positions.append(Gf.Vec3f(*map(float, tokens[1:4])))
        elif tokens[0] == "vt":
            texcoords.append(Gf.Vec2f(*map(float, tokens[1:3])))
        elif tokens[0] == "vn":
            normals.append(Gf.Vec3f(*map(float, tokens[1:4])))
        elif tokens[0] == "f":
            counts.append(len(tokens) - 1)
            for token in tokens[1:]:
                fields = token.split("/")
                def offset(raw: str, size: int) -> int:
                    value = int(raw)
                    return value - 1 if value > 0 else size + value
                indices.append(offset(fields[0], len(positions)))
                uv.append(texcoords[offset(fields[1], len(texcoords))] if len(fields) > 1 and fields[1] else None)
                ns.append(normals[offset(fields[2], len(normals))] if len(fields) > 2 and fields[2] else None)
    if not positions or not counts or min(indices) < 0 or max(indices) >= len(positions):
        raise RuntimeError("Official geometry has no valid polygon mesh")
    return positions, counts, indices, uv, ns


def connect(input_port, element) -> None:
    if isinstance(element, mx.Output):
        parent = element.getParent()
        if isinstance(parent, mx.NodeGraph):
            input_port.setNodeGraphString(parent.getName())
            input_port.setOutputString(element.getName())
        else:
            input_port.setConnectedNode(element.getConnectedNode())
            input_port.setOutputString(element.getOutputString())
    else:
        input_port.setConnectedNode(element)


def resolve_source(port, seen=None):
    """Resolve a content graph edge through outputs and graph interfaces."""
    seen = set() if seen is None else seen
    key = port.getNamePath()
    if key in seen:
        raise RuntimeError("Cyclic source port resolution: " + key)
    seen.add(key)
    # A multioutput node's own output is a value produced by that node. Its
    # optional empty value attribute is not a disconnected graph interface.
    if isinstance(port, mx.Output) and isinstance(port.getParent(), mx.Node):
        return port.getParent(), port.getName(), None
    # getConnectedNode can traverse an interface implicitly while leaving the
    # consumer's output string empty. Resolve its actual interface port first,
    # retaining named multi-output selections and interface-owned values.
    if port.getInterfaceName():
        parent = port.getParent()
        graph = parent if isinstance(parent, (mx.NodeGraph, mx.Document)) else parent.getParent()
        interface = graph.getInput(port.getInterfaceName()) if isinstance(graph, (mx.NodeGraph, mx.Document)) else None
        if interface is None and isinstance(graph, mx.NodeGraph):
            definition = graph.getNodeDef()
            interface = definition.getActiveInput(port.getInterfaceName()) if definition is not None else None
        if interface is None:
            raise RuntimeError("Unresolved source interface: " + key)
        return resolve_source(interface, seen)
    output = port.getConnectedOutput()
    if output is not None:
        return resolve_source(output, seen)
    node = port.getConnectedNode()
    if node is not None:
        selected = port.getOutputString()
        if not selected:
            definition = node.getNodeDef()
            outputs = definition.getActiveOutputs() if definition is not None else []
            selected = outputs[0].getName() if len(outputs) == 1 else "out"
        return node, selected, None
    return None, "", port


def source_contract(element) -> dict:
    nodes, edges, literals, geometric_defaults = {}, [], [], []
    selections = []
    def select(source, output, kind):
        if source.getCategory() in ("surfacematerial", "volumematerial"):
            for port in source.getInputs():
                upstream, selected, _ = resolve_source(port)
                if upstream is not None:
                    select(upstream, selected, port.getType())
        else:
            selections.append({"logical_path": source.getNamePath(), "output": output, "type": kind})
    def visit(node):
        path = node.getNamePath()
        if path in nodes:
            return
        definition = node.getNodeDef()
        nodes[path] = {"logical_path": path, "identifier": definition.getName() if definition else "",
                       "category": node.getCategory(), "type": node.getType()}
        for port in node.getInputs():
            source, output, literal = resolve_source(port)
            if source is not None:
                if port.getUnit():
                    conversion = unit_contract(port, port)
                    if conversion["applies"] and conversion["ratio"] != 1:
                        raise RuntimeError("Connected source unit requires an explicit transform: " + port.getNamePath())
                edges.append({"from": source.getNamePath(), "output": output,
                              "to": path, "input": port.getName()})
                visit(source)
            elif literal is not None and literal.getAttribute("defaultgeomprop"):
                geometric_defaults.append(dict(geomprop_contract(literal, port.getType()), to=path, input=port.getName()))
            elif literal is not None and literal.hasValueString():
                operand = {"to": path, "input": port.getName(), "type": literal.getType(),
                           "value": literal.getValueString()}
                if literal.getType() in ("filename", "color3", "color4") and literal.getActiveColorSpace():
                    operand["color_space"] = literal.getActiveColorSpace()
                conversion = unit_contract(literal, port)
                if conversion:
                    operand.update(source_value=literal.getValueString(), unit_conversion=conversion,
                                   value=canonical_unit_value(literal.getValueString(), conversion))
                if literal.getType() in ("float", "integer", "color3", "color4", "vector2", "vector3", "vector4", "matrix33", "matrix44"):
                    try:
                        [float(value) for value in re.split(r"[\s,]+", operand["value"].strip()) if value]
                    except ValueError:
                        operand["numeric_interpretation"] = {"policy": NUMERIC_POLICY,
                            "raw_value": operand["value"],
                            "native_values": native_numeric_values(operand["value"], literal.getType())}
                literals.append(operand)
    if isinstance(element, mx.Node):
        visit(element)
        if element.getType() == "material":
            if element.getCategory() not in ("surfacematerial", "volumematerial"):
                definition = element.getNodeDef()
                outputs = definition.getActiveOutputs() if definition is not None else []
                select(element, outputs[0].getName() if len(outputs) == 1 else "out", "material")
            for port in element.getInputs():
                source, output, _ = resolve_source(port)
                if source is not None:
                    select(source, output, port.getType())
        else:
            definition = element.getNodeDef()
            outputs = definition.getActiveOutputs() if definition is not None else []
            select(element, outputs[0].getName() if len(outputs) == 1 else "out", element.getType())
    else:
        source, output, _ = resolve_source(element)
        if source is not None:
            visit(source)
            select(source, output, element.getType())
    return {"nodes": [value for value in nodes.values() if value["category"] not in ("surfacematerial", "volumematerial")],
            "edges": edges, "literals": literals, "selections": selections, "geometric_defaults": geometric_defaults}


def unit_contract(literal, consumer) -> dict | None:
    """Resolve source units before UsdMtlx discards their metadata."""
    if not literal.getUnit():
        return None
    kind, source = literal.getType(), literal.getUnit()
    unit_type = literal.getUnitType()
    target = consumer.getActiveUnit() or ("meter" if unit_type == "distance" else "")
    if kind not in ("float", "vector2", "vector3", "vector4"):
        # MaterialX ShaderGraph::populateUnitTransformMap excludes filenames,
        # colors and matrices. Preserve this explicit no-transform decision.
        return {"source_unit": source, "unit_type": unit_type, "target_unit": target,
                "applies": False, "reason": "MaterialX_non_numeric_unit_type", "ratio": 1.0}
    declaration = literal.getDocument().getUnitTypeDef(unit_type)
    if declaration is None or not target:
        raise RuntimeError("Original numeric unit has no declared canonical target: " + literal.getNamePath())
    converter = mx.LinearUnitConverter.create(declaration)
    scales = converter.getUnitScale()
    if source not in scales or target not in scales:
        raise RuntimeError("Original unit conversion is not defined: " + source + " -> " + target)
    definitions = []
    for definition in [declaration] + list(declaration.getUnitDefs()):
        uri = Path(definition.getActiveSourceUri())
        if not uri.is_file():
            raise RuntimeError("Original UnitDef source is not available: " + str(uri))
        definitions.append({"name": definition.getName(), "category": definition.getCategory(),
            "source_uri": str(uri.resolve()), "semantic_sha256": element_semantic_sha256(definition),
            "document_sha256": digest(uri)})
    return {"source_unit": source, "target_unit": target, "unit_type": unit_type, "applies": True,
            "ratio": scales[source] / scales[target], "source_scale": scales[source],
            "target_scale": scales[target], "definitions": definitions,
            "target_policy": "NodeDef_active_unit_or_explicit_meter_scene"}


def canonical_unit_value(raw: str, conversion: dict) -> str:
    if not conversion["applies"]:
        return raw
    values = [float(value) for value in re.split(r"[\s,;{}]+", raw.strip()) if value]
    return ", ".join(format(value * conversion["ratio"], ".17g") for value in values)


def geomprop_contract(port, kind: str) -> dict:
    name = port.getAttribute("defaultgeomprop")
    definition = port.getDocument().getGeomPropDef(name)
    if definition is None:
        raise RuntimeError("Original default geometric property has no pinned definition: " + name)
    category = definition.getAttribute("geomprop")
    if not category:
        raise RuntimeError("Original geometric property has no declared computation: " + name)
    return {"name": name, "source_port": port.getNamePath(), "category": category, "type": kind,
            "identifier": "ND_" + category + "_" + kind,
            "space": definition.getAttribute("space"), "index": definition.getAttribute("index"),
            "definition_sha256": element_semantic_sha256(definition)}


def geomprop_node_name(contract: dict) -> str:
    return "geomprop_" + hashlib.sha256((contract["source_port"] + ":" + contract["type"]).encode()).hexdigest()[:20]


def portable_value(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Sdf.AssetPath):
        return value.path
    try:
        return [portable_value(item) for item in value]
    except TypeError:
        raise RuntimeError("Unrepresentable native USD literal type: " + type(value).__name__)


def native_numeric_values(raw: str, kind: str) -> list[float]:
    value = mx.createValueFromStrings(raw, kind)
    if kind in ("matrix33", "matrix44"):
        size = int(kind[-1])
        values = [float(value[row, column]) for row in range(size) for column in range(size)]
    elif kind in ("float", "integer"):
        values = [float(value)]
    else:
        size = int(kind[-1])
        values = [float(value[index]) for index in range(size)]
    replayed = numeric_values(raw, kind)
    if len(values) != len(replayed) or any(not math.isfinite(a) or abs(a - b) > 2e-6 * max(1, abs(a), abs(b)) for a, b in zip(values, replayed)):
        raise RuntimeError("Native MaterialX numeric interpretation differs from independent replay")
    return values


def verify_literal(source: dict, actual: dict) -> None:
    kind, raw = source["type"], source["value"]
    value = actual["value"]
    if kind in ("BSDF", "EDF", "VDF", "surfaceshader", "volumeshader", "displacementshader") and raw == "":
        equal = value is None
    elif kind in ("string", "filename", "geomname") or kind.endswith("_struct"):
        equal = isinstance(value, str) and value == raw
    elif kind == "boolean":
        equal = isinstance(value, bool) and value == (raw.lower() == "true")
    else:
        numeric = ("float", "integer", "color", "vector", "matrix")
        if not kind.startswith(numeric):
            raise RuntimeError("No typed USD literal verifier for source type " + kind)
        expected = verify_numeric_interpretation(source)
        def flatten(item):
            if isinstance(item, list):
                return [number for child in item for number in flatten(child)]
            if isinstance(item, (float, int)) and not isinstance(item, bool):
                return [float(item)]
            raise RuntimeError("Native USD literal has the wrong numeric representation")
        observed = flatten(value)
        equal = len(expected) == len(observed) and all(
            abs(a - b) <= 2e-6 * max(1, abs(a), abs(b)) for a, b in zip(expected, observed))
    if not equal:
        raise RuntimeError("Original source operand changed during USD import: " + json.dumps(source))


def verify_source_contract(contract: dict, actual: dict, mapping: dict | None = None) -> dict:
    mapping = mapping or {}
    matched = {}
    for source in contract["nodes"]:
        name = mapping.get(source["logical_path"], source["logical_path"])
        candidates = [node for node in actual["expected_nodes"] if node["identifier"] == source["identifier"] and
                      node["path"].endswith("/" + name)]
        if len(candidates) != 1:
            raise RuntimeError("Original source computation was lost or aliased by USD import: " +
                               source["logical_path"] + " (" + source["identifier"] + ")")
        matched[source["logical_path"]] = candidates[0]["path"]
    if not matched:
        raise RuntimeError("The selected original renderable has no verified source computation")
    actual_edges = actual.get("expected_edges", [])
    for selection in contract.get("selections", []):
        path = matched.get(selection["logical_path"])
        choices = [edge["output"] for edge in actual_edges if edge["from"] == path]
        choices += [terminal["output"] for terminal in actual.get("expected_terminals", []) if terminal["node"] == path]
        aliases = {"surfaceshader": "surface", "displacementshader": "displacement", "volumeshader": "volume"}
        valid = selection["output"] in choices or selection["output"] == "out" and aliases.get(selection["type"]) in choices
        if not valid:
            raise RuntimeError("Original selected source output was lost: " + json.dumps(selection))
    for edge in contract["edges"]:
        if edge["from"] not in matched or edge["to"] not in matched:
            continue
        choices = [candidate for candidate in actual_edges if candidate["from"] == matched[edge["from"]] and
                   candidate["to"] == matched[edge["to"]] and candidate["input"] == edge["input"]]
        if len(choices) != 1:
            raise RuntimeError("Original source dependency was lost or rewired: " + json.dumps(edge))
        if choices[0]["output"] != edge["output"] and not (edge["output"] == "out" and choices[0]["output"] in ("surface", "displacement")):
            raise RuntimeError("Original source output selection changed: " + json.dumps(edge))
    for literal in contract.get("literals", []):
        if literal["to"] not in matched:
            continue
        choices = [candidate for candidate in actual.get("expected_literals", [])
                   if candidate["to"] == matched[literal["to"]] and candidate["input"] == literal["input"]]
        if len(choices) != 1:
            raise RuntimeError("Original source operand disappeared: " + json.dumps(literal))
        verify_literal(literal, choices[0])
        if literal.get("color_space") and choices[0].get("color_space") != literal["color_space"]:
            raise RuntimeError("Original source color space was lost: " + json.dumps(literal))
    for geometry in contract.get("geometric_defaults", []):
        candidates = [node for node in actual["expected_nodes"] if node["path"].endswith("/" + geomprop_node_name(geometry)) and
                      node["identifier"] == geometry["identifier"]]
        if len(candidates) != 1 or not any(edge["from"] == candidates[0]["path"] and
                edge["to"] == matched.get(geometry["to"]) and edge["input"] == geometry["input"]
                for edge in actual_edges):
            raise RuntimeError("Original geometric default computation was lost: " + json.dumps(geometry))
        for parameter, kind in (("space", "string"), ("index", "integer")):
            if geometry[parameter]:
                choices = [candidate for candidate in actual["expected_literals"] if
                           candidate["to"] == candidates[0]["path"] and candidate["input"] == parameter]
                if len(choices) != 1:
                    raise RuntimeError("Original geometric default parameter disappeared")
                verify_literal({"type": kind, "value": geometry[parameter]}, choices[0])
    return dict(contract, authored_paths=matched, verified=True, edges_verified=True, literals_verified=True,
                selections_verified=True, geometric_defaults_verified=True, units_verified=True, colorspaces_verified=True,
                target_distance_unit="meter")


def normalize_document(content, material_name: str, library):
    """Resolve scope/interface edges into one real MaterialX document graph.

    UsdMtlx 25.05 can silently drop a cross-nodegraph edge feeding an adapter.
    Cloning the selected upstream graph into a single scope removes that importer
    ambiguity while retaining each original node, NodeDef, input and typed value.
    """
    content.setDataLibrary(library)
    material = content.getNode(material_name)
    if material is None:
        raise RuntimeError("Selected material is absent before graph normalization")
    output = mx.createDocument()
    output.setDataLibrary(library)
    for name in content.getAttributeNames():
        output.setAttribute(name, content.getAttribute(name))
    # Inline declaration metadata only. Implementations continue to come from
    # the pinned libraries/custom paths; unused content graphs are not emitted.
    for child in content.getChildren():
        if child.getCategory() in ("nodedef", "typedef", "unitdef", "unittypedef", "targetdef", "geompropdef"):
            cloned = output.addChildOfCategory(child.getCategory(), child.getName())
            cloned.copyContentFrom(child)
            cloned.setSourceUri("")
    mapping, nodes, visiting = {}, {}, set()
    def clone(node, *, terminal=False):
        path = node.getNamePath()
        if path in visiting:
            raise RuntimeError("Cyclic original graph: " + path)
        if path in nodes:
            return nodes[path]
        visiting.add(path)
        name = material_name if terminal else "source_" + hashlib.sha256(path.encode()).hexdigest()[:20]
        target = output.addNode(node.getCategory(), name, node.getType())
        target.copyContentFrom(node)
        target.setSourceUri("")
        definition = node.getNodeDef()
        if definition is not None:
            target.setNodeDefString(definition.getName())
        nodes[path], mapping[path] = target, name
        for original in node.getInputs():
            port = target.getInput(original.getName())
            source, source_output, literal = resolve_source(original)
            if literal is not None and literal is not original:
                port.copyContentFrom(literal)
            for attribute in ("nodename", "nodegraph", "output", "interfacename"):
                port.removeAttribute(attribute)
            if source is not None:
                port.removeAttribute("value")
                port.setConnectedNode(clone(source))
                if source.getType() == "multioutput" or source_output != "out":
                    port.setOutputString(source_output)
            elif literal is not None and literal.getAttribute("defaultgeomprop"):
                geometry = geomprop_contract(literal, original.getType())
                name = geomprop_node_name(geometry)
                geometric_node = output.getNode(name)
                if geometric_node is None:
                    geometric_node = output.addNode(geometry["category"], name, geometry["type"])
                    geometric_node.setNodeDefString(geometry["identifier"])
                    if geometry["space"]:
                        geometric_node.addInput("space", "string").setValue(geometry["space"])
                    if geometry["index"]:
                        geometric_node.addInput("index", "integer").setValue(int(geometry["index"]))
                port.removeAttribute("value")
                port.removeAttribute("defaultgeomprop")
                port.setConnectedNode(geometric_node)
            elif literal is not None and literal.hasValueString():
                conversion = unit_contract(literal, original)
                if conversion and conversion["applies"]:
                    port.setValueString(canonical_unit_value(literal.getValueString(), conversion))
                    # The operand now uses the NodeDef's canonical unit. Leaving
                    # source metadata would apply the conversion a second time.
                    port.removeAttribute("unit")
                    port.removeAttribute("unittype")
            if literal is not None and literal.getType() in ("filename", "color3", "color4") and literal.getActiveColorSpace():
                port.setColorSpace(literal.getActiveColorSpace())
            port.setSourceUri("")
        visiting.remove(path)
        return target
    clone(material, terminal=True)
    return output, mapping


def attach_material(doc, element) -> str:
    if element.getType() == "material":
        if isinstance(element, mx.Node) and isinstance(element.getParent(), mx.Document):
            return element.getName()
        material_node = element.getConnectedNode() if isinstance(element, mx.Output) else element
        source = material_node.getInput("surfaceshader") if material_node else None
        if source is None:
            raise RuntimeError("Nested material has no resolvable native surface input")
        parent = material_node.getParent()
        while source.getInterfaceName():
            source = parent.getInput(source.getInterfaceName())
            if source is None:
                raise RuntimeError("Nested material interface is unresolved")
        material = doc.addNode("surfacematerial", doc.createValidChildName("corpus_material"), "material")
        target = material.addInput("surfaceshader", "surfaceshader")
        if source.getNodeGraphString():
            target.setNodeGraphString(source.getNodeGraphString())
            graph = doc.getNodeGraph(source.getNodeGraphString())
            target.setOutputString(source.getOutputString() or (graph.getOutputs()[0].getName() if graph and len(graph.getOutputs()) == 1 else ""))
        elif source.getConnectedNode():
            shader = source.getConnectedNode()
            if isinstance(shader.getParent(), mx.NodeGraph):
                graph = shader.getParent()
                output = graph.addOutput(graph.createValidChildName("corpus_surface"), "surfaceshader")
                output.setConnectedNode(shader)
                connect(target, output)
            else:
                connect(target, shader)
        else:
            raise RuntimeError("Nested material surface connection is unresolved")
        return material.getName()
    name = doc.createValidChildName("corpus_surface")
    if element.getType() == "displacementshader":
        surface = doc.addNode("standard_surface", name, "surfaceshader")
        surface.addInput("base_color", "color3").setValue(mx.Color3(.4, .4, .4))
        material = doc.addNode("surfacematerial", doc.createValidChildName("corpus_material"), "material")
        connect(material.addInput("surfaceshader", "surfaceshader"), surface)
        connect(material.addInput("displacementshader", "displacementshader"), element)
        return material.getName()
    if element.getType() in ("matrix33", "matrix44"):
        # A matrix has no native RGB display value. Evaluate the original
        # matrix against each basis vector in visible spatial panels. For a
        # 4x4 matrix the upper hemisphere displays W, the lower displays XYZ;
        # all sixteen authored components can affect the actual image.
        count = 3 if element.getType() == "matrix33" else 4
        vector_type = "vector" + str(count)
        def node(category, kind):
            return doc.addNode(category, doc.createValidChildName("corpus_" + category), kind)
        position = node("position", "vector3")
        position.addInput("space", "string").setValue("object")
        x = node("extract", "float")
        connect(x.addInput("in", "vector3"), position)
        x.addInput("index", "integer").setValue(0)
        shifted = node("add", "float")
        connect(shifted.addInput("in1", "float"), x)
        shifted.addInput("in2", "float").setValue(1.0)
        scaled = node("multiply", "float")
        connect(scaled.addInput("in1", "float"), shifted)
        scaled.addInput("in2", "float").setValue(count * .5)
        index = node("floor", "float")
        connect(index.addInput("in", "float"), scaled)
        bounded = node("min", "float")
        connect(bounded.addInput("in1", "float"), index)
        bounded.addInput("in2", "float").setValue(float(count - 1))
        basis = node("switch", vector_type)
        for column in range(count):
            values = [float(i == column) for i in range(count)]
            basis.addInput("in" + str(column + 1), vector_type).setValue(
                mx.Vector3(*values) if count == 3 else mx.Vector4(*values))
        connect(basis.addInput("which", "float"), bounded)
        product = node("transformmatrix", vector_type)
        connect(product.addInput("in", vector_type), basis)
        connect(product.addInput("mat", element.getType()), element)
        color = node("convert", "color3")
        connect(color.addInput("in", vector_type), product)
        if count == 4:
            w = node("extract", "float")
            connect(w.addInput("in", "vector4"), product)
            w.addInput("index", "integer").setValue(3)
            w_color = node("convert", "color3")
            connect(w_color.addInput("in", "float"), w)
            y = node("extract", "float")
            connect(y.addInput("in", "vector3"), position)
            y.addInput("index", "integer").setValue(1)
            selected = node("ifgreater", "color3")
            connect(selected.addInput("value1", "float"), y)
            selected.addInput("value2", "float").setValue(0.0)
            connect(selected.addInput("in1", "color3"), w_color)
            connect(selected.addInput("in2", "color3"), color)
            color = selected
        element = color
    if element.getType() in ("color4", "vector4"):
        # Show every component. A direct color3 conversion silently discards
        # alpha/W, making a broken fourth component invisible to image checks.
        def component_node(category, kind):
            return doc.addNode(category, doc.createValidChildName("corpus_component_" + category), kind)
        rgb = component_node("convert", "color3")
        connect(rgb.addInput("in", element.getType()), element)
        fourth = component_node("extract", "float")
        connect(fourth.addInput("in", element.getType()), element)
        fourth.addInput("index", "integer").setValue(3)
        fourth_color = component_node("convert", "color3")
        connect(fourth_color.addInput("in", "float"), fourth)
        position = component_node("position", "vector3")
        position.addInput("space", "string").setValue("object")
        y = component_node("extract", "float")
        connect(y.addInput("in", "vector3"), position)
        y.addInput("index", "integer").setValue(1)
        selected = component_node("ifgreater", "color3")
        connect(selected.addInput("value1", "float"), y)
        selected.addInput("value2", "float").setValue(0.0)
        connect(selected.addInput("in1", "color3"), fourth_color)
        connect(selected.addInput("in2", "color3"), rgb)
        element = selected
    if element.getType() == "surfaceshader":
        surface = element
    elif element.getType() in ("color3", "color4", "float", "integer", "boolean", "vector2", "vector3", "vector4"):
        value = element
        if element.getType() != "color3":
            convert = doc.addNode("convert", doc.createValidChildName("corpus_color"), "color3")
            connect(convert.addInput("in", element.getType()), element)
            value = convert
        surface = doc.addNode("surface_unlit", name, "surfaceshader")
        surface.addInput("emission", "float").setValue(1.0)
        connect(surface.addInput("emission_color", "color3"), value)
    else:
        raise RuntimeError("No native surface display adapter for renderable type " + element.getType())
    material = doc.addNode("surfacematerial", doc.createValidChildName("corpus_material"), "material")
    connect(material.addInput("surfaceshader", "surfaceshader"), surface)
    return material.getName()


def author_typed_usd(document, material_name: str, output: Path) -> None:
    """Preserve typed source dependencies that UsdMtlx 25.05 omits.

    Use native UsdShade/Sdr APIs and the same selected source graph. This does
    not expand or evaluate any computation; both renderers receive its NodeDefs.
    """
    stage = Usd.Stage.CreateNew(str(output))
    material = UsdShade.Material.Define(stage, "/MaterialX/Materials/" + material_name)
    registry, shaders = Sdr.Registry(), {}
    original = document.getNode(material_name)
    wrapper = original.getCategory() in ("surfacematerial", "volumematerial")
    def native_type(property, port):
        canonical_types = {"float": Sdf.ValueTypeNames.Float, "integer": Sdf.ValueTypeNames.Int,
            "boolean": Sdf.ValueTypeNames.Bool, "string": Sdf.ValueTypeNames.String,
            "filename": Sdf.ValueTypeNames.Asset, "geomname": Sdf.ValueTypeNames.String,
            "color3": Sdf.ValueTypeNames.Color3f, "color4": Sdf.ValueTypeNames.Color4f,
            "vector2": Sdf.ValueTypeNames.Float2, "vector3": Sdf.ValueTypeNames.Float3,
            "vector4": Sdf.ValueTypeNames.Float4, "matrix33": Sdf.ValueTypeNames.Matrix3d,
            "matrix44": Sdf.ValueTypeNames.Matrix4d}
        if port.getType() in canonical_types:
            return canonical_types[port.getType()]
        if property and property.GetTypeAsSdfType().HasSdfType():
            return property.GetTypeAsSdfType().GetSdfType()
        # MaterialX closure values have native USD token ports even when Sdr's
        # renderer-specific BSDF/EDF/VDF indicator has no registered Sdf type.
        if property and port.getType() in ("BSDF", "EDF", "VDF", "surfaceshader", "displacementshader", "volumeshader", "material"):
            return Sdf.ValueTypeNames.Token
        raise RuntimeError("Native Sdr has no typed original port " + port.getNamePath())
    def typed_value(port):
        kind, raw = port.getType(), port.getValueString()
        if kind in ("BSDF", "EDF", "VDF", "surfaceshader", "displacementshader", "volumeshader") and not raw:
            return None
        if kind in ("string", "geomname") or document.getTypeDef(kind) and document.getTypeDef(kind).getChildren():
            return raw
        if kind == "filename":
            return Sdf.AssetPath(raw)
        if kind == "boolean":
            return raw.lower() == "true"
        numbers = native_numeric_values(raw, kind)
        constructors = {"float": lambda *v: v[0], "integer": lambda *v: int(v[0]),
                        "color3": Gf.Vec3f, "color4": Gf.Vec4f, "vector2": Gf.Vec2f,
                        "vector3": Gf.Vec3f, "vector4": Gf.Vec4f,
                        "matrix33": Gf.Matrix3d, "matrix44": Gf.Matrix4d}
        if kind not in constructors:
            raise RuntimeError("No native typed multi-surface USD value author for " + kind)
        return constructors[kind](*numbers)
    for node in document.getNodes():
        if node == original and wrapper:
            continue
        definition = node.getNodeDef()
        identifier = definition.getName() if definition is not None else ""
        native = registry.GetShaderNodeByIdentifier(identifier)
        if not native:
            raise RuntimeError("Native Sdr cannot resolve original multi-surface NodeDef " + identifier)
        shader = UsdShade.Shader.Define(stage, material.GetPath().AppendChild(node.getName()))
        shader.CreateIdAttr(identifier)
        shaders[node.getName()] = shader
        for port in node.getInputs():
            property = native.GetShaderInput(port.getName())
            target = shader.CreateInput(port.getName(), native_type(property, port))
            if port.hasValueString() and not port.getConnectedNode():
                value = typed_value(port)
                if value is not None and not target.Set(value):
                    raise RuntimeError("Native USD rejected an original typed operand")
            if port.getColorSpace():
                target.GetAttr().SetColorSpace(port.getColorSpace())
        for port in definition.getActiveOutputs():
            property = native.GetShaderOutput(port.getName())
            shader.CreateOutput(port.getName(), native_type(property, port))
    for node in document.getNodes():
        for port in node.getInputs():
            source, output_name, _ = resolve_source(port)
            if source is None:
                continue
            upstream = shaders[source.getName()].GetOutput(output_name)
            if not upstream:
                raise RuntimeError("Native USD lost original selected multi-surface output")
            if node == original and wrapper:
                names = {"surfaceshader": "surface", "displacementshader": "displacement", "volumeshader": "volume"}
                if port.getName() not in names:
                    raise RuntimeError("Unexpected native material terminal " + port.getName())
                material.GetPrim().CreateAttribute("outputs:mtlx:" + names[port.getName()], Sdf.ValueTypeNames.Token).SetConnections([upstream.GetAttr().GetPath()])
            elif not shaders[node.getName()].GetInput(port.getName()).ConnectToSource(upstream):
                raise RuntimeError("Native USD rejected original multi-surface dependency")
    if not wrapper:
        definition = original.getNodeDef()
        outputs = definition.getActiveOutputs() if definition is not None else []
        if len(outputs) != 1 or outputs[0].getType() != "material":
            raise RuntimeError("Selected original material requires an unambiguous material output")
        source = shaders[original.getName()].GetOutput(outputs[0].getName())
        material.CreateSurfaceOutput("mtlx").ConnectToSource(source)
    stage.GetRootLayer().Save()


def scene_from_material(mtlx: Path, material_name: str, output: Path, root: Path,
                        literal_repairs: list | None = None, document=None,
                        missing_assets: list | None = None, color_spaces: list | None = None) -> dict:
    layer = Sdf.Layer.FindOrOpen(str(mtlx))
    if not layer:
        raise RuntimeError("Native USD MaterialX file format rejected the document")
    converted = Usd.Stage.Open(layer)
    materials = [p for p in converted.Traverse() if p.IsA(UsdShade.Material) and p.GetName() == material_name]
    if len(materials) != 1:
        raise RuntimeError("Native importer did not retain the selected material identity: " + material_name)
    conversion = "UsdMtlx_file_format"
    if not UsdShade.Material(materials[0]).ComputeSurfaceSource("mtlx")[0] and document is not None:
        if not any(node.getType() == "multioutput" and any(port.getType() == "surfaceshader" for port in node.getOutputs())
                   for node in document.getNodes()):
            raise RuntimeError("Native USD importer omitted the original material surface")
        mtlx = output.with_name("native_multishader.usda")
        author_typed_usd(document, material_name, mtlx)
        layer, converted = Sdf.Layer.FindOrOpen(str(mtlx)), Usd.Stage.Open(str(mtlx))
        materials = [p for p in converted.Traverse() if p.IsA(UsdShade.Material) and p.GetName() == material_name]
        conversion = "UsdShade_Sdr_typed_multi_surface"
    material_path = materials[0].GetPath()
    stage = Usd.Stage.CreateNew(str(output))
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    stage.GetRootLayer().subLayerPaths.append(str(mtlx))
    for semantic in color_spaces or []:
        matches = [prim for prim in stage.Traverse() if prim.IsA(UsdShade.Shader) and prim.GetName() == semantic["node"]]
        if not matches:
            raise RuntimeError("Native importer lost original color-space consumer")
        for prim in matches:
            attribute = prim.GetAttribute("inputs:" + semantic["input"])
            if not attribute:
                raise RuntimeError("Native importer lost original color-space operand: " + json.dumps(semantic))
            attribute.SetColorSpace(semantic["color_space"])
    repaired = []
    for repair in literal_repairs or []:
        matches = [prim for prim in stage.Traverse() if prim.IsA(UsdShade.Shader) and
                   prim.GetName() == repair["node"]]
        if not matches:
            raise RuntimeError("Native struct literal repair lost its original shader")
        for prim in matches:
            attribute = prim.GetAttribute("inputs:" + repair["input"])
            if not attribute or attribute.GetTypeName() != Sdf.ValueTypeNames.Token or attribute.GetConnections():
                raise RuntimeError("Native importer changed custom struct literal representation")
            if not attribute.Set(repair["value"]):
                raise RuntimeError("Unable to author original struct literal as native USD token")
            repaired.append(dict(repair, usd_path=str(attribute.GetPath())))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(stage.GetPrimAtPath("/World"))
    mesh = UsdGeom.Mesh.Define(stage, "/World/TestGeometry")
    positions, counts, indices, uv, normals = read_obj(root / "resources/Geometry/sphere.obj")
    mesh.CreatePointsAttr(positions)
    mesh.CreateFaceVertexCountsAttr(counts)
    mesh.CreateFaceVertexIndicesAttr(indices)
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    if all(v is not None for v in uv):
        UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray,
                                               UsdGeom.Tokens.faceVarying).Set(Vt.Vec2fArray(uv))
    if all(v is not None for v in normals):
        mesh.CreateNormalsAttr(Vt.Vec3fArray(normals))
        mesh.SetNormalsInterpolation(UsdGeom.Tokens.faceVarying)
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(UsdShade.Material(stage.GetPrimAtPath(material_path)))
    low = Gf.Vec3d(*(min(p[c] for p in positions) for c in range(3)))
    high = Gf.Vec3d(*(max(p[c] for p in positions) for c in range(3)))
    center, span = (low + high) * .5, max(high - low)
    camera = UsdGeom.Camera.Define(stage, "/World/Camera")
    camera.CreateProjectionAttr(UsdGeom.Tokens.orthographic)
    camera.CreateHorizontalApertureAttr(span * 12)
    camera.CreateVerticalApertureAttr(span * 12)
    camera.AddTranslateOp().Set(center + Gf.Vec3d(0, 0, span * 3))
    camera.CreateClippingRangeAttr(Gf.Vec2f(.001, span * 20))
    camera.CreateShutterOpenAttr(0)
    camera.CreateShutterCloseAttr(0)
    dome = UsdLux.DomeLight.Define(stage, "/World/Environment")
    dome.CreateTextureFileAttr(Sdf.AssetPath(str(root / "resources/Lights/san_giuseppe_bridge.hdr")))
    dome.CreateIntensityAttr(1)
    settings = UsdRender.Settings.Define(stage, "/Render/Settings")
    settings.CreateCameraRel().SetTargets([camera.GetPath()])
    settings.CreateResolutionAttr(Gf.Vec2i(128, 128))
    for name, value, kind in (("cycles:samples", 64, Sdf.ValueTypeNames.Int),
                              ("cycles:use_denoising", False, Sdf.ValueTypeNames.Bool),
                              ("karma:global:engine", "cpu", Sdf.ValueTypeNames.Token),
                              ("karma:global:pathsamples", 64, Sdf.ValueTypeNames.Int)):
        settings.GetPrim().CreateAttribute(name, kind).Set(value)
    stage.GetRootLayer().Save()
    flattened = stage.Flatten()
    missing_repairs = []
    if missing_assets:
        frozen = Usd.Stage.Open(flattened)
        for repair in missing_assets:
            matches = [prim for prim in frozen.Traverse() if prim.IsA(UsdShade.Shader) and
                       prim.GetName() == repair["node"]]
            for prim in matches:
                attribute = prim.GetAttribute("inputs:" + repair["input"])
                if not attribute or attribute.GetTypeName() != Sdf.ValueTypeNames.Asset:
                    raise RuntimeError("Original missing filename lost its native asset type")
                # Flatten may anchor an unresolved '../' reference at the new
                # graph directory. Preserve the exact original SDK-resolved
                # missing reference; its default semantics remain renderer work.
                attribute.Set(Sdf.AssetPath(repair["canonical_value"]))
                missing_repairs.append(dict(repair, usd_path=str(attribute.GetPath())))
    if not flattened.Export(str(output)):
        raise RuntimeError("Failed to freeze the exact same USD scene for both delegates")
    # Exporting an anonymous flattened layer over an existing layer identifier
    # does not replace the live Sdf registry entry. Inspect the actual saved
    # bytes, including filename repairs, rather than the pre-flatten layer.
    stage.GetRootLayer().Reload(True)
    if stage.GetRootLayer().subLayerPaths:
        raise RuntimeError("Unable to reopen the actual frozen USD bytes")
    reopened = Usd.Stage.Open(str(output))
    material = UsdShade.Material(reopened.GetPrimAtPath(material_path))
    source = material.ComputeSurfaceSource("mtlx")
    if not source or not source[0]:
        source = material.ComputeSurfaceSource("")
    if not source or not source[0]:
        raise RuntimeError("Imported MaterialX material has no connected native surface")
    expected, visited, expected_edges, expected_literals = [], set(), [], []
    registry = Sdr.Registry()
    def shader_sources(attribute, seen=None):
        seen = set() if seen is None else seen
        key = str(attribute.GetPath())
        if key in seen:
            raise RuntimeError("Cyclic USD input connection: " + key)
        seen.add(key)
        if attribute.GetName().startswith("outputs:") and attribute.GetPrim().IsA(UsdShade.Shader):
            return [(str(attribute.GetPrimPath()), attribute.GetBaseName())]
        result = []
        for path in attribute.GetConnections():
            source_attr = reopened.GetAttributeAtPath(path)
            if source_attr:
                result.extend(shader_sources(source_attr, seen.copy()))
        return result
    def visit(prim) -> None:
        if str(prim.GetPath()) in visited:
            return
        visited.add(str(prim.GetPath()))
        shader = UsdShade.Shader(prim)
        if shader:
            identifier = str(shader.GetIdAttr().Get() or "")
            if identifier:
                node = registry.GetShaderNodeByIdentifier(identifier)
                expected.append({"path": str(prim.GetPath()), "identifier": identifier,
                                 "sdr_found": bool(node),
                                 "sdr_source_uri": str(node.GetResolvedDefinitionURI()) if node else ""})
        for attr in prim.GetAttributes():
            if shader and attr.GetName().startswith("inputs:"):
                for path, output in shader_sources(attr):
                    expected_edges.append({"from": path, "output": output,
                                           "to": str(prim.GetPath()), "input": attr.GetBaseName()})
                def read_literal(attribute, seen=None):
                    seen = set() if seen is None else seen
                    if str(attribute.GetPath()) in seen:
                        raise RuntimeError("Cyclic USD literal interface")
                    seen.add(str(attribute.GetPath()))
                    connections = attribute.GetConnections()
                    if not connections:
                        return attribute.Get()
                    if len(connections) != 1 or shader_sources(attribute):
                        return None
                    return read_literal(reopened.GetAttributeAtPath(connections[0]), seen)
                value = read_literal(attr)
                if value is not None or not shader_sources(attr):
                    expected_literals.append({"to": str(prim.GetPath()), "input": attr.GetBaseName(),
                                              "usd_type": str(attr.GetTypeName()), "value": portable_value(value),
                                              "color_space": attr.GetColorSpace()})
            for connection in attr.GetConnections():
                target = reopened.GetPrimAtPath(connection.GetPrimPath())
                if target:
                    visit(target)
    visit(source[0].GetPrim())
    expected_terminals = [{"terminal": "surface", "node": str(source[0].GetPath()), "output": str(source[1])}]
    displacement = material.ComputeDisplacementSource("mtlx")
    if displacement and displacement[0]:
        visit(displacement[0].GetPrim())
        expected_terminals.append({"terminal": "displacement", "node": str(displacement[0].GetPath()),
                                   "output": str(displacement[1])})
    if not expected:
        raise RuntimeError("Native USD conversion produced no reachable authored shader nodes")
    return {"scene": str(output), "scene_sha256": digest(output),
            "usd_material_path": str(material_path), "expected_nodes": expected, "expected_edges": expected_edges,
            "expected_literals": expected_literals,
            "expected_terminals": expected_terminals,
            "native_import_repairs": repaired,
            "native_missing_asset_repairs": missing_repairs,
            "native_conversion": conversion,
            "geometry": "resources/Geometry/sphere.obj",
            "environment": "resources/Lights/san_giuseppe_bridge.hdr"}


def author_material_reference(content, selected, source: Path, directory: Path,
                              root: Path, library) -> dict:
    """Expand a material-valued implementation with MaterialX's native API.

    Karma cannot consume a custom material-valued USD Shader. Keep the original
    Cycles graph, and independently bind every expanded implementation operand
    and dependency to a second, explicitly recorded reference scene.
    """
    definition = selected.getNodeDef()
    implementation = definition.getImplementation() if definition is not None else None
    if not isinstance(implementation, mx.NodeGraph):
        raise RuntimeError("Custom material reference requires its actual NodeGraph implementation")
    outputs = implementation.getOutputs()
    if len(outputs) != 1 or outputs[0].getType() != "material":
        raise RuntimeError("Custom material reference output is ambiguous")
    # The current official material-valued definition has no interfaces. Never
    # silently accept a future interface expansion without an independent replay.
    if selected.getInputs() or definition.getActiveInputs() or any(
            port.getInterfaceName() for node in implementation.getNodes() for port in node.getInputs()):
        raise RuntimeError("Custom material reference interface replay is not implemented")
    body_contract = source_contract(outputs[0])
    lowered = mx.createDocument(); lowered.copyContentFrom(content); lowered.setDataLibrary(library)
    marker = lowered.addOutput(lowered.createValidChildName("corpus_reference_output"), "material")
    marker.setConnectedNode(lowered.getNode(selected.getName()))
    marker_name = marker.getName()
    before = {node.getName() for node in lowered.getNodes()}
    lowered.flattenSubgraphs("", lambda node: node.getNamePath() == selected.getNamePath())
    if lowered.getNode(selected.getName()) is not None:
        raise RuntimeError("Native MaterialX did not expand the original material node")
    expanded = [node for node in lowered.getNodes() if node.getName() not in before]
    mapping = {}
    for node in implementation.getNodes():
        descriptor = element_descriptor(node)
        candidates = []
        for candidate in expanded:
            actual = element_descriptor(candidate)
            actual["name"] = descriptor["name"]
            if actual == descriptor:
                candidates.append(candidate)
        if len(candidates) != 1:
            raise RuntimeError("Native material expansion lost or aliased an implementation node: " + node.getNamePath())
        mapping[node.getNamePath()] = candidates[0].getName()
    # Native expansion must retain body edges, selected output and typed values;
    # the recursive authorer applies the same unit/CM/asset guards to the result.
    result = author_selected_document(lowered, marker_name, source, directory, root, library,
                                      material_reference=False)
    authored = result["source_contract"]["authored_paths"]
    actual_mapping = {path: authored[name].rsplit("/", 1)[-1]
                      for path, name in mapping.items() if path in {node["logical_path"] for node in body_contract["nodes"]}}
    checked = verify_source_contract(body_contract, result, actual_mapping)
    result["lowering"] = {"schema": "native_material_nodegraph_v1",
        "source_document_sha256": digest(source), "source_element_path": selected.getNamePath(),
        "source_element": element_descriptor(selected), "selected_output": outputs[0].getName(),
        "definition": element_descriptor(definition), "definition_sha256": element_semantic_sha256(definition),
        "implementation": element_descriptor(implementation),
        "implementation_sha256": element_semantic_sha256(implementation),
        "body_to_expanded": mapping, "body_contract": checked,
        "expanded_nodes": [element_descriptor(node) for node in expanded],
        "native_operation": "MaterialX.GraphElement.flattenSubgraphs"}
    return result


def author_selected_document(content, element_path: str, source: Path, directory: Path,
                             root: Path, library, *, material_reference: bool = True) -> dict:
    """Author one selected, possibly edited source document for native diagnosis.

    This returns authoring evidence, never a renderer qualification verdict.
    The complete corpus producer independently enforces its entire locked matrix.
    """
    directory.mkdir(parents=True, exist_ok=True)
    content.setDataLibrary(library)
    from materialx_asset_contract import capture_materialx_assets, verify_materialx_assets, verify_usd_assets
    asset_lock = Path(__file__).resolve().parents[1] / "fixtures/materialx/official_1_39_3_manifest.json"
    paths = mx.FileSearchPath(str(source.parent))
    paths.append(str(root))
    paths.append(str(root / "resources"))
    for child in content.traverseTree():
        uri = child.getSourceUri()
        if uri and not Path(uri).is_absolute():
            child.setSourceUri((source.parent / uri).resolve().as_posix())
    source_assets = capture_materialx_assets(content, paths, root, asset_lock)
    mx.flattenFilenames(content, paths)
    selected = content.getDescendant(element_path)
    if selected is None:
        raise RuntimeError("Selected source identity is absent: " + element_path)
    reference = None
    if material_reference and isinstance(selected, mx.Node) and selected.getType() == "material" and selected.getCategory() not in ("surfacematerial", "volumematerial"):
        reference = author_material_reference(content, selected, source, directory / "karma_reference", root, library)
    contract = source_contract(selected)
    material_name = attach_material(content, selected)
    normalized, mapping = normalize_document(content, material_name, library)
    color_spaces = [{"node": node.getName(), "input": port.getName(), "color_space": port.getColorSpace()}
                    for node in normalized.getNodes() for port in node.getInputs() if port.getColorSpace()]
    normalized_assets = verify_materialx_assets(normalized, mx.FileSearchPath(str(directory)),
                                                source_assets, root, asset_lock)
    original_missing = {asset["canonical_value"] for asset in source_assets if asset["original_missing"]}
    missing_repairs = [{"node": node.getName(), "input": port.getName(), "canonical_value": port.getValueString()}
                       for node in normalized.getNodes() for port in node.getInputs()
                       if port.getType() == "filename" and port.hasValueString() and port.getValueString() in original_missing]
    native = directory / "graph.mtlx"
    mx.writeToXmlFile(normalized, str(native))
    # UsdMtlx 25.05 maps custom types to token but passes their encoded value as
    # VtString, which its native stage rejects. Keep the exact source graph and
    # author those same encoded values through the typed USD Python boundary.
    # This repairs representation only; unsupported renderer semantics still fail.
    custom_types = {definition.getName() for definition in normalized.getTypeDefs()
                    if any(child.getCategory() == "member" for child in definition.getChildren())}
    repairs = []
    for node in normalized.getNodes():
        for port in node.getInputs():
            if port.getType() in custom_types and port.hasValueString():
                repairs.append({"node": node.getName(), "input": port.getName(),
                                "materialx_type": port.getType(), "value": port.getValueString()})
                port.removeAttribute("value")
    imported = native
    if repairs:
        imported = directory / "native_import.mtlx"
        mx.writeToXmlFile(normalized, str(imported))
    try:
        result = scene_from_material(imported, material_name, directory / "scene.usda", root, repairs, normalized, missing_repairs, color_spaces)
        result["source_contract"] = verify_source_contract(contract, result, mapping)
    except RuntimeError as error:
        # The file format also discards source surface-composition dependencies.
        # Re-author the same NodeDefs with typed native APIs, then independently
        # apply the identical original graph/edge/value contract. A conversion
        # failure is never turned into a pass by omitting the lost computation.
        diagnostic = str(error)
        for repair in repairs:
            normalized.getNode(repair["node"]).getInput(repair["input"]).setValueString(repair["value"])
        typed = directory / "native_graph.usda"
        author_typed_usd(normalized, material_name, typed)
        # Keep the failed conversion and its SDK layer cache as evidence. Use a
        # distinct final layer identifier so Usd's live layer registry stays valid.
        result_scene = directory / "scene_typed.usda"
        result = scene_from_material(typed, material_name, result_scene, root, missing_assets=missing_repairs, color_spaces=color_spaces)
        result["source_contract"] = verify_source_contract(contract, result, mapping)
        result["native_conversion"] = "UsdShade_Sdr_typed_graph"
        result["native_import_diagnostic"] = diagnostic
    result["mtlx_sha256"] = digest(native)
    result["normalization"] = "resolved_single_document_graph"
    result["native_color_space_repairs"] = color_spaces
    if any(terminal["terminal"] == "displacement" for terminal in result["expected_terminals"]):
        from materialx_adapter_causality import tessellate_displacement_scene
        result["geometry_refinement"] = tessellate_displacement_scene(Path(result["scene"]), steps=2)
        result["scene_sha256"] = result["geometry_refinement"]["scene_sha256"]
    stage = Usd.Stage.Open(result["scene"])
    result["asset_contract"] = {"source_assets": source_assets, "normalized_bindings": normalized_assets,
        "usd_bindings": verify_usd_assets(stage, source_assets, root, asset_lock), "verified": True}
    if reference is not None:
        result["karma_reference"] = reference
    return result


def renderable_identity(relative: str, element) -> dict:
    definition = element.getNodeDef() if isinstance(element, mx.Node) else None
    kind = element.getType()
    return {"id": relative + "#" + element.getNamePath(), "document": relative,
            "element_path": element.getNamePath(), "category": element.getCategory(), "type": kind,
            "node_def": definition.getName() if definition else "", "status": "fail", "error": "",
            "display_adapter": ("matrix_basis_panels" if kind in ("matrix33", "matrix44") else
                                "four_component_panels" if kind in ("vector4", "color4") else
                                "surface_plus_native_displacement" if kind == "displacementshader" else
                                "native_surface" if kind in ("surfaceshader", "material") else "emission_color")}


_LIBRARY_EVIDENCE = {}


def enrich_scene_evidence(item: dict, library, scope: dict, root: Path) -> None:
    """Bind one actual native scene to its exact source definition scope."""
    cache_key = (id(library), str(root))
    if cache_key not in _LIBRARY_EVIDENCE:
        index = {}
        for implementation in list(library.getNodeGraphs()) + list(library.getImplementations()):
            index.setdefault(implementation.getNodeDefString(), []).append(implementation)
        _LIBRARY_EVIDENCE[cache_key] = {"index": index, "nodes": {}, "documents": {}}
    cache = _LIBRARY_EVIDENCE[cache_key]
    def source_identity(element):
        uri = element.getActiveSourceUri()
        path = Path(uri)
        if not path.is_absolute():
            path = root / path
        if not path.is_file():
            raise RuntimeError("Actual native library element has no pinned source document: " + uri)
        path = path.resolve()
        if str(path) not in cache["documents"]:
            cache["documents"][str(path)] = digest(path)
        return {"name": element.getName(), "source_uri": str(path),
                "semantic_sha256": element_semantic_sha256(element), "document_sha256": cache["documents"][str(path)]}
    custom_definitions = {entry["name"]: entry for entry in scope["declarations"] if entry["category"] == "nodedef"}
    for node in item["expected_nodes"]:
        declaration = custom_definitions.get(node["identifier"])
        if declaration:
            resolved = Path(node["sdr_source_uri"]).resolve()
            if resolved != Path(scope["path"]).resolve():
                raise RuntimeError("Native Sdr selected another custom definition source: " + json.dumps(node))
            node["custom_definition"] = declaration
            node["custom_implementations"] = [candidate for candidate in scope["declarations"]
                if candidate["category"] in ("nodegraph", "implementation") and
                candidate["node_def"] == node["identifier"]]
            node["expected_definition"] = {"name": declaration["name"], "source_uri": scope["path"],
                "semantic_sha256": declaration["emitted_semantic_sha256"], "document_sha256": scope["sha256"]}
            node["expected_implementations"] = [{"name": candidate["name"], "source_uri": scope["path"],
                "semantic_sha256": candidate["emitted_semantic_sha256"], "document_sha256": scope["sha256"]}
                for candidate in node["custom_implementations"]]
        else:
            identifier = node["identifier"]
            if identifier not in cache["nodes"]:
                definition = library.getNodeDef(identifier)
                if definition is None:
                    raise RuntimeError("Original NodeDef has no exact pinned declaration: " + identifier)
                implementations = list(cache["index"].get(identifier, []))
                implementations += [library.getNodeGraph(candidate.getAttribute("nodegraph")) for candidate in implementations
                                    if candidate.getAttribute("nodegraph")]
                cache["nodes"][identifier] = {"expected_definition": source_identity(definition),
                    "expected_implementations": [source_identity(candidate) for candidate in implementations if candidate is not None]}
            node.update(cache["nodes"][identifier])
    item.update(custom_library=scope, authoring_process_scope_verified=True, status="pass")
    if "karma_reference" in item:
        enrich_scene_evidence(item["karma_reference"], library, scope, root)


def author_document(source: Path, root: Path, out: Path, library, search) -> int:
    """Internal fresh-process authoring for one exact declaration/implementation scope."""
    relative = source.relative_to(root).as_posix()
    document = mx.createDocument(); mx.readFromXmlFile(document, str(source), search)
    document.setDataLibrary(library)
    scope = prepare_document_scope(document, source, out, root)
    os.environ["PXR_MTLX_PLUGIN_SEARCH_PATHS"] = scope["directory"]
    os.environ["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(root / "libraries")
    receipt = {"document": relative, "custom_library": scope, "materialx_version": mx.getVersionString(),
               "isolated_process": True, "author_source_sha256": AUTHOR_SOURCE_SHA256,
               "contract_source_sha256": CONTRACT_SOURCE_SHA256,
               "source_file_sha256": SOURCE_FILE_SHA256,
               "renderables": [], "status": "fail"}
    halted = ""
    for element in gs.findRenderableElements(document):
        item = renderable_identity(relative, element)
        receipt["renderables"].append(item)
        item["attempted"] = not bool(halted)
        if halted:
            item["error"] = "Not attempted after first document authoring failure: " + halted
            continue
        try:
            directory = out / hashlib.sha256(item["id"].encode()).hexdigest()[:20]
            original = mx.createDocument(); mx.readFromXmlFile(original, str(source), search)
            item.update(author_selected_document(original, item["element_path"], source, directory, root, library))
            enrich_scene_evidence(item, library, scope, root)
        except Exception as error:
            item["error"] = str(error)
            halted = item["id"] + ": " + str(error)
            print(halted, flush=True)
        (out / "document_authoring.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    stable = (all(digest(Path(__file__).resolve().parents[2] / name) == value for name, value in SOURCE_FILE_SHA256.items()) and
              digest(Path(__file__)) == receipt["author_source_sha256"] and
              digest(Path(__file__).with_name("materialx_corpus_contract.py")) == receipt["contract_source_sha256"])
    receipt["source_stable"] = stable
    if not stable:
        halted = "Native authoring source changed during the isolated SDK process"
    receipt["status"] = "pass" if not halted else "fail"
    (out / "document_authoring.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return 0 if not halted else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--author-document", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    root, out = args.corpus_dir.resolve(), args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.environ.pop("PXR_MTLX_PLUGIN_SEARCH_PATHS", None)
    os.environ["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(root / "libraries")
    library = mx.createDocument()
    search = mx.FileSearchPath(str(root))
    mx.loadLibraries(["libraries"], search, library)
    if args.author_document is not None:
        source = args.author_document.resolve()
        if not source.is_relative_to(root / "resources/Materials/TestSuite"):
            raise RuntimeError("Internal document is outside the pinned official TestSuite")
        return author_document(source, root, out, library, search)
    sdk_library = mx.createDocument()
    mx.loadLibraries(mx.getDefaultDataLibraryFolders(), mx.getDefaultDataSearchPath(), sdk_library)
    sdk_root = Path(mx.__file__).parent
    native_root = Path(sys.executable).resolve().parent.parent / "houdini/materialx"
    sdk_files = {prefix + "/" + p.relative_to(folder).as_posix(): digest(p)
                 for prefix, folder in (("python", sdk_root), ("usd", native_root))
                 for p in sorted((folder / "libraries").rglob("*")) if p.is_file()}
    sdk_bin = Path(sys.executable).resolve().parent
    binary_paths = set(sdk_bin.glob("*MaterialX*.dll")) | set(sdk_bin.glob("*pxr*.dll"))
    binary_paths |= set(sdk_bin.glob("*MaterialX*.so*")) | set(sdk_bin.glob("*MaterialX*.dylib"))
    result = {"sdk": {"materialx_version": mx.getVersionString(), "library_sha256": sdk_files,
                       "custom_search_paths": "isolated_document_processes",
                       "native_binary_sha256": {str(p): digest(p) for p in sorted(binary_paths) if p.is_file()},
                       "node_defs": [{"name": nd.getName(), "type": nd.getType(),
                                      "node": nd.getNodeString(), "node_group": nd.getNodeGroup(),
                                      "version": nd.getAttribute("version"),
                                      "is_default_version": nd.getAttribute("isdefaultversion"),
                                      "inherit": nd.getAttribute("inherit"),
                                      "source_uri": nd.getActiveSourceUri()} for nd in sdk_library.getNodeDefs()]},
              "inventory": {"documents": [], "renderables": []}, "controls": [], "authoring_processes": [],
              "author_source_sha256": AUTHOR_SOURCE_SHA256,
              "contract_source_sha256": CONTRACT_SOURCE_SHA256}
    result["source_file_sha256"] = SOURCE_FILE_SHA256
    halted_reason = ""
    for source in sorted((root / "resources/Materials/TestSuite").rglob("*.mtlx")):
        relative = source.relative_to(root).as_posix()
        entry = {"id": relative, "path": relative, "sha256": digest(source),
                 "status": "fail", "error": "", "renderable_ids": []}
        result["inventory"]["documents"].append(entry)
        try:
            doc = mx.createDocument()
            mx.readFromXmlFile(doc, str(source), search)
            doc.importLibrary(library)
            elements = gs.findRenderableElements(doc)
            selected_paths = {element.getNamePath() for element in elements}
            candidates = list(doc.getOutputs())
            for graph in doc.getNodeGraphs():
                candidates.extend(graph.getOutputs())
            entry["non_renderable_outputs"] = [
                {"element_path": output.getNamePath(), "type": output.getType(),
                 "connected": bool(output.getConnectedNode()),
                 "reason": "not selected by native MaterialX findRenderableElements"}
                for output in candidates if output.getNamePath() not in selected_paths and
                output.getActiveSourceUri() == doc.getActiveSourceUri()]
            entry["selection_api"] = "MaterialX.PyMaterialXGenShader.findRenderableElements"
            entry["validation"] = list(doc.validate())
            if not entry["validation"][0] and not halted_reason:
                halted_reason = relative + ": native document validation failed"
            for element in elements:
                item = renderable_identity(relative, element)
                identifier = item["id"]
                entry["renderable_ids"].append(identifier)
                result["inventory"]["renderables"].append(item)
                item.update(attempted=False, error="Pending isolated native document authoring")
            entry["status"] = "pass" if entry["validation"][0] else "fail"
            if not entry["validation"][0]:
                entry["error"] = entry["validation"][1]
        except Exception as error:
            entry["error"] = str(error)
            if not halted_reason:
                halted_reason = relative + ": " + str(error)
        print(relative + ": " + str(len(entry["renderable_ids"])) + " renderables", flush=True)
    inventory = result["inventory"]
    inventory["document_count"] = len(inventory["documents"])
    inventory["renderable_count"] = len(inventory["renderables"])
    identities = {"documents": [{"id": d["id"], "sha256": d["sha256"], "renderable_ids": d["renderable_ids"]}
                                for d in inventory["documents"]],
                  "renderables": [{k: r[k] for k in ("id", "document", "element_path", "category", "type", "node_def")}
                                  for r in inventory["renderables"]]}
    inventory["inventory_sha256"] = hashlib.sha256(canonical(identities)).hexdigest()
    result["identities"] = identities
    # Discovery completes before dispatch, preserving the entire independently
    # locked denominator even when the first actual child authoring fails.
    for entry in inventory["documents"]:
        items = [item for item in inventory["renderables"] if item["document"] == entry["id"]]
        if halted_reason:
            for item in items:
                item["error"] = "Not attempted after first authoring failure: " + halted_reason
            continue
        directory = out / "documents" / hashlib.sha256(entry["id"].encode()).hexdigest()[:20]
        directory.mkdir(parents=True, exist_ok=True)
        argv = [sys.executable, str(Path(__file__).resolve()), "--corpus-dir", str(root),
                "--out-dir", str(directory), "--author-document", str(root / entry["id"])]
        command = run_logged_command(argv, directory / "authoring.log", timeout=AUTHOR_DOCUMENT_TIMEOUT_SECONDS,
                                     env=os.environ.copy()).receipt()
        record = {"document": entry["id"], "command": command, "receipt": str(directory / "document_authoring.json")}
        result["authoring_processes"].append(record)
        try:
            authored = json.loads((directory / "document_authoring.json").read_text(encoding="utf-8"))
            identity_fields = ("id", "document", "element_path", "category", "type", "node_def")
            if [{key: item[key] for key in identity_fields} for item in items] != [
                    {key: item[key] for key in identity_fields} for item in authored["renderables"]]:
                raise RuntimeError("Fresh SDK process changed the original document renderable inventory")
            for item, observed in zip(items, authored["renderables"]):
                item.update(observed)
            record["receipt_sha256"] = digest(directory / "document_authoring.json")
            record["custom_library"] = authored["custom_library"]
            if (command["returncode"] != 0 or command["timed_out"] or command["cleanup"]["errors"] or
                    authored["status"] != "pass" or authored["materialx_version"] != mx.getVersionString() or
                    authored["isolated_process"] is not True or authored.get("source_stable") is not True or
                    authored.get("author_source_sha256") != result["author_source_sha256"] or
                    authored.get("source_file_sha256") != result["source_file_sha256"] or
                    authored.get("contract_source_sha256") != result["contract_source_sha256"]):
                raise RuntimeError("Isolated native document authoring failed: " + entry["id"])
        except Exception as error:
            entry.update(status="fail", error=str(error))
            halted_reason = str(error)
            print("AUTHORING FAILED " + halted_reason, flush=True)
        print(entry["id"] + ": isolated authoring " + ("fail" if halted_reason else "pass"), flush=True)
        result["fail_fast_reason"] = halted_reason
        (out / "authoring.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    result["fail_fast_reason"] = halted_reason
    result["source_stable"] = (all(digest(Path(__file__).resolve().parents[2] / name) == value for name, value in SOURCE_FILE_SHA256.items()) and
                               digest(Path(__file__)) == result["author_source_sha256"] and
                               digest(Path(__file__).with_name("materialx_corpus_contract.py")) == result["contract_source_sha256"])
    if not result["source_stable"]:
        halted_reason = result["fail_fast_reason"] = "Native authoring source changed during corpus dispatch"
    (out / "authoring.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0 if not halted_reason and inventory["documents"] and all(d["status"] == "pass" for d in inventory["documents"]) and all(r["status"] == "pass" for r in inventory["renderables"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
