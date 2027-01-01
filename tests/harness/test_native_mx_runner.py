# SPDX-License-Identifier: Apache-2.0
"""Exercise timeout cleanup of a real owned compiler-like process tree."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

SPEC = importlib.util.spec_from_file_location(
    "mx_runner", Path(__file__).resolve().parents[2] / "tools/run_native_mx_pattern_contracts.py")
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class OwnedProcessTests(unittest.TestCase):
    def test_timeout_stops_owned_descendant(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mx-owned-tree-") as directory:
            root = Path(directory)
            heartbeat = root / "heartbeat.txt"
            child = root / "child.py"
            child.write_text("import pathlib,time\np=pathlib.Path(" + repr(str(heartbeat)) + ")\n"
                             "while True:\n p.write_text(str(time.monotonic_ns()))\n time.sleep(.025)\n")
            parent = root / "parent.py"
            parent.write_text("import pathlib,subprocess,sys,time\n"
                              "subprocess.Popen([sys.executable," + repr(str(child)) + "])\n"
                              "p=pathlib.Path(" + repr(str(heartbeat)) + ")\n"
                              "while not p.exists(): time.sleep(.01)\n"
                              "print('descendant running',flush=True)\ntime.sleep(60)\n")
            result = RUNNER.run_owned([sys.executable, str(parent)], os.environ.copy(), 1.5)
            self.assertTrue(result["timed_out"], result)
            self.assertIn("descendant running", result["output"])
            before = heartbeat.read_text()
            time.sleep(.2)
            self.assertEqual(before, heartbeat.read_text(), "Owned descendant survived timeout cleanup")
            self.assertLess(result["elapsed_seconds"], 20)

    def test_launch_failure_is_recorded(self) -> None:
        result = RUNNER.run_owned(["__hdcycles_nonexistent_oslc__"], os.environ.copy(), 1)
        self.assertTrue(result["launch_error"])
        self.assertIsNone(result["returncode"])
        self.assertFalse(result["timed_out"])


if __name__ == "__main__":
    unittest.main()
