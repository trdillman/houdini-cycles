# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "houdini" / "python3.11libs"))
from cycles_houdini.device_selection import normalize_device_spec
from cycles_houdini.render_settings_bridge import validate_kernel_quality_values
from cycles_houdini.render_preferences import validate_preferences
from cycles_houdini.render_controls_panel import normalize_ipr_device_affinity


@pytest.mark.parametrize("source,expected", [
    ("cpu", "CPU"), (" auto ", "AUTO"), ("Optix:0,1+CPU", "OPTIX:0+OPTIX:1+CPU"),
    ("cuda:0001+cuda:1", "CUDA:1"), ("HIP:0+CPU", "HIP:0+CPU"),
    ("METAL", "METAL"), ("ONEAPI:0", "ONEAPI:0"),
])
def test_masks_reach_render_settings_validation(source, expected):
    assert normalize_device_spec(source) == expected
    validate_kernel_quality_values(device=source)


@pytest.mark.parametrize("source", [
    None, 1, True, "", "CUDA+", "+CPU", "OPTIX++CPU", "0", "AUTO+CPU",
    "CUDA:-1", "CUDA:2147483648", "CUDA:0:1", "CUDA:1e3", "CUDA:１２", "UNKNOWN",
])
def test_invalid_masks_fail_before_render_or_node_mutation(source):
    with pytest.raises(ValueError):
        normalize_device_spec(source)


def test_huge_numeric_input_never_calls_unbounded_python_integer_parser():
    with pytest.raises(ValueError, match="Invalid device index"):
        normalize_device_spec("CUDA:" + "9" * 5000)


def test_preferences_preserve_canonical_mask_and_affinity():
    result = validate_preferences({"device": "optix:0,1+cpu", "device_id": "GPU-id"})
    assert result["device"] == "OPTIX:0+OPTIX:1+CPU"
    assert result["device_id"] == "GPU-id"
    assert normalize_ipr_device_affinity("HIP:0+CPU", "GPU-id") == "GPU-id"
