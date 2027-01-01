# SPDX-License-Identifier: Apache-2.0
"""Replay the explicit no-interface native MaterialX material reference lowering."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import math

SOURCE_FLAGS = ("verified", "edges_verified", "literals_verified", "selections_verified",
                "geometric_defaults_verified", "units_verified", "colorspaces_verified")


def semantic_digest(descriptor):
    fields = []
    def field(value):
        encoded = str(value).encode("utf-8")
        fields.append(str(len(encoded)).encode("ascii") + b":" + encoded)
    def visit(node):
        attributes, children = node["attributes"], node["children"]
        field(node["category"]); field(node["name"]); field(len(attributes))
        for name in sorted(attributes):
            field(name); field(attributes[name])
        field(len(children))
        for child in children:
            visit(child)
    visit(descriptor)
    return hashlib.sha256(b"".join(fields)).hexdigest()


def reference_errors(element, document_sha256, declarations):
    try:
        return _reference_errors(element, document_sha256, declarations)
    except (KeyError, TypeError, ValueError, StopIteration, IndexError) as error:
        return ["explicit Karma material reference is malformed or unsupported: " + str(error)]


def _reference_errors(element, document_sha256, declarations):
    reference = element["karma_reference"]
    lower = reference["lowering"]
    definition, implementation = lower["definition"], lower["implementation"]
    if (lower["schema"] != "native_material_nodegraph_v1" or lower["native_operation"] != "MaterialX.GraphElement.flattenSubgraphs" or
            lower["source_document_sha256"] != document_sha256 or lower["source_element_path"] != element["element_path"] or
            lower["source_element"]["name"] != element["element_path"] or lower["source_element"]["children"] or
            lower["source_element"]["attributes"] != {"type": "material"} or
            lower["source_element"]["category"] != definition["attributes"]["node"] or
            definition["name"] != element["node_def"] or implementation["attributes"]["nodedef"] != definition["name"] or
            definition["category"] != "nodedef" or implementation["category"] != "nodegraph"):
        raise ValueError("lowering does not identify the original no-interface material definition")
    for descriptor, field, category in ((definition, "definition_sha256", "nodedef"), (implementation, "implementation_sha256", "nodegraph")):
        digest = semantic_digest(descriptor)
        matches = [entry for entry in declarations if entry["category"] == category and entry["name"] == descriptor["name"] and
                   entry["source_asset"] == element["document"] and entry["semantic_sha256"] == digest]
        if len(matches) != 1 or digest != lower[field]:
            raise ValueError("reference definition/implementation body differs from independently locked original source")
    if any(child["category"] != "output" for child in definition["children"]):
        raise ValueError("material interface lowering requires a separately reviewed operand mapping")
    children = [child for child in implementation["children"] if child["category"] != "output"]
    names = {child["name"]: child for child in children}
    outputs = [child for child in implementation["children"] if child["category"] == "output" and child["name"] == lower["selected_output"]]
    if len(outputs) != 1 or outputs[0]["attributes"].get("type") != "material":
        raise ValueError("original material selected output changed")
    prefix = implementation["name"] + "/"
    mapping = lower["body_to_expanded"]
    if set(mapping) != {prefix + name for name in names} or len(set(mapping.values())) != len(mapping):
        raise ValueError("flattening map drops or aliases an original implementation node")
    rewritten = []
    edges, literals = [], []
    for child in children:
        clone = deepcopy(child)
        clone["name"] = mapping[prefix + child["name"]]
        for port in clone["children"]:
            attrs = port["attributes"]
            if "interfacename" in attrs or "nodegraph" in attrs or port["category"] != "input":
                raise ValueError("unreviewed interface/nested graph lowering")
            if "nodename" in attrs:
                if attrs["nodename"] not in names:
                    raise ValueError("implementation references a node outside the pinned body")
                edges.append({"from": prefix + attrs["nodename"], "output": attrs.get("output", "out"),
                              "to": prefix + child["name"], "input": port["name"]})
                attrs["nodename"] = mapping[prefix + attrs["nodename"]]
            elif "value" in attrs:
                literals.append({"to": prefix + child["name"], "input": port["name"], "type": attrs["type"], "value": attrs["value"]})
            else:
                raise ValueError("implementation operand has no independently replayable value or edge")
        rewritten.append(clone)
    if rewritten != lower["expanded_nodes"]:
        raise ValueError("expanded reference replaces an original body operand or consumed edge")
    wrapper = names[outputs[0]["attributes"]["nodename"]]
    if wrapper["category"] != "surfacematerial" or len(wrapper["children"]) != 1:
        raise ValueError("only the reviewed single surface terminal material wrapper is supported")
    surface = wrapper["children"][0]
    terminal_name = surface["attributes"]["nodename"]
    terminal = names[terminal_name]
    # This first official no-interface contract contains a standard_surface.
    # Additional material bodies fail until their actual terminal mapping is reviewed.
    if terminal["category"] != "standard_surface" or surface["name"] != "surfaceshader":
        raise ValueError("unreviewed native material terminal lowering")
    path = prefix + terminal_name
    contract = lower["body_contract"]
    reference_source = reference["source_contract"]
    node = {"logical_path": path, "identifier": "ND_standard_surface_surfaceshader", "category": "standard_surface", "type": "surfaceshader"}
    selection = {"logical_path": path, "output": surface["attributes"].get("output", "out"), "type": "surfaceshader"}
    if (contract["nodes"] != [node] or contract["edges"] != edges or contract["literals"] != literals or
            contract["selections"] != [selection] or contract.get("geometric_defaults") != [] or
            any(contract.get(flag) is not True or reference_source.get(flag) is not True for flag in SOURCE_FLAGS)):
        raise ValueError("reference body closure/selected output/source semantic guard changed")
    def renamed(record):
        record = deepcopy(record)
        for field in ("logical_path", "from", "to"):
            if field in record:
                record[field] = mapping[record[field]]
        return record
    for field in ("nodes", "edges", "literals", "selections"):
        if reference_source[field] != [renamed(record) for record in contract[field]]:
            raise ValueError("reference original body-to-USD source contract changed: " + field)
    actual_path = contract["authored_paths"][path]
    if (reference_source["authored_paths"] != {mapping[path]: actual_path} or
            reference["expected_terminals"] != [{"terminal": "surface", "node": actual_path, "output": "surface"}] or
            len(reference["expected_nodes"]) != 1 or reference["expected_nodes"][0]["path"] != actual_path or
            reference["expected_nodes"][0]["identifier"] != node["identifier"] or reference["expected_edges"] != []):
        raise ValueError("reference native USD no longer consumes the original terminal closure")
    actual_literals = [entry for entry in reference["expected_literals"] if entry["value"] is not None]
    if len(actual_literals) != len(literals):
        raise ValueError("reference native USD introduces or removes an authored operand")
    for original in literals:
        if original["type"] != "color3":
            raise ValueError("unreviewed material body literal type")
        actual = next(value for value in actual_literals if value["to"] == actual_path and value["input"] == original["input"])
        wanted = [float(value) for value in original["value"].split(",")]
        if (actual["usd_type"] != "color3f" or actual["color_space"] != "" or len(actual["value"]) != 3 or
                any(not math.isfinite(value) or abs(value - expected) > 2e-6 for value, expected in zip(actual["value"], wanted))):
            raise ValueError("reference typed original color operand changed")
    return []
