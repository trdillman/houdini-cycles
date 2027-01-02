# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_husk"))
from materialx_numeric_contract import POLICY, numeric_values, verify_numeric_interpretation


class MaterialXNumericContractTests(unittest.TestCase):
    def test_native_prefix_policy_retains_official_malformed_token(self):
        source = {"type": "float", "value": "0.5.0", "numeric_interpretation": {
            "policy": POLICY, "raw_value": "0.5.0", "native_values": [.5]}}
        self.assertEqual(verify_numeric_interpretation(source), [.5])

    def test_fabricated_native_value_is_rejected(self):
        source = {"type": "float", "value": "0.5.0", "numeric_interpretation": {
            "policy": POLICY, "raw_value": "0.5.0", "native_values": [0]}}
        with self.assertRaises(RuntimeError):
            verify_numeric_interpretation(source)

    def test_permissive_parse_requires_native_evidence(self):
        with self.assertRaises(RuntimeError):
            verify_numeric_interpretation({"type": "float", "value": "0.5.0"})

    def test_wrong_arity_and_invalid_exponents_are_rejected(self):
        for raw, kind in (("1,2", "vector3"), ("1e+", "float"), ("e1", "float"), ("nan", "float")):
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                numeric_values(raw, kind)

    def test_regular_values_and_integer_stream_policy(self):
        self.assertEqual(numeric_values("-.5,+2e-1,3.", "vector3"), [-.5, .2, 3])
        self.assertEqual(numeric_values("3.75", "integer"), [3])


if __name__ == "__main__":
    unittest.main()
