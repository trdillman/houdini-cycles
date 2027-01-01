# SPDX-License-Identifier: Apache-2.0
"""Exercise rejection proof rules without launching Houdini or any renderer."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/e2e_husk"))
spec = importlib.util.spec_from_file_location("checkpoint_gate_review", ROOT / "tests/e2e_husk/gate_checkpoint.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
REJECTION = ("HDCYCLES_RENDER_ERROR status=1 message=Checkpoint restore failed: "
             "Checkpoint belongs to a different scene, build, or film layout\n")


@pytest.mark.parametrize("defect", [None, "black", "nonfinite", "missing_finite", "wrong_dimensions", "timeout", "process_failure"])
def test_positive_checkpoint_image_requires_actual_complete_finite_pixels(tmp_path, monkeypatch, defect):
    image = tmp_path / "image.exr"
    image.write_bytes(b"synthetic host parser control, not native qualification")
    text = ("image.exr : 128 x 96, 4 channel, float openexr\n"
            "Stats Min: 0.1 0.2 0.4 1\nStats Max: 0.1 0.2 0.4 1\n"
            "Stats Avg: 0.1 0.2 0.4 1\nStats FiniteCount: 12288 12288 12288 12288\n")
    if defect == "black": text = text.replace("0.1 0.2 0.4", "0 0 0")
    elif defect == "nonfinite": text = text.replace("Stats Avg: 0.1", "Stats Avg: nan")
    elif defect == "missing_finite": text = text.replace("12288 12288 12288 12288", "12288 12287 12288 12288")
    elif defect == "wrong_dimensions": text = text.replace("128 x 96", "128 x 95")
    def run(command, log, **kwargs):
        assert kwargs["timeout"] == 30
        log.write_text(text)
        process = SimpleNamespace(returncode=1 if defect == "process_failure" else 0,
                                  timed_out=defect == "timeout", cleanup={"errors": []})
        process.receipt = lambda: {"returncode": process.returncode, "timed_out": process.timed_out}
        return process
    monkeypatch.setattr(gate, "run_logged_command", run)
    if defect:
        with pytest.raises(RuntimeError):
            gate.inspect_checkpoint_image(image, Path("host-verifier"), {}, tmp_path / "stats.log")
    else:
        result = gate.inspect_checkpoint_image(image, Path("host-verifier"), {}, tmp_path / "stats.log")
        assert result["image_stats"]["all_components_finite"]
        assert result["image_sha256"] and result["image_stats_log_sha256"]


@pytest.mark.parametrize(("code", "log", "timeout", "errors", "valid"), [
    (1, REJECTION, False, [], True),
    (0, REJECTION, False, [], False),  # Historical zero-exit black EXR regression.
    (1, "unrelated dependency failed", False, [], False),
    (-11, REJECTION, False, [], False),
    (3221225477, REJECTION, False, [], False),
    (1, REJECTION, True, [], False),
    (1, REJECTION, False, ["owned child did not exit"], False),
    (1, REJECTION + "HDCYCLES_CHECKPOINT resumed samples=512", False, [], False),
])
def test_only_specific_clean_native_rejection_is_proof(code, log, timeout, errors, valid):
    process = SimpleNamespace(returncode=code, timed_out=timeout, cleanup={"errors": errors})
    if valid:
        gate.verify_rejected_resume(process, log)
    else:
        with pytest.raises(RuntimeError):
            gate.verify_rejected_resume(process, log)


@pytest.mark.parametrize("failure", [None, "raw_mismatch", "zero_exit", "changed_film", "completed_partial", "metadata_only"])
def test_gate_requires_raw_identity_and_rejection_without_overwrite(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(gate, "verify_staged_package", lambda *args: ({"build": {}}, None, b"{}"))
    monkeypatch.setattr(gate.metrics, "make_env", lambda *args, device: {"CYCLES_DEVICE": device})
    monkeypatch.setattr(gate, "checkpoint_difference", lambda *args: {"rms_reported": True, "rms_error": 0})
    monkeypatch.setattr(gate, "inspect_checkpoint_image", lambda *args: {"image_sha256": "synthetic-host-image"})
    def film(path):
        partial = path.stem.endswith("partial")
        return {"width": 128, "height": 96, "pass_stride": 4, "pixel_count": 128*96*4,
                "sample_offset": 0, "rendered_samples": 1 if partial else 512,
                "raw_pixels_sha256": "partial" if partial and failure != "metadata_only" else "final"}
    monkeypatch.setattr(gate, "film_evidence", film)

    def run(command, log_path, **kwargs):
        assert kwargs["env"]["CYCLES_DEVICE"] == "CPU"
        film = Path(command[command.index("--checkpoint") + 1])
        image = Path(command[command.index("--output") + 1])
        name = Path(log_path).stem
        code = 0
        log = ""
        if name.endswith("partial"):
            film.write_bytes(b"identical full accumulation" if failure == "completed_partial" else b"partial accumulation")
            log = "HDCYCLES_CHECKPOINT saved samples=1"
        elif name.endswith("wrong_scene"):
            log = REJECTION
            code = 0 if failure == "zero_exit" else 1
            if failure == "changed_film":
                film.write_bytes(b"overwritten rejected film")
        else:
            film.write_bytes(b"different accumulation" if failure == "raw_mismatch" and name.endswith("reference")
                             else b"identical full accumulation")
            if name.endswith("resumed"):
                log = "HDCYCLES_CHECKPOINT resumed samples=1"
        Path(log_path).write_text(log, encoding="utf-8")
        image.write_bytes(b"native image is not needed for this host regression")
        process = SimpleNamespace(returncode=code, timed_out=False, cleanup={"errors": []}, log_path=str(log_path))
        process.receipt = lambda: {"returncode": code, "timed_out": False, "log_path": str(log_path)}
        return process

    monkeypatch.setattr(gate, "run_logged_command", run)
    monkeypatch.setattr(sys, "argv", ["gate_checkpoint", "--package-dir", str(tmp_path), "--out-dir", str(tmp_path),
                                    "--hython", sys.executable, "--husk", sys.executable, "--oiiotool", sys.executable])
    assert gate.main() == (1 if failure else 0)
    receipt = json.loads((tmp_path / "gate_checkpoint.json").read_text())
    assert receipt["status"] == ("fail" if failure else "pass")
    if failure == "raw_mismatch":
        assert not receipt["uniform"]["raw_film_identical"]
    elif failure == "completed_partial":
        assert not receipt["uniform"]["partial_film_distinct"]
    elif failure == "metadata_only":
        assert not receipt["uniform"]["sampling_advanced"]
    elif failure is None:
        assert receipt["uniform"]["raw_film_identical"] and receipt["adaptive"]["raw_film_identical"]
        negatives = [run for run in receipt["runs"] if not run["expected_success"]]
        assert len(negatives) == 2
        assert all(run["rejection_verified"] and run["checkpoint_unchanged"] and
                   run["checkpoint_sha256_before"] == run["checkpoint_sha256_after"] for run in negatives)
    elif failure == "changed_film":
        assert receipt["runs"][-1]["checkpoint_unchanged"] is False
        assert receipt["runs"][-1]["rejection_verified"] is False
