# SPDX-License-Identifier: Apache-2.0
"""Synthetic host controls for the qualification verifier; no native claims/runs."""
from __future__ import annotations
from copy import deepcopy
import hashlib
import importlib.util
from functools import lru_cache
import json
from pathlib import Path
import sys
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import zipfile
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import qualification as q
import graph_error_qualification as graph_q
import native_catalog_qualification as catalog_q
import hda_provenance as hda_q
from test_hda_provenance import fixture as hda_fixture
import test_materialx_adapter_qualification as adapter_fixtures
import test_checkpoint_qualification as checkpoint_fixtures
import test_native_pattern_evidence as native_pattern_fixtures
import test_checkpoint_hybrid_qualification as hybrid_fixtures
import test_materialx_corpus_qualification as corpus_fixtures
import test_phase2_artist_qualification as artist_fixtures
import test_classic_artist_socket_qualification as classic_fixtures
import test_materialx_literal_qualification as literal_fixtures
from platform_layout import plugin_paths
from package_provenance import HOUDINI_CONFIG
spec = importlib.util.spec_from_file_location("parity_runner", ROOT / "tests/harness/run_parity_gates.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
HEAD = "1" * 40


def catalog_fixture():
    raw = {"schema": "cycles_houdini.native_node_reflection.v1", "nodes": [{"runtime_type": "surface", "inputs": [], "outputs": []}]}
    for kind in ("mx_noise", "mx_flake", "mx_hextile"):
        socket = lambda name, direction: {"name": name, "direction": direction, "type": "float", "label": name,
            "default": 0, "enum_values": [], "flags": [], "linkable": True}
        raw["nodes"].append({"runtime_type": kind, "inputs": [socket("position", "input")], "outputs": [socket("value", "output")]})
    identity = {"cycles_commit": "a" * 40, "source_tree_sha256": "b" * 64, "renderer_extensions_sha256": "c" * 64}
    features = ["WITH_CYCLES_OSL=ON"]
    tool = catalog_q.generator()
    catalog = tool.make_catalog(raw, identity, features, {"exporter_sha256": "d" * 64})
    annotations = {"sockets": {}}
    report = {"schema": 1, "gate": "native_node_catalog", "status": "pass", "identity_schema": "cycles_houdini.node_catalog_identity.v2",
        "checks": {name: True for name in catalog_q.CHECKS}, "catalog_sha256": catalog["catalog_sha256"],
        "raw_reflection_sha256": catalog["provenance"]["raw_catalog_sha256"], "stored_raw_reflection_sha256": catalog["provenance"]["raw_catalog_sha256"],
        "generation_exporter_sha256": "d" * 64, "final_exporter_sha256": "e" * 64,
        "generation_exporter_role": "generation_executable_not_final_binary", "build_identity": identity, "build_features": features,
        "registered_nodes": 4, "exposed_nodes": 4, "runtime_search_paths": ["/synthetic/sdk"],
        "build": {"synthetic": True, "houdini_version": "21.0.440", "python_version": "3.11"},
        "hda_generation_lock_sha256": "f" * 64, "package_manifest_sha256": "f" * 64,
        "exporter_process": {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}}}
    return raw, catalog, annotations, tool.header(catalog, annotations), report


@pytest.fixture(autouse=True)
def synthetic_hda_generation_source(tmp_path, monkeypatch):
    """Retained packet controls use an explicit fake source, never native assets."""
    source = tmp_path / "synthetic-hda-source"
    catalog = catalog_fixture()[1]
    hda_fixture(source, catalog)
    path = source / "tools/generate_hdcycles_node_catalog.py"
    path.write_bytes((ROOT / "tools/generate_hdcycles_node_catalog.py").read_bytes())
    monkeypatch.setattr(catalog_q, "ROOT", source)
    # Matrix-identity controls model independent originating SDK sources. These
    # synthetic directories are not a claim that H21 HDAs qualify for H22.
    source22 = tmp_path / "synthetic-hda-source-h22"
    lock22 = hda_fixture(source22, catalog)
    lock22["houdini_version"] = "22.0.440"
    (source22 / "houdini" / hda_q.LOCK).write_text(json.dumps(lock22))
    verify = catalog_q.verify_catalog_hdas

    def originating_source(root, hpath, version):
        if version == "22.0.440":
            return verify(source22, source22 / "houdini", version)
        return verify(root, hpath, version)

    monkeypatch.setattr(catalog_q, "verify_catalog_hdas", originating_source)


@lru_cache(maxsize=1)
def native_image_gate_payloads():
    # Reuse the producer owners' explicit valid EXR unit packets; no rendering.
    with tempfile.TemporaryDirectory(prefix="platform-native-image-controls-") as temporary:
        base = Path(temporary)
        return {"mx_patterns": native_pattern_fixtures.pattern_packet(base / "patterns"),
                "subdivision_hituv": native_pattern_fixtures.subd_packet(base / "subd")}


@lru_cache(maxsize=2)
def native_hybrid_payload(backend):
    with tempfile.TemporaryDirectory(prefix="platform-hybrid-controls-") as temporary:
        return hybrid_fixtures.packet(Path(temporary), backend)


@lru_cache(maxsize=1)
def classic_artist_payload():
    with tempfile.TemporaryDirectory(prefix="classic-json-plumbing-controls-") as temporary:
        return classic_fixtures.packet(Path(temporary))


@pytest.mark.parametrize("platform,backend", [("windows", "CUDA"), ("windows", "OPTIX"), ("linux", "HIP"), ("macos", "METAL")])
def test_command_plan_covers_every_applicable_gate_and_real_device_argument(tmp_path, monkeypatch, platform, backend):
    monkeypatch.setattr(runner, "houdini_executable", lambda name: "/native/hfs/bin/" + name)
    args = SimpleNamespace(package_dir=tmp_path / "package", native_build_dir=tmp_path / "build", out_dir=tmp_path / "out", gallery_assets=tmp_path / "assets",
        catalog=tmp_path / "catalog.json", materialx_corpus_dir=tmp_path / "materialx", aces_config=tmp_path / "aces.ocio",
        subdivision_reference=tmp_path / "native_reference.json",
        artist_mcp_config=tmp_path / "mcp.json", artist_session_id="leased-session", artist_agent_id="lease-owner", artist_run_token="unique-token",
        artist_preference_root=tmp_path / "prefs", artist_display_trace=tmp_path / "display.log", artist_native_log=tmp_path / "native.log",
        hfs=tmp_path / "hfs", backend=backend)
    entries = runner.command_plan(args, platform, tmp_path / "renderer", tmp_path / "verifier", tmp_path / "generator", HEAD)
    assert {entry["name"] for entry in entries} == q.required_gates(platform, backend) - {"native_ctest"}
    assert len(entries) == len({entry["name"] for entry in entries})
    for entry in entries:
        if entry["name"].startswith(("geometry_emitter_weights_", "dome_weights_")):
            index = entry["command"].index("--device")
            assert entry["command"][index + 1] == ("CPU" if entry["name"].endswith("_CPU") else backend)
    controls = next(entry for entry in entries if entry["name"] == "houdini_shader_controls")["command"]
    assert controls[-4:] == ["--backend", "SVM", "--backend", "OSL"]
    connected = next(entry for entry in entries if entry["name"] == "houdini_connected_controls")["command"]
    assert connected[-5:] == ["--backend", "SVM", "--backend", "OSL", "--connected-inputs"]
    campaign = next(entry for entry in entries if entry["name"] == "mtlx_corpus")
    assert campaign["command"][1].endswith("materialx_shard_campaign.py")
    assert "--timeout-seconds" not in campaign["command"]
    assert campaign["command"][campaign["command"].index("--session") + 1] == "hc-materialx-" + HEAD[:12] + "-" + backend
    assert campaign["timeout"] == campaign["execution_budget"]["timeout_seconds"]
    if platform == "windows":
        assert entries[-1]["name"] == "phase2_artist"
        classic = next(entry for entry in entries if entry["name"] == "classic_artist_sockets")["command"]
        assert classic[classic.index("--renderer-library") + 1] == str(args.package_dir / plugin_paths(platform)["cycles_houdini_rop"])


