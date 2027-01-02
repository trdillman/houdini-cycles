# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_all_gates import check_receipt


@pytest.mark.parametrize("gate,count,required", [
    ("gate_1", 24, ["package_delegate_cache_default", "package_delegate_cache_override", "create_quick_material_node", "create_cycles_vop_quick_material",
        "create_cycles_material_builder", "classic_tiled_concave_reopen", "classic_environment_direction", "quick_material_sop", "create_cycles_material_builder_node",
        "create_object_render_setup", "create_render_output", "create_render_target_graph",
        "create_universal_light", "tx_srgb_pixel", "staged_hda_definitions", "staged_python_modules"]),
    ("gate_2", 67, [
        "karma_vs_cycles_mtlx_parity",
        "dome_centre", "dome_yaw", "dome_pitch", "dome_pole_z",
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
        "native_glossy",
        "native_noise",
        "artist_emit_tex",
        "artist_z_mx_emit",
        "artist_q_red_mtlx_green_preview",
        "artist_inst_red",
        "orm_channels",
        "corner_normal_matches_vertex",
        "corner_normal_changes_light",
        "neutral_tangent_map",
        "subdivision_hole",
        "varying_width_visible",
        "varying_width_matches_vertex",
        "curve_bspline",
        "curve_catmullRom",
        "curve_cubic_bases",
        "packed_r",
        "packed_g",
        "scalar_primvar",
        "mtlx_transmission",
        "mtlx_mix",
        "prototype_attribute_isolation", "prototype_width_isolation", "asymmetric_crop",
        "curve_shutter",
        "point_shutter",
        "mtlx_image_float",
        "mtlx_normalmap",
        "osl_discovered_identifier",
        "composition_volume_cryptomatte",
    ]),
    ("gate_3", 9, ["live_copernicus_op_texture", "live_aperture_reset", "live_shutter_edit", "live_depth_only_restore",
                      "live_classic_timeline", "viewport_hud_overlay", "windowed_viewport_ipr"]),
])
def test_receipt_requires_current_complete_evidence(gate, count, required):
    names = required + [f"check{i}" for i in range(count - len(required))]
    checks = [{"name": name, "status": "pass"} for name in names]
    good = {"status": "pass", "checks": checks, "skipped_count": 0, "git_head": "current", "git_dirty": False,
            "source_and_artifacts_unchanged": True, "build": {"source": {"git_head": "current"}},
            "package_manifest_sha256": "a" * 64, "plugins_sha256": {str(i): "b" * 64 for i in range(4)}}
    assert check_receipt(gate, good, "current")
    for delta in [
        {"git_head": "previous"}, {"skipped_count": 1}, {"checks": checks[:-1]},
        {"git_head": None}, {"build": {}}, {"source_and_artifacts_unchanged": False}, {"plugins_sha256": {}},
        {"checks": checks[:-1] + checks[:1]},
        {"checks": checks[1:] + [{"name": "unrelated", "status": "pass"}]},
        {"checks": checks[:-1] + [dict(checks[-1], status="fail")]},
    ]:
        assert not check_receipt(gate, {**good, **delta}, "current")
