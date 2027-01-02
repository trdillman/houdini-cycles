#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Execute all applicable parity gates for one native package/backend, serially.

This is a renderer/GPU qualification command. --plan only prints the real CLI
plan and never produces a passing qualification. Missing runtimes, CTests,
fixtures or receipts fail qualification rather than becoming skips.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from package_provenance import HOUDINI_CONFIG, verify_build, verify_staged_package
from platform_layout import normalize_platform, plugin_paths
from qualification import SCHEMA, digest, junit_results, materialx_execution_budget, materialx_lock_errors, required_gates, required_native_tests, result_errors, splat_artifact_errors
from graph_error_qualification import artifact_errors as graph_artifact_errors
from native_catalog_qualification import artifact_errors as catalog_artifact_errors
from qualification import materialx_adapter_budget, materialx_adapter_lock_errors, adapter_artifact_errors, source_materialx_library_lock
from qualification import materialx_contract_errors, corpus_artifact_errors, corpus_delivery_errors
from checkpoint_qualification import artifact_errors as checkpoint_artifact_errors
from mx_pattern_qualification import artifact_errors as pattern_artifact_errors
from subdivision_hituv_qualification import artifact_errors as subd_artifact_errors
from checkpoint_hybrid_qualification import artifact_errors as hybrid_artifact_errors
from classic_artist_socket_qualification import artifact_errors as classic_artifact_errors
from phase2_artist_qualification import artifact_errors as phase2_artifact_errors
from artist_runtime_qualification import classic_package_errors
from materialx_literal_qualification import artifact_errors as literal_artifact_errors
from houdini_runtime import executable_name, houdini_executable
from native_runtime_environment import configure_native_runtime


def cache_values(build: Path) -> dict[str, str]:
    values = {}
    for line in (build / "CMakeCache.txt").read_text(encoding="utf-8").splitlines():
        match = re.match(r"([^#/:][^:]*):[^=]+=(.*)$", line)
        if match:
            values[match[1]] = match[2]
    return values


