# SPDX-License-Identifier: Apache-2.0
"""Host-side negative controls for benchmark receipt acceptance, without a renderer."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("gallery_benchmark", ROOT / "gallery/production/benchmark.py")
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


def valid_trial(tmp_path):
    return {"exit_code": 0, "exr_exists": True, "image_is_4k": True, "nonconstant_rgb": True,
            "active_backends": ["OPTIX"], "loaded_modules": [str(tmp_path / "hdCycles.dll")],
            "vram": [{"available": True, "dedicated_mb": 1000, "pids": [321]} for _ in range(3)]}


def test_receipt_positive_control(tmp_path):
    assert not benchmark.validate_trial(valid_trial(tmp_path), tmp_path, "OPTIX")


def test_rejects_reduced_resolution_fallback_and_missing_telemetry(tmp_path):
    for key, value in (("exit_code", 1), ("image_is_4k", False), ("exr_exists", False),
                       ("nonconstant_rgb", False), ("active_backends", ["CPU"]),
                       ("loaded_modules", []), ("vram", [])):
        trial = valid_trial(tmp_path)
        trial[key] = value
        assert benchmark.validate_trial(trial, tmp_path, "OPTIX"), (key, value)


def test_rejects_foreign_loaded_candidate_and_zero_vram(tmp_path):
    trial = valid_trial(tmp_path)
    trial["loaded_modules"] = [str(tmp_path.parent / "foreign/hdCycles.dll")]
    assert benchmark.validate_trial(trial, tmp_path, "OPTIX")
    trial = valid_trial(tmp_path)
    trial["vram"] = [{"available": False, "dedicated_mb": 0}] * 3
    assert benchmark.validate_trial(trial, tmp_path, "OPTIX")


def test_package_identity_changes_with_payload(tmp_path):
    (tmp_path / "hdCycles.dll").write_bytes(b"candidate A")
    before = benchmark.package_identity(tmp_path)
    (tmp_path / "hdCycles.dll").write_bytes(b"candidate B")
    assert before["tree_sha256"] != benchmark.package_identity(tmp_path)["tree_sha256"]
