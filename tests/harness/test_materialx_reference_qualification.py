# SPDX-License-Identifier: Apache-2.0
"""Replay actual native reference lowering; these are source, not image proofs."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from materialx_reference_qualification import reference_errors


def example():
    return json.loads((ROOT / "tests/fixtures/materialx_trace/karma_material_reference.json").read_bytes())


def test_actual_native_material_reference_preserves_locked_body_and_typed_color():
    fixture = example()
    assert fixture["rendered"] is False
    assert not reference_errors(fixture["element"], fixture["document_sha256"], fixture["declarations"])


@pytest.mark.parametrize("mutation", ["body", "mapping", "expanded", "selection", "literal", "typed_literal", "terminal", "scope", "interface", "semantic_guard", "instance_operand"])
def test_alternate_reference_cannot_replace_source_semantics(mutation):
    fixture = example()
    element = fixture["element"]
    reference = element["karma_reference"]
    lower = reference["lowering"]
    if mutation == "body":
        lower["implementation"]["children"][1]["children"][0]["attributes"]["value"] = "0,0,0"
    elif mutation == "mapping":
        lower["body_to_expanded"]["NG_mymaterial/standard_surface"] = "unrelated"
    elif mutation == "expanded":
        lower["expanded_nodes"][1]["children"][0]["attributes"]["value"] = "0,0,0"
    elif mutation == "selection":
        lower["selected_output"] = "unrelated"
    elif mutation == "literal":
        lower["body_contract"]["literals"][0]["value"] = "0,0,0"
    elif mutation == "typed_literal":
        next(value for value in reference["expected_literals"] if value["value"] is not None)["value"] = [0, 0, 0]
    elif mutation == "terminal":
        reference["expected_terminals"][0]["node"] = "/WrongMaterial"
    elif mutation == "scope":
        fixture["declarations"][0]["semantic_sha256"] = "a" * 64
    elif mutation == "interface":
        lower["definition"]["children"].append({"category": "input", "name": "value", "attributes": {}, "children": []})
    elif mutation == "instance_operand":
        lower["source_element"]["attributes"]["input"] = "unmapped"
    else:
        reference["source_contract"]["units_verified"] = False
    assert reference_errors(element, fixture["document_sha256"], fixture["declarations"])