def command_plan(args, host: str, renderer: Path, verifier: Path, generator: Path, head: str,
                 recovery_runner: Path = Path("<cmake-exported-graph-recovery-runner>")) -> list[dict]:
    python, hython = sys.executable, houdini_executable("hython")
    husk, oiio = houdini_executable("husk"), houdini_executable("hoiiotool")
    package, out = str(args.package_dir), args.out_dir
    scripts = ROOT / "tests/e2e_husk"
    entries = []

    def add(name, executable, script, options, receipt, timeout=14400):
        entries.append({"name": name, "command": [executable, str(script)] + options,
                        "receipt": receipt, "timeout": timeout})

    base = ["--package-dir", package]
    if host == "windows":
        artist = ("mcp_config", "session_id", "agent_id", "run_token", "preference_root", "display_trace", "native_log")
        if any(not getattr(args, "artist_" + field, None) for field in artist):
            raise ValueError("Windows qualification requires the explicitly leased Phase2 GUI session and its MCP/diagnostic inputs")
        options = base + ["--device", args.backend, "--output-dir", str(out / "phase2_artist")]
        for field in artist:
            options += ["--" + field.replace("_", "-"), str(getattr(args, "artist_" + field))]
        add("classic_artist_sockets", python, ROOT / "tests/classic/gate_artist_sockets.py", base +
            ["--renderer-library", str(args.package_dir / plugin_paths(host)["cycles_houdini_rop"]),
             "--catalog", str(args.catalog), "--out-dir", str(out / "classic_artist_sockets"), "--hython", hython],
            "classic_artist_sockets/classic_artist_socket_receipt.json", 17 * (180 + 10) + 120)
    add("native_catalog", python, ROOT / "tools/verify_hdcycles_node_catalog.py", base +
        ["--native-build-dir", str(args.native_build_dir), "--out-dir", str(out / "native_catalog")], "native_catalog/native_catalog.json")
    add("mx_patterns", python, scripts / "gate_mx_patterns.py", base +
        ["--renderer-library", str(renderer), "--catalog", str(args.catalog), "--out-dir", str(out / "mx_patterns"),
         "--husk", husk, "--hython", hython, "--oiiotool", oiio], "mx_patterns/gate_mx_patterns.json", 101 * (240 + 10) + 600)
    add("subdivision_hituv", hython, scripts / "gate_subdivision_hituv.py", base +
        ["--renderer-library", str(renderer), "--native-reference-receipt", str(args.subdivision_reference),
         "--out-dir", str(out / "subdivision_hituv"), "--husk", husk, "--oiiotool", oiio],
        "subdivision_hituv/gate_subdivision_hituv.json", 12 * (180 + 10) + 600)
    add("native_material_errors", hython, scripts / "native_material_errors_runtime.py", base +
        ["--output-dir", str(out / "native_material_errors"), "--source-sha", head],
        "native_material_errors/native_material_errors_receipt.json")
    add("graph_error_recovery", python, scripts / "graph_error_recovery.py", base +
        ["--output-dir", str(out / "graph_error_recovery"), "--source-sha", head, "--runner", str(recovery_runner)],
        "graph_error_recovery/graph_error_recovery_receipt.json")
    add("gallery_assets", hython, ROOT / "gallery/production/verify_scenes.py",
        [str(args.gallery_assets), "--receipt", str(out / "gallery_assets.json")], "gallery_assets.json", 7200)
    add("checkpoint", python, scripts / "gate_checkpoint.py", base + ["--out-dir", str(out / "checkpoint"),
        "--hython", hython, "--husk", husk, "--oiiotool", oiio], "checkpoint/gate_checkpoint.json")
    if args.backend in {"CUDA", "OPTIX"}:
        add("checkpoint_hybrid", python, scripts / "checkpoint_hybrid_runtime.py", base +
            ["--out-dir", str(out / "checkpoint_hybrid"), "--hython", hython, "--husk", husk,
             "--oiiotool", oiio, "--backend", args.backend], "checkpoint_hybrid/checkpoint_hybrid_receipt.json", 5 * (300 + 10) + 2 * (60 + 10) + 600)
    add("deep", python, scripts / "gate_deep.py", base + ["--out-dir", str(out / "deep"), "--husk", husk,
        "--verifier", str(verifier), "--renderer-library", str(renderer), "--hython", hython], "deep/gate_deep.json")
    add("native_shaders", python, scripts / "gate_native_shader_parity.py", base + ["--out-dir", str(out / "native_shaders"),
        "--renderer-library", str(renderer), "--catalog", str(args.catalog), "--husk", husk,
        "--hython", hython, "--oiio", oiio], "native_shaders/native_shader_parity.json")
    add("houdini_shader_controls", python, scripts / "gate_houdini_shader_controls.py", base +
        ["--out-dir", str(out / "houdini_shader_controls"), "--husk", husk, "--hython", hython,
         "--oiiotool", oiio, "--backend", "SVM", "--backend", "OSL"], "houdini_shader_controls/gate_houdini_shader_controls.json")
    add("houdini_connected_controls", python, scripts / "gate_houdini_shader_controls.py", base +
        ["--out-dir", str(out / "houdini_connected_controls"), "--husk", husk, "--hython", hython,
         "--oiiotool", oiio, "--backend", "SVM", "--backend", "OSL", "--connected-inputs"],
        "houdini_connected_controls/gate_houdini_shader_controls.json", 16 * (180 + 10) + 600)
    add("materialx_literal_colors", python, scripts / "gate_materialx_literal_colors.py", base +
        ["--out-dir", str(out / "materialx_literal_colors"), "--husk", husk, "--hython", hython, "--oiiotool", oiio],
        "materialx_literal_colors/gate_materialx_literal_colors.json", 16 * (180 + 30 + 10) + 180)
    if args.backend == "OPTIX":
        add("gpu_osl", python, scripts / "gate_gpu_osl.py", base + ["--out-dir", str(out / "gpu_osl"),
            "--husk", husk, "--oiiotool", oiio], "gpu_osl/gate_gpu_osl.json")
        add("temporal_denoise", python, scripts / "gate_temporal_denoise.py", base + ["--out-dir", str(out / "temporal_denoise"),
            "--husk", husk, "--oiiotool", oiio], "temporal_denoise/gate_temporal_denoise.json")
    add("lpe_denoise", hython, scripts / "lpe_denoise_runtime.py", base + ["--out-dir", str(out / "lpe_denoise"),
        "--husk", husk, "--denoiser", "OPTIX" if args.backend == "OPTIX" else "OIDN"], "lpe_denoise/receipt.json")
    for name, device in (("lightgroups_CPU", "CPU"), ("lightgroups_GPU", args.backend)):
        add(name, hython, scripts / "lightgroup_aov_runtime.py", base + ["--out-dir", str(out / name), "--husk", husk,
            "--device", device, "--kind", "all" if device in {"CPU", "CUDA", "OPTIX"} else "lights"], name + "/lightgroup_aov_receipt.json")
    add("mtlx", python, scripts / "karma_mtlx_parity.py", base + ["--out-dir", str(out / "mtlx")], "mtlx.json")
    add("mtlx_full_graph", python, scripts / "gate_materialx_full_graph.py", base + ["--out-dir", str(out / "mtlx_full_graph"),
        "--husk", husk, "--oiiotool", oiio], "mtlx_full_graph/gate_materialx_full_graph.json")
    corpus_budget = materialx_execution_budget(head, args.backend)
    add("mtlx_adapters", python, scripts / "materialx_adapter_causality_runtime.py", base +
        ["--out-dir", str(out / "mtlx_adapters"), "--corpus-dir", str(args.materialx_corpus_dir),
         "--hython", hython, "--husk", husk, "--oiiotool", oiio, "--device", args.backend,
         "--timeout-seconds", "300"], "mtlx_adapters/adapter_causality_receipt.json", materialx_adapter_budget(head, args.backend))
    add("mtlx_corpus", python, scripts / "materialx_shard_campaign.py", base + ["--out-dir", str(out / "mtlx_corpus"),
        "--corpus-dir", str(args.materialx_corpus_dir), "--hython", hython, "--husk", husk, "--oiiotool", oiio,
        "--device", args.backend, "--session", "hc-materialx-" + head[:12] + "-" + args.backend],
        "mtlx_corpus/materialx_corpus_runtime.json", corpus_budget["timeout_seconds"])
    entries[-1]["execution_budget"] = corpus_budget
    for name, script in (("light_filters", "light_filters_runtime.py"), ("lighting_semantics", "lighting_semantics_runtime.py"),
                         ("instanced_lights", "instanced_lights_runtime.py"), ("geometry_lights", "geometry_lights_runtime.py"),
                         ("material_override", "material_override_runtime.py")):
        add(name, hython, scripts / script, base + ["--output-dir", str(out / name), "--source-sha", head],
            name + "/" + name + "_receipt.json")
    for producer in ("geometry_emitter_weights", "dome_weights"):
        for suffix, device in (("CPU", "CPU"), ("GPU", args.backend)):
            name = producer + "_" + suffix
            add(name, hython, scripts / (producer + "_runtime.py"), base + ["--output-dir", str(out / name),
                "--source-sha", head, "--device", device], name + "/" + producer + "_receipt.json")
    add("bake", python, scripts / "bake_normal_ablation.py", base + ["--out-dir", str(out / "bake")], "bake/bake_normal_receipt.json")
    for name, script, receipt in (("splats", "gsplat_motion_ablation.py", "gsplat_motion_receipt.json"),
                                   ("splats_peel", "gsplat_peel_ablation.py", "gsplat_peel_receipt.json"),
                                   ("splats_light_occlusion", "gsplat_peel_light_occlusion.py", "gsplat_peel_light_receipt.json")):
        add(name, python, scripts / script, base + ["--out-dir", str(out / name), "--device", "CPU"], name + "/" + receipt)
        if args.backend in {"CUDA", "OPTIX"}:
            gpu_name = name + "_" + args.backend
            add(gpu_name, python, scripts / script, base + ["--out-dir", str(out / gpu_name), "--device", args.backend], gpu_name + "/" + receipt)
    add("splats_motion_edges", python, scripts / "gsplat_motion_edge_ablation.py", base +
        ["--out-dir", str(out / "splats_motion_edges"), "--aces-config", str(args.aces_config)], "splats_motion_edges/gsplat_motion_edges_receipt.json")
    if args.backend in {"CUDA", "OPTIX"}:
        gpu_name = "splats_motion_edges_" + args.backend
        add(gpu_name, python, scripts / "gsplat_motion_edge_ablation.py", base +
            ["--out-dir", str(out / gpu_name), "--aces-config", str(args.aces_config), "--device", args.backend], gpu_name + "/gsplat_motion_edges_receipt.json")
    for device in (["CPU", args.backend] if args.backend in {"CUDA", "OPTIX"} else ["CPU"]):
        name = "splats_dense_" + device
        add(name, python, scripts / "gsplat_peel_dense_stack.py", base + ["--out-dir", str(out / name), "--device", device], name + "/gsplat_peel_stack_receipt.json")
    add("textures", python, scripts / "texture_runtime.py", base + ["--out-dir", str(out / "textures"),
        "--husk", husk, "--oiiotool", oiio, "--device", args.backend,
        "--fixture-generator", str(generator)], "textures/texture_runtime.json")
    add("gallery_" + args.backend, python, ROOT / "gallery/production/benchmark.py", base + ["--assets", str(args.gallery_assets),
        "--hfs", str(args.hfs), "--output", str(out / ("gallery_" + args.backend)), "--device", args.backend,
        "--trials", "3", "--execute"], "gallery_" + args.backend + ".json", 7 * 3 * 7200 + 600)
    if host == "windows":
        # Leave the leased GUI empty until all render/performance work finishes.
        add("phase2_artist", python, ROOT / "tests/e2e_viewport/phase2_artist_runtime.py", options,
            "phase2_artist/phase2_artist_receipt.json", 5 * 60 + 900 + 2 * 60 + 120)
    return entries


