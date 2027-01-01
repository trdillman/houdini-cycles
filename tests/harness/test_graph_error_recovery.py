# SPDX-License-Identifier: Apache-2.0
"""Adversarial receipt checks only; synthetic images never qualify the renderer."""
import importlib
import json
from pathlib import Path
import struct
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_husk"))
import graph_error_recovery as gate
from runtime_command import RuntimeCommandResult


def complete_trace(out):
    plugin = out / "hdCycles.dll"
    phases, lines = [], []
    for name in gate.PHASES:
        blocked = name in gate.BLOCKED
        phase = {"name": name, "device": "CPU", "session_generation": 42,
                 "blocked": blocked, "husk_error_status": int(blocked),
                 "blocked_observations": 5 if blocked else 0,
                 "annotation": gate.BLOCKED.get(name, "finished")}
        lines.append("HDCYCLES_RECOVERY_PHASE_BEGIN " + name)
        if blocked:
            lines.append("HDCYCLES_MATERIAL_REJECTED /Looks/NativeA /Looks/NativeB /World/Light0")
        else:
            phase["image"] = name + ".pfm"
            value = .3 if name == "color_edit_causal" else .1
            (out / phase["image"]).write_bytes(b"PF\n96 72\n-1.0\n" + struct.pack("<f", value) * (96*72*3))
        phases.append(phase)
        lines.append("HDCYCLES_RECOVERY_PHASE_END " + name)
    return {"passed": True, "delegate_creations": 1, "plugin_path": str(plugin), "phases": phases}, "\n".join(lines)+"\n", plugin


def test_complete_synthetic_receipt_contract(tmp_path):
    trace, log, plugin = complete_trace(tmp_path)
    checks, _ = gate.validate_trace(trace, log, tmp_path, plugin)
    assert all(checks.values()), checks


@pytest.mark.parametrize("defect", ["replacement", "missing_phase", "wrong_plugin", "wrong_backend",
                                  "unblocked", "wrong_owner", "no_hold", "missing_second_rejection",
                                  "stale_color_image", "nonfinite", "truncated", "no_phase_end"])
def test_runtime_evidence_cannot_hide_failure(tmp_path, defect):
    trace, log, plugin = complete_trace(tmp_path)
    if defect == "replacement": trace["phases"][2]["session_generation"] += 1
    elif defect == "missing_phase": trace["phases"].pop(4)
    elif defect == "wrong_plugin": trace["plugin_path"] = str(tmp_path / "other.dll")
    elif defect == "wrong_backend": trace["phases"][0]["device"] = "OPTIX"
    elif defect == "unblocked": trace["phases"][4]["husk_error_status"] = 0
    elif defect == "wrong_owner": trace["phases"][4]["annotation"] = "/Looks/NativeA"
    elif defect == "no_hold": trace["phases"][4]["blocked_observations"] = 1
    elif defect == "missing_second_rejection": log = log.replace(" /Looks/NativeB", "")
    elif defect == "no_phase_end": log = log.replace("HDCYCLES_RECOVERY_PHASE_END all_recovered\n", "")
    else:
        path = tmp_path / "color_edit_causal.pfm"
        if defect == "stale_color_image": path.write_bytes((tmp_path / "valid_initial.pfm").read_bytes())
        elif defect == "nonfinite": path.write_bytes(b"PF\n96 72\n-1.0\n" + struct.pack("<f", float("nan")) * (96*72*3))
        elif defect == "truncated": path.write_bytes(path.read_bytes()[:-4])
    checks, _ = gate.validate_trace(trace, log, tmp_path, plugin)
    assert not all(checks.values()), (defect, checks)


@pytest.mark.parametrize(("code", "timeout", "cleanup_error", "expected"),
                         [(1, False, False, True), (127, False, False, True),
                          (0, False, False, False), (128, False, False, False),
                          (-11, False, False, False), (3221225477, False, False, False),
                          (1, True, False, False), (1, False, True, False)])
def test_initial_rejection_requires_ordinary_exit_and_owned_cleanup(tmp_path, monkeypatch, code,
                                                                   timeout, cleanup_error, expected):
    initial = importlib.import_module("native_material_errors_runtime")
    monkeypatch.setattr(initial, "make_material_scene", lambda path, case: path.write_text(case))
    monkeypatch.setattr("package_provenance.verify_staged_package", lambda *args:
                        ({"build": {"source": {"git_head": "host-test"}}}, {}, b"host-test"))
    requested = []

    def make_env(*args, device):
        requested.append(device)
        return {"CYCLES_DEVICE": device}

    monkeypatch.setattr(initial, "make_env", make_env)
    def run(command, log, **kwargs):
        assert kwargs["env"]["CYCLES_DEVICE"] == "CPU"
        log.write_text("HDCYCLES_GPU_DIAGNOSTICS active_session_device type=CPU id=host\n"
                       "HDCYCLES_MATERIAL_REJECTED actual diagnostic before exit\n")
        return RuntimeCommandResult(list(command), 1, code, str(log), 120, timeout, .1,
                                    {"errors": ["cleanup failed"] if cleanup_error else []})
    monkeypatch.setattr(initial, "run_logged_command", run)
    monkeypatch.setattr("native_gate_artifacts.renderer_binary_hashes", lambda *args: {"native": "host"})
    monkeypatch.setattr(sys, "argv", ["gate", "--package-dir", str(tmp_path), "--output-dir", str(tmp_path),
                                      "--source-sha", "host-test"])
    assert initial.main() == 1  # Valid positive control intentionally does not render.
    receipt = json.loads((tmp_path / "native_material_errors_receipt.json").read_text())
    assert requested == ["CPU"]
    assert receipt["checks"]["wrong_type"] is expected
    assert receipt["results"]["wrong_type"]["process"]["timed_out"] is timeout
    assert "actual diagnostic before exit" in (tmp_path / "wrong_type.log").read_text()
