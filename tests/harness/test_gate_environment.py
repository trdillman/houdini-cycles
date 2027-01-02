# SPDX-License-Identifier: Apache-2.0
"""Device selection for native gate environments without launching a renderer."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_husk"))
from gate2_causal_ablations import make_env


class GateEnvironmentTests(unittest.TestCase):
    def test_explicit_cpu_ignores_gpu_only_ambient_default(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"CYCLES_DEVICE": "CPU", "HC_TEST_DEVICE": "CPU"}):
            env = make_env(Path(tmp), Path(tmp), device="CPU")
            self.assertEqual(env["CYCLES_DEVICE"], "CPU")
            self.assertIn("__HVER__", env["HOUDINI_USER_PREF_DIR"])
            with self.assertRaises(ValueError):
                make_env(Path(tmp), Path(tmp))

    def test_explicit_backend_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(make_env(Path(tmp), Path(tmp), device="optix")["CYCLES_DEVICE"], "OPTIX")
            with self.assertRaises(ValueError):
                make_env(Path(tmp), Path(tmp), device="invalid")


if __name__ == "__main__":
    unittest.main()

