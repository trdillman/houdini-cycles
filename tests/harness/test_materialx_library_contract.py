# SPDX-License-Identifier: Apache-2.0
"""Reject self-consistent provenance that is absent from the official source lock."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_husk"))
from materialx_library_contract import verify_library_declarations, verify_unit_operands


class OfficialLibraryContractTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "fixtures/materialx/library_declarations_1_39_3.json"
        self.lock = json.loads(path.read_text())
        self.corpus = {"revision": self.lock["revision"], "materialx_version": self.lock["materialx_version"],
                       "tree_sha256": self.lock["corpus_tree_sha256"], "assets": copy.deepcopy(self.lock["assets"])}
        declaration = next(value for value in self.lock["declarations"] if value["category"] == "nodedef")
        asset = next(value for value in self.lock["assets"] if value["path"] == declaration["source_asset"])
        self.elements = [{"expected_nodes": [{"identifier": declaration["name"], "expected_definition": {
            "name": declaration["name"], "source_uri": "H:/original/" + declaration["source_asset"],
            "semantic_sha256": declaration["semantic_sha256"], "document_sha256": asset["sha256"]},
            "expected_implementations": []}]}]

    def test_pinned_native_declaration_is_accepted(self):
        verify_library_declarations(self.elements, self.corpus, self.lock)

    def test_receipt_only_definition_body_is_rejected(self):
        self.elements[0]["expected_nodes"][0]["expected_definition"]["semantic_sha256"] = "a" * 64
        with self.assertRaisesRegex(RuntimeError, "independently locked official body"):
            verify_library_declarations(self.elements, self.corpus, self.lock)

    def test_wrong_document_hash_or_same_basename_is_rejected(self):
        for field, value in (("document_sha256", "b" * 64), ("source_uri", "H:/wrong/same_name.mtlx")):
            with self.subTest(field=field):
                changed = copy.deepcopy(self.elements)
                changed[0]["expected_nodes"][0]["expected_definition"][field] = value
                with self.assertRaisesRegex(RuntimeError, "independently locked official body"):
                    verify_library_declarations(changed, self.corpus, self.lock)

    def test_unpinned_implementation_and_actual_asset_bytes_are_rejected(self):
        changed = copy.deepcopy(self.elements)
        changed[0]["expected_nodes"][0]["expected_implementations"] = [
            dict(changed[0]["expected_nodes"][0]["expected_definition"], name="invented_implementation")]
        with self.assertRaisesRegex(RuntimeError, "implementation is not"):
            verify_library_declarations(changed, self.corpus, self.lock)
        self.corpus["assets"][0]["git_blob_sha1"] = "0" * 40
        with self.assertRaisesRegex(RuntimeError, "standard-library bytes differ"):
            verify_library_declarations(self.elements, self.corpus, self.lock)

    def test_unit_conversion_is_bound_to_original_scales_and_operand(self):
        definitions = [value for value in self.lock["declarations"] if
                       value["category"] in ("unitdef", "unittypedef") and value["name"] in ("angle", "UD_stdlib_angle")]
        documents = {value["path"]: value for value in self.lock["assets"]}
        identities = [{"name": value["name"], "source_uri": "H:/original/" + value["source_asset"],
            "semantic_sha256": value["semantic_sha256"], "document_sha256": documents[value["source_asset"]]["sha256"]}
            for value in definitions]
        ratio = 57.295779513
        element = {"source_contract": {"nodes": [{"logical_path": "rotate", "identifier": "ND_rotate2d_vector2"}],
            "target_distance_unit": "meter", "literals": [{"to": "rotate", "input": "amount", "type": "float",
                "source_value": "1.5708", "value": str(1.5708 * ratio), "unit_conversion": {
                    "source_unit": "radian", "target_unit": "degree", "unit_type": "angle", "applies": True,
                    "ratio": ratio, "source_scale": ratio, "target_scale": 1.0, "definitions": identities}}]}}
        verify_unit_operands(element, self.lock)
        for field, value in (("value", "1.5708"), ("unit_conversion", dict(element["source_contract"]["literals"][0]["unit_conversion"], ratio=1.0))):
            changed = copy.deepcopy(element)
            changed["source_contract"]["literals"][0][field] = value
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                verify_unit_operands(changed, self.lock)


if __name__ == "__main__":
    unittest.main()
