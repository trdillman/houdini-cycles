#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify every renderable in a locked official ASWF MaterialX TestSuite.

Native authoring is separate from runtime acceptance. There is no subset, skip,
generate-only or unknown-node fallback path to a passing corpus receipt.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
from pathlib import Path
import re
import sys

from gate2_causal_ablations import make_env
from texture_runtime import identities, sha
from materialx_corpus_contract import author_timeout_seconds
from materialx_library_contract import verify_library_declarations

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/harness"))
from runtime_command import run_logged_command
sys.path.insert(0, str(ROOT / "tools/package"))
from materialx_source_evidence import retain_sources

CHECKS = ("native_renderer", "finite_image", "materialx_translation", "node_identity", "karma_comparison")
REVISION = "3b79bd735036dc96942836a9d076b6af3bd8fbdf"


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def retain_library_sources(corpus_dir: Path, out: Path, library_lock: dict) -> list[dict]:
    """Retain readable official bodies for independent offline identity replay."""
    retained = []
    for asset in library_lock["assets"]:
        source = (corpus_dir / asset["path"]).resolve()
        if not source.is_relative_to(corpus_dir.resolve()):
            raise RuntimeError("Official library asset escaped corpus directory")
        content = source.read_bytes()
        git_sha = hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
        actual_sha = hashlib.sha256(content).hexdigest()
        if (len(content) != asset["bytes"] or git_sha != asset["git_blob_sha1"] or actual_sha != asset["sha256"]):
            raise RuntimeError("Retained official library body differs from independent lock: " + asset["path"])
        target = out / "definition_sources" / asset["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        retained.append({"source_asset": asset["path"], "path": str(target), "sha256": actual_sha,
                         "git_blob_sha1": git_sha, "bytes": len(content)})
    return retained


def command(argv: list, log: Path, timeout: int, env: dict | None = None, cwd: Path | None = None) -> dict:
    return run_logged_command(argv, log, timeout=timeout, env=env, cwd=cwd).receipt()


