# SPDX-License-Identifier: Apache-2.0
"""Reject provenance records that do not establish actual graph translation."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_husk"))
from materialx_corpus_runtime import translation_records, verify_translation


class TranslationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.element = {
            "usd_material_path": "/M", "expected_nodes": [
                {"path": "/M/value", "identifier": "ND_value"},
                {"path": "/M/surface", "identifier": "ND_surface"}],
            "expected_edges": [{"from": "/M/value", "output": "out", "to": "/M/surface", "input": "color"}],
            "expected_terminals": [{"terminal": "surface", "node": "/M/surface", "output": "out"}],
            "source_contract": {"verified": True, "edges_verified": True, "literals_verified": True,
                                "selections_verified": True}}
        self.actual = {
            "nodes": [{"material": "/M", "node": node["path"], "identifier": node["identifier"],
                       "phase": "translation", "evaluation": "eval", "representation": "native",
                       "native_reachable": "1"} for node in self.element["expected_nodes"]],
            "edges": [dict(self.element["expected_edges"][0], material="/M", phase="translation")],
            "terminals": [dict(self.element["expected_terminals"][0], material="/M", phase="translation")]}

    def test_actual_evaluation_with_dependency_and_terminal(self):
        self.assertTrue(verify_translation(self.element, self.actual)["pass"])

    def test_old_authored_membership_is_rejected(self):
        self.actual["nodes"] = [{k: node[k] for k in ("material", "node", "identifier")}
                                for node in self.actual["nodes"]]
        self.assertFalse(verify_translation(self.element, self.actual)["pass"])

    def test_severed_edge_and_unreachable_native_output_are_rejected(self):
        bad = copy.deepcopy(self.actual)
        bad["edges"] = []
        self.assertFalse(verify_translation(self.element, bad)["pass"])
        bad = copy.deepcopy(self.actual)
        bad["nodes"][0]["native_reachable"] = "0"
        self.assertFalse(verify_translation(self.element, bad)["pass"])

    def test_constant_evaluation_is_distinct_from_native_reachability(self):
        self.actual["nodes"][0].update(representation="constant", native_reachable="0")
        self.assertTrue(verify_translation(self.element, self.actual)["pass"])
        self.actual["nodes"][0]["native_reachable"] = "1"
        self.assertFalse(verify_translation(self.element, self.actual)["pass"])

    def test_missing_original_operand_verification_is_rejected(self):
        self.element["source_contract"]["literals_verified"] = False
        self.assertFalse(verify_translation(self.element, self.actual)["pass"])

    def test_parser_requires_explicit_translation_phase(self):
        records = translation_records("HDCYCLES_MATERIAL_NODE material=/M node=/M/value identifier=ND_value phase=translation", "HDCYCLES_MATERIAL_NODE")
        self.assertEqual(records[0]["phase"], "translation")


if __name__ == "__main__":
    unittest.main()