def test_real_parity_cli_declares_required_subdivision_and_owned_artist_inputs():
    result = subprocess.run([sys.executable, str(ROOT / "tests/harness/run_parity_gates.py"), "--help"],
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    for flag in ("--subdivision-reference", "--artist-mcp-config", "--artist-session-id", "--artist-agent-id",
                 "--artist-run-token", "--artist-preference-root", "--artist-display-trace", "--artist-native-log"):
        assert flag in result.stdout


def payloads(platform, backend, plugins):
    primary = next(value for key, value in plugins.items() if "/hdCycles/hdCycles." in key)
    shader_rows = [{"id": feature, "feature": feature, "backend": shading, "status": "pass", "returncode": 0,
                    "fixture_sha256": "b" * 64, "image_sha256": "c" * 64, "missing_native_backend_nodes": []}
                   for feature in q.SHADER_FEATURES for shading in ("SVM", "OSL")]
    shader_specifications = [{"feature": feature, "case": feature, "minimum_mean": 0} for feature in q.SHADER_FEATURES]
    values = {
        "native_ctest": {"tests": {name: "pass" for name in q.required_native_tests(platform, backend)},
                          "registered_tests": sorted(q.required_native_tests(platform, backend)), "registry_sha256": "a" * 64,
                          "gpu_tests_enabled": True, "matching_build_provenance": True, "executables_sha256": {"test": "2" * 64}},
        "checkpoint": {"status": "pass", "runs": [{"name": kind + "_" + operation, "timed_out": False, "cleanup": {"errors": []},
                           "returncode": 1 if operation == "wrong_scene" else 0, "expected_success": operation != "wrong_scene",
                           "failed": operation == "wrong_scene", "rejection_verified": True, "checkpoint_unchanged": True,
                           "checkpoint_sha256_before": "b" * 64, "checkpoint_sha256_after": "b" * 64}
                           for kind in ("uniform", "adaptive") for operation in ("partial", "resumed", "reference", "wrong_scene")],
                       **{kind: {"partial_samples": 32, "difference": {"rms_reported": True, "rms_error": 0},
                                 "raw_film_identical": True, "resumed_film_sha256": "b" * 64, "reference_film_sha256": "b" * 64}
                          for kind in ("uniform", "adaptive")}},
        "deep": {"status": "pass", "renders": [{"id": name, "status": "pass", "returncode": 0}
                 for name in ("transparent", "volume", "distinct", "camera_sequence", "checkpoint_save")] +
                 [{"id": "checkpoint_rejected", "status": "pass", "returncode": 1, "expected_rejection": True}],
                 "checks": [{"name": name, "status": "pass", "returncode": 0,
                             "metrics": {"native_deep": True, "multiple_depth_pixels": 4,
                                         "flatten_max_error": .001, "volume_samples": 3}}
                            for name in ("transparent_layers", "volume_intervals", "distinct_front", "distinct_far", "camera_frame_1", "camera_frame_2", "camera_frame_3")]},
        "native_shaders": {"status": "pass", "selected_features": sorted(q.SHADER_FEATURES),
                           "backends": ["SVM", "OSL"], "checks": [{**item, "backend": shading, "status": "pass"}
                               for item in shader_specifications for shading in ("SVM", "OSL")], "renders": shader_rows,
                           "fixture_manifest": {"schema": "cycles_houdini.native_shader_cases.v1",
                               "cases": [{"id": feature, "feature": feature} for feature in q.SHADER_FEATURES],
                               "comparisons": [], "conditions": shader_specifications}, "renderer_sha256": primary},
        "mtlx": {"status": "pass", "max_rms": .15, "shaders": {str(i): {"status": "pass"} for i in range(4)}},
        "mtlx_full_graph": {"status": "pass", "context_rms": 0, "frequency_ablation_rms": .01,
            "runs": [{"name": name, "returncode": 0, "image_sha256": "b" * 64} for name in ("mtlx", "kma", "ablation")]},
        "bake": {"pass": True, "self_normal_ok": True, "projected_normal_ok": True, "invalid_source_rejected": True},
        "splats": {"checks": [{"channel": name, "pass": True, "errors": []}
                              for name in ("position", "scale", "rotation", "opacity", "radiance", "displayColor")]},
    }
    values["native_catalog"] = catalog_fixture()[-1]
    for name, payload in native_image_gate_payloads().items():
        values[name] = deepcopy(payload)
        values[name]["renderer_sha256"] = primary
    if backend in {"CUDA", "OPTIX"}:
        values["checkpoint_hybrid"] = deepcopy(native_hybrid_payload(backend))
    helpers = {"graph_error_recovery_runner": "a" * 64, "texture_runtime_fixtures": "5" * 64, "export_cycles_node_catalog": "e" * 64}
    values["native_ctest"].update(auxiliary_executables_sha256=helpers)
    values["native_ctest"]["executables_sha256"].update(helpers)
    values["native_material_errors"] = {"passed": True, "generated_only": False, "device": "CPU", "binary_sha256": plugins,
        "checks": {name: True for name in graph_q.MATERIAL_CASES}, "results": {name: {
            "returncode": 0 if name == "valid" else 1, "process": {"returncode": 0 if name == "valid" else 1,
                "timed_out": False, "cleanup": {"errors": []}}, "rejection_visible": name != "valid",
            "backend_verified": True, "actual_device_types": ["CPU"], "log_sha256": "a" * 64,
            "image_exists": name == "valid", "image_sha256": "b" * 64,
            "stats": {"raw_rc": 0, "mean": [.125] * 4, "finite": 64 * 48 * 4}}
            for name in graph_q.MATERIAL_CASES}}
    values["graph_error_recovery"] = {"schema_version": 1, "gate": "graph_error_recovery", "passed": True, "device": "CPU",
        "binary_sha256": plugins, "runner_sha256": "a" * 64, "scene_sha256": "b" * 64, "log_sha256": "c" * 64,
        "author_process": {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}},
        "process": {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}},
        "checks": {key: True for key in graph_q.required_recovery_checks()},
        "trace": {"passed": True, "delegate_creations": 1, "plugin_path": "/synthetic/hdCycles.dll", "phases": [
            {"name": name, "device": "CPU", "session_generation": 1, "blocked": name in graph_q.BLOCKED,
             "husk_error_status": 1 if name in graph_q.BLOCKED else 0,
             **({"blocked_observations": 5, "annotation": graph_q.BLOCKED[name]} if name in graph_q.BLOCKED else {"image": name + ".pfm"})}
            for name in graph_q.PHASES]},
        "images": {name: {"sha256": "d" * 64, "width": 96, "height": 72, "channels": 3,
            "all_components_finite": True, "mean": .25 if name == "color_edit_causal" else .125,
            **({"baseline_rms": .125 if name == "color_edit_causal" else 0} if name != "valid_initial" else {})}
            for name in graph_q.PHASES if name not in graph_q.BLOCKED}}
    control_pairs = [{"a": a, "b": b, "minimum_rms": minimum} for a, b, minimum in sorted(q.HOUDINI_CONTROL_PAIRS)]
    values["houdini_shader_controls"] = {"schema": "cycles_houdini.houdini_shader_controls.v1", "status": "pass",
        "gpu_used": False, "backends": ["SVM", "OSL"], "skipped_backends": [],
        "fixture_manifest": {"schema": "cycles_houdini.houdini_shader_controls.v1",
            "cases": [{"id": case} for case in sorted(q.HOUDINI_CONTROL_CASES)], "comparisons": control_pairs},
        "renders": [{"id": case, "backend": shading, "returncode": 0, "timed_out": False,
                     "backend_verified": True, "translator_verified": True, "finite_components": 160 * 120 * 3,
                     "cleanup": {"errors": []}, "image_sha256": "b" * 64, "fixture_sha256": "c" * 64}
                    for shading in ("SVM", "OSL") for case in sorted(q.HOUDINI_CONTROL_CASES)],
        "comparisons": [{**item, "backend": shading, "rms": .01} for shading in ("SVM", "OSL") for item in control_pairs]}
    connected = deepcopy(values["houdini_shader_controls"])
    connected.update(connected_inputs=True, fixture_schema="cycles_houdini.vex_connected_controls.v1")
    connected["fixture_manifest"] = {"schema": connected["fixture_schema"],
        "cases": [{"id": case} for case in sorted(q.HOUDINI_CONNECTED_CASES)],
        "comparisons": [{"a": a, "b": b, "minimum_rms": minimum} for a, b, minimum in sorted(q.HOUDINI_CONNECTED_PAIRS)]}
    template = deepcopy(connected["renders"][0])
    connected["renders"] = [{**template, "id": case, "backend": shading}
        for shading in ("SVM", "OSL") for case in sorted(q.HOUDINI_CONNECTED_CASES)]
    connected["comparisons"] = [{**item, "backend": shading, "rms": .01}
        for shading in ("SVM", "OSL") for item in connected["fixture_manifest"]["comparisons"]]
    values["houdini_connected_controls"] = connected
    values["materialx_literal_colors"] = literal_fixtures.metadata()[0]
    for check in values["deep"]["checks"]:
        if check["name"].startswith("camera_frame_"):
            check["expected_camera_z"] = 7 if check["name"].endswith("1") else 8
    values["deep"]["checks"].extend([
        {"name": "same_session_repeated_execute", "status": "pass", "same_session": True,
         "unchanged_frame_reused": True, "completed_batches": [["pointer", "1"], ["pointer", "2"]],
         "cached_executes": ["pointer"], "unchanged_deep_sha256": "1" * 64,
         "frame2_file": {"mtime_ns": 1, "bytes": 5}, "frame3_file": {"mtime_ns": 1, "bytes": 5}},
        {"name": "checkpoint_wrong_scene_rejected", "status": "pass", "returncode": 1,
         "visible_identity_error": True, "stored_film_unchanged": True,
         "checkpoint_sha256": {"film": "2" * 64}, "deep_sha256": "3" * 64}])
    for name in q.LIGHT_CHECKS:
        values[name] = {"passed": True, "generated_only": False, "checks": {key: True for key in q.LIGHT_CHECKS[name]},
            "errors": {}, "binary_sha256": plugins,
            "stats": {case: {"raw_rc": 0, "finite": 123, "mean": [.1, .1, .1], "max": [1, 1, 1]} for case in q.LIGHT_CASES[name]}}
        if name in {"light_filters", "geometry_lights"}:
            values[name].update(authoring_passed=True, authoring={case: {"cooked": True} for case in q.LIGHT_CASES[name]})
    for producer in ("geometry_emitter_weights", "dome_weights"):
        dome = producer == "dome_weights"
        cases, checks = q.weight_contract(dome)
        for suffix, device in (("CPU", "CPU"), ("GPU", backend)):
            data = {"passed": True, "generated_only": False, "device": device, "groups": sorted(q.WEIGHT_GROUPS),
                "checks": {key: True for key in checks}, "errors": {}, "binary_sha256": plugins,
                "authoring": {case: {"reopened": True} for case in cases},
                "stats": {case: {"raw_rc": 0, "finite": 64 * 48 * 4, "mean": [.1] * 4, "max": [1] * 4} for case in cases},
                "runs": {case: {"returncode": 0, "timed_out": False, "backend_verified": True,
                                "cleanup": {"errors": []},
                                "active_backend": device, "image_sha256": "b" * 64} for case in cases}}
            if dome:
                data.update(surface_stats={case: {} for case in cases}, primary_pixels={case: [1, 1, 1] for case in cases})
            values[producer + "_" + suffix] = data
    lpe_runs = ("requested", "off", "reference_a", "reference_b", "holdout_on", "holdout_off",
                "shadow_black", "shadow_red", "shadow_black_denoised", "shadow_red_denoised")
    image_checks = {"explicit_false_overrides_both_lists", "noisy_alias_reuses_exact_pass", "karma_list_uses_requested_pass",
        "cycles_list_uses_requested_pass", "noisy_beauty_preserved", "different_expressions_preserve_distinct_images",
        "shadow_uses_matching_noisy_sources", "shadow_uses_matching_denoised_sources", "holdout_alpha_not_denoised",
        "holdout_has_coverage_range", "shadowcolor_preserves_unoccluded", "red_shadowcolor_changes_only_red_direct",
        "black_shadowcolor_shadow_ratio", "red_shadowcolor_shadow_ratio", "actual_noisy_and_denoised_sources_distinct",
        "black_shadowcolor_denoised_shadow_ratio", "red_shadowcolor_denoised_shadow_ratio", "shadowcolor_preserves_denoised_unoccluded"}
    image_checks |= {stem + suffix for stem in ("diffuse", "glossy", "direct", "unoccluded", "color")
                     for suffix in ("_reference_nonempty", "_stable_reference", "_denoising_improves_reference_error")}
    values["lpe_denoise"] = {"status": "pass", "runs": [{"name": name, "returncode": 0, "image_sha256": "b" * 64} for name in lpe_runs],
                             "checks": [{"name": name, "pass": True} for name in image_checks]}
    for name in lpe_runs:
        invocation = {"engine_completed_requested_expressions", "requested_native_denoiser_invoked", "engine_noisy_denoised_offsets_are_distinct"} if name in {
            "requested", "holdout_on", "shadow_black_denoised", "shadow_red_denoised"} else {"disabled_has_no_engine_denoise_invocations"}
        values["lpe_denoise"]["checks"].extend({"run": name, "name": check, "pass": True} for check in invocation |
            {"actual_render_sample_count", "native_backend_active", "active_plugin_resources_from_staged_package"})
    for name, device in (("lightgroups_CPU", "CPU"), ("lightgroups_GPU", backend)):
        kinds = {"lights", "splats"} if device in {"CPU", "CUDA", "OPTIX"} else {"lights"}
        values[name] = {"schema": 1, "gate": "hydra_lightgroup_aovs", "status": "pass", "device_requested": device,
            "kinds": sorted(kinds), "unchanged": True, "runs": [{"name": kind + "_" + case, "returncode": 0,
                "timed_out": False, "cleanup": {"errors": []}, "image_sha256": "b" * 64} for kind in kinds for case in ("base", "retagged")],
            "checks": [{"name": check, "pass": True} for check in q.lightgroup_checks(kinds)],
            "invalid_empty_group": {"returncode": 1, "timed_out": False, "cleanup": {"errors": []}, "image_created": False}}
    runs = [("CPU", "SVM"), ("CPU", "OSL"), (backend, "SVM")] + ([("OPTIX", "OSL")] if backend == "OPTIX" else [])
    corpus_runs = [{"id": "surface.mtlx#material@" + device + "/" + shading, "renderable_id": "surface.mtlx#material",
                   "backend": device, "shading": shading, "status": "pass", "checks": [{"name": name, "status": "pass"}
                   for name in ("native_renderer", "finite_image", "materialx_translation", "node_identity", "karma_comparison")]}
                  for device, shading in runs]
    values["mtlx_corpus"] = {"schema": 1, "gate": "materialx_official_corpus", "status": "pass", "artifact_stable": True,
        "corpus": {"repository": "https://github.com/AcademySoftwareFoundation/MaterialX", "revision": "c" * 40, "tree_sha256": "d" * 64,
                   "materialx_version": "1.39.3", "assets": [
                       {"path": "surface.mtlx", "git_blob_sha1": "a" * 40, "bytes": 17, "sha256": "a" * 64},
                       {"path": "utility.mtlx", "git_blob_sha1": "b" * 40, "bytes": 19, "sha256": "b" * 64}]},
        "sdk": {"node_defs": [{"name": "synthetic"}], "library_sha256": "e" * 64, "materialx_version": "1.39.3"},
        "inventory": {"document_count": 2, "renderable_count": 1, "inventory_sha256": "f" * 64,
            "documents": [{"id": "surface.mtlx", "status": "pass", "sha256": "a" * 64, "renderable_ids": ["surface.mtlx#material"]},
                          {"id": "utility.mtlx", "status": "pass", "sha256": "b" * 64, "renderable_ids": []}],
            "renderables": [{"id": "surface.mtlx#material", "document": "surface.mtlx", "status": "pass",
                             "element_path": "material", "category": "surfacematerial", "type": "material", "node_def": "ND_surfacematerial"}]},
        "runs": corpus_runs, "expected_case_ids": [run["id"] for run in corpus_runs], "executed_case_ids": [run["id"] for run in corpus_runs],
        "controls": [{"name": "invalid_nodedef_rejected", "status": "pass", "rejection_verified": True,
            "render": {"pass": False, "command": {"returncode": 1, "timed_out": False, "cleanup": {"errors": []}}}},
            {"name": "parameter_causality", "status": "pass", "difference": {"valid": True, "rms": .01},
             **{key: {"pass": True, "translated": True, "attested": True, "image_sha256": "b" * 64,
                 "stats": {"finite": True}, "command": {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}}}
                for key in ("baseline", "ablation")}}],
        "renderer_sha256": plugins, "kernel_sha256": {"kernel": "b" * 64}, "native_binary_sha256": {"husk": "c" * 64}}
    descriptors = [{key: item[key] for key in ("path", "git_blob_sha1", "bytes")} for item in values["mtlx_corpus"]["corpus"]["assets"]]
    values["mtlx_corpus"]["corpus"]["tree_sha256"] = hashlib.sha256(json.dumps(descriptors, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    values["textures"] = {"schema": 1, "status": "pass", "device_requested": backend,
        "renderer_sha256": plugins, "kernel_sha256": {"kernel": "3" * 64}, "coverage": sorted(q.TEXTURE_CASES), "artifact_stable": True,
        "fixture_generator_sha256": "5" * 64, "runs": [{"backend": device, "shading": shading, "attested": True, "status": "pass",
            "fixture_sha256": {"before": {"fixture": "4" * 64}, "after": {"fixture": "5" * 64}},
            "checks": [{"name": name, "status": "pass"} for name in sorted(q.TEXTURE_CASES)]} for device, shading in runs]}
    values["splats_peel"] = {"pass": True, "plugin_sha256": plugins, "device_requested": "CPU", "center_ok": True,
        "results": {**{name: {"rendered": True, "error": ""} for name in ("peel_low", "peel_high", "stochastic")},
                    "on_off": {"rms_reported": True, "rms_error": .01}, "sampling": {"rms_reported": True, "rms_error": .01}}}
    values["splats_light_occlusion"] = {"pass": True, "plugin_sha256": plugins,
        "results": {**{name: {"rendered": True, "error": ""} for name in ("control", "splats_behind")},
                    "difference": {"rms_reported": True, "rms_error": .001}, "center": {"mean": [0, .1, 0]}}}
    values["splats_motion_edges"] = {"pass": True, "plugin_sha256": plugins, "ocio_sha256": "b" * 64,
        "ocio_roles": {"scene_linear": "ACEScg", "aces_interchange": True}, "results": {
            **{name: {"rendered": True, "error": ""} for name in ("sh_sampled", "sh_midpoint", "sh_frame", "aces_fallback", "aces_reference", "aces_naive")},
            **{name: {"rms_reported": True, "rms_error": .001 if name.endswith("match") else .01}
               for name in ("sh_match", "sh_control", "aces_match", "aces_control")}}}
    for device in (["CPU", backend] if backend in {"CUDA", "OPTIX"} else ["CPU"]):
        values["splats_dense_" + device] = {"pass": True, "plugin_sha256": plugins, "device_requested": device,
            "stack_count": 4200 if device == "CPU" else 1600, "front_opacity": .004, "camera_projection": "orthographic", "horizontal_aperture": 2,
            "results": {**{name: {"rendered": True, "active_backend_verified": True, "error": ""} for name in ("control", "rear_bright")},
                        "difference": {"rms_reported": True, "rms_error": .001}}}
    values["gallery_assets"] = {"verifier_sha256": "a" * 64, "scenes": [{"scene": name, "samples": samples,
        "resolution": [3840, 2160], "verdict": "native_scene_generation_pass", "assets": [{"path": "scene.usdc", "sha256": "b" * 64}],
        "generator_sha256": "c" * 64, "scene_contract": {"scene": name, "contract": {"samples": samples}},
        "instances": {"01_forest": 2_000_000, "06_concert_hall": 240_000, "07_live_cop": 60_000}.get(name, 0),
        "hair_strands": 1_050_000, "curve_points": 8_400_000, "shader_models": ["kma_hair"],
        "vdb_fields": ["density", "temperature", "flame"], "vdb_active_voxels": {"density": 1_000_001, "temperature": 500_001, "flame": 1_000_001},
        "sphere_count": 49 if name == "04_openpbr" else 144, "area_lights": 48}
        for name, samples in q.GALLERY_SAMPLES.items()]}
    gallery = {"summary": {"resolution": [3840, 2160], "scenes": [
        {"scene": name, "all_trials_valid": True, "trials": 3} for name in q.GALLERY_SAMPLES]},
        "verified_assets": values["gallery_assets"], "trials": [
        {"scene": name, "scene_contract": {"scene": name, "contract": {"samples": samples}}, "exit_code": 0, "errors": [], "exr_exists": True, "image_is_4k": True,
         "nonconstant_rgb": True, "active_backends": [backend], "loaded_module_hashes": {"module": primary},
         "image_stats": {"all_components_finite": True, "returncode": 0},
         "vram": [{"available": True, "dedicated_mb": 1000}] * 3,
         "output_hashes": {"hero.exr": "6" * 64, "hero.png": "7" * 64}} for name, samples in q.GALLERY_SAMPLES.items() for trial in range(3)]}
    values["gallery_" + backend] = gallery
    if backend == "OPTIX":
        values["temporal_denoise"] = {"status": "pass", "cut_reset_rms": 0,
            "reference_corrected_flicker_mse": {"spatial": .1, "temporal": .08}, "invalid_cpu": {"image_created": False, "returncode": 1},
            "runs": [{"name": name, "returncode": 0, "image_sha256": ["9" * 64], "events": [
                {"frame": frame, "model": "SPATIAL" if frame in (1, 4) or name == "gap" else "TEMPORAL",
                 "previous_layers": 0 if frame in (1, 4) or name == "gap" else 1}
                for frame in ([1, 3] if name == "gap" else range(1, 7))]}
                for name in ("temporal", "spatial", "reference", "gap", "cut_independent")]}
        values["gpu_osl"] = {"status": "pass", "runs": [{"name": name, "actual_optix_osl": True, "fallback": False,
            "returncode": 0, "timed_out": False, "cleanup": {"errors": []}, "image_sha256": "8" * 64, "optix_cache_verified": True}
            for name in ("cold", "warm", "ablation", "precompiled")]}
    def splat_command(name, label, device):
        return {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}, "device_requested": device,
                "active_render": [[device, "SVM"]], "active_backend_verified": True,
                "log_path": "/native/" + name + "/" + label + ".log"}
    for name, data in list(values.items()):
        if not name.startswith("splats"):
            continue
        device = name.rsplit("_", 1)[-1] if name.startswith("splats_dense_") else "CPU"
        data.update(device_requested=device, plugin_sha256=plugins)
        if name == "splats":
            for item in data["checks"]:
                labels = {"control", "animated"} | ({"motion_disabled"} if item["channel"] != "displayColor" else set())
                item["commands"] = {label: splat_command(name, item["channel"] + "_" + label, device) for label in labels}
                item.update(difference={"rms_reported": True, "rms_error": .01}, motion_disabled_difference={"rms_reported": True, "rms_error": 0})
        else:
            for label, result in data["results"].items():
                if result.get("rendered"):
                    result["command"] = splat_command(name, label, device)
    if backend in {"CUDA", "OPTIX"}:
        for base in ("splats", "splats_peel", "splats_light_occlusion", "splats_motion_edges"):
            name = base + "_" + backend
            data = deepcopy(values[base])
            data["device_requested"] = backend
            for command in q.splat_commands(data):
                command.update(device_requested=backend, active_render=[[backend, "SVM"]])
                command["log_path"] = command["log_path"].replace("/" + base + "/", "/" + name + "/")
            values[name] = data
    corpus = values["mtlx_corpus"]["corpus"]
    corpus["assets"].append(adapter_fixtures.library_asset_fixture()[1])
    corpus["assets"].sort(key=lambda item: item["path"])
    descriptors = [{key: item[key] for key in ("path", "git_blob_sha1", "bytes")} for item in corpus["assets"]]
    corpus["tree_sha256"] = hashlib.sha256(json.dumps(descriptors, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    values["mtlx_adapters"] = adapter_fixtures.example(backend)[0]
    values["mtlx_adapters"].update(renderer_sha256=plugins, corpus=deepcopy(values["mtlx_corpus"]["corpus"]))
    if platform == "windows":
        artist = artist_fixtures.valid_metadata()
        artist.update(device=backend, source_version=HEAD, renderer_binaries={plugin_paths(platform)["hdCycles"]: primary})
        for capture in artist["runs"].values():
            capture["active_backend"] = backend
        values["phase2_artist"] = artist
        classic = deepcopy(classic_artist_payload())
        classic["renderer_sha256"] = plugins[plugin_paths(platform)["cycles_houdini_rop"]]
        values["classic_artist_sockets"] = classic
    return values


@pytest.fixture(autouse=True)
def synthetic_source_corpus_locks(monkeypatch):
    # Packet unit fixtures use tiny explicit data, never a native qualification.
    # The production loader reads the complete source-owned locks from Git HEAD.
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    data = payloads("windows", "OPTIX", plugins)["mtlx_corpus"]
    data["inventory"].update(revision=data["corpus"]["revision"], materialx_version="1.39.3")
    # Synthetic packet plumbing does not claim real shard/source-byte proof;
    # dedicated source/shard adversarial suites exercise those actual readers.
    monkeypatch.setattr(q, "corpus_delivery_errors", lambda *arguments: [])
    monkeypatch.setattr(q, "source_materialx_locks", lambda head: (deepcopy(data["corpus"]), deepcopy(data["inventory"])))
    _, selected, documents, scopes = adapter_fixtures.example()
    monkeypatch.setattr(q, "source_adapter_locks", lambda head: (deepcopy(data["corpus"]), deepcopy(selected), deepcopy(documents), deepcopy(scopes), "f" * 64))
    monkeypatch.setattr(q, "source_materialx_library_lock", lambda head: adapter_fixtures.library_lock_fixture(data["corpus"]))
    monkeypatch.setattr(q, "source_materialx_scope_lock", lambda head: {"documents": [
        {"id": "surface.mtlx", "declarations": []}, {"id": "utility.mtlx", "declarations": []}]})
    # These packet tests isolate commit/ZIP/SDK plumbing. Real artist pixel,
    # transcript and package bindings have separate adversarial owner suites.
    # No synthetic packet produced here is a native qualification artifact.
    monkeypatch.setattr(q, "phase2_zip_errors", lambda *args: [])
    monkeypatch.setattr(q, "classic_artifact_errors", lambda *args: [])
    monkeypatch.setattr(q, "classic_package_errors", lambda *args: [])


@pytest.mark.parametrize("platform,backend", [("windows", "OPTIX"), ("linux", "HIP"), ("macos", "METAL")])
def test_backend_contract_positive_and_negative_controls(platform, backend):
    plugins = {key: "a" * 64 for key in plugin_paths(platform).values()}
    values = payloads(platform, backend, plugins)
    assert set(values) == q.required_gates(platform, backend)
    for name, data in values.items():
        assert not q.result_errors(name, data, platform, plugins, backend), name
        bad = deepcopy(data)
        bad["skipped_count"] = 1
        assert q.result_errors(name, bad, platform, plugins, backend), name
    assert ("gpu_osl" in values) == (backend == "OPTIX")
    assert ("ptex_cuda_filter_tests" in q.required_native_tests(platform, backend)) == (backend in {"CUDA", "OPTIX"})
    assert ("viewport_wireframe_gl_tests" in q.required_native_tests(platform, backend)) == (platform == "windows")


def test_rejects_native_shader_partial_and_texture_backend_omissions():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    values = payloads("windows", "OPTIX", plugins)
    for key in ("selected_features", "renders", "checks"):
        data = deepcopy(values["native_shaders"])
        data[key] = data[key][:-1] if key != "checks" else []
        assert q.result_errors("native_shaders", data, "windows", plugins, "OPTIX")
    data = deepcopy(values["textures"])
    data["runs"].pop()
    assert q.result_errors("textures", data, "windows", plugins, "OPTIX")
    data = deepcopy(values["textures"])
    data["runs"][0]["checks"].pop()
    assert q.result_errors("textures", data, "windows", plugins, "OPTIX")


def test_houdini_controls_require_every_native_case_and_causal_pair():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    original = payloads("windows", "OPTIX", plugins)["houdini_shader_controls"]
    for field in ("renders", "comparisons"):
        data = deepcopy(original)
        data[field].pop()
        assert q.result_errors("houdini_shader_controls", data, "windows", plugins, "OPTIX")
    data = deepcopy(original)
    data["comparisons"][0]["rms"] = 0
    assert q.result_errors("houdini_shader_controls", data, "windows", plugins, "OPTIX")
    data = deepcopy(original)
    data["renders"][0]["timed_out"] = True
    assert q.result_errors("houdini_shader_controls", data, "windows", plugins, "OPTIX")
    for field, value in (("backend_verified", False), ("translator_verified", False), ("finite_components", 0), ("cleanup", {})):
        data = deepcopy(original)
        data["renders"][0][field] = value
        assert q.result_errors("houdini_shader_controls", data, "windows", plugins, "OPTIX")


def test_connected_vex_requires_all_original_operands_in_both_shading_systems():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    original = payloads("windows", "OPTIX", plugins)["houdini_connected_controls"]
    assert not q.result_errors("houdini_connected_controls", original, "windows", plugins, "OPTIX")
    for mutate in (lambda data: data.update(connected_inputs=False),
                   lambda data: data.update(fixture_schema="cycles_houdini.houdini_shader_controls.v1"),
                   lambda data: data["renders"].pop(), lambda data: data["comparisons"].pop(),
                   lambda data: data["comparisons"][0].update(rms=0),
                   lambda data: data["renders"][0].update(backend_verified=False)):
        data = deepcopy(original)
        mutate(data)
        assert q.result_errors("houdini_connected_controls", data, "windows", plugins, "OPTIX")


def test_lpe_and_temporal_require_native_invocation_and_causal_checks():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    values = payloads("windows", "OPTIX", plugins)
    for mutate in (lambda data: data.update(status="prepared_not_run"), lambda data: data["runs"].pop(),
                   lambda data: data.update(checks=[item for item in data["checks"] if item["name"] != "requested_native_denoiser_invoked"])):
        data = deepcopy(values["lpe_denoise"])
        mutate(data)
        assert q.result_errors("lpe_denoise", data, "windows", plugins, "OPTIX")
    data = deepcopy(values["temporal_denoise"])
    data["runs"][0]["events"][2]["model"] = "SPATIAL"
    assert q.result_errors("temporal_denoise", data, "windows", plugins, "OPTIX")


def test_lighting_requires_complete_named_checks_and_native_image_cases():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    values = payloads("windows", "OPTIX", plugins)
    for name in q.LIGHT_CHECKS:
        for mutate in (lambda data: data.update(checks={"unrelated": True}), lambda data: data["stats"].pop(next(iter(data["stats"]))),
                       lambda data: data.update(binary_sha256={})):
            data = deepcopy(values[name])
            mutate(data)
            assert q.result_errors(name, data, "windows", plugins, "OPTIX"), name


def test_public_graph_errors_require_same_session_owner_blocking_and_real_images():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    values = payloads("windows", "OPTIX", plugins)
    for mutation in (lambda data: data["trace"]["phases"].pop(),
                     lambda data: data["trace"]["phases"][1].update(session_generation=2),
                     lambda data: data["trace"]["phases"][4].update(annotation="fixed wrong owner"),
                     lambda data: data["trace"]["phases"][7].update(husk_error_status=0),
                     lambda data: data["images"]["color_edit_causal"].update(baseline_rms=0),
                     lambda data: data["images"]["color_restored"].update(baseline_rms=.1),
                     lambda data: data["process"].update(timed_out=True)):
        data = deepcopy(values["graph_error_recovery"])
        mutation(data)
        assert q.result_errors("graph_error_recovery", data, "windows", plugins, "OPTIX")
    for mutation in (lambda data: data["results"]["filter_cycle"]["process"].update(timed_out=True),
                     lambda data: data["results"]["wrong_type"]["process"].update(returncode=139),
                     lambda data: data["results"]["valid"].update(actual_device_types=["OPTIX"]),
                     lambda data: data["results"].pop("unknown_node")):
        data = deepcopy(values["native_material_errors"])
        mutation(data)
        assert q.result_errors("native_material_errors", data, "windows", plugins, "OPTIX")


def test_native_catalog_requires_final_reflection_and_all_identity_checks():
    data = catalog_fixture()[-1]
    assert data["generation_exporter_sha256"] != data["final_exporter_sha256"]
    assert catalog_q.receipt_valid(data)
    for change in (lambda value: value["checks"].pop("native_reflection"),
                   lambda value: value.update(identity_schema="legacy"),
                   lambda value: value["exporter_process"].update(timed_out=True),
                   lambda value: value.update(stored_raw_reflection_sha256="0" * 64)):
        modified = deepcopy(data)
        change(modified)
        assert not catalog_q.receipt_valid(modified)


def test_emitter_and_dome_weights_require_complete_native_cpu_and_gpu_runs():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    values = payloads("windows", "OPTIX", plugins)
    assert len(q.weight_contract(False)[0]) == 24
    assert len(q.weight_contract(True)[0]) == 28
    for producer in ("geometry_emitter_weights", "dome_weights"):
        for suffix in ("CPU", "GPU"):
            name = producer + "_" + suffix
            for mutate in (lambda data: data["runs"].pop(next(iter(data["runs"]))),
                           lambda data: data["checks"].pop(next(iter(data["checks"]))),
                           lambda data: data.update(device="HIP"),
                           lambda data: next(iter(data["runs"].values())).update(backend_verified=False),
                           lambda data: next(iter(data["runs"].values())).update(cleanup={"errors": ["orphan"]}),
                           lambda data: next(iter(data["stats"].values())).update(finite=1)):
                data = deepcopy(values[name])
                mutate(data)
                assert q.result_errors(name, data, "windows", plugins, "OPTIX"), name


def test_splats_reject_truncated_dense_stack_and_unobserved_backend():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    values = payloads("windows", "OPTIX", plugins)
    for name in ("splats_dense_CPU", "splats_dense_OPTIX"):
        for change in (lambda data: data.update(stack_count=3), lambda data: data["results"]["rear_bright"].update(active_backend_verified=False)):
            data = deepcopy(values[name])
            change(data)
            assert q.result_errors(name, data, "windows", plugins, "OPTIX")


@pytest.mark.parametrize("backend", ["CUDA", "OPTIX"])
def test_all_gpu_splat_witnesses_require_actual_selected_svm_and_clean_processes(backend):
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    values = payloads("windows", backend, plugins)
    for base in q.GPU_SPLAT_GATES:
        name = base + "_" + backend
        assert name in q.required_gates("windows", backend)
        for mutation in (lambda command: command.update(active_render=[["CPU", "SVM"]]),
                         lambda command: command.update(active_render=[[backend, "SVM"], [backend, "OSL"]]),
                         lambda command: command.update(cleanup={"errors": ["orphan"]}),
                         lambda command: command.update(timed_out=True)):
            data = deepcopy(values[name])
            mutation(next(q.splat_commands(data)))
            assert q.result_errors(name, data, "windows", plugins, backend), name
    assert values["lightgroups_GPU"]["kinds"] == ["lights", "splats"]


def test_transferred_splat_witness_rechecks_owned_sidecar_and_actual_backend_log(tmp_path):
    packet = synthetic_packet(tmp_path / "packet", backend="CUDA")
    data = json.loads((packet.parent / "evidence/splats_peel_CUDA.json").read_bytes())
    directory = packet.parent / "evidence/splats_peel_CUDA"
    assert not q.splat_artifact_errors(data, directory)
    log = directory / "peel_low.log"
    log.write_text("HDCYCLES_ACTIVE_RENDER backend=CPU shading=SVM\n")
    assert q.splat_artifact_errors(data, directory)


def test_corpus_accounts_for_utility_documents_and_all_native_runs():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    source = payloads("windows", "OPTIX", plugins)["mtlx_corpus"]
    for change in (lambda data: data["inventory"]["documents"].pop(), lambda data: data["runs"].pop(),
                   lambda data: data["controls"].pop(), lambda data: data["runs"][0]["checks"].pop()):
        data = deepcopy(source)
        change(data)
        assert q.result_errors("mtlx_corpus", data, "windows", plugins, "OPTIX")
    for mutation in (lambda data: data["controls"][0]["render"]["command"].update(timed_out=True),
                     lambda data: data["controls"][0]["render"]["command"].update(returncode=None),
                     lambda data: data["controls"][0]["render"]["command"].update(cleanup={"errors": ["orphan"]}),
                     lambda data: data["controls"][1]["difference"].update(rms=0)):
        data = deepcopy(source)
        mutation(data)
        assert q.result_errors("mtlx_corpus", data, "windows", plugins, "OPTIX")


def test_corpus_is_bound_to_an_independent_source_owned_lock():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    data = payloads("windows", "OPTIX", plugins)["mtlx_corpus"]
    assert not q.materialx_lock_errors(data, HEAD)
    data["corpus"]["assets"].pop()
    assert q.materialx_lock_errors(data, HEAD)
    for mutation in (lambda data: data["corpus"]["assets"][0].update(git_blob_sha1="f" * 40),
                     lambda data: data["corpus"]["assets"][0].update(bytes=0),
                     lambda data: data["corpus"]["assets"][0].pop("sha256"),
                     lambda data: data["inventory"]["renderables"][0].update(node_def="foreign")):
        data = payloads("windows", "OPTIX", plugins)["mtlx_corpus"]
        mutation(data)
        try:
            errors = q.materialx_lock_errors(data, HEAD)
        except KeyError:
            errors = ["missing required source identity"]
        assert errors


def test_corpus_execution_budget_counts_every_native_and_karma_process():
    budget = q.materialx_execution_budget(HEAD, "OPTIX")
    assert budget["renderables"] == 1
    assert budget["render_invocations"] == 8  # Four native + Karma + three controls.
    assert budget["image_diff_invocations"] == 5
    assert budget["documents"] == 2  # Utility-only documents still get isolated SDK processes.
    assert budget["authoring_seconds"] == 300 + 2 * (300 + 10)
    assert budget["shards"] == 1
    assert budget["shard_child_seconds"] == 4960
    assert budget["shard_child_seconds"] + 120 < budget["maximum_shared_lease_seconds"]
    assert budget["timeout_seconds"] == (920 + 1800) + (1 * (4960 + 180) + 600) + 3600 + 30 + 600


def test_newly_registered_native_tests_cannot_disappear_from_execution():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    data = payloads("windows", "OPTIX", plugins)["native_ctest"]
    data["registered_tests"].append("new_native_feature_tests")
    assert q.result_errors("native_ctest", data, "windows", plugins, "OPTIX")
    data["tests"]["new_native_feature_tests"] = "pass"
    assert not q.result_errors("native_ctest", data, "windows", plugins, "OPTIX")


def test_native_build_helpers_require_registered_immutable_executable_hashes():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    data = payloads("windows", "OPTIX", plugins)["native_ctest"]
    for target in ("graph_error_recovery_runner", "texture_runtime_fixtures", "export_cycles_node_catalog"):
        bad = deepcopy(data)
        bad["auxiliary_executables_sha256"].pop(target)
        assert q.result_errors("native_ctest", bad, "windows", plugins, "OPTIX")
    data["auxiliary_executables_sha256"]["graph_error_recovery_runner"] = "f" * 64
    assert q.result_errors("native_ctest", data, "windows", plugins, "OPTIX")


def test_gallery_requires_real_backend_loaded_hash_telemetry_and_complete_4k_trials():
    plugins = {key: "a" * 64 for key in plugin_paths().values()}
    original = payloads("windows", "OPTIX", plugins)["gallery_OPTIX"]
    for key, value in (("active_backends", ["CPU"]), ("loaded_module_hashes", {}), ("vram", []),
                       ("image_is_4k", False), ("output_hashes", {}), ("errors", ["export failed"])):
        data = deepcopy(original)
        data["trials"][0][key] = value
        assert q.result_errors("gallery_OPTIX", data, "windows", plugins, "OPTIX"), key
    data = deepcopy(original)
    data["trials"].pop()
    assert q.result_errors("gallery_OPTIX", data, "windows", plugins, "OPTIX")


def test_junit_rejects_missing_skipped_failed_and_duplicate_cases(tmp_path):
    path = tmp_path / "junit.xml"
    path.write_text('<testsuite><testcase name="a"/><testcase name="b"/></testsuite>')
    assert runner.junit_results(path, {"a", "b"}) == {"a": "pass", "b": "pass"}
    for body in ('<testcase name="a"/>', '<testcase name="a"/><testcase name="a"/>',
                 '<testcase name="a"/><testcase name="b"><skipped/></testcase>',
                 '<testcase name="a"/><testcase name="b"><failure/></testcase>'):
        path.write_text('<testsuite>' + body + '</testsuite>')
        with pytest.raises(ValueError):
            runner.junit_results(path, {"a", "b"})


def synthetic_packet(directory: Path, platform="windows", version="21.0", backend="OPTIX"):
    directory.mkdir(parents=True)
    plugins_bytes = {key: b"synthetic unit-test payload " + key.encode() for key in plugin_paths(platform).values()}
    plugins = {key: hashlib.sha256(data).hexdigest() for key, data in plugins_bytes.items()}
    contents = dict(plugins_bytes)
    raw_catalog, stored_catalog, annotations, header, _ = catalog_fixture()
    for name, value in (("cycles_node_catalog.json", stored_catalog), ("cycles_node_ui_annotations.json", annotations)):
        encoded = json.dumps(value).encode()
        contents[HOUDINI_CONFIG + "/" + name] = encoded
        contents["cycles/runtime_stage/hdCycles/hdCyclesDiscovery/resources/" + name] = encoded
    source_hpath = catalog_q.ROOT / "houdini"
    for path in source_hpath.rglob("*"):
        if path.is_file():
            contents["cycles/runtime_stage/houdini/" + path.relative_to(source_hpath).as_posix()] = path.read_bytes()
    lock_path = "cycles/runtime_stage/houdini/" + hda_q.LOCK
    lock = json.loads(contents[lock_path])
    lock["houdini_version"] = version + ".440"
    contents[lock_path] = json.dumps(lock).encode()
    contents["cycles/package_manifest.json"] = json.dumps({"build": {
        "source": {"git_head": HEAD, "git_dirty": False}, "platform": platform, "houdini_version": version + ".440", "python_version": "3.11"},
        "files": {key: {"sha256": hashlib.sha256(value).hexdigest()} for key, value in contents.items()}}).encode()
    package_sha = hashlib.sha256(contents["cycles/package_manifest.json"]).hexdigest()
    checks, evidence = [], {}

    def retain(relative, value):
        artifact = directory / "evidence" / relative
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(value) if isinstance(value, bytes) else artifact.write_text(json.dumps(value))
        evidence[relative] = {"sha256": q.digest(artifact), "size_bytes": artifact.stat().st_size}
        return q.digest(artifact)

    retain("native_version.log", ("HDCYCLES_NATIVE_HOUDINI=" + version + ".440\nHDCYCLES_NATIVE_PYTHON=3.11\n").encode())
    for name, data in payloads(platform, backend, plugins).items():
        if name == "materialx_literal_colors":
            data = literal_fixtures.packet(directory / "evidence" / name)
            for path in (directory / "evidence" / name).rglob("*"):
                if path.is_file():
                    retain(path.relative_to(directory / "evidence").as_posix(), path.read_bytes())
        if name == "mtlx_corpus":
            data["package_build"] = json.loads(contents["cycles/package_manifest.json"])["build"]
            actual, _ = corpus_fixtures.fixture(directory / "evidence" / name, backend)
            native = {**actual["inventory"]["renderables"][0], **data["inventory"]["renderables"][0]}
            actual["inventory"] = {**data["inventory"], "renderables": [native]}
            for run in actual["runs"]:
                run.update(renderable_id=native["id"], id=native["id"] + "@" + run["backend"] + "/" + run["shading"],
                    status="pass", checks=data["runs"][0]["checks"])
            actual["expected_case_ids"] = actual["executed_case_ids"] = [run["id"] for run in actual["runs"]]
            actual["authoring_processes"] = [{"document": document["id"], "command": actual["authoring_command"]}
                for document in data["inventory"]["documents"]]
            actual.pop("corpus")
            actual.pop("controls")
            data.update(actual)
            # Actual control images/rejection log, rather than pass-only objects.
            control_directory = directory / "evidence" / name
            baseline = deepcopy(data["runs"][0]["actual"])
            ablation = deepcopy(baseline)
            ablation["image"] = str(control_directory / "control_ablation.exr")
            ablation["image_sha256"] = retain(name + "/control_ablation.exr", adapter_fixtures.synthetic_exr((.2, .2, .3, 1.)))
            ablation["command"]["command"][2] = ablation["image"]
            ablation["stats"]["command"]["command"][-1] = ablation["image"]
            data["controls"][1].update(baseline=baseline, ablation=ablation)
            negative = data["controls"][0]["render"]
            negative["command"]["log_path"] = str(control_directory / "invalid.log")
            negative["log_sha256"] = retain(name + "/invalid.log", b"HDCYCLES_MATERIAL_REJECTED ND_corpus_invalid_node_definition")
            for path in control_directory.rglob("*"):
                if path.is_file():
                    retain(path.relative_to(directory / "evidence").as_posix(), path.read_bytes())
        if name == "checkpoint_hybrid":
            data = hybrid_fixtures.packet(directory / "evidence" / name, backend)
            data.update(build=json.loads(contents["cycles/package_manifest.json"])["build"], package_manifest_sha256=package_sha)
            for path in (directory / "evidence" / name).rglob("*"):
                if path.is_file():
                    retain(path.relative_to(directory / "evidence").as_posix(), path.read_bytes())
        if name in {"mx_patterns", "subdivision_hituv"}:
            (directory / "evidence" / name).mkdir(parents=True)
            data = (native_pattern_fixtures.pattern_packet if name == "mx_patterns" else native_pattern_fixtures.subd_packet)(directory / "evidence" / name)
            data["renderer_sha256"] = next(value for key, value in plugins.items() if "/hdCycles/hdCycles." in key)
            if name == "mx_patterns":
                (directory / "evidence" / name / "catalog.json").write_bytes(contents[HOUDINI_CONFIG + "/cycles_node_catalog.json"])
                data["catalog_sha256"] = q.digest(directory / "evidence" / name / "catalog.json")
            for path in (directory / "evidence" / name).rglob("*"):
                if path.is_file():
                    retain(path.relative_to(directory / "evidence").as_posix(), path.read_bytes())
        if name == "checkpoint":
            data = checkpoint_fixtures.populate(data, directory / "evidence/checkpoint")
            for path in (directory / "evidence/checkpoint").rglob("*"):
                if path.is_file():
                    retain(path.relative_to(directory / "evidence").as_posix(), path.read_bytes())
        if name == "mtlx_adapters":
            original = data
            data = adapter_fixtures.retained_fixture(directory / "evidence" / name, backend)
            data.update(renderer_sha256=plugins, corpus=original["corpus"])
            for path in (directory / "evidence" / name).rglob("*"):
                if path.is_file():
                    retain(path.relative_to(directory / "evidence").as_posix(), path.read_bytes())
        if name == "native_catalog":
            data.update(build=json.loads(contents["cycles/package_manifest.json"])["build"], package_manifest_sha256=package_sha)
            retain(name + "/native_reflection.json", raw_catalog)
            retain(name + "/catalog.json", stored_catalog)
            retain(name + "/annotations.json", annotations)
            retain(name + "/catalog_generated.h", header.encode())
            data["hda_generation_lock_sha256"] = retain(name + "/hda_generation.json", contents[lock_path])
            retain(name + "/shader_hda_manifest.json", (source_hpath / hda_q.SHADER_MANIFEST).read_bytes())
        if name.startswith("splats"):
            for command in q.splat_commands(data):
                filename = command["log_path"].rsplit("/", 1)[-1]
                retain(name + "/" + filename, ("HDCYCLES_ACTIVE_RENDER backend=" + command["device_requested"] + " shading=SVM\n").encode())
                retain(name + "/" + filename + ".command.json", command)
        if name == "native_material_errors":
            for case, result in data["results"].items():
                text = "HDCYCLES_GPU_DIAGNOSTICS active_session_device type=CPU\n"
                if case != "valid":
                    text += "HDCYCLES_MATERIAL_REJECTED /synthetic/invalid\n"
                result["log_sha256"] = retain(name + "/" + case + ".log", text.encode())
            data["results"]["valid"]["image_sha256"] = retain(name + "/valid.exr", b"synthetic host-control image")
        if name == "graph_error_recovery":
            text = ""
            for phase in graph_q.PHASES:
                text += "HDCYCLES_RECOVERY_PHASE_BEGIN " + phase + "\n"
                for owner in {"materials_ab_invalid": ("/Looks/NativeA", "/Looks/NativeB"),
                              "material_a_and_filter_invalid": ("/Looks/NativeA", "/World/Light0")}.get(phase, ()):
                    text += "HDCYCLES_MATERIAL_REJECTED " + owner + "\n"
                text += "HDCYCLES_RECOVERY_PHASE_END " + phase + "\n"
            data["log_sha256"] = retain(name + "/runtime.log", text.encode())
            data["scene_sha256"] = retain(name + "/recovery.usda", b"synthetic host-control scene")
            retain(name + "/hydra_trace.json", data["trace"])
            for phase, image in data["images"].items():
                value = .25 if phase == "color_edit_causal" else .125
                raw = b"PF\n96 72\n-1.0\n" + struct.pack("<f", value) * (96 * 72 * 3)
                image["sha256"] = retain(name + "/" + phase + ".pfm", raw)
        if name == "native_ctest":
            data["registry_sha256"] = retain("native_ctest_registry.json", {"schema": 1, "tests": data["registered_tests"], "targets": data["registered_tests"]})
            retain("native_ctest.xml", ('<testsuite>' + ''.join('<testcase name="' + test + '"/>' for test in data["registered_tests"]) + '</testsuite>').encode())
        if name in {"native_shaders", "houdini_shader_controls", "houdini_connected_controls", "materialx_literal_colors"}:
            retain(name + "/fixtures/manifest.json", data["fixture_manifest"])
            filename = ("native_shader_parity.json" if name == "native_shaders" else
                        "gate_materialx_literal_colors.json" if name == "materialx_literal_colors" else "gate_houdini_shader_controls.json")
            data["raw_receipt_sha256"] = retain(name + "/" + filename, {key: value for key, value in data.items() if key != "fixture_manifest"})
        relative = name + ".json"
        path = directory / "evidence" / relative
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))
        sha = q.digest(path)
        evidence[relative] = {"sha256": sha, "size_bytes": path.stat().st_size}
        checks.append({"name": name, "status": "pass", "returncode": 0, "skipped_count": 0,
                       "receipt": relative, "receipt_sha256": sha})
    parity = {"schema": q.SCHEMA, "status": "pass", "git_head": HEAD, "git_dirty": False,
              "skipped_count": 0, "unchanged": True, "native_build_unchanged": True, "build_platform": platform, "backend": backend,
              "houdini_version": version + ".440", "python_version": "3.11", "package_manifest_sha256": package_sha, "plugins_sha256": plugins,
              "native_execution": {"sys_platform": {"windows": "win32", "linux": "linux", "macos": "darwin"}[platform],
                                   "houdini_version": version + ".440", "python_version": "3.11"}, "checks": checks, "evidence_files": evidence}
    parity_bytes = json.dumps(parity).encode()
    (directory / "gate_parity.json").write_bytes(parity_bytes)
    contents["receipts/gate_parity.json"] = parity_bytes
    for name in ("gate_abi_audit", "gate_1", "gate_2", "gate_3"):
        legacy = {"status": "pass", "git_head": HEAD, "package_manifest_sha256": package_sha, "skipped_count": 0,
                  "git_dirty": False, "source_and_artifacts_unchanged": True,
                  "build": {"source": {"git_head": HEAD}}, "plugins_sha256": plugins}
        if name == "gate_abi_audit":
            legacy.update(scanned_binary_count=4, forbidden_collisions=[], forbidden_imports=[], leaked_exports=[])
        else:
            count, required = q.LEGACY_GATES[name]
            names = sorted(required) + ["extra_" + str(index) for index in range(count - len(required))]
            legacy["checks"] = [{"name": key, "status": "pass"} for key in names]
        contents["receipts/" + name + ".json"] = json.dumps(legacy).encode()
    manifest = {"git_head": HEAD, "git_dirty": False, "files": [
        {"path": name, "sha256": hashlib.sha256(data).hexdigest()} for name, data in contents.items()]}
    with zipfile.ZipFile(directory / "release.zip", "w") as archive:
        for name, data in contents.items():
            archive.writestr(name, data)
        archive.writestr("release_manifest.json", json.dumps(manifest))
        archive.writestr("SHA256SUMS.txt", "synthetic unit-test control")
    gate4 = {"status": "pass", "git_head": HEAD, "git_dirty": False, "skipped_count": 0,
             "final_package_identity": {"build": json.loads(contents["cycles/package_manifest.json"])["build"],
                 "package_manifest_sha256": package_sha, "plugins_sha256": plugins}, "final_package_identity_error": None,
             "source_and_artifacts_unchanged": True, "clean_install_verified": True, "zip_receipts_verified": True,
             "abi_audit_passed": True, "release_zip_sha256": q.digest(directory / "release.zip"),
             "package_manifest_sha256": package_sha, "platform": parity["native_execution"]["sys_platform"],
             "houdini_version": version + ".440", "active_backend": backend, "plugins_sha256": plugins,
             "gates": [{"gate": name, "status": "pass", "returncode": 0, "skipped_count": 0}
                       for name in ("gate_abi_audit", "gate_1", "gate_2", "gate_3", "gate_parity", "gate_clean_install_zip")]}
    gate4.update(final_package_identity_error=None, final_package_identity={
        "build": json.loads(contents["cycles/package_manifest.json"])["build"],
        "package_manifest_sha256": package_sha, "plugins_sha256": plugins})
    (directory / "gate_4.json").write_text(json.dumps(gate4))
    files = {path.relative_to(directory).as_posix(): q.digest(path) for path in directory.rglob("*") if path.is_file()}
    packet = directory / "native_packet.json"
    packet.write_text(json.dumps({"schema": "cycles_houdini.native_packet.v1", "files": files}))
    return packet


def test_native_packet_rehashes_zip_plugins_raw_evidence_and_commit(tmp_path):
    path = synthetic_packet(tmp_path / "packet")
    assert q.validate_native_packet(path, HEAD)[:3] == ("windows", "21.0", "OPTIX")
    with pytest.raises(ValueError, match="Gate 4"):
        q.validate_native_packet(path, "2" * 40)
    evidence = path.parent / "evidence/native_ctest.json"
    evidence.write_bytes(evidence.read_bytes() + b" ")
    with pytest.raises(ValueError, match="file changed"):
        q.validate_native_packet(path, HEAD)


def test_recovery_artifact_reader_recomputes_native_pixels_and_phase_logs(tmp_path):
    packet = synthetic_packet(tmp_path / "packet")
    data = json.loads((packet.parent / "evidence/graph_error_recovery.json").read_bytes())
    directory = packet.parent / "evidence/graph_error_recovery"
    assert not graph_q.artifact_errors("graph_error_recovery", data, directory)
    image = directory / "color_restored.pfm"
    image.write_bytes(b"PF\n96 72\n-1.0\n" + struct.pack("<f", .25) * (96 * 72 * 3))
    data["images"]["color_restored"]["sha256"] = q.digest(image)
    data["images"]["color_restored"]["mean"] = .25
    assert graph_q.artifact_errors("graph_error_recovery", data, directory)


def test_native_catalog_rebuilds_semantics_from_retained_final_reflection(tmp_path):
    packet = synthetic_packet(tmp_path / "packet")
    data = json.loads((packet.parent / "evidence/native_catalog.json").read_bytes())
    directory = packet.parent / "evidence/native_catalog"
    assert not catalog_q.artifact_errors(data, directory, packet.parent / "release.zip")
    reflection = json.loads((directory / "native_reflection.json").read_bytes())
    reflection["nodes"].append({"runtime_type": "new_native_node", "inputs": [], "outputs": []})
    (directory / "native_reflection.json").write_text(json.dumps(reflection))
    assert catalog_q.artifact_errors(data, directory, packet.parent / "release.zip")


def test_native_catalog_rejects_stale_hda_inside_retained_zip(tmp_path):
    packet = synthetic_packet(tmp_path / "packet")
    data = json.loads((packet.parent / "evidence/native_catalog.json").read_bytes())
    directory = packet.parent / "evidence/native_catalog"
    archive = packet.parent / "release.zip"
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    contents["cycles/runtime_stage/houdini/otls/cycles_shader_nodes.hda"] = b"stale HDA; package hashes alone could be relabelled"
    with zipfile.ZipFile(archive, "w") as target:
        for name, encoded in contents.items():
            target.writestr(name, encoded)
    with pytest.raises(ValueError, match="Generated HDA library differs"):
        catalog_q.artifact_errors(data, directory, archive)
    # Also reject a fully rehashed replacement: original source assets remain
    # authoritative even if every transferred HDA/lock/manifest hash agrees.
    lock = json.loads((directory / "hda_generation.json").read_bytes())
    replacement = hashlib.sha256(contents["cycles/runtime_stage/houdini/otls/cycles_shader_nodes.hda"]).hexdigest()
    lock["assets"]["cycles_shader_nodes.hda"]["sha256"] = replacement
    lock["shader_manifest"]["hda_sha256"] = replacement
    encoded_lock = json.dumps(lock).encode()
    data["hda_generation_lock_sha256"] = hashlib.sha256(encoded_lock).hexdigest()
    (directory / "hda_generation.json").write_bytes(encoded_lock)
    encoded_manifest = json.dumps(lock["shader_manifest"]).encode()
    (directory / "shader_hda_manifest.json").write_bytes(encoded_manifest)
    contents["cycles/runtime_stage/houdini/" + hda_q.LOCK] = encoded_lock
    contents["cycles/runtime_stage/houdini/" + hda_q.SHADER_MANIFEST] = encoded_manifest
    with zipfile.ZipFile(archive, "w") as target:
        for name, encoded in contents.items():
            target.writestr(name, encoded)
    assert any("source-owned generation/assets" in error for error in
               catalog_q.artifact_errors(data, directory, archive))


def test_native_catalog_requires_artist_config_and_matching_discovery(tmp_path):
    packet = synthetic_packet(tmp_path / "packet")
    data = json.loads((packet.parent / "evidence/native_catalog.json").read_bytes())
    directory = packet.parent / "evidence/native_catalog"
    archive = packet.parent / "release.zip"
    with zipfile.ZipFile(archive) as source:
        original = {name: source.read(name) for name in source.namelist()}
    canonical = HOUDINI_CONFIG + "/cycles_node_catalog.json"
    for missing in (True, False):
        contents = dict(original)
        if missing:
            # A legacy misplaced copy cannot replace the artist runtime copy.
            contents["cycles/runtime_stage/config/cycles_node_catalog.json"] = contents.pop(canonical)
        else:
            contents[canonical] = b"stale artist catalog"
        with zipfile.ZipFile(archive, "w") as target:
            for name, encoded in contents.items():
                target.writestr(name, encoded)
        if missing:
            with pytest.raises(KeyError):
                catalog_q.artifact_errors(data, directory, archive)
        else:
            assert any("catalog/config/discovery bytes differ" in error for error in
                       catalog_q.artifact_errors(data, directory, archive))


@pytest.mark.parametrize("field,value", [("houdini_version", "22.0.440"), ("houdini_version", "21.0.999"),
                                         ("python_version", "3.12"), ("build_platform", "linux")])
def test_packet_rejects_self_consistent_foreign_runtime_identity(tmp_path, field, value):
    packet = synthetic_packet(tmp_path / "packet")
    directory = packet.parent
    parity = json.loads((directory / "gate_parity.json").read_bytes())
    parity[field] = value
    native_field = "sys_platform" if field == "build_platform" else field
    parity["native_execution"][native_field] = value
    encoded = json.dumps(parity).encode()
    (directory / "gate_parity.json").write_bytes(encoded)
    archive = directory / "release.zip"
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    contents["receipts/gate_parity.json"] = encoded
    release = json.loads(contents["release_manifest.json"])
    for entry in release["files"]:
        entry["sha256"] = hashlib.sha256(contents[entry["path"]]).hexdigest()
    contents["release_manifest.json"] = json.dumps(release).encode()
    with zipfile.ZipFile(archive, "w") as target:
        for name, data in contents.items():
            target.writestr(name, data)
    gate4 = json.loads((directory / "gate_4.json").read_bytes())
    gate4["release_zip_sha256"] = q.digest(archive)
    (directory / "gate_4.json").write_text(json.dumps(gate4))
    record = json.loads(packet.read_bytes())
    record["files"] = {name: q.digest(directory / name) for name in record["files"]}
    packet.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="runtime OS/SDK/Python ABI differs"):
        q.validate_native_packet(packet, HEAD)