def read_log(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def translation_records(text: str, marker: str) -> list[dict]:
    return [dict(re.findall(r"(\w+)=(\S+)", line)) for line in text.splitlines()
            if line.startswith(marker + " ")]


def source_identity_matches(expected: dict, actual: dict, prefix: str) -> bool:
    try:
        observed_path = Path(bytes.fromhex(actual[prefix + "_uri_hex"]).decode("utf-8")).resolve()
        return (observed_path == Path(expected["source_uri"]).resolve() and
                actual[prefix + "_sha256"] == expected["semantic_sha256"] and
                actual[prefix + "_document_sha256"] == expected["document_sha256"])
    except (KeyError, ValueError, UnicodeError, OSError):
        return False


def node_source_verified(expected: dict, actual: dict) -> bool:
    definition = expected.get("expected_definition", {})
    if (actual.get("identity_schema") != "element_v1" or actual.get("resolved_identifier") != definition.get("name") or
            not source_identity_matches(definition, actual, "definition")):
        return False
    kind = actual.get("implementation_kind")
    if kind == "native_builtin":
        return (not expected.get("custom_implementations") and
                all(actual.get(field) == "none" for field in ("implementation", "implementation_uri_hex",
                    "implementation_sha256", "implementation_document_sha256")))
    return kind in ("nodegraph", "inline_struct") and any(
        actual.get("implementation") == candidate["name"] and source_identity_matches(candidate, actual, "implementation")
        for candidate in expected.get("expected_implementations", []))


def verify_document_scopes(authored: dict, lock: dict) -> None:
    if (lock.get("revision") != REVISION or lock.get("identity_schema") != "element_v1" or
            hashlib.sha256(canonical(lock["documents"])).hexdigest() != lock.get("scopes_sha256")):
        raise RuntimeError("Independent custom declaration scope lock is invalid")
    expected = {document["id"]: document["declarations"] for document in lock["documents"]}
    if set(expected) != {document["id"] for document in authored["inventory"]["documents"]}:
        raise RuntimeError("Custom declaration lock omits original corpus documents")
    processes = authored.get("authoring_processes", [])
    if [process["document"] for process in processes] != list(expected):
        raise RuntimeError("Every corpus document requires its own fresh native authoring process")
    for process in processes:
        command = process["command"]
        if command["returncode"] != 0 or command["timed_out"] or command["cleanup"]["errors"]:
            raise RuntimeError("Native isolated document authoring did not finish cleanly")
    fields = ("category", "name", "node_def", "target", "source_asset", "semantic_sha256")
    for element in authored["inventory"]["renderables"]:
        scope = element["custom_library"]
        observed = [{key: declaration[key] for key in fields} for declaration in scope["declarations"]]
        if (element.get("authoring_process_scope_verified") is not True or
                observed != expected[element["document"]] or sha(Path(scope["path"])) != scope["sha256"]):
            raise RuntimeError("Actual custom scope differs from independently locked source declarations: " + element["id"])


def verify_translation(element: dict, actual: dict) -> dict:
    material = element["usd_material_path"]
    nodes = [node for node in actual.get("nodes", []) if node.get("material") == material]
    expected = {(node["path"], node["identifier"]) for node in element["expected_nodes"]}
    observed = {(node.get("node"), node.get("identifier")) for node in nodes}
    expected_by_identity = {(node["path"], node["identifier"]): node for node in element["expected_nodes"]}
    provenance = bool(nodes) and all(node_source_verified(
        expected_by_identity.get((node.get("node"), node.get("identifier")), {}), node) for node in nodes)
    evaluated = bool(nodes) and all(node.get("phase") == "translation" and
        node.get("evaluation") in ("eval", "closure_composition") and
        ((node.get("representation") == "constant" and node.get("native_reachable") == "0") or
         (node.get("representation") in ("native", "geometric_default") and node.get("native_reachable") == "1"))
        for node in nodes)
    expected_edges = {tuple(edge[name] for name in ("from", "output", "to", "input"))
                      for edge in element.get("expected_edges", [])}
    observed_edges = {tuple(edge.get(name) for name in ("from", "output", "to", "input"))
                      for edge in actual.get("edges", []) if edge.get("material") == material and
                      edge.get("phase") == "translation"}
    expected_terminals = {tuple(terminal[name] for name in ("terminal", "node", "output"))
                          for terminal in element.get("expected_terminals", [])}
    observed_terminals = {tuple(terminal.get(name) for name in ("terminal", "node", "output"))
                          for terminal in actual.get("terminals", []) if terminal.get("material") == material and
                          terminal.get("phase") == "translation"}
    source = element.get("source_contract", {})
    source_verified = all(source.get(field) is True for field in ("verified", "edges_verified", "literals_verified", "selections_verified", "geometric_defaults_verified", "units_verified", "colorspaces_verified"))
    assets_verified = (element.get("asset_contract", {}).get("verified") is True and
                       element.get("custom_library", {}).get("asset_contract", {}).get("verified") is True)
    result = {"source_verified": source_verified, "identities_match": bool(expected) and expected == observed,
              "asset_bindings_verified": assets_verified,
              "definition_provenance_verified": provenance,
              "actual_evaluation_verified": evaluated, "edges_match": expected_edges == observed_edges,
              "terminals_match": bool(expected_terminals) and expected_terminals == observed_terminals,
              "expected_edges": element.get("expected_edges", []),
              "expected_terminals": element.get("expected_terminals", [])}
    result["pass"] = all(result[field] for field in ("source_verified", "identities_match",
        "actual_evaluation_verified", "definition_provenance_verified", "asset_bindings_verified", "edges_match", "terminals_match"))
    return result


def image_stats(args, image: Path, stem: Path) -> dict:
    run = command([args.oiiotool, "--stats", image], stem.with_suffix(".stats.log"), 60)
    text = read_log(Path(run["log_path"]))
    values = {}
    for name in ("Avg", "Min", "Max", "NanCount", "InfCount"):
        match = re.search(rf"Stats {name}:\s*(.*)", text)
        if match:
            values[name.lower()] = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", match[1])]
    values["command"] = run
    values["finite"] = (run["returncode"] == 0 and not run["timed_out"] and
                         not run["cleanup"]["errors"] and
                         all(len(values.get(k, [])) >= 3 for k in ("avg", "min", "max")) and
                         all(math.isfinite(v) for k in ("avg", "min", "max") for v in values.get(k, [])) and
                         "nancount" in values and "infcount" in values and
                         not any(values["nancount"]) and not any(values["infcount"]))
    return values


def image_diff(args, first: Path, second: Path, log: Path) -> dict:
    run = command([args.oiiotool, "-v", first, second, "--diff"], log, 60)
    text = read_log(log)
    values = {}
    for label in ("RMS", "Max", "Mean"):
        match = re.search(rf"{label} error\s*=\s*([-+\d.eE]+)", text)
        if match:
            values[label.lower()] = float(match[1])
    values["valid"] = (run["returncode"] in (0, 1, 2) and not run["timed_out"] and
                       not run["cleanup"]["errors"] and
                       "rms" in values and all(math.isfinite(v) for v in values.values()))
    values["command"] = run
    return values


def render(args, scene: Path, output: Path, env: dict, backend: str, shading: str,
           *, karma: bool = False) -> dict:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    log = output.with_suffix(".log")
    argv = [args.husk, "-R", "BRAY_HdKarma" if karma else "HdCyclesPlugin", "-r", "128", "128",
            "-s", "/Render/Settings", "-o", output]
    if not karma and backend != "CPU":
        argv.append("--gpu")
    argv.append(scene)
    run = command(argv, log, args.timeout_seconds, env)
    text = read_log(log)
    active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", text)
    attested = ("BRAY_HdKarma" in text or "Karma" in text) if karma else bool(active and all(p == (backend, shading) for p in active))
    failures = [marker for marker in ("HDCYCLES_MATERIAL_REJECTED", "HDCYCLES_SHADER_FALLBACK",
                "could not be translated", "MaterialX libraries not found", "Unknown MaterialX",
                "Failed to load image", "Unable to open image", "Invalid shader", "Unhandled node type") if marker in text]
    translated = bool(re.search(r"HDCYCLES_MATERIAL_GRAPH .*translator=MaterialX\b", text))
    nodes = translation_records(text, "HDCYCLES_MATERIAL_NODE")
    data = {"command": run, "image": str(output), "log_sha256": sha(log),
            "scene_sha256": sha(scene), "attested": attested, "active_render": active,
            "translated": translated, "failures": failures, "nodes": nodes,
            "edges": translation_records(text, "HDCYCLES_MATERIAL_EDGE"),
            "terminals": translation_records(text, "HDCYCLES_MATERIAL_TERMINAL")}
    if output.is_file():
        data["image_sha256"] = sha(output)
        data["stats"] = image_stats(args, output, output)
    data["pass"] = (run["returncode"] == 0 and not run["timed_out"] and attested and
                    not run["cleanup"]["errors"] and
                    output.is_file() and data.get("stats", {}).get("finite", False) and not failures)
    return data


def verified_corpus(args) -> dict:
    lock_path = ROOT / "tests/fixtures/materialx/official_1_39_3_manifest.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if lock["revision"] != REVISION:
        raise RuntimeError("Unreviewed official corpus revision")
    actual = []
    for asset in lock["assets"]:
        path = args.corpus_dir / asset["path"]
        if not path.is_file():
            raise RuntimeError("Official corpus asset missing or modified: " + asset["path"])
        payload = path.read_bytes()
        git_blob = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
        if len(payload) != asset["bytes"] or git_blob != asset["git_blob_sha1"]:
            raise RuntimeError("Official corpus Git blob mismatch: " + asset["path"])
        actual.append(dict(asset, sha256=hashlib.sha256(payload).hexdigest()))
    selected = ("libraries/", "resources/Materials/TestSuite/", "resources/Geometry/", "resources/Images/", "resources/Lights/")
    files = {p.relative_to(args.corpus_dir).as_posix() for p in args.corpus_dir.rglob("*")
             if p.is_file() and p.relative_to(args.corpus_dir).as_posix().startswith(selected)}
    expected = {a["path"] for a in actual if a["path"].startswith(selected)}
    if files != expected:
        raise RuntimeError("Official corpus directory inventory differs from the independent source lock")
    descriptors = [{k: a[k] for k in ("path", "git_blob_sha1", "bytes")} for a in actual]
    if hashlib.sha256(canonical(descriptors)).hexdigest() != lock["tree_sha256"]:
        raise RuntimeError("Official corpus lock inventory hash is inconsistent")
    return dict(lock, assets=actual)


def controls(args, out: Path, env: dict) -> list:
    from gate_materialx_full_graph import scene as procedural_scene
    images, results = {}, []
    def control(name, frequency):
        source = procedural_scene("mtlx", frequency)
        if name == "invalid":
            source = source.replace("ND_noise3d_float", "ND_corpus_invalid_node_definition")
        scene = out / ("control_" + name + ".usda")
        scene.write_text(source, encoding="utf-8")
        return render(args, scene, out / ("control_" + name + ".exr"), env, "CPU", "SVM")
    for name, frequency in (("baseline", 2), ("ablation", 9)):
        images[name] = control(name, frequency)
        if not images[name]["pass"] or not images[name]["translated"]:
            return [{"name": "parameter_causality", "status": "fail", "failed_render": images[name]},
                    {"name": "invalid_nodedef_rejected", "status": "fail", "attempted": False,
                     "rejection_verified": False, "error": "Not attempted after procedural control failure"}]
    baseline, ablation = (images[n] for n in ("baseline", "ablation"))
    difference = image_diff(args, Path(baseline["image"]), Path(ablation["image"]), out / "control_parameter.diff.log") if baseline["pass"] and ablation["pass"] else {}
    results.append({"name": "parameter_causality", "status": "pass" if
                    baseline["pass"] and ablation["pass"] and baseline["translated"] and ablation["translated"] and
                    difference.get("valid") and difference.get("rms", 0) > .005 else "fail",
                    "baseline": baseline, "ablation": ablation, "difference": difference})
    if results[-1]["status"] != "pass":
        return results + [{"name": "invalid_nodedef_rejected", "status": "fail", "attempted": False,
                           "rejection_verified": False, "error": "Not attempted after parameter causality failure"}]
    invalid = control("invalid", 2)
    rejection_log = read_log(Path(invalid["command"]["log_path"]))
    invalid_command = invalid["command"]
    rejected = (isinstance(invalid_command["returncode"], int) and 1 <= invalid_command["returncode"] <= 127 and
                not invalid_command["timed_out"] and not invalid_command["cleanup"]["errors"] and
                "HDCYCLES_MATERIAL_REJECTED" in rejection_log and not invalid["pass"] and
                "ND_corpus_invalid_node_definition" in rejection_log)
    results.append({"name": "invalid_nodedef_rejected", "status": "pass" if rejected else "fail",
                    "rejection_verified": rejected, "diagnostic": "HDCYCLES_MATERIAL_REJECTED ND_corpus_invalid_node_definition",
                    "render": invalid})
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("package-dir", "out-dir", "corpus-dir", "hython", "husk", "oiiotool"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--device", choices=("CPU", "CUDA", "OPTIX", "HIP", "METAL"), required=True)
    parser.add_argument("--timeout-seconds", type=int, default=300)
    parser.add_argument("--max-relative-rms", type=float, default=.15)
    args = parser.parse_args()
    if not 1 <= args.timeout_seconds <= 600 or not 0 < args.max_relative_rms <= .15:
        parser.error("Timeout must be 1..600 seconds; relative RMS threshold must be >0 and <=.15")
    for name in ("package_dir", "corpus_dir", "hython", "husk", "oiiotool"):
        value = getattr(args, name).resolve()
        if not value.exists():
            parser.error(name + " does not exist")
        setattr(args, name, value)
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("Use a fresh output directory; stale native artifacts cannot qualify")
    receipt = {"schema": 1, "gate": "materialx_official_corpus", "status": "fail",
               "device_requested": args.device, "runs": [], "expected_case_ids": [], "executed_case_ids": [],
               "controls": [], "renderer_sha256": identities(args.package_dir),
               "kernel_sha256": identities(args.package_dir, True),
               "native_binary_sha256": {str(p): sha(p) for p in (args.hython, args.husk, args.oiiotool)},
               "gate_sha256": sha(Path(__file__)), "errors": []}
    try:
        if not receipt["renderer_sha256"] or not receipt["kernel_sha256"]:
            raise RuntimeError("Packaged native renderer or kernel identity missing")
        receipt["corpus"] = verified_corpus(args)
        author_dir = out / "authoring"
        author_env = os.environ.copy()
        author_env["PATH"] = str(args.hython.parent) + os.pathsep + author_env.get("PATH", "")
        author_env.pop("PXR_MTLX_PLUGIN_SEARCH_PATHS", None)
        author_env["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(args.corpus_dir / "libraries")
        receipt["author_source_sha256"] = sha(Path(__file__).with_name("materialx_corpus_author.py"))
        receipt["contract_source_sha256"] = sha(Path(__file__).with_name("materialx_corpus_contract.py"))
        dependencies = tuple("tests/e2e_husk/" + name for name in (
            "materialx_corpus_author.py", "materialx_corpus_contract.py", "materialx_asset_contract.py",
            "materialx_numeric_contract.py", "materialx_adapter_causality.py")) + ("tests/harness/runtime_command.py",)
        receipt["source_file_sha256"] = {name: sha(ROOT / name) for name in dependencies}
        receipt["source_dependency_artifacts"] = retain_sources(ROOT, out, receipt["source_file_sha256"])
        inventory_lock = json.loads((ROOT / "tests/fixtures/materialx/renderables_1_39_3.json").read_text(encoding="utf-8"))
        author = command([args.hython, Path(__file__).with_name("materialx_corpus_author.py"),
                          "--corpus-dir", args.corpus_dir, "--out-dir", author_dir],
                         out / "authoring.log", author_timeout_seconds(len(inventory_lock["documents"])), author_env)
        receipt["authoring_command"] = author
        authored = json.loads((author_dir / "authoring.json").read_text(encoding="utf-8"))
        receipt.update(sdk=authored["sdk"], inventory=authored["inventory"])
        receipt["authoring_processes"] = authored["authoring_processes"]
        receipt["native_binary_sha256"].update(authored["sdk"]["native_binary_sha256"])
        receipt["authored_sha256"] = {str(p): sha(p) for p in sorted(author_dir.rglob("*"))
                                     if p.is_file() and (p.suffix in (".usda", ".mtlx") or
                                        p.name in ("authoring.json", "document_authoring.json"))}
        if authored["identities"] != {k: inventory_lock[k] for k in ("documents", "renderables")} or receipt["inventory"]["inventory_sha256"] != inventory_lock["inventory_sha256"]:
            raise RuntimeError("Native discovered document/renderable denominator differs from independent lock")
        if authored["sdk"]["materialx_version"] != receipt["corpus"]["materialx_version"]:
            raise RuntimeError("This SDK MaterialX version has no reviewed official corpus lock")
        backends = [("CPU", "SVM"), ("CPU", "OSL")]
        if args.device != "CPU":
            backends.append((args.device, "SVM"))
        if args.device == "OPTIX":
            backends.append(("OPTIX", "OSL"))
        receipt["backends"] = [{"backend": b, "shading": s} for b, s in backends]
        for element in receipt["inventory"]["renderables"]:
            receipt["expected_case_ids"].extend(element["id"] + "@" + b + "/" + s for b, s in backends)
        if (author["returncode"] != 0 or author["timed_out"] or author["cleanup"]["errors"] or
                authored.get("source_stable") is not True or
                authored.get("author_source_sha256") != receipt["author_source_sha256"] or
                authored.get("source_file_sha256") != receipt["source_file_sha256"] or
                authored.get("contract_source_sha256") != receipt["contract_source_sha256"] or
                any(d["status"] != "pass" for d in receipt["inventory"]["documents"]) or
                any(r["status"] != "pass" for r in receipt["inventory"]["renderables"])):
            raise RuntimeError("Native authoring failed; render matrix was not dispatched. " + authored.get("fail_fast_reason", ""))
        scope_lock_path = ROOT / "tests/fixtures/materialx/custom_scopes_1_39_3.json"
        scope_lock = json.loads(scope_lock_path.read_text(encoding="utf-8"))
        verify_document_scopes(authored, scope_lock)
        receipt["scope_lock_sha256"] = sha(scope_lock_path)
        receipt["scopes_sha256"] = scope_lock["scopes_sha256"]
        library_lock_path = ROOT / "tests/fixtures/materialx/library_declarations_1_39_3.json"
        library_lock = json.loads(library_lock_path.read_text(encoding="utf-8"))
        verify_library_declarations(receipt["inventory"]["renderables"], receipt["corpus"], library_lock)
        receipt["definition_source_artifacts"] = retain_library_sources(args.corpus_dir, out, library_lock)
        receipt.update(library_lock_sha256=sha(library_lock_path),
                       library_declarations_sha256=library_lock["declarations_sha256"],
                       library_declarations_verified=True)
        karma_env = make_env(args.package_dir, out / "preferences/karma", device="CPU")
        karma_env.pop("PXR_MTLX_PLUGIN_SEARCH_PATHS", None)
        karma_env["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(args.corpus_dir / "libraries")
        cpu_env = make_env(args.package_dir, out / "preferences/control", device="CPU")
        cpu_env.update(CYCLES_USE_OSL="0", HDCYCLES_MATERIAL_DIAGNOSTICS="1")
        cpu_env.pop("PXR_MTLX_PLUGIN_SEARCH_PATHS", None)
        cpu_env["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(args.corpus_dir / "libraries")
        receipt["controls"] = controls(args, out, cpu_env)
        if any(control["status"] != "pass" for control in receipt["controls"]):
            raise RuntimeError("Native causal/rejection control failed; corpus renders were not dispatched")
        for element in receipt["inventory"]["renderables"]:
            case_dir = out / "renders" / hashlib.sha256(element["id"].encode()).hexdigest()[:20]
            case_dir.mkdir(parents=True, exist_ok=True)
            karma = None
            if element["status"] == "pass":
                scope = element["custom_library"]
                if element.get("authoring_process_scope_verified") is not True or sha(Path(scope["path"])) != scope["sha256"]:
                    raise RuntimeError("Isolated custom declaration/implementation scope changed")
                karma_env["PXR_MTLX_PLUGIN_SEARCH_PATHS"] = scope["directory"]
                reference = element.get("karma_reference", element)
                if sha(Path(reference["scene"])) != reference["scene_sha256"]:
                    raise RuntimeError("Karma reference scene changed after native authoring")
                karma = render(args, Path(reference["scene"]), case_dir / "karma.exr", karma_env, "CPU", "SVM", karma=True)
                karma["reference_lowering"] = reference.get("lowering")
                if not karma["pass"]:
                    receipt["failed_reference"] = {"renderable_id": element["id"], "karma": karma}
                    raise RuntimeError("Karma reference failed: " + element["id"])
            for backend, shading in backends:
                identifier = element["id"] + "@" + backend + "/" + shading
                run = {"id": identifier, "renderable_id": element["id"], "backend": backend,
                       "shading": shading, "status": "fail", "checks": [], "karma": karma}
                receipt["runs"].append(run)
                values = {name: False for name in CHECKS}
                if element["status"] != "pass":
                    run["error"] = element["error"]
                else:
                    env = make_env(args.package_dir, out / ("preferences/" + backend + "_" + shading), device=backend)
                    env.update(CYCLES_USE_OSL="1" if shading == "OSL" else "0",
                               CYCLES_OPTIX_OSL="1" if backend == "OPTIX" and shading == "OSL" else "0",
                               HDCYCLES_MATERIAL_DIAGNOSTICS="1")
                    env["PXR_MTLX_PLUGIN_SEARCH_PATHS"] = element["custom_library"]["directory"]
                    env["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(args.corpus_dir / "libraries")
                    actual = render(args, Path(element["scene"]), case_dir / (backend + "_" + shading + ".exr"), env, backend, shading)
                    receipt["executed_case_ids"].append(identifier)
                    run["actual"] = actual
                    values["native_renderer"] = (actual["attested"] and actual["command"]["returncode"] == 0 and
                                                  not actual["command"]["timed_out"] and not actual["command"]["cleanup"]["errors"])
                    values["finite_image"] = actual.get("stats", {}).get("finite", False)
                    values["materialx_translation"] = actual["translated"] and not actual["failures"]
                    run["translation_evidence"] = verify_translation(element, actual)
                    values["node_identity"] = run["translation_evidence"]["pass"]
                    run["expected_nodes"] = element["expected_nodes"]
                    if actual["pass"] and karma and karma["pass"]:
                        difference = image_diff(args, Path(actual["image"]), Path(karma["image"]), case_dir / (backend + "_" + shading + ".diff.log"))
                        scale = max(.05, max(abs(v) for v in karma["stats"]["avg"][:3]))
                        relative = difference.get("rms", math.inf) / scale
                        run.update(difference=difference, relative_rms=relative if math.isfinite(relative) else None,
                                   reference_scale=scale, max_relative_rms=args.max_relative_rms)
                        values["karma_comparison"] = difference.get("valid", False) and relative <= args.max_relative_rms
                run["checks"] = [{"name": name, "status": "pass" if passed else "fail"} for name, passed in values.items()]
                run["status"] = "pass" if all(values.values()) else "fail"
                (out / "materialx_corpus_runtime.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
                print(identifier + ": " + run["status"], flush=True)
                if run["status"] != "pass":
                    raise RuntimeError("Native corpus case failed: " + identifier)
        complete = (author["returncode"] == 0 and not author["timed_out"] and
                    receipt["expected_case_ids"] and sorted(receipt["executed_case_ids"]) == sorted(receipt["expected_case_ids"]) and
                    all(d["status"] == "pass" for d in receipt["inventory"]["documents"]) and
                    all(r["status"] == "pass" for r in receipt["inventory"]["renderables"]) and
                    all(r["status"] == "pass" for r in receipt["runs"]) and
                    all(c["status"] == "pass" for c in receipt["controls"]))
        receipt["status"] = "pass" if complete else "fail"
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        receipt["errors"].append(str(error))
    receipt["artifact_stable"] = (receipt["renderer_sha256"] == identities(args.package_dir) and
                                  all(sha(ROOT / name) == value for name, value in receipt.get("source_file_sha256", {}).items()) and
                                  receipt["kernel_sha256"] == identities(args.package_dir, True) and
                                  all(Path(p).is_file() and sha(Path(p)) == value for p, value in receipt["native_binary_sha256"].items()) and
                                  all(Path(p).is_file() and sha(Path(p)) == value for p, value in receipt.get("authored_sha256", {}).items()) and
                                  all((args.corpus_dir / a["path"]).is_file() and sha(args.corpus_dir / a["path"]) == a["sha256"]
                                      for a in receipt.get("corpus", {}).get("assets", [])))
    if not receipt["artifact_stable"]:
        receipt["status"] = "fail"
    (out / "materialx_corpus_runtime.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": receipt["status"], "runs": len(receipt["runs"]), "errors": receipt["errors"]}), flush=True)
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
