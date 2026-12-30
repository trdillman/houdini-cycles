# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_all_gates import check_receipt


@pytest.mark.parametrize("gate,count,required", [
    ("gate_1", 12, ["classic_tiled_concave_reopen", "tx_srgb_pixel"]),
    ("gate_2", 33, [
        "analytic_shapes",
        "camera_fisheye_equisolid_stage_scale",
        "vram_texture_budget",
        "light_linking_isolation",
        "light_material_procedural",
        "lpe_karma_syntax",
        "openpbr12_haze_emission",
        "gltf_pbr_ablation",
        "vex_principled_ablation",
        "kma_hair_ablation",
        "multi_instancer_shared_proto",
    ]),
    ("gate_3", 4, ["viewport_hud_overlay", "windowed_viewport_ipr"]),
])
def test_receipt_requires_current_complete_evidence(gate, count, required):
    names = required + [f"check{i}" for i in range(count - len(required))]
    checks = [{"name": name, "status": "pass"} for name in names]
    good = {"status": "pass", "checks": checks, "skipped_count": 0}
    assert check_receipt(gate, good, "current")
    for delta in [
        {"git_head": "previous"}, {"skipped_count": 1}, {"checks": checks[:-1]},
        {"checks": checks[:-1] + checks[:1]},
        {"checks": checks[1:] + [{"name": "unrelated", "status": "pass"}]},
        {"checks": checks[:-1] + [dict(checks[-1], status="fail")]},
    ]:
        assert not check_receipt(gate, {**good, **delta}, "current")
