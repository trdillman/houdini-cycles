# SPDX-License-Identifier: Apache-2.0
"""Fail-closed native asset packets and the complete roadmap platform matrix."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile

from platform_layout import normalize_platform, plugin_paths
from package_provenance import HOUDINI_CONFIG
from graph_error_qualification import artifact_errors as graph_artifact_errors, material_errors_valid, recovery_valid
from native_catalog_qualification import artifact_errors as catalog_artifact_errors, receipt_valid as catalog_receipt_valid
from materialx_adapter_qualification import artifact_errors as adapter_artifact_errors, receipt_errors as adapter_receipt_errors, lock_errors as adapter_source_errors, library_lock_errors as adapter_library_errors
from checkpoint_qualification import artifact_errors as checkpoint_artifact_errors
from mx_pattern_qualification import receipt_errors as pattern_receipt_errors, artifact_errors as pattern_artifact_errors
from subdivision_hituv_qualification import receipt_errors as subd_receipt_errors, artifact_errors as subd_artifact_errors
from checkpoint_hybrid_qualification import receipt_errors as hybrid_receipt_errors, artifact_errors as hybrid_artifact_errors
from materialx_corpus_qualification import contract_errors as corpus_contract_errors, artifact_errors as corpus_artifact_errors
from classic_artist_socket_qualification import receipt_errors as classic_receipt_errors, artifact_errors as classic_artifact_errors
from phase2_artist_qualification import receipt_errors as phase2_receipt_errors
from artist_runtime_qualification import classic_package_errors, phase2_zip_errors
from materialx_literal_qualification import receipt_errors as literal_receipt_errors, artifact_errors as literal_artifact_errors
from materialx_source_evidence import DEPENDENCIES as MATERIALX_SOURCE_DEPENDENCIES, source_errors as corpus_source_errors
from materialx_shard_qualification import artifact_errors as corpus_shard_errors

SOURCE_ROOT = Path(__file__).resolve().parents[2]

SCHEMA = "cycles_houdini.parity_qualification.v1"
MATRIX = {(platform, version): backends for version in ("21.0", "22.0") for platform, backends in (
    ("windows", ("CUDA", "OPTIX")), ("linux", ("CUDA", "OPTIX", "HIP")), ("macos", ("METAL",)))}
FEATURE_GATES = ("native_ctest", "native_catalog", "checkpoint", "deep", "native_shaders", "houdini_shader_controls", "houdini_connected_controls", "materialx_literal_colors", "mx_patterns", "subdivision_hituv", "mtlx", "mtlx_full_graph", "mtlx_corpus", "mtlx_adapters",
                 "light_filters", "lighting_semantics", "instanced_lights", "geometry_lights", "material_override",
                 "native_material_errors", "graph_error_recovery",
                 "geometry_emitter_weights_CPU", "geometry_emitter_weights_GPU", "dome_weights_CPU", "dome_weights_GPU",
                 "lpe_denoise", "lightgroups_CPU", "lightgroups_GPU", "bake", "splats", "splats_peel", "splats_light_occlusion", "splats_motion_edges",
                 "splats_dense_CPU", "textures", "gallery_assets")
GALLERY_SAMPLES = dict(zip(("01_forest", "02_hair", "03_fire_smoke", "04_openpbr", "05_glass_caustics", "06_concert_hall", "07_live_cop"),
                           (256, 256, 256, 256, 1024, 512, 256)))
SHADER_FEATURES = {"scene_time", "integer_math", "boolean_math", "get_vector_component", "openpbr",
                   "layered", "glint", "outline", "parallax_occlusion", "dome_texture", "dielectric"}
GPU_SPLAT_GATES = ("splats", "splats_peel", "splats_light_occlusion", "splats_motion_edges", "splats_dense")
HOUDINI_CONTROL_PAIRS = {("hair_base", "hair_" + control, .0001) for control in
                        ("melanin", "tt", "trt", "seed", "identity", "tint", "thickness", "diffuse")} | {
                        ("principled_base", "principled_variant", .001), ("classic_base", "classic_variant", .001)}
HOUDINI_CONTROL_CASES = {case for a, b, _ in HOUDINI_CONTROL_PAIRS for case in (a, b)}
HOUDINI_CONNECTED_PAIRS = {(group + "_0", group + "_1", .001) for group in
                           ("principled_rough", "classic_rough", "principled_color", "principled_normal")}
HOUDINI_CONNECTED_CASES = {case for a, b, _ in HOUDINI_CONNECTED_PAIRS for case in (a, b)}
WEIGHT_GROUPS = {"diffuse_nee", "diffuse_path", "glossy_nee", "glossy_path"}


def weight_contract(dome: bool) -> tuple[set[str], set[str]]:
    cases, checks = set(), {"authoring_survives_reopen", "every_component_finite"}
    for group in WEIGHT_GROUPS:
        cases |= {group + "_" + suffix for suffix in ("base", "quarter", "twice", "zero", "orthogonal")}
        checks.add(group + (":observable_surface_and_world" if dome else ":observable"))
        for suffix in (("quarter", "twice", "orthogonal", "zero") if dome else ("quarter", "twice", "orthogonal")):
            checks.add(group + "_" + suffix + ":energy_ratio")
            if dome:
                checks.add(group + "_" + suffix + ":primary_world_unchanged")
        if not dome:
            checks.add(group + ":zero_blocks_selected_lobe")
        if dome or group.endswith("_nee"):
            cases |= {group + "_bound_base", group + "_bound_quarter"}
            checks |= {group + ":bound_world_observable", group + ":bound_world_scales", group + ":bound_primary_unchanged"} if dome else {
                       group + ":bound_material_observable", group + ":bound_material_scales"}
    return cases, checks
TEXTURE_CASES = {"ptex_seams_hdr_alpha", "ptex_footprint", "ptex_triangle_ids", "ptex_ngon_ids_holes",
                 "rat_disk", "rat_udim", "rat_uvtile", "exr_udim", "exr_uvtile", "ptex_reload", "rat_reload",
                 "missing_texture_control"}
LIGHT_CHECKS = {
    "light_filters": set("baseline_nonblack quarter:scales_energy connected_quarter:scales_energy exposure:scales_energy connected_one:causal gobo_white:causal relationship_removed:causal linked_none:causal barndoor:causal attenuation:causal linked_target:causal black_gobo_blocks_light gel_tints_red finite_images".split()),
    "lighting_semantics": {kind + suffix for kind in ("diffuse", "specular") for suffix in
        (":baseline_nonblack", ":0.25:linear_scale", ":2:linear_scale", ":zero_off")} | set("white_shadows_restore_blocked_energy shadow_enable_false_equals_white tinted_shadow_changes_image zero_shadow_distance_changes_image long_shadow_distance_preserves_image shadow_tint_is_red_only finite_images".split()),
    "instanced_lights": {kind + ":explicit_equivalence" for kind in ("sphere", "rect", "rect_scaled", "cylinder")} |
        set("sphere_single:causal_change sphere_shifted:causal_change zero_instances_emit_nothing cylinder_count_changes_illumination lit_images_finite_nonblack".split()),
    "geometry_lights": set("emitter_lights_scene api_removed_restores_dark_scene no_api_emits_nothing quarter:energy normalized:energy color_tints_emission material_without_api:material_keep material_keep:material_replace on:linked_all on:linked_none finite_images".split()),
    "material_override": set("hda_create_cook_edit_clear hda_save_reopen_cook clay_changes_surface path_replaces_material path_material_edit_changes_output unbound_material_path_supported camera_glass_visible_without_override camera_glass_hidden_under_clay pure_volume_exempt clay_retains_displacement path_replaces_source_displacement all_images_rendered finite_nonblack".split()),
}
LIGHT_CASES = {
    "light_filters": set("none quarter red exposure connected_quarter connected_one gobo_white gobo_black barndoor attenuation linked_target linked_none relationship_removed".split()),
    "lighting_semantics": {kind + "_" + factor for kind in ("diffuse", "specular") for factor in ("0", "0.25", "1", "2")} |
        set("shadow_black shadow_white shadow_red shadow_disabled shadow_distance_zero shadow_distance_long".split()),
    "instanced_lights": set("sphere_explicit sphere_instanced sphere_single sphere_empty sphere_shifted rect_explicit rect_instanced rect_scaled_explicit rect_scaled_instanced cylinder_explicit cylinder_instanced cylinder_single".split()),
    "geometry_lights": set("off on quarter red normalized removed material_without_api material_keep material_replace linked_all linked_none".split()),
    "material_override": set("original clay replacement_blue replacement_red replacement_unbound glass_rain clay_glass_rain volume_original volume_clay clay_displaced replacement_displaced".split()),
}


LEGACY_GATES = {
        "gate_1": (24, {"package_delegate_cache_default", "package_delegate_cache_override", "create_quick_material_node", "create_cycles_vop_quick_material",
            "create_cycles_material_builder", "classic_tiled_concave_reopen", "classic_environment_direction", "quick_material_sop", "create_cycles_material_builder_node",
            "create_object_render_setup", "create_render_output", "create_render_target_graph",
            "create_universal_light", "tx_srgb_pixel", "staged_hda_definitions", "staged_python_modules"}),
        "gate_2": (67, {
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
        }),
        "gate_3": (9, {"live_copernicus_op_texture", "live_aperture_reset", "live_shutter_edit", "live_depth_only_restore",
                      "live_classic_timeline", "viewport_hud_overlay", "windowed_viewport_ipr"}),
}

def required_native_tests(platform: str, backend: str) -> set[str]:
    tests = {"glint_kernel_tests", "openpbr_kernel_tests", "layered_kernel_tests", "dielectric_kernel_tests",
             "dielectric_setting_tests", "shader_expansion_tests", "deep_products_tests", "deep_writer_tests",
             "deep_exr_verify", "houdini_rat_image_tests", "constant_primvar_tests", "ptex_image_loader_tests",
             "openpgl_runtime_tests", "openpgl_checkpoint_tests", "checkpoint_film_layout_tests", "mesh_face_values_tests"}
    tests |= {"cycles_bridge_tests", "common_tx_cache_tests", "osl_cache_tests", "mtlx_translator_tests",
              "device_selection_tests", "scene_sync_errors_tests", "render_checkpoint_tests", "deep_samples_tests",
              "lpe_output_tests", "aov_pass_cache_tests", "aov_denoise_tests", "materialx_network_validation_tests",
              "lpe_engine_contract_tests", "gpu_memory_tests", "viewport_hud_tests", "viewport_resolution_tests",
              "viewport_wireframe_tests", "geometry_light_scene_index_tests", "aov_engine_contract_tests",
              "direct_device_policy_tests"}
    tests |= {"gsplat_peeling_policy_tests", "denoiser_setting_tests", "lightgroup_aov_tests", "principled_transmission_kernel_tests",
              "hair_kernel_tests", "houdini_shader_builder_tests", "houdini_shader_connections_tests", "materialx_colorspace_tests", "subd_face_value_tests", "subd_mesh_domain_tests",
              "houdini_ramp_authoring_fixture", "houdini_ramp_parameter_tests",
              "mx_pattern_kernel_tests", "mx_pattern_shader_compile", "mx_pattern_osl_tests",
              "uint_socket_tests", "uint_socket_native_tests", "materialx_struct_tests", "materialx_translation_evidence_tests"}
    tests |= {"material_array_native_tests", "material_transform_native_tests", "viewport_aov_presentation_tests"}
    if backend in {"CUDA", "OPTIX"}:
        tests |= {"ptex_cuda_filter_tests", "ptex_cuda_ablate_footprint", "ptex_cuda_ablate_topology", "ptex_cuda_ablate_triangle"}
    if normalize_platform(platform) == "windows":
        tests.add("viewport_wireframe_gl_tests")
    return tests


def skipped(value) -> bool:
    if isinstance(value, dict):
        return any((key == "skipped_count" and item != 0) or
                   (key.startswith("skipped_") and bool(item)) or skipped(item)
                   for key, item in value.items())
    return isinstance(value, list) and any(skipped(item) for item in value)


def lightgroup_checks(kinds: set[str]) -> set[str]:
    names = {"empty_group_fails_visibly"}
    for kind in kinds:
        for case in ("base", "retagged"):
            names |= {kind + "_" + case + ":" + suffix for suffix in ("native_backend", "staged_plugin", "actual_samples", "native_group_alias_identity")}
            names |= {kind + ":" + case + ":" + suffix for suffix in ("group_sum_equals_beauty", "alias_reads_exact_group", "alpha_reads_beauty")}
        names |= {kind + ":" + suffix for suffix in ("both_groups_nonempty", "groups_distinct", "front_red_rear_blue", "unused_group_empty",
                  "retagged_old_group_empty", "retag_moves_only_rear", "retag_preserves_front", "retag_preserves_beauty")}
    return names


def junit_results(path: Path, expected: set[str]) -> dict[str, str]:
    results = {}
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise ValueError("native CTest JUnit is malformed: " + str(error)) from error
    for case in root.iter("testcase"):
        name = case.get("name")
        if name in results:
            raise ValueError("duplicate CTest result: " + str(name))
        results[name] = "fail" if any(case.find(tag) is not None for tag in ("failure", "error", "skipped")) else "pass"
    if set(results) != expected or any(value != "pass" for value in results.values()):
        raise ValueError("CTest result is missing, failed or skipped; expected " + str(sorted(expected)))
    return results


def _result_errors(name: str, data: dict, platform: str, plugins: dict[str, str], backend: str) -> list[str]:
    """Validate native gate payloads, including their completeness, not just exits."""
    errors = []
    if not isinstance(data, dict):
        return ["native gate payload is not an object: " + name]
    if skipped(data):
        errors.append("gate reported skipped coverage")
    primary = next((value.lower() for key, value in plugins.items() if key.endswith("/hdCycles.dll") or
                    key.endswith("/hdCycles.so") or key.endswith("/hdCycles.dylib")), "")
    valid = False
    splat_kind = re.sub(r"_(CUDA|OPTIX)$", "", name)
    splat_device = name.rsplit("_", 1)[1] if name.endswith(("_CUDA", "_OPTIX")) else "CPU"
    if name == "native_ctest":
        tests = data.get("tests", {})
        registered = data.get("registered_tests", [])
        valid = (required_native_tests(platform, backend) <= set(tests) and set(tests) == set(registered) and len(registered) == len(set(registered))
                 and all(value == "pass" for value in tests.values()) and bool(data.get("registry_sha256"))
                 and data.get("gpu_tests_enabled") is True and data.get("matching_build_provenance") is True
                 and bool(data.get("executables_sha256")))
        auxiliary = data.get("auxiliary_executables_sha256", {})
        valid = valid and set(auxiliary) == {"graph_error_recovery_runner", "texture_runtime_fixtures", "export_cycles_node_catalog"}
        valid = valid and all(re.fullmatch(r"[0-9a-fA-F]{64}", value) and value in data["executables_sha256"].values() for value in auxiliary.values())
    elif name == "native_catalog":
        valid = catalog_receipt_valid(data)
    elif name == "classic_artist_sockets":
        classic = plugins.get(plugin_paths(platform)["cycles_houdini_rop"], "").lower()
        valid = bool(classic) and not classic_receipt_errors(data, classic)
    elif name == "phase2_artist":
        valid = not phase2_receipt_errors(data, primary, backend)
    elif name == "materialx_literal_colors":
        valid = not literal_receipt_errors(data)
    elif name == "mtlx_adapters":
        valid = not adapter_receipt_errors(data, backend) and primary in {value.lower() for value in data.get("renderer_sha256", {}).values()}
    elif name == "mx_patterns":
        valid = not pattern_receipt_errors(data, primary)
    elif name == "subdivision_hituv":
        valid = not subd_receipt_errors(data, primary)
    elif name == "checkpoint_hybrid":
        valid = not hybrid_receipt_errors(data, backend)
    elif name == "native_material_errors":
        valid = material_errors_valid(data, primary)
    elif name == "graph_error_recovery":
        valid = recovery_valid(data, primary)
    elif name == "checkpoint":
        runs = data.get("runs", [])
        expected = {kind + "_" + operation for kind in ("uniform", "adaptive") for operation in ("partial", "resumed", "reference", "wrong_scene")}
        valid = data.get("status") == "pass" and len(runs) == 8 and {item.get("name") for item in runs} == expected and all(
            0 < data.get(kind, {}).get("partial_samples", 0) < 512 and
            data.get(kind, {}).get("difference", {}).get("rms_reported") and
            data[kind]["difference"].get("rms_error", 1) <= 1e-5 and data[kind].get("raw_film_identical") is True and
            bool(data[kind].get("resumed_film_sha256")) and data[kind].get("resumed_film_sha256") == data[kind].get("reference_film_sha256")
            for kind in ("uniform", "adaptive"))
        for run in runs:
            valid = valid and run.get("timed_out") is False and run.get("cleanup", {}).get("errors") == []
            if run.get("name", "").endswith("_wrong_scene"):
                valid = valid and run.get("expected_success") is False and run.get("failed") is True and type(run.get("returncode")) is int and 1 <= run["returncode"] <= 127 and run.get("rejection_verified") is True and run.get("checkpoint_unchanged") is True and bool(run.get("checkpoint_sha256_before")) and run.get("checkpoint_sha256_before") == run.get("checkpoint_sha256_after")
            else:
                valid = valid and run.get("expected_success") is True and run.get("failed") is False and run.get("returncode") == 0
    elif name == "deep":
        checks = data.get("checks", [])
        names = {"transparent_layers", "volume_intervals", "distinct_front", "distinct_far", "camera_frame_1", "camera_frame_2", "camera_frame_3",
                 "same_session_repeated_execute", "checkpoint_wrong_scene_rejected"}
        images = [item for item in checks if item.get("name") not in {"same_session_repeated_execute", "checkpoint_wrong_scene_rejected"}]
        valid = (data.get("status") == "pass" and len(checks) == 9 and len(data.get("renders", [])) == 6
                 and {item.get("name") for item in checks} == names and len(images) == 7
                 and all(item.get("status") == "pass" for item in checks + data["renders"])
                 and all(item.get("returncode") == 0 and item.get("metrics", {}).get("native_deep") is True and
                         item["metrics"].get("multiple_depth_pixels", 0) > 0 and item["metrics"].get("flatten_max_error", 1) < .005
                         for item in images)
                 and next((item["metrics"].get("volume_samples", 0) for item in checks if item["name"] == "volume_intervals"), 0) > 0)
        by_name = {item.get("name"): item for item in checks}
        reuse = by_name.get("same_session_repeated_execute", {})
        batches = reuse.get("completed_batches", [])
        rejected = by_name.get("checkpoint_wrong_scene_rejected", {})
        valid = valid and (reuse.get("same_session") is True and reuse.get("unchanged_frame_reused") is True
            and len(batches) == 2 and batches[0][0] == batches[1][0] and bool(batches[0][0])
            and [entry[1] for entry in batches] == ["1", "2"] and bool(reuse.get("cached_executes"))
            and bool(reuse.get("unchanged_deep_sha256")) and bool(reuse.get("frame2_file"))
            and reuse.get("frame2_file") == reuse.get("frame3_file")
            and type(rejected.get("returncode")) is int and 1 <= rejected["returncode"] <= 127
            and rejected.get("visible_identity_error") is True and rejected.get("stored_film_unchanged") is True
            and bool(rejected.get("checkpoint_sha256")) and bool(rejected.get("deep_sha256")))
        for frame, expected_z in ((1, 7), (2, 8), (3, 8)):
            valid = valid and by_name.get("camera_frame_" + str(frame), {}).get("expected_camera_z") == expected_z
        renders = {item.get("id"): item for item in data.get("renders", [])}
        valid = valid and set(renders) == {"transparent", "volume", "distinct", "camera_sequence", "checkpoint_save", "checkpoint_rejected"}
        for identifier, render in renders.items():
            if identifier == "checkpoint_rejected":
                valid = valid and render.get("expected_rejection") is True and type(render.get("returncode")) is int and 1 <= render["returncode"] <= 127
            else:
                valid = valid and render.get("returncode") == 0
    elif name == "native_shaders":
        valid = (data.get("status") == "pass" and set(data.get("selected_features", [])) == SHADER_FEATURES
                 and set(data.get("backends", [])) == {"SVM", "OSL"} and data.get("checks") and data.get("renders")
                 and all(item.get("status") == "pass" for item in data["checks"] + data["renders"])
                 and str(data.get("renderer_sha256", "")).lower() == primary)
        for shading in ("SVM", "OSL"):
            valid = valid and SHADER_FEATURES == {item.get("feature") for item in data.get("renders", []) if item.get("backend") == shading}
        manifest = data.get("fixture_manifest", {})
        cases = manifest.get("cases", [])
        specifications = manifest.get("comparisons", []) + manifest.get("conditions", [])
        valid = valid and manifest.get("schema") == "cycles_houdini.native_shader_cases.v1" and bool(specifications) and bool(cases)
        for shading in ("SVM", "OSL"):
            renders = [item for item in data.get("renders", []) if item.get("backend") == shading]
            checks = [item for item in data.get("checks", []) if item.get("backend") == shading]
            valid = valid and len(renders) == len(cases) and {item.get("id") for item in renders} == {item.get("id") for item in cases}
            by_id = {item.get("id"): item for item in renders}
            for case in cases:
                render = by_id.get(case.get("id"), {})
                valid = valid and render.get("feature") == case.get("feature") and bool(render.get("fixture_sha256"))
                if case.get("expected_error"):
                    valid = valid and render.get("expected_rejection") == case["expected_error"] and type(render.get("returncode")) is int and 1 <= render["returncode"] <= 127
                else:
                    valid = valid and render.get("returncode") == 0 and bool(render.get("image_sha256")) and render.get("missing_native_backend_nodes") == []
            valid = valid and len(checks) == len(specifications) and all(
                sum(all(item.get(key) == value for key, value in specification.items()) for item in checks) == 1 for specification in specifications)
    elif name in {"houdini_shader_controls", "houdini_connected_controls"}:
        connected = name == "houdini_connected_controls"
        expected_cases = HOUDINI_CONNECTED_CASES if connected else HOUDINI_CONTROL_CASES
        expected_pairs = HOUDINI_CONNECTED_PAIRS if connected else HOUDINI_CONTROL_PAIRS
        fixture_schema = "cycles_houdini.vex_connected_controls.v1" if connected else "cycles_houdini.houdini_shader_controls.v1"
        manifest = data.get("fixture_manifest", {})
        cases, comparisons = manifest.get("cases", []), manifest.get("comparisons", [])
        pairs = {(item["a"], item["b"], item["minimum_rms"]) for item in comparisons}
        valid = (data.get("status") == "pass" and data.get("gpu_used") is False
                 and data.get("schema") == "cycles_houdini.houdini_shader_controls.v1"
                 and manifest.get("schema") == fixture_schema
                 and (not connected or (data.get("connected_inputs") is True and data.get("fixture_schema") == fixture_schema))
                 and set(data.get("backends", [])) == {"SVM", "OSL"} and data.get("skipped_backends") == []
                 and len(cases) == len(expected_cases) and {item["id"] for item in cases} == expected_cases
                 and len(comparisons) == len(expected_pairs) and pairs == expected_pairs)
        for shading in ("SVM", "OSL"):
            renders = [item for item in data.get("renders", []) if item.get("backend") == shading]
            checks = [item for item in data.get("comparisons", []) if item.get("backend") == shading]
            valid = valid and len(renders) == len(cases) and {item["id"] for item in renders} == expected_cases
            valid = valid and all(item.get("returncode") == 0 and item.get("timed_out") is False
                and item.get("cleanup", {}).get("errors") == [] and bool(item.get("fixture_sha256"))
                and item.get("backend_verified") is True and item.get("translator_verified") is True
                and item.get("finite_components", 0) > 0 and bool(item.get("image_sha256")) for item in renders)
            valid = valid and len(checks) == len(comparisons) and {(item["a"], item["b"], item["minimum_rms"]) for item in checks} == pairs
            valid = valid and all(math.isfinite(item["rms"]) and item["rms"] >= item["minimum_rms"] for item in checks)
        valid = valid and len(data.get("renders", [])) == len(cases) * 2 and len(data.get("comparisons", [])) == len(comparisons) * 2
    elif name == "gallery_assets":
        scenes = data.get("scenes", [])
        valid = len(scenes) == 7 and {item.get("scene") for item in scenes} == GALLERY_SAMPLES.keys() and bool(data.get("verifier_sha256"))
        for item in scenes:
            scene = item.get("scene")
            valid = valid and item.get("verdict") == "native_scene_generation_pass" and item.get("resolution") == [3840, 2160] and item.get("samples") == GALLERY_SAMPLES.get(scene) and bool(item.get("assets")) and bool(item.get("generator_sha256")) and bool(item.get("scene_contract"))
            if scene in {"01_forest", "06_concert_hall", "07_live_cop"}:
                valid = valid and item.get("instances") == {"01_forest": 2_000_000, "06_concert_hall": 240_000, "07_live_cop": 60_000}[scene]
            if scene == "02_hair":
                valid = valid and item.get("hair_strands") == 1_050_000 and item.get("curve_points") == 8_400_000 and "kma_hair" in item.get("shader_models", [])
            if scene == "03_fire_smoke":
                voxels = item.get("vdb_active_voxels", {})
                valid = valid and set(item.get("vdb_fields", [])) == {"density", "temperature", "flame"} and voxels.get("density", 0) > 1_000_000 and voxels.get("flame", 0) > 1_000_000 and voxels.get("temperature", 0) > 500_000
            if scene in {"04_openpbr", "05_glass_caustics"}:
                valid = valid and item.get("sphere_count") == (49 if scene == "04_openpbr" else 144)
            if scene == "06_concert_hall":
                valid = valid and item.get("area_lights") == 48
    elif name == "gpu_osl":
        runs = data.get("runs", [])
        valid = (data.get("status") == "pass" and {item.get("name") for item in runs} == {"cold", "warm", "ablation", "precompiled"}
                 and len(runs) == 4 and all(item.get("actual_optix_osl") is True and item.get("fallback") is False
                     and item.get("returncode") == 0 and item.get("timed_out") is False and
                     item.get("optix_cache_verified") is True and not item.get("cleanup", {}).get("errors") and item.get("image_sha256") for item in runs))
    elif name == "mtlx":
        shaders = data.get("shaders", {})
        valid = (data.get("status") == "pass" and len(shaders) == 4 and data.get("max_rms", 1) <= .15
                 and all(item.get("status") == "pass" for item in shaders.values()))
    elif name == "mtlx_full_graph":
        runs = data.get("runs", [])
        valid = (data.get("status") == "pass" and len(runs) == 3 and {item.get("name") for item in runs} == {"mtlx", "kma", "ablation"}
                 and all(item.get("returncode") == 0 and item.get("image_sha256") for item in runs)
                 and 0 <= data.get("context_rms", 1) <= 1e-6 and data.get("frequency_ablation_rms", 0) >= .005)
    elif name == "mtlx_corpus":
        inventory = data.get("inventory", {})
        documents, renderables = inventory.get("documents", []), inventory.get("renderables", [])
        runs = data.get("runs", [])
        expected_shading = {("CPU", "SVM"), ("CPU", "OSL"), (backend, "SVM")} | ({("OPTIX", "OSL")} if backend == "OPTIX" else set())
        renderable_ids = {item.get("id") for item in renderables}
        document_ids = {item.get("id") for item in documents}
        actual_ids = [item.get("id") for item in runs]
        corpus, sdk = data.get("corpus", {}), data.get("sdk", {})
        valid = (data.get("schema") == 1 and data.get("gate") == "materialx_official_corpus" and data.get("status") == "pass"
                 and corpus.get("repository", "").removesuffix(".git").rstrip("/") == "https://github.com/AcademySoftwareFoundation/MaterialX"
                 and bool(re.fullmatch(r"[0-9a-fA-F]{40}", corpus.get("revision", ""))) and bool(corpus.get("tree_sha256")) and bool(corpus.get("assets"))
                 and bool(sdk.get("node_defs")) and bool(sdk.get("library_sha256")) and bool(sdk.get("materialx_version"))
                 and bool(documents) and bool(renderables) and inventory.get("document_count") == len(documents) == len(document_ids)
                 and inventory.get("renderable_count") == len(renderables) == len(renderable_ids) and bool(inventory.get("inventory_sha256"))
                 and all(item.get("status") == "pass" and not item.get("error") and item.get("sha256") for item in documents)
                 and all(item.get("status") == "pass" and not item.get("error") and item.get("document") in document_ids for item in renderables)
                 and renderable_ids == {identifier for item in documents for identifier in item.get("renderable_ids", [])}
                 and len(actual_ids) == len(set(actual_ids)) and set(actual_ids) == set(data.get("expected_case_ids", [])) == set(data.get("executed_case_ids", []))
                 and len(runs) == len(renderables) * len(expected_shading)
                 and {(item.get("renderable_id"), item.get("backend"), item.get("shading")) for item in runs} == {
                     (identifier, device, shading) for identifier in renderable_ids for device, shading in expected_shading}
                 and data.get("artifact_stable") is True and bool(data.get("kernel_sha256")) and bool(data.get("native_binary_sha256")))
        renderer = data.get("renderer_sha256", {})
        valid = valid and primary in ({value.lower() for value in renderer.values()} if isinstance(renderer, dict) else {str(renderer).lower()})
        for run in runs:
            checks = run.get("checks", [])
            valid = valid and run.get("status") == "pass" and {"native_renderer", "finite_image", "materialx_translation", "node_identity", "karma_comparison"} <= {item.get("name") for item in checks} and all(item.get("status") == "pass" for item in checks)
        controls = data.get("controls", [])
        valid = valid and {"invalid_nodedef_rejected", "parameter_causality"} <= {item.get("name") for item in controls} and all(item.get("status") == "pass" for item in controls)
        by_name = {item.get("name"): item for item in controls}
        rejected = by_name.get("invalid_nodedef_rejected", {})
        invalid = rejected.get("render", {})
        command = invalid.get("command", {})
        valid = valid and rejected.get("rejection_verified") is True and invalid.get("pass") is False
        valid = valid and type(command.get("returncode")) is int and 1 <= command["returncode"] <= 127
        valid = valid and command.get("timed_out") is False and command.get("cleanup", {}).get("errors") == []
        causal = by_name.get("parameter_causality", {})
        for key in ("baseline", "ablation"):
            render = causal.get(key, {})
            command = render.get("command", {})
            valid = valid and render.get("pass") is True and render.get("translated") is True and render.get("attested") is True
            valid = valid and bool(render.get("image_sha256")) and render.get("stats", {}).get("finite") is True
            valid = valid and command.get("returncode") == 0 and command.get("timed_out") is False and command.get("cleanup", {}).get("errors") == []
        difference = causal.get("difference", {})
        valid = valid and difference.get("valid") is True and math.isfinite(difference.get("rms", math.inf)) and difference.get("rms", 0) > .005
    elif name == "lpe_denoise":
        runs, checks = data.get("runs", []), data.get("checks", [])
        expected = {"requested", "off", "reference_a", "reference_b", "holdout_on", "holdout_off",
                    "shadow_black", "shadow_red", "shadow_black_denoised", "shadow_red_denoised"}
        required = {"explicit_false_overrides_both_lists", "noisy_alias_reuses_exact_pass", "karma_list_uses_requested_pass",
                    "cycles_list_uses_requested_pass", "noisy_beauty_preserved", "different_expressions_preserve_distinct_images",
                    "shadow_uses_matching_noisy_sources", "shadow_uses_matching_denoised_sources", "holdout_alpha_not_denoised",
                    "holdout_has_coverage_range", "shadowcolor_preserves_unoccluded", "red_shadowcolor_changes_only_red_direct",
                    "black_shadowcolor_shadow_ratio", "red_shadowcolor_shadow_ratio", "actual_noisy_and_denoised_sources_distinct",
                    "black_shadowcolor_denoised_shadow_ratio", "red_shadowcolor_denoised_shadow_ratio", "shadowcolor_preserves_denoised_unoccluded"}
        required |= {stem + suffix for stem in ("diffuse", "glossy", "direct", "unoccluded", "color")
                     for suffix in ("_reference_nonempty", "_stable_reference", "_denoising_improves_reference_error")}
        valid = (data.get("status") == "pass" and len(runs) == 10 and {item.get("name") for item in runs} == expected
                 and all(item.get("returncode") == 0 and item.get("image_sha256") for item in runs)
                 and required <= {item.get("name") for item in checks} and all(item.get("pass") is True for item in checks))
        for run in expected:
            required_run = {"actual_render_sample_count", "native_backend_active", "active_plugin_resources_from_staged_package"}
            if run in {"requested", "holdout_on", "shadow_black_denoised", "shadow_red_denoised"}:
                required_run |= {"engine_completed_requested_expressions", "requested_native_denoiser_invoked", "engine_noisy_denoised_offsets_are_distinct"}
            else:
                required_run.add("disabled_has_no_engine_denoise_invocations")
            valid = valid and required_run <= {item.get("name") for item in checks if item.get("run") == run}
    elif name in {"lightgroups_CPU", "lightgroups_GPU"}:
        device = "CPU" if name.endswith("CPU") else backend
        kinds = {"lights", "splats"} if device in {"CPU", "CUDA", "OPTIX"} else {"lights"}
        runs, checks = data.get("runs", []), data.get("checks", [])
        expected = {kind + "_" + case for kind in kinds for case in ("base", "retagged")}
        invalid = data.get("invalid_empty_group", {})
        valid = (data.get("schema") == 1 and data.get("gate") == "hydra_lightgroup_aovs" and data.get("status") == "pass"
                 and data.get("device_requested") == device and set(data.get("kinds", [])) == kinds and data.get("unchanged") is True
                 and len(runs) == len(expected) and {item.get("name") for item in runs} == expected
                 and all(item.get("returncode") == 0 and item.get("timed_out") is False and item.get("cleanup", {}).get("errors") == [] and item.get("image_sha256") for item in runs)
                 and lightgroup_checks(kinds) <= {item.get("name") for item in checks} and all(item.get("pass") is True for item in checks)
                 and type(invalid.get("returncode")) is int and 1 <= invalid["returncode"] <= 127 and invalid.get("timed_out") is False
                 and invalid.get("cleanup", {}).get("errors") == [] and type(invalid.get("image_created")) is bool)
    elif name == "temporal_denoise":
        runs = data.get("runs", [])
        flicker = data.get("reference_corrected_flicker_mse", {})
        valid = (data.get("status") == "pass" and len(runs) == 5 and {item.get("name") for item in runs} ==
                 {"temporal", "spatial", "reference", "gap", "cut_independent"}
                 and all(item.get("returncode") == 0 and item.get("image_sha256") for item in runs)
                 and 0 <= data.get("cut_reset_rms", 1) <= 1e-6 and flicker.get("spatial", 0) > 1e-10
                 and 0 <= flicker.get("temporal", 1) < flicker.get("spatial", 0) * .95
                 and data.get("invalid_cpu", {}).get("image_created") is False
                 and type(data.get("invalid_cpu", {}).get("returncode")) is int and 1 <= data["invalid_cpu"]["returncode"] <= 127)
        by_name = {item.get("name"): item for item in runs}
        events = {item.get("frame"): item for item in by_name.get("temporal", {}).get("events", [])}
        valid = valid and set(events) == {1, 2, 3, 4, 5, 6} and all(
            events[frame].get("model") == "SPATIAL" and events[frame].get("previous_layers") == 0 for frame in (1, 4)) and all(
            events[frame].get("model") == "TEMPORAL" and events[frame].get("previous_layers", 0) > 0 for frame in (3, 6))
        gap = by_name.get("gap", {}).get("events", [])
        valid = valid and {item.get("frame") for item in gap} == {1, 3} and all(
            item.get("model") == "SPATIAL" and item.get("previous_layers") == 0 for item in gap)
    elif name.startswith(("geometry_emitter_weights_", "dome_weights_")):
        dome = name.startswith("dome_weights_")
        device = "CPU" if name.endswith("_CPU") else backend
        cases, checks = weight_contract(dome)
        stats, authoring, runs = data.get("stats", {}), data.get("authoring", {}), data.get("runs", {})
        valid = (data.get("passed") is True and data.get("generated_only") is False and not data.get("errors")
                 and data.get("device") == device and set(data.get("groups", [])) == WEIGHT_GROUPS
                 and set(data.get("checks", {})) == checks and all(value is True for value in data["checks"].values())
                 and set(stats) == set(authoring) == set(runs) == cases
                 and primary in {value.lower() for value in data.get("binary_sha256", {}).values()})
        for case in cases:
            image, run = stats.get(case, {}), runs.get(case, {})
            valid = valid and bool(authoring.get(case)) and all(value is True for value in authoring[case].values())
            valid = valid and image.get("raw_rc") == 0 and len(image.get("mean", [])) >= 3 and image.get("finite") == 64 * 48 * len(image.get("mean", []))
            valid = valid and all(len(image.get(channel, [])) >= 3 and all(math.isfinite(value) for value in image[channel]) for channel in ("mean", "max"))
            valid = valid and run.get("returncode") == 0 and run.get("timed_out") is False and run.get("backend_verified") is True
            valid = valid and run.get("cleanup", {}).get("errors") == []
            valid = valid and run.get("active_backend") == device and bool(run.get("image_sha256"))
        if dome:
            valid = valid and set(data.get("surface_stats", {})) == set(data.get("primary_pixels", {})) == cases
    elif name in {"light_filters", "lighting_semantics", "instanced_lights", "geometry_lights", "material_override"}:
        checks = data.get("checks", {})
        valid = (data.get("passed") is True and data.get("generated_only") is False and not data.get("errors")
                 and LIGHT_CHECKS[name] <= checks.keys() and all(value is True for value in checks.values())
                 and ("authoring_passed" not in data or data["authoring_passed"] is True))
        stats = data.get("stats", {})
        valid = valid and LIGHT_CASES[name] <= stats.keys() and primary in {value.lower() for value in data.get("binary_sha256", {}).values()}
        for case in LIGHT_CASES[name]:
            image = stats.get(case, {})
            valid = valid and image.get("raw_rc") == 0 and bool(image.get("finite")) and all(
                len(image.get(channel, [])) >= 3 and all(math.isfinite(value) for value in image[channel]) for channel in ("mean", "max"))
        if name in {"light_filters", "geometry_lights"}:
            authoring = data.get("authoring", {})
            valid = valid and data.get("authoring_passed") is True and LIGHT_CASES[name] <= authoring.keys() and all(
                bool(authoring[case]) and all(value is True for value in authoring[case].values()) for case in LIGHT_CASES[name])
    elif name == "bake":
        valid = (data.get("pass") is True and data.get("self_normal_ok") is True and
                 data.get("projected_normal_ok") is True and data.get("invalid_source_rejected") is True)
    elif splat_kind == "splats":
        checks = data.get("checks", [])
        valid = (len(checks) == 6 and {item.get("channel") for item in checks} ==
                 {"position", "scale", "rotation", "opacity", "radiance", "displayColor"}
                 and data.get("device_requested") == splat_device and primary in {value.lower() for value in data.get("plugin_sha256", {}).values()}
                 and all(item.get("pass") is True and not any(item.get("errors", [])) for item in checks))
        for item in checks:
            commands = item.get("commands", {})
            expected = {"control", "animated"} | ({"motion_disabled"} if item["channel"] != "displayColor" else set())
            valid = valid and set(commands) == expected and all(splat_command_valid(command, splat_device) for command in commands.values())
            difference = item.get("difference", {})
            valid = valid and difference.get("rms_reported") is True and difference.get("rms_error", 0) > .002
            if item["channel"] != "displayColor":
                difference = item.get("motion_disabled_difference", {})
                valid = valid and difference.get("rms_reported") is True and 0 <= difference.get("rms_error", 1) < .002
    elif splat_kind in {"splats_peel", "splats_light_occlusion", "splats_motion_edges", "splats_dense", "splats_dense_CPU"}:
        results = data.get("results", {})
        valid = data.get("pass") is True and primary in {value.lower() for value in data.get("plugin_sha256", {}).values()}
        valid = valid and data.get("device_requested") == splat_device
        if splat_kind == "splats_peel":
            valid = valid and data.get("center_ok") is True
            rendered = {"peel_low", "peel_high", "stochastic"}
            valid = valid and results.get("on_off", {}).get("rms_reported") is True and results["on_off"].get("rms_error", 0) > .002 and results.get("sampling", {}).get("rms_reported") is True and results["sampling"].get("rms_error", 1) < .04
        elif splat_kind == "splats_light_occlusion":
            rendered = {"control", "splats_behind"}
            valid = valid and results.get("difference", {}).get("rms_reported") is True and results["difference"].get("rms_error", 1) < .002
            mean = results.get("center", {}).get("mean", [])
            valid = valid and len(mean) >= 3 and mean[1] > .01
        elif splat_kind == "splats_motion_edges":
            rendered = {"sh_sampled", "sh_midpoint", "sh_frame", "aces_fallback", "aces_reference", "aces_naive"}
            valid = valid and "acescg" in data.get("ocio_roles", {}).get("scene_linear", "").lower().replace(" ", "").replace("-", "") and data.get("ocio_roles", {}).get("aces_interchange") is True and bool(data.get("ocio_sha256"))
            for group in ("sh", "aces"):
                valid = valid and results.get(group + "_match", {}).get("rms_reported") is True and results[group + "_match"].get("rms_error", 1) < .002 and results.get(group + "_control", {}).get("rms_reported") is True and results[group + "_control"].get("rms_error", 0) > .002
        else:
            device = name.removeprefix("splats_dense_")
            rendered = {"control", "rear_bright"}
            valid = valid and data.get("device_requested") == device and data.get("stack_count") == (4200 if device == "CPU" else 1600) and data.get("front_opacity") == .004 and data.get("camera_projection") == "orthographic" and data.get("horizontal_aperture") == 2 and all(results.get(case, {}).get("active_backend_verified") is True for case in rendered)
            valid = valid and results.get("difference", {}).get("rms_reported") is True and results["difference"].get("rms_error", 0) > .00001
        valid = valid and all(results.get(case, {}).get("rendered") is True and not results[case].get("error") and
                              splat_command_valid(results[case].get("command", {}), splat_device) for case in rendered)
    elif name == "textures":
        expected = {("CPU", "SVM"), ("CPU", "OSL"), (backend, "SVM")} | ({("OPTIX", "OSL")} if backend == "OPTIX" else set())
        runs = data.get("runs", [])
        valid = (data.get("schema") == 1 and data.get("status") == "pass" and data.get("device_requested") == backend
                 and len(runs) == len(expected) and {(item.get("backend"), item.get("shading")) for item in runs} == expected
                 and primary in {value.lower() for value in data.get("renderer_sha256", {}).values()}
                 and bool(data.get("kernel_sha256")) and bool(data.get("fixture_generator_sha256"))
                 and data.get("artifact_stable") is True and set(data.get("coverage", [])) == TEXTURE_CASES)
        for run in runs:
            checks = run.get("checks", [])
            valid = valid and run.get("status") == "pass" and bool(run.get("fixture_sha256", {}).get("before")) and bool(run.get("fixture_sha256", {}).get("after")) and run.get("attested") is True and len(checks) == len(TEXTURE_CASES) and {
                item.get("name") for item in checks} == TEXTURE_CASES and all(item.get("status") == "pass" for item in checks)
    elif name.startswith("gallery_"):
        backend = name.removeprefix("gallery_")
        summary, trials = data.get("summary", {}), data.get("trials", [])
        scenes = summary.get("scenes", [])
        valid = (summary.get("resolution") == [3840, 2160] and len(scenes) == 7 and len(trials) == 21
                 and {item.get("scene") for item in scenes} == GALLERY_SAMPLES.keys()
                 and not result_errors("gallery_assets", data.get("verified_assets", {}), platform, plugins, backend)
                 and all(item.get("all_trials_valid") is True and item.get("trials") == 3 for item in scenes))
        assets = {item.get("scene"): item for item in data.get("verified_assets", {}).get("scenes", [])}
        counts = {}
        for trial in trials:
            counts[trial.get("scene")] = counts.get(trial.get("scene"), 0) + 1
            valid = valid and (trial.get("exit_code") == 0 and trial.get("errors") == [] and
                trial.get("scene_contract") == assets.get(trial.get("scene"), {}).get("scene_contract") and
                trial.get("exr_exists") is True and trial.get("image_is_4k") is True and trial.get("nonconstant_rgb") is True
                and trial.get("image_stats", {}).get("all_components_finite") is True
                and trial.get("image_stats", {}).get("returncode") == 0
                and backend in trial.get("active_backends", []) and
                set(trial.get("active_backends", [])) <= {backend, "MULTI"} and
                primary in {value.lower() for value in trial.get("loaded_module_hashes", {}).values()} and
                len([sample for sample in trial.get("vram", []) if sample.get("available") and sample.get("dedicated_mb", 0) > 0]) >= 3
                and {"hero.exr", "hero.png"} <= trial.get("output_hashes", {}).keys())
        valid = valid and len(counts) == 7 and set(counts.values()) == {3}
    if not valid:
        errors.append("native gate payload is failed, partial or incomplete: " + name)
    return errors


def splat_command_valid(command: dict, device: str) -> bool:
    active = command.get("active_render", [])
    return (type(command.get("returncode")) is int and command["returncode"] == 0
            and command.get("timed_out") is False and command.get("cleanup", {}).get("errors") == []
            and command.get("device_requested") == device and command.get("active_backend_verified") is True
            and bool(active) and all(list(pair) == [device, "SVM"] for pair in active) and bool(command.get("log_path")))


def splat_commands(value):
    if isinstance(value, dict):
        if {"returncode", "active_render", "device_requested"} <= value.keys():
            yield value
        else:
            for item in value.values():
                yield from splat_commands(item)
    elif isinstance(value, list):
        for item in value:
            yield from splat_commands(item)


def splat_artifact_errors(data: dict, directory: Path) -> list[str]:
    errors = []
    for command in splat_commands(data):
        filename = command["log_path"].replace("\\", "/").rsplit("/", 1)[-1] + ".command.json"
        matching = [path for path in directory.rglob(filename) if json.loads(path.read_bytes()) == command]
        if len(matching) != 1:
            errors.append("native splat owned command sidecar is missing or ambiguous: " + filename)
            continue
        log = Path(str(matching[0])[:-len(".command.json")])
        actual = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", log.read_text(encoding="utf-8", errors="replace"))
        if not actual or [list(pair) for pair in actual] != [list(pair) for pair in command["active_render"]]:
            errors.append("native splat active backend log differs: " + filename)
    return errors


def result_errors(name: str, data: dict, platform: str, plugins: dict[str, str], backend: str) -> list[str]:
    try:
        return _result_errors(name, data, platform, plugins, backend)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        return ["malformed native gate evidence " + name + ": " + str(error)]


def source_materialx_locks(head: str) -> tuple[dict, dict]:
    locks = []
    for name in ("official_1_39_3_manifest.json", "renderables_1_39_3.json"):
        relative = "tests/fixtures/materialx/" + name
        process = subprocess.run(["git", "-C", str(SOURCE_ROOT), "show", head + ":" + relative],
                                 capture_output=True, check=False)
        if process.returncode:
            raise ValueError("source commit lacks the mandatory official MaterialX lock: " + relative)
        locks.append(json.loads(process.stdout))
    return locks[0], locks[1]


def source_adapter_locks(head: str):
    official, native = source_materialx_locks(head)
    relative = "tests/fixtures/materialx/custom_scopes_1_39_3.json"
    process = subprocess.run(["git", "-C", str(SOURCE_ROOT), "show", head + ":" + relative], capture_output=True, check=False)
    if process.returncode:
        raise ValueError("source commit lacks the independent MaterialX custom scope lock")
    scope = json.loads(process.stdout)
    canonical = json.dumps(scope["documents"], sort_keys=True, separators=(",", ":")).encode()
    if (scope.get("revision") != official["revision"] or scope.get("materialx_version") != native["materialx_version"] or
            scope.get("identity_schema") != "element_v1" or hashlib.sha256(canonical).hexdigest() != scope.get("scopes_sha256") or
            {item["id"] for item in scope["documents"]} != {item["id"] for item in native["documents"]}):
        raise ValueError("independent MaterialX definition scope lock is inconsistent")
    selected = [item for item in native["renderables"] if item["type"] in {"matrix33", "matrix44", "displacementshader"}]
    if len(selected) != 19 or sum(item["type"] == "displacementshader" for item in selected) != 2:
        raise ValueError("source-owned original adapter denominator is not 17 matrices and two displacement cases")
    return official, selected, {item["id"]: item for item in native["documents"]}, {item["id"]: item["declarations"] for item in scope["documents"]}, hashlib.sha256(process.stdout).hexdigest()


def materialx_adapter_lock_errors(data: dict, head: str) -> list[str]:
    official, selected, documents, scopes, scope_sha = source_adapter_locks(head)
    observed = data["corpus"]
    projection = lambda entries: [{key: item[key] for key in ("path", "git_blob_sha1", "bytes")} for item in entries]
    errors = adapter_source_errors(data, selected, documents, scopes, scope_sha)
    errors += adapter_library_errors(data, source_materialx_library_lock(head))
    if (any(observed.get(key) != official.get(key) for key in ("repository", "revision", "materialx_version", "tree_sha256")) or
            projection(observed["assets"]) != projection(official["assets"]) or
            not all(re.fullmatch(r"[0-9a-fA-F]{64}", item["sha256"]) for item in observed["assets"])):
        errors.append("adapter source corpus bytes differ from the complete independent official asset lock")
    return errors


def source_materialx_library_lock(head: str) -> dict:
    relative = "tests/fixtures/materialx/library_declarations_1_39_3.json"
    process = subprocess.run(["git", "-C", str(SOURCE_ROOT), "show", head + ":" + relative], capture_output=True, check=False)
    if process.returncode:
        raise ValueError("source commit lacks the mandatory official standard-library declaration lock")
    return json.loads(process.stdout)


def source_materialx_scope_lock(head: str) -> dict:
    relative = "tests/fixtures/materialx/custom_scopes_1_39_3.json"
    process = subprocess.run(["git", "-C", str(SOURCE_ROOT), "show", head + ":" + relative], capture_output=True, check=False)
    if process.returncode:
        raise ValueError("source commit lacks the complete original MaterialX definition scope lock")
    return json.loads(process.stdout)


def materialx_contract_errors(data: dict, head: str) -> list[str]:
    return corpus_contract_errors(data, source_materialx_scope_lock(head), source_materialx_library_lock(head))


def source_materialx_helper_blobs(head: str) -> dict[str, bytes]:
    result = {}
    for relative in MATERIALX_SOURCE_DEPENDENCIES:
        process = subprocess.run(["git", "-C", str(SOURCE_ROOT), "show", head + ":" + relative], capture_output=True, check=False)
        if process.returncode:
            raise ValueError("source commit lacks a mandatory native MaterialX helper: " + relative)
        result[relative] = process.stdout
    return result


def corpus_delivery_errors(data: dict, directory: Path, head: str) -> list[str]:
    # The source-owned lock supplies the denominator; neither a packet nor its
    # dispatcher can define a smaller accepted source or shard inventory.
    _, native = source_materialx_locks(head)
    return (corpus_source_errors(data, directory, source_materialx_helper_blobs(head)) +
            corpus_shard_errors(data, directory, native, head))


def materialx_adapter_budget(head: str, backend: str) -> int:
    _, selected, _, _, _ = source_adapter_locks(head)
    # Three renders/stats and two image differences for each native delegate and Karma.
    delegate_count = 5 if backend == "OPTIX" else 4
    return (1800 + 10 + len(selected) * delegate_count * (3 * (300 + 60 + 20) + 2 * (60 + 10)) +
            len(selected) * (delegate_count - 1) * 2 * (60 + 10) + 600)


def materialx_execution_budget(head: str, backend: str) -> dict:
    """Bound the complete native corpus, including Karma, image tools and cleanup."""
    official, native = source_materialx_locks(head)
    count = len(native["renderables"])
    if not count or len({item["id"] for item in native["renderables"]}) != count:
        raise ValueError("official MaterialX native denominator is empty or duplicated")
    shading_count = 4 if backend == "OPTIX" else 3
    render_count = count * (shading_count + 1) + 3  # One Karma per identity and three controls.
    difference_count = count * shading_count + 1
    cleanup_seconds, render_seconds, image_tool_seconds = 10, 300, 60
    # Match the bounded source author contract: inventory plus one fresh SDK
    # child per source document, with no shared custom-definition cache.
    document_count = len(native["documents"])
    author_seconds = 300 + document_count * (300 + cleanup_seconds)
    # The real campaign prepares once, then dispatches bounded two-case shards
    # under fresh shared leases. Include every nested supervisor/aggregate bound.
    shard_count = (count + 1) // 2
    child_budget = 600 + 2 * ((shading_count + 1) * (render_seconds + image_tool_seconds + 2 * cleanup_seconds)
                              + shading_count * (image_tool_seconds + cleanup_seconds))
    preparation_seconds = author_seconds + 1800
    resume_seconds = shard_count * (child_budget + 180) + 600
    aggregate_seconds = 3600
    timeout = preparation_seconds + resume_seconds + aggregate_seconds + 3 * cleanup_seconds + 600
    return {"renderables": count, "documents": document_count, "native_shadings": shading_count, "render_invocations": render_count,
            "image_stat_invocations": render_count, "image_diff_invocations": difference_count,
            "per_render_seconds": render_seconds, "per_image_tool_seconds": image_tool_seconds,
            "authoring_seconds": author_seconds, "per_process_cleanup_seconds": cleanup_seconds,
            "bookkeeping_seconds": 600, "shards": shard_count, "cases_per_shard": 2,
            "shard_child_seconds": child_budget, "maximum_shared_lease_seconds": 7000,
            "campaign_preparation_seconds": preparation_seconds, "campaign_resume_seconds": resume_seconds,
            "campaign_aggregate_seconds": aggregate_seconds,
            "timeout_seconds": timeout, "inventory_sha256": native["inventory_sha256"],
            "asset_tree_sha256": official["tree_sha256"]}


def materialx_lock_errors(data: dict, head: str) -> list[str]:
    official, native = source_materialx_locks(head)
    corpus, inventory = data["corpus"], data["inventory"]
    asset_fields = ("path", "git_blob_sha1", "bytes")
    assets = lambda entries: [{key: item[key] for key in asset_fields} for item in entries]
    descriptors = assets(official["assets"])
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    documents = lambda entries: {item["id"]: (item["sha256"].lower(), sorted(item["renderable_ids"])) for item in entries}
    renderable_fields = ("id", "document", "element_path", "category", "type", "node_def")
    renderables = lambda entries: {item["id"]: {key: item[key] for key in renderable_fields} for item in entries}
    if (corpus["revision"] != official["revision"] or corpus["tree_sha256"] != official["tree_sha256"] or
            native["revision"] != official["revision"] or
            corpus["materialx_version"] != official["materialx_version"] or
            data["sdk"]["materialx_version"] != native["materialx_version"] or native["materialx_version"] != official["materialx_version"] or
            descriptors != sorted(descriptors, key=lambda item: item["path"]) or
            len({item["path"] for item in descriptors}) != len(descriptors) or
            hashlib.sha256(canonical(descriptors)).hexdigest() != official["tree_sha256"] or
            assets(corpus["assets"]) != descriptors or not all(
                re.fullmatch(r"[0-9a-fA-F]{64}", item["sha256"]) and re.fullmatch(r"[0-9a-fA-F]{40}", item["git_blob_sha1"])
                and type(item["bytes"]) is int and item["bytes"] >= 0 for item in corpus["assets"]) or
            inventory["inventory_sha256"] != native["inventory_sha256"] or
            documents(inventory["documents"]) != documents(native["documents"]) or
            renderables(inventory["renderables"]) != renderables(native["renderables"])):
        return ["official MaterialX corpus or full native inventory differs from the source-owned locks"]
    return []


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            value.update(block)
    return value.hexdigest()


def zip_digest(archive: zipfile.ZipFile, name: str) -> str:
    value = hashlib.sha256()
    with archive.open(name) as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            value.update(block)
    return value.hexdigest()


def final_package_identity_valid(gate4, build, manifest_sha, plugins):
    return (gate4.get("final_package_identity_error", "missing") is None and
            gate4.get("final_package_identity") == {"build": build,
                "package_manifest_sha256": manifest_sha, "plugins_sha256": plugins})


def required_gates(platform: str, backend: str) -> set[str]:
    if backend not in MATRIX[(normalize_platform(platform), "21.0")]:
        raise ValueError("backend is outside the declared native asset contract")
    return (set(FEATURE_GATES) | {"gallery_" + backend} | ({"gpu_osl", "temporal_denoise"} if backend == "OPTIX" else set())
            | ({"phase2_artist", "classic_artist_sockets"} if normalize_platform(platform) == "windows" else set())
            | ({"checkpoint_hybrid"} if backend in {"CUDA", "OPTIX"} else set())
            | ({name + "_" + backend for name in GPU_SPLAT_GATES} if backend in {"CUDA", "OPTIX"} else set()))


def _parity_errors(data: dict, head: str, manifest_sha: str, plugins: dict[str, str]) -> list[str]:
    errors = []
    if data.get("schema") != SCHEMA or data.get("status") != "pass":
        errors.append("parity qualification did not pass the current schema")
    if data.get("git_head") != head or data.get("git_dirty") is not False:
        errors.append("parity source commit differs or is dirty")
    if str(data.get("package_manifest_sha256", "")).lower() != manifest_sha.lower():
        errors.append("parity package manifest hash differs")
    if (len(plugins) != 4 or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value) for value in plugins.values())
            or {k: v.lower() for k, v in data.get("plugins_sha256", {}).items()} != {k: v.lower() for k, v in plugins.items()}):
        errors.append("parity plugin hashes differ")
    if data.get("skipped_count") != 0 or data.get("unchanged") is not True or data.get("native_build_unchanged") is not True:
        errors.append("parity skipped checks or changed inputs/artifacts")
    try:
        native = data["native_execution"]
        platform = normalize_platform(native["sys_platform"])
        if (platform != normalize_platform(data["build_platform"]) or native["houdini_version"] != data["houdini_version"]
                or not re.fullmatch(r"\d+\.\d+", data["python_version"])
                or native["python_version"] != data["python_version"]):
            errors.append("native runtime OS/SDK differs from built asset")
        required = required_gates(platform, data["backend"])
    except (KeyError, ValueError, TypeError):
        errors.append("missing native runtime OS/SDK observation")
        required = set(FEATURE_GATES)
    checks = data.get("checks", [])
    names = [entry.get("name") for entry in checks]
    if len(names) != len(set(names)) or set(names) != required:
        errors.append("mandatory parity gates are missing, duplicated or unexpected")
    if not checks or any(entry.get("status") != "pass" or entry.get("returncode") != 0 or
                         entry.get("skipped_count") != 0 for entry in checks):
        errors.append("mandatory parity gate failed, skipped or lacks a native exit code")
    if not data.get("evidence_files"):
        errors.append("raw parity evidence manifest is empty")
    return errors


def parity_errors(data: dict, head: str, manifest_sha: str, plugins: dict[str, str]) -> list[str]:
    try:
        return _parity_errors(data, head, manifest_sha, plugins)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        return ["malformed parity qualification: " + str(error)]


def relative_file(root: Path, name: str) -> Path:
    path = root / name
    if not name or Path(name).is_absolute() or not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError("qualification packet path escapes its directory: " + name)
    return path


def export_native_packet(gate4_path: Path, parity_path: Path, output: Path) -> Path:
    """Copy a passed native asset and its raw evidence; never edit gate verdicts."""
    gate4 = json.loads(gate4_path.read_bytes())
    parity = json.loads(parity_path.read_bytes())
    if gate4.get("status") != "pass" or gate4.get("skipped_count") != 0:
        raise ValueError("cannot export a failed/skipped native Gate 4")
    errors = parity_errors(parity, gate4["git_head"], gate4["package_manifest_sha256"], parity.get("plugins_sha256", {}))
    if errors:
        raise ValueError("; ".join(errors))
    output.mkdir(parents=True, exist_ok=False)
    files = {}

    def copy(source: Path, name: str, expected: str | None = None) -> None:
        destination = relative_file(output, name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        before = digest(source)
        if expected is not None and before.lower() != expected.lower():
            raise ValueError("native evidence changed before export: " + str(source))
        shutil.copyfile(source, destination)
        if digest(destination) != before or digest(source) != before:
            raise ValueError("native evidence changed while exporting: " + str(source))
        files[name] = before

    copy(gate4_path, "gate_4.json")
    copy(parity_path, "gate_parity.json")
    copy(Path(gate4["release_zip_path"]), "release.zip", gate4["release_zip_sha256"])
    root = Path(parity["evidence_root"])
    for name, identity in parity["evidence_files"].items():
        copy(relative_file(root, name), "evidence/" + name, identity["sha256"])
    packet = {"schema": "cycles_houdini.native_packet.v1", "files": files}
    path = output / "native_packet.json"
    path.write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")
    validate_native_packet(path, gate4["git_head"])
    return path


def validate_native_packet(path: Path, head: str) -> tuple[str, str, str, str]:
    packet = json.loads(path.read_bytes())
    if packet.get("schema") != "cycles_houdini.native_packet.v1":
        raise ValueError("unrecognized native qualification packet")
    root = path.parent
    files = packet.get("files", {})
    if not {"gate_4.json", "gate_parity.json", "release.zip"} <= files.keys():
        raise ValueError("native packet lacks asset, Gate 4 or parity evidence")
    for name, expected in files.items():
        if digest(relative_file(root, name)) != expected:
            raise ValueError("native packet file changed: " + name)
    gate4 = json.loads((root / "gate_4.json").read_bytes())
    parity = json.loads((root / "gate_parity.json").read_bytes())
    if (gate4.get("git_head") != head or gate4.get("git_dirty") is not False or gate4.get("status") != "pass"
            or gate4.get("skipped_count") != 0 or gate4.get("source_and_artifacts_unchanged") is not True
            or gate4.get("clean_install_verified") is not True or gate4.get("zip_receipts_verified") is not True
            or gate4.get("abi_audit_passed") is not True or
            str(gate4.get("release_zip_sha256", "")).lower() != files["release.zip"]):
        raise ValueError("native Gate 4 is incomplete, stale, skipped or failed")
    legacy = {entry.get("gate"): entry for entry in gate4.get("gates", [])}
    if not {"gate_abi_audit", "gate_1", "gate_2", "gate_3", "gate_parity", "gate_clean_install_zip"} <= legacy.keys() or any(
            item.get("status") != "pass" or item.get("returncode") != 0 or item.get("skipped_count") != 0
            for item in legacy.values()):
        raise ValueError("original gates or mandatory parity gate did not pass")
    with zipfile.ZipFile(root / "release.zip") as archive:
        manifest = json.loads(archive.read("release_manifest.json"))
        package_bytes = archive.read("cycles/package_manifest.json")
        package = json.loads(package_bytes)
        package_sha = hashlib.sha256(package_bytes).hexdigest()
        if (manifest["git_head"] != head or manifest.get("git_dirty") is not False or
                package["build"]["source"]["git_head"] != head or package["build"]["source"]["git_dirty"] is not False or
                str(gate4.get("package_manifest_sha256", "")).lower() != package_sha):
            raise ValueError("release ZIP source or package identity differs")
        for entry in manifest["files"]:
            if zip_digest(archive, entry["path"]) != entry["sha256"].lower():
                raise ValueError("release ZIP payload changed: " + entry["path"])
        declared = [entry["path"] for entry in manifest["files"]]
        if len(declared) != len(set(declared)) or len(archive.namelist()) != len(set(archive.namelist())) or set(declared) != set(archive.namelist()) - {"SHA256SUMS.txt", "release_manifest.json"}:
            raise ValueError("release ZIP has duplicate, omitted or unmanifested payloads")
        if archive.read("receipts/gate_parity.json") != (root / "gate_parity.json").read_bytes():
            raise ValueError("release ZIP does not include this exact parity qualification")
        native_platform = normalize_platform(package["build"]["platform"])
        for name, identity in package["files"].items():
            if zip_digest(archive, name) != identity["sha256"].lower():
                raise ValueError("package manifest payload differs: " + name)
        plugins = {relative: zip_digest(archive, relative)
                   for relative in plugin_paths(native_platform).values()}
        if not set(plugins) <= package["files"].keys():
            raise ValueError("package manifest omits native renderer plugins")
        if {key: value.lower() for key, value in gate4.get("plugins_sha256", {}).items()} != plugins:
            raise ValueError("Gate 4 plugin hashes differ from native release")
        for name in ("gate_abi_audit", "gate_1", "gate_2", "gate_3"):
            receipt = json.loads(archive.read("receipts/" + name + ".json"))
            if (receipt.get("status") != "pass" or receipt.get("git_head") != head or
                    str(receipt.get("package_manifest_sha256", "")).lower() != package_sha or receipt.get("skipped_count", 0) != 0 or
                    receipt.get("git_dirty") is not False or receipt.get("source_and_artifacts_unchanged") is not True or
                    receipt.get("build", {}).get("source", {}).get("git_head") != head or
                    {key: value.lower() for key, value in receipt.get("plugins_sha256", {}).items()} != plugins):
                raise ValueError("native legacy receipt is failed, stale or skipped: " + name)
            if name == "gate_abi_audit":
                valid = (receipt.get("scanned_binary_count", 0) > 0 and receipt.get("forbidden_collisions") == []
                         and receipt.get("forbidden_imports", []) == [] and receipt.get("leaked_exports", []) == [])
            else:
                minimum, required = LEGACY_GATES[name]
                checks = receipt.get("checks", [])
                names = {item.get("name") for item in checks}
                valid = (len(checks) >= minimum and required <= names and len(names) == len(checks) and all(names)
                         and all(item.get("status") == "pass" for item in checks))
            if not valid:
                raise ValueError("native legacy gate coverage is incomplete: " + name)
        if not final_package_identity_valid(gate4, package["build"], package_sha, plugins):
            raise ValueError("Gate 4 final staged payload/build identity differs from the release ZIP")
        if (normalize_platform(gate4["platform"]) != native_platform or
                gate4["houdini_version"] != package["build"]["houdini_version"]):
            raise ValueError("Gate 4 native runtime OS/SDK differs from release asset")
        if (normalize_platform(parity["build_platform"]) != native_platform or
                parity["houdini_version"] != package["build"]["houdini_version"] or
                parity["python_version"] != package["build"]["python_version"]):
            raise ValueError("Parity native runtime OS/SDK/Python ABI differs from release asset")
        errors = parity_errors(parity, head, package_sha, plugins)
        if errors:
            raise ValueError("; ".join(errors))
    probe = relative_file(root, "evidence/native_version.log").read_text(encoding="utf-8", errors="replace")
    if (re.findall(r"HDCYCLES_NATIVE_HOUDINI=(\d+\.\d+\.\d+)", probe) != [parity["houdini_version"]] or
            re.findall(r"HDCYCLES_NATIVE_PYTHON=(\d+\.\d+)", probe) != [parity["python_version"]]):
        raise ValueError("retained native runtime probe differs from release SDK/Python ABI")
    for name, identity in parity["evidence_files"].items():
        if files.get("evidence/" + name, "").lower() != identity["sha256"].lower():
            raise ValueError("raw evidence is missing from native packet: " + name)
    native_check = next(check for check in parity["checks"] if check["name"] == "native_ctest")
    native_helpers = json.loads(relative_file(root, "evidence/" + native_check["receipt"]).read_bytes())["auxiliary_executables_sha256"]
    for check in parity["checks"]:
        payload = relative_file(root, "evidence/" + check["receipt"])
        if digest(payload) != check["receipt_sha256"]:
            raise ValueError("native gate receipt hash differs")
        raw_payload = json.loads(payload.read_bytes())
        helper = {"graph_error_recovery": ("runner_sha256", "graph_error_recovery_runner"),
                  "textures": ("fixture_generator_sha256", "texture_runtime_fixtures"),
                  "native_catalog": ("final_exporter_sha256", "export_cycles_node_catalog")}.get(check["name"])
        if helper and raw_payload.get(helper[0]) != native_helpers[helper[1]]:
            raise ValueError("native gate helper differs from the candidate build executable registry")
        if (("build" in raw_payload and raw_payload["build"] != package["build"]) or
                ("package_manifest_sha256" in raw_payload and raw_payload["package_manifest_sha256"] != package_sha) or
                any(key in raw_payload and raw_payload[key] != head for key in ("git_head", "source_sha"))):
            raise ValueError("raw native gate source/build/package identity differs: " + check["name"])
        if check["name"] == "native_ctest":
            registry = relative_file(root, "evidence/native_ctest_registry.json")
            if digest(registry) != raw_payload.get("registry_sha256") or sorted(json.loads(registry.read_bytes())["tests"]) != sorted(raw_payload["registered_tests"]):
                raise ValueError("native CTest registry differs from executed denominator")
            if junit_results(relative_file(root, "evidence/native_ctest.xml"), set(raw_payload["registered_tests"])) != raw_payload["tests"]:
                raise ValueError("raw native CTest JUnit results differ from qualification")
        if check["name"] in {"native_shaders", "houdini_shader_controls", "houdini_connected_controls", "materialx_literal_colors"}:
            directory = check["name"]
            filename = ("native_shader_parity.json" if directory == "native_shaders" else
                        "gate_materialx_literal_colors.json" if directory == "materialx_literal_colors" else "gate_houdini_shader_controls.json")
            raw_receipt = relative_file(root, "evidence/" + directory + "/" + filename)
            fixture_manifest = relative_file(root, "evidence/" + directory + "/fixtures/manifest.json")
            original = {key: value for key, value in raw_payload.items() if key not in {"fixture_manifest", "raw_receipt_sha256"}}
            if (digest(raw_receipt) != raw_payload.get("raw_receipt_sha256") or json.loads(raw_receipt.read_bytes()) != original or
                    json.loads(fixture_manifest.read_bytes()) != raw_payload.get("fixture_manifest")):
                raise ValueError("native shader manifest or raw receipt differs from verified comparisons")
        errors = result_errors(check["name"], raw_payload, native_platform,
                               plugins, parity["backend"])
        if check["name"] == "mtlx_corpus":
            errors += materialx_lock_errors(raw_payload, head)
            errors += materialx_contract_errors(raw_payload, head)
            errors += corpus_artifact_errors(raw_payload, root / "evidence/mtlx_corpus", source_materialx_library_lock(head))
            errors += corpus_delivery_errors(raw_payload, root / "evidence/mtlx_corpus", head)
            if raw_payload.get("package_build") != package["build"]:
                errors.append("corpus frozen package build differs from the release ZIP")
        if check["name"] == "classic_artist_sockets":
            errors += classic_artifact_errors(raw_payload, root / "evidence/classic_artist_sockets")
            errors += classic_package_errors(raw_payload, root / "evidence/classic_artist_sockets", package["files"])
        if check["name"] == "phase2_artist":
            if raw_payload.get("source_version") != head:
                errors.append("Phase2 GUI producer source differs from candidate")
            errors += phase2_zip_errors(raw_payload, root / "evidence/phase2_artist", root / "release.zip", package["files"])
        if check["name"] == "materialx_literal_colors":
            errors += literal_artifact_errors(raw_payload, root / "evidence/materialx_literal_colors")
        if check["name"] == "mtlx_adapters":
            errors += materialx_adapter_lock_errors(raw_payload, head)
            errors += adapter_artifact_errors(raw_payload, root / "evidence/mtlx_adapters", source_materialx_library_lock(head))
        if check["name"] == "checkpoint":
            errors += checkpoint_artifact_errors(raw_payload, root / "evidence/checkpoint")
        if check["name"] == "checkpoint_hybrid":
            errors += hybrid_artifact_errors(raw_payload, root / "evidence/checkpoint_hybrid")
        if check["name"] == "mx_patterns":
            errors += pattern_artifact_errors(raw_payload, root / "evidence/mx_patterns")
            with zipfile.ZipFile(root / "release.zip") as archive:
                if digest(root / "evidence/mx_patterns/catalog.json") != zip_digest(archive, HOUDINI_CONFIG + "/cycles_node_catalog.json"):
                    errors.append("pattern gate native catalog differs from release ZIP")
        if check["name"] == "subdivision_hituv":
            errors += subd_artifact_errors(raw_payload, root / "evidence/subdivision_hituv")
        if check["name"] in {"native_material_errors", "graph_error_recovery"}:
            errors += graph_artifact_errors(check["name"], raw_payload, root / "evidence" / check["name"])
        if check["name"].startswith("splats"):
            errors += splat_artifact_errors(raw_payload, root / "evidence" / check["name"])
        if check["name"] == "native_catalog":
            errors += catalog_artifact_errors(raw_payload, root / "evidence/native_catalog", root / "release.zip")
        if errors:
            raise ValueError("; ".join(errors))
    if gate4.get("active_backend") != parity["backend"]:
        raise ValueError("clean-install native backend differs from qualification backend")
    asset_identity = hashlib.sha256(json.dumps({"package_manifest_sha256": package_sha, "plugins_sha256": plugins}, sort_keys=True).encode()).hexdigest()
    return native_platform, ".".join(parity["houdini_version"].split(".")[:2]), parity["backend"], asset_identity


def aggregate_native_packets(paths: list[Path], head: str, release_profile: str = "full") -> dict:
    observed, errors, assets = {}, [], {}
    for path in paths:
        try:
            platform, version, backend, artifact = validate_native_packet(path, head)
            if (platform, version) not in MATRIX or backend not in MATRIX[(platform, version)]:
                raise ValueError("native packet is outside the promised platform/SDK/backend matrix")
            key, asset = (platform, version, backend), (platform, version)
            if key in observed:
                raise ValueError("duplicate native OS/SDK/backend packet: " + str(key))
            if asset in assets and assets[asset] != artifact:
                raise ValueError("backend packets belong to different native asset manifests")
            assets[asset] = artifact
            observed[key] = {"platform": platform, "houdini": version, "backend": backend,
                             "packet": str(path.resolve()), "sha256": digest(path)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, zipfile.BadZipFile) as error:
            errors.append({"packet": str(path), "error": str(error)})
    required = {(platform, version, backend) for (platform, version), backends in MATRIX.items() for backend in backends}
    missing = sorted(required - observed.keys())
    result = {"schema": "cycles_houdini.full_roadmap_qualification.v1", "git_head": head,
            "status": "pass" if not errors and not missing else "blocked", "skipped_count": 0,
            "scope": "all promised native OS/Houdini assets and backend galleries; owner visual approval remains separate",
            "required_matrix": [{"platform": key[0], "houdini": key[1], "backends": list(value)} for key, value in MATRIX.items()],
            "native_packets": list(observed.values()),
            "missing_native_qualifications": [{"platform": key[0], "houdini": key[1], "backend": key[2]} for key in missing],
            "invalid_packets": errors}
    if release_profile == "full":
        return result
    if release_profile != "windows-h21":
        raise ValueError("unknown release qualification profile: " + release_profile)
    current = {("windows", "21.0", backend) for backend in ("CUDA", "OPTIX")}
    current_missing = sorted(current - observed.keys())
    return {**result, "schema": "cycles_houdini.release_qualification.v1", "release_profile": release_profile,
            "scope": "Windows Houdini 21.0 asset, CUDA and OptiX native packets; all mandatory CPU checks inside both packets; owner visual approval remains separate",
            "status": "pass" if not errors and not current_missing else "blocked",
            "required_matrix": [{"platform": "windows", "houdini": "21.0", "backends": ["CUDA", "OPTIX"]}],
            "missing_native_qualifications": [{"platform": key[0], "houdini": key[1], "backend": key[2]} for key in current_missing],
            "user_deferral": {"quote": "pass for now", "source": "current chat: user response about unavailable H22 and non-Windows native workers",
                "meaning": "Exclude these native assets from the current release; they remain unqualified in the global matrix",
                "excluded_assets": [{"platform": key[0], "houdini": key[1], "backends": list(backends)}
                                    for key, backends in MATRIX.items() if key != ("windows", "21.0")]},
            "global_matrix": result}