def run(args) -> dict:
    from runtime_command import run_logged_command
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=False)
    report = {"schema": SCHEMA, "status": "fail", "skipped_count": 0, "checks": [],
              "backend": args.backend, "evidence_root": str(out), "evidence_files": {}, "unchanged": False,
              "native_build_unchanged": False}
    before, plan = None, []
    try:
        package, _, contents = verify_staged_package(ROOT, args.package_dir)
        build = package["build"]
        head = build["source"]["git_head"]
        host = normalize_platform(sys.platform)
        if host != normalize_platform(build["platform"]):
            raise ValueError("native OS differs from recorded package platform")
        report.update(git_head=head, git_dirty=build["source"]["git_dirty"], build_platform=host,
                      houdini_version=build["houdini_version"], python_version=build["python_version"],
                      package_manifest_sha256=__import__("hashlib").sha256(contents).hexdigest(),
                      plugins_sha256={name: digest(args.package_dir / name) for name in plugin_paths(host).values()})
        before = (contents, report["plugins_sha256"].copy())
        minimum_tests = required_native_tests(host, args.backend)
        required_gates(host, args.backend)  # Reject undeclared platform/backend pairs.
        native_build, _ = verify_build(ROOT, args.native_build_dir)
        if native_build != build:
            raise ValueError("native test build differs from the staged package provenance")
        cache = cache_values(args.native_build_dir)
        if cache.get("HOUDINI_CYCLES_BUILD_GPU_TESTS") != "ON":
            raise ValueError("mandatory applicable GPU CTests require HOUDINI_CYCLES_BUILD_GPU_TESTS=ON")
        if Path(cache.get("CMAKE_HOME_DIRECTORY", "")).resolve() != ROOT:
            raise ValueError("native CTest build belongs to another source checkout")
        env = os.environ.copy()
        env.update(HFS=str(args.hfs), HOUDINI_ROOT=str(args.hfs), HC_TEST_DEVICE=args.backend, CYCLES_DEVICE=args.backend,
                   PYTHONDONTWRITEBYTECODE="1")
        env["PATH"] = str(args.hfs / "bin") + os.pathsep + env.get("PATH", "")
        report["runtime_search_paths"] = configure_native_runtime(env, args.native_build_dir, build["configuration"],
                                                                  package_directory=args.package_dir)

        def execute(command, name, timeout):
            result = run_logged_command(command, out / (name + ".log"), env=env, cwd=ROOT, timeout=timeout)
            (out / (name + ".process.json")).write_text(json.dumps(result.receipt(), indent=2) + "\n", encoding="utf-8")
            if result.returncode != 0 or result.timed_out or result.cleanup["errors"]:
                raise RuntimeError(name + " failed/timed out (exit=" + str(result.returncode) + "); inspect " + result.log_path)
            return result

        execute([houdini_executable("hython"), "-c", "import hou,sys; print('HDCYCLES_NATIVE_HOUDINI='+hou.applicationVersionString()); print('HDCYCLES_NATIVE_PYTHON=%d.%d'%sys.version_info[:2])"],
                "native_version", 60)
        version_text = (out / "native_version.log").read_text(encoding="utf-8", errors="replace")
        versions = re.findall(r"HDCYCLES_NATIVE_HOUDINI=(\d+\.\d+\.\d+)", version_text)
        python_versions = re.findall(r"HDCYCLES_NATIVE_PYTHON=(\d+\.\d+)", version_text)
        if versions != [build["houdini_version"]] or python_versions != [build["python_version"]]:
            raise ValueError("actual native Houdini runtime or Python ABI differs from built SDK")
        report["native_execution"] = {"sys_platform": sys.platform, "machine": platform.machine(),
            "host": platform.platform(), "houdini_version": versions[0], "python_version": python_versions[0], "hfs": str(args.hfs)}
        registry_path = args.native_build_dir / "generated/qualification" / build["configuration"] / "native_tests.json"
        registry_bytes = registry_path.read_bytes()
        registry = json.loads(registry_bytes)
        expected = set(registry["tests"])
        if registry.get("schema") != 1 or len(expected) != len(registry["tests"]) or not minimum_tests <= expected:
            raise ValueError("native CTest registry is incomplete: " + str(sorted(minimum_tests - expected)))
        (out / "native_ctest_registry.json").write_bytes(registry_bytes)
        targets = sorted(registry["targets"])
        if not targets or len(targets) != len(set(targets)) or "texture_runtime_fixtures" not in targets:
            raise ValueError("native CTest build target registry is empty or incomplete")
        execute(["cmake", "--build", str(args.native_build_dir), "--config", build["configuration"],
                 "--parallel", "2", "--target"] + targets, "ctest_build", 7200)
        if verify_build(ROOT, args.native_build_dir)[0] != build:
            raise ValueError("building native tests changed the candidate build provenance")
        execute(["ctest", "--test-dir", str(args.native_build_dir), "-C", build["configuration"], "--show-only=json-v1"],
                "ctest_discovery", 120)
        discovered = json.loads((out / "ctest_discovery.log").read_bytes())["tests"]
        selected = {item["name"]: item for item in discovered if item["name"] in expected}
        if selected.keys() != expected or any(prop.get("name") == "DISABLED" and prop.get("value")
                for test in selected.values() for prop in test.get("properties", [])):
            raise ValueError("mandatory native CTests are absent or disabled: " + str(sorted(expected - selected.keys())))
        executables = {str(Path(item["command"][0]).resolve()): digest(Path(item["command"][0])) for item in selected.values()}
        auxiliary = {}
        for target in ("graph_error_recovery_runner", "texture_runtime_fixtures", "export_cycles_node_catalog"):
            if target not in targets:
                raise ValueError("mandatory native helper is absent from built target registry: " + target)
            path = Path((args.native_build_dir / "generated/qualification" / build["configuration"] / (target + ".path")).read_text().strip())
            if not path.is_file():
                raise ValueError("mandatory native helper executable is missing: " + target)
            auxiliary[target] = digest(path)
            executables[str(path.resolve())] = auxiliary[target]
        junit = out / "native_ctest.xml"
        native_result = execute(["ctest", "--test-dir", str(args.native_build_dir), "-C", build["configuration"],
            "--output-on-failure", "--parallel", "1", "--no-tests=error", "--output-junit", str(junit),
            "--tests-regex", "^(" + "|".join(sorted(expected)) + ")$"], "native_ctest", 7200)
        payload = {"tests": junit_results(junit, expected), "gpu_tests_enabled": True, "matching_build_provenance": True,
                   "registered_tests": sorted(expected), "registry_sha256": digest(out / "native_ctest_registry.json"),
                   "executables_sha256": executables, "auxiliary_executables_sha256": auxiliary, "process": native_result.receipt()}
        for executable, previous in executables.items():
            if digest(Path(executable)) != previous:
                raise ValueError("native test executable changed during qualification")
        (out / "native_ctest.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        report["checks"].append({"name": "native_ctest", "status": "pass", "returncode": 0, "skipped_count": 0,
                                 "receipt": "native_ctest.json", "receipt_sha256": digest(out / "native_ctest.json")})
        renderer = args.package_dir / plugin_paths(host)["hdCycles"]
        verifier = Path(selected["deep_exr_verify"]["command"][0])
        generator = Path((args.native_build_dir / "generated/qualification" / build["configuration"] /
                          "texture_runtime_fixtures.path").read_text().strip())
        if not generator.is_file():
            raise ValueError("native texture fixture generator is missing")
        recovery_runner = Path((args.native_build_dir / "generated/qualification" / build["configuration"] /
                                "graph_error_recovery_runner.path").read_text().strip())
        if not recovery_runner.is_file():
            raise ValueError("native public graph recovery runner is missing")
        plan = command_plan(args, host, renderer, verifier, generator, head, recovery_runner)
        for entry in plan:
            check = {"name": entry["name"], "status": "fail", "returncode": None, "skipped_count": 0,
                     "command": entry["command"], "receipt": entry["receipt"], "timeout_seconds": entry["timeout"]}
            if "execution_budget" in entry:
                check["execution_budget"] = entry["execution_budget"]
            report["checks"].append(check)
            try:
                process = execute(entry["command"], entry["name"], entry["timeout"])
                check["returncode"] = process.returncode
                receipt = out / entry["receipt"]
                if entry["name"] == "mtlx":
                    receipt.write_bytes((out / "mtlx.log").read_bytes())
                elif entry["name"].startswith("gallery_"):
                    if entry["name"] == "gallery_assets":
                        payload = json.loads(receipt.read_bytes())
                    else:
                        directory = out / entry["name"]
                        receipt.write_text(json.dumps({"summary": json.loads((directory / "summary.json").read_bytes()),
                            "verified_assets": json.loads((out / "gallery_assets.json").read_bytes()),
                            "trials": [json.loads(path.read_bytes()) for path in sorted(directory.glob("*/trial-*/receipt.json"))]}, indent=2) + "\n")
                if entry["name"] in {"native_shaders", "houdini_shader_controls", "houdini_connected_controls", "materialx_literal_colors"}:
                    raw = json.loads(receipt.read_bytes())
                    directory = out / entry["name"]
                    raw["fixture_manifest"] = json.loads((directory / "fixtures/manifest.json").read_bytes())
                    raw["raw_receipt_sha256"] = digest(receipt)
                    receipt = directory / "qualification_payload.json"
                    receipt.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
                    check["receipt"] = receipt.relative_to(out).as_posix()
                payload = json.loads(receipt.read_bytes())
                helper = {"graph_error_recovery": ("runner_sha256", "graph_error_recovery_runner"),
                          "textures": ("fixture_generator_sha256", "texture_runtime_fixtures"),
                          "native_catalog": ("final_exporter_sha256", "export_cycles_node_catalog")}.get(entry["name"])
                if helper and payload.get(helper[0]) != auxiliary[helper[1]]:
                    raise ValueError("gate used a helper outside the hash-bound candidate native build")
                if ("git_head" in payload and payload["git_head"] != head) or ("source_sha" in payload and payload["source_sha"] != head):
                    raise ValueError("native gate source commit differs from candidate")
                if "build" in payload and (payload["build"] != build or
                        str(payload.get("package_manifest_sha256", "")).lower() != report["package_manifest_sha256"]):
                    raise ValueError("native gate build/package identity differs from candidate")
                errors = result_errors(entry["name"], payload, host, report["plugins_sha256"], args.backend)
                if entry["name"] == "mtlx_corpus":
                    errors += materialx_lock_errors(payload, head)
                    errors += materialx_contract_errors(payload, head)
                    errors += corpus_artifact_errors(payload, out / "mtlx_corpus", source_materialx_library_lock(head))
                    errors += corpus_delivery_errors(payload, out / "mtlx_corpus", head)
                    if payload.get("package_build") != build:
                        errors.append("corpus frozen package build differs from the staged candidate")
                if entry["name"] == "classic_artist_sockets":
                    errors += classic_artifact_errors(payload, out / entry["name"])
                    manifest = json.loads((args.package_dir / "cycles/package_manifest.json").read_bytes())
                    errors += classic_package_errors(payload, out / entry["name"], manifest["files"])
                if entry["name"] == "phase2_artist":
                    if payload.get("source_version") != head:
                        errors.append("Phase2 GUI producer source differs from candidate")
                    errors += phase2_artifact_errors(payload, out / entry["name"], args.package_dir)
                if entry["name"] == "materialx_literal_colors":
                    errors += literal_artifact_errors(payload, out / entry["name"])
                if entry["name"] == "mtlx_adapters":
                    errors += materialx_adapter_lock_errors(payload, head)
                    errors += adapter_artifact_errors(payload, out / entry["name"], source_materialx_library_lock(head))
                if entry["name"] == "checkpoint":
                    errors += checkpoint_artifact_errors(payload, out / "checkpoint")
                if entry["name"] == "checkpoint_hybrid":
                    errors += hybrid_artifact_errors(payload, out / "checkpoint_hybrid")
                if entry["name"] == "mx_patterns":
                    errors += pattern_artifact_errors(payload, out / "mx_patterns")
                    if digest(out / "mx_patterns/catalog.json") != digest(args.package_dir / HOUDINI_CONFIG / "cycles_node_catalog.json"):
                        errors.append("pattern native catalog differs from the staged release")
                if entry["name"] == "subdivision_hituv":
                    errors += subd_artifact_errors(payload, out / "subdivision_hituv")
                if entry["name"] in {"native_material_errors", "graph_error_recovery"}:
                    errors += graph_artifact_errors(entry["name"], payload, out / entry["name"])
                if entry["name"].startswith("splats"):
                    errors += splat_artifact_errors(payload, out / entry["name"])
                if entry["name"] == "native_catalog":
                    errors += catalog_artifact_errors(payload, out / entry["name"])
                if errors:
                    raise ValueError("; ".join(errors))
                check.update(status="pass", receipt_sha256=digest(receipt))
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
                check["error"] = str(error)
                process_path = out / (entry["name"] + ".process.json")
                if process_path.is_file():
                    check["returncode"] = json.loads(process_path.read_bytes()).get("returncode")
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        report["error"] = str(error)
    finally:
        try:
            _, _, after = verify_staged_package(ROOT, args.package_dir)
            report["unchanged"] = before is not None and before == (after,
                {name: digest(args.package_dir / name) for name in report["plugins_sha256"]})
            report["native_build_unchanged"] = verify_build(ROOT, args.native_build_dir)[0] == package["build"]
        except Exception as error:
            report["identity_error"] = str(error)
        report["evidence_files"] = {path.relative_to(out).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size}
                                    for path in sorted(out.rglob("*")) if path.is_file()}
        if (report.get("git_head") and report.get("native_execution") and report["unchanged"] and report["native_build_unchanged"] and
                set(item["name"] for item in report["checks"]) == required_gates(report["build_platform"], args.backend) and
                all(item["status"] == "pass" for item in report["checks"])):
            report["status"] = "pass"
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("package-dir", "native-build-dir", "gallery-assets", "aces-config", "materialx-corpus-dir", "subdivision-reference", "hfs", "out-dir", "receipt"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--catalog", type=Path, default=ROOT / "src/hdCycles/resources/cycles_node_catalog.json")
    parser.add_argument("--backend", choices=["CUDA", "OPTIX", "HIP", "METAL"], required=True)
    parser.add_argument("--plan", action="store_true")
    for field in ("mcp-config", "preference-root", "display-trace", "native-log"):
        parser.add_argument("--artist-" + field, type=Path, help="Explicit existing leased GUI input; no automatic GUI launch")
    for field in ("session-id", "agent-id", "run-token"):
        parser.add_argument("--artist-" + field, help="Exact existing leased GUI identity")
    args = parser.parse_args()
    for name in ("package_dir", "native_build_dir", "gallery_assets", "aces_config", "materialx_corpus_dir", "subdivision_reference", "hfs", "out_dir", "receipt", "catalog"):
        setattr(args, name, getattr(args, name).resolve())
    artist_fields = ("mcp_config", "preference_root", "display_trace", "native_log", "session_id", "agent_id", "run_token")
    if normalize_platform(sys.platform) == "windows" and any(not getattr(args, "artist_" + field) for field in artist_fields):
        parser.error("Windows qualification requires all --artist-* inputs for an explicitly leased Phase2 GUI")
    for field in artist_fields[:4]:
        value = getattr(args, "artist_" + field)
        if value is not None:
            setattr(args, "artist_" + field, value.resolve())
    os.environ.update(HFS=str(args.hfs), HOUDINI_ROOT=str(args.hfs))
    if args.plan:
        host = normalize_platform(sys.platform)
        head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        print(json.dumps({"status": "not_run", "mandatory_ctests": sorted(required_native_tests(host, args.backend)),
            "commands": command_plan(args, host, args.package_dir / plugin_paths(host)["hdCycles"],
                                     Path("<cmake-exported-deep-verifier>"), Path("<cmake-exported-texture-generator>"), head)}, indent=2))
        return 0
    report = run(args)
    print(json.dumps({key: value for key, value in report.items() if key not in {"evidence_files", "checks"}}, indent=2))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
