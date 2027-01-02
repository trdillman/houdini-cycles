# SPDX-License-Identifier: Apache-2.0
"""Host contract tests; no Metal device, renderer or GPU is launched."""
import json
import os
from pathlib import Path
import sys
import time

import pytest

from metal_telemetry import ENVIRONMENT_KEY, configure_metal_telemetry, metal_telemetry_context

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/e2e_viewport"))
import vram_tracker


@pytest.mark.parametrize("device", ["CPU", "OPTIX", "CUDA", "HIP"])
def test_other_backends_leave_environment_and_output_untouched(tmp_path, device):
    env = {"CYCLES_DEVICE": device, ENVIRONMENT_KEY: "ambient"}
    assert configure_metal_telemetry(env, tmp_path / "unused") is None
    assert env == {"CYCLES_DEVICE": device, ENVIRONMENT_KEY: "ambient"}
    assert not (tmp_path / "unused").exists()


def test_unique_packet_folders_retain_evidence_and_restore_sampler_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(ENVIRONMENT_KEY, "previous-sampler-path")
    env = {"CYCLES_DEVICE": "METAL:0+CPU", ENVIRONMENT_KEY: "untrusted-ambient-path"}
    first = configure_metal_telemetry(env, tmp_path)
    second_env = {"CYCLES_DEVICE": "METAL"}
    second = configure_metal_telemetry(second_env, tmp_path)
    assert first.is_dir() and second.is_dir() and first != second
    assert first.parent == second.parent == tmp_path.resolve()
    packet = first / "123.json"
    packet.write_text("retained evidence")
    with pytest.raises(RuntimeError, match="negative control"):
        with metal_telemetry_context(env):
            assert os.environ[ENVIRONMENT_KEY] == env[ENVIRONMENT_KEY] == str(first)
            with metal_telemetry_context(second_env):
                assert os.environ[ENVIRONMENT_KEY] == str(second)
            assert os.environ[ENVIRONMENT_KEY] == str(first)
            raise RuntimeError("negative control")
    assert os.environ[ENVIRONMENT_KEY] == "previous-sampler-path"
    assert packet.read_text() == "retained evidence"


def test_external_reader_uses_child_directory_and_rejects_foreign_or_stale_packets(tmp_path, monkeypatch):
    monkeypatch.delenv(ENVIRONMENT_KEY, raising=False)
    monkeypatch.setattr(vram_tracker, "_metal_device_pointer", None)
    env = {"CYCLES_DEVICE": "METAL"}
    directory = configure_metal_telemetry(env, tmp_path)
    packet = {"pid": 123, "timestamp": time.time(), "source": "MTLDevice.currentAllocatedSize",
              "allocated_bytes": 1048576}
    path = directory / "123.json"
    with metal_telemetry_context(env):
        path.write_text(json.dumps(packet))
        assert vram_tracker.query_macos_metal_mb({123}) == 1.0
        packet["pid"] = 124
        path.write_text(json.dumps(packet))
        assert vram_tracker.query_macos_metal_mb({123}) is None
        packet["pid"], packet["timestamp"] = 123, time.time() - 10
        path.write_text(json.dumps(packet))
        assert vram_tracker.query_macos_metal_mb({123}) is None
        packet["timestamp"] = time.time() + 10
        path.write_text(json.dumps(packet))
        assert vram_tracker.query_macos_metal_mb({123}) is None
    assert ENVIRONMENT_KEY not in os.environ
    assert path.is_file()


def test_gate_environment_activates_metal_without_changing_explicit_cpu(tmp_path):
    sys.path.insert(0, str(ROOT / "tests/e2e_husk"))
    import gate2_causal_ablations

    metal = gate2_causal_ablations.make_env(tmp_path, tmp_path / "metal", device="METAL")
    assert Path(metal[ENVIRONMENT_KEY]).is_dir()
    assert Path(metal[ENVIRONMENT_KEY]).parent == (tmp_path / "metal").resolve()
    cpu = gate2_causal_ablations.make_env(tmp_path, tmp_path / "cpu", device="CPU")
    assert cpu["CYCLES_DEVICE"] == "CPU"
    assert not list((tmp_path / "cpu").glob("metal-telemetry-*"))