def test_full_native_matrix_cannot_pass_missing_or_duplicate_backends(tmp_path):
    assert q.aggregate_native_packets([], HEAD)["status"] == "blocked"
    packets = [synthetic_packet(tmp_path / (platform + version + backend), platform, version, backend)
               for (platform, version), backends in q.MATRIX.items() for backend in backends]
    report = q.aggregate_native_packets(packets, HEAD)
    assert report["status"] == "pass", report
    assert not report["missing_native_qualifications"]
    assert q.aggregate_native_packets(packets[:-1], HEAD)["status"] == "blocked"
    assert q.aggregate_native_packets(packets + packets[:1], HEAD)["status"] == "blocked"


def test_windows_release_profile_records_deferral_without_passing_other_platforms(tmp_path):
    packets = [synthetic_packet(tmp_path / backend, backend=backend) for backend in ("CUDA", "OPTIX")]
    report = q.aggregate_native_packets(packets, HEAD, "windows-h21")
    assert report["status"] == "pass", report
    assert report["global_matrix"]["status"] == "blocked"
    assert len(report["global_matrix"]["missing_native_qualifications"]) == 10
    assert report["user_deferral"]["quote"] == "pass for now"
    assert len(report["user_deferral"]["excluded_assets"]) == 5
    assert report["skipped_count"] == 0
    assert q.aggregate_native_packets(packets[:1], HEAD, "windows-h21")["status"] == "blocked"


def test_packet_paths_cannot_escape_evidence_root(tmp_path):
    with pytest.raises(ValueError, match="escapes"):
        q.relative_file(tmp_path, "../foreign")


def test_gate4_final_full_package_identity_is_required_and_exact():
    build, plugins = {"source": {"git_head": HEAD}}, {"module": "a" * 64}
    data = {"final_package_identity_error": None, "final_package_identity": {
        "build": build, "package_manifest_sha256": "b" * 64, "plugins_sha256": plugins}}
    assert q.final_package_identity_valid(data, build, "b" * 64, plugins)
    for mutate in (lambda item: item.pop("final_package_identity_error"),
                   lambda item: item.update(final_package_identity_error="staged payload changed"),
                   lambda item: item["final_package_identity"].update(build={}),
                   lambda item: item["final_package_identity"].update(package_manifest_sha256="c" * 64),
                   lambda item: item["final_package_identity"].update(plugins_sha256={})):
        changed = deepcopy(data)
        mutate(changed)
        assert not q.final_package_identity_valid(changed, build, "b" * 64, plugins)
