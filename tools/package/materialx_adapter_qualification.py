# SPDX-License-Identifier: Apache-2.0
"""Validate original-operand adapter ablations and their retained native evidence."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import struct
import zlib
import xml.etree.ElementTree as ET
from native_image_evidence import read_exr, rms

ROOT = Path(__file__).resolve().parents[2]
SOURCE_FLAGS = ("verified", "edges_verified", "literals_verified", "selections_verified", "geometric_defaults_verified", "units_verified", "colorspaces_verified")
TRANSLATION_FLAGS = ("pass", "source_verified", "identities_match", "actual_evaluation_verified",
                     "definition_provenance_verified", "asset_bindings_verified", "edges_match", "terminals_match")


def sha_valid(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def clean(command, codes=(0,)):
    return (type(command.get("returncode")) is int and command["returncode"] in codes and
            command.get("timed_out") is False and command.get("cleanup", {}).get("errors") == [])


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def normalized_path(value):
    return str(value).replace("\\", "/").casefold()


def comparison_inputs(command, first, second):
    argv = command.get("command", [])
    return len(argv) == 5 and argv[1] == "-v" and argv[-1] == "--diff" and [normalized_path(value) for value in argv[2:4]] == [normalized_path(first), normalized_path(second)]


def delegates(backend):
    result = {"karma": ("CPU", "SVM"), "cycles_CPU_SVM": ("CPU", "SVM"), "cycles_CPU_OSL": ("CPU", "OSL")}
    if backend != "CPU":
        result["cycles_" + backend + "_SVM"] = (backend, "SVM")
    if backend == "OPTIX":
        result["cycles_OPTIX_OSL"] = ("OPTIX", "OSL")
    return result


def render_valid(run, device, shading, karma=False):
    stats = run.get("stats", {})
    active = run.get("active_render", [])
    return (run.get("pass") is True and clean(run.get("command", {})) and run.get("attested") is True and
            run.get("failures") == [] and all(sha_valid(run.get(field)) for field in ("image_sha256", "log_sha256", "scene_sha256")) and
            stats.get("finite") is True and clean(stats.get("command", {})) and
            all(len(stats.get(key, [])) >= 3 and all(finite_number(value) for value in stats[key]) for key in ("avg", "min", "max")) and
            bool(stats.get("nancount")) and bool(stats.get("infcount")) and not any(stats["nancount"]) and not any(stats["infcount"]) and
            (karma or (bool(active) and all(list(pair) == [device, shading] for pair in active) and run.get("translated") is True and
             run.get("original_source_verified") is True and all(run.get("translation_evidence", {}).get(key) is True for key in TRANSLATION_FLAGS))))


def receipt_errors(data, backend):
    errors = []
    if (data.get("status") != "pass" or data.get("device") != backend or data.get("errors") != [] or
            not clean(data.get("authoring", {})) or not data.get("renderer_sha256") or not data.get("kernel_sha256") or
            not all(sha_valid(data.get(key)) for key in ("husk_sha256", "gate_sha256"))):
        errors.append("adapter native authoring, device, or artifact provenance did not pass")
    cases = data.get("cases", [])
    if not cases or len({case.get("id") for case in cases}) != len(cases):
        errors.append("adapter case denominator is empty or duplicated")
    for case in cases:
        source, results = case.get("source", {}), case.get("delegates", {})
        variants = source.get("variants", {})
        if (case.get("status") != "pass" or source.get("id") != case.get("id") or
                set(variants) != {"baseline", "ablation"} or set(results) != set(delegates(backend))):
            errors.append("adapter original case or delegate denominator differs: " + str(case.get("id")))
            continue
        for name, (device, shading) in delegates(backend).items():
            result = results[name]
            noise, signal = result.get("noise", {}), result.get("signal", {})
            threshold = max(.005, 3 * noise["rms"]) if finite_number(noise.get("rms")) else math.inf
            if (result.get("backend") != device or result.get("shading") != shading or result.get("pass") is not True or
                    set(result.get("runs", {})) != {"baseline", "repeat", "ablation"} or
                    any(not render_valid(run, device, shading, name == "karma") for run in result.get("runs", {}).values()) or
                    not all(item.get("valid") is True and finite_number(item.get("rms")) and item["rms"] >= 0 and
                            clean(item.get("command", {}), (0, 1, 2)) for item in (noise, signal)) or
                    result.get("minimum_rms") != threshold or signal.get("rms", -1) <= threshold):
                errors.append("adapter paired native image causality is incomplete: " + str(case.get("id")) + " " + name)
            if name != "karma":
                comparisons = result.get("karma_comparisons", {})
                if set(comparisons) != {"baseline", "ablation"} or any(
                        comparison.get("max_relative_rms") != .15 or not finite_number(comparison.get("relative_rms")) or
                        not 0 <= comparison["relative_rms"] <= .15 or not finite_number(comparison.get("reference_scale")) or
                        comparison["reference_scale"] < .05 or comparison.get("difference", {}).get("valid") is not True or
                        not clean(comparison.get("difference", {}).get("command", {}), (0, 1, 2)) for comparison in comparisons.values()):
                    errors.append("adapter perturbed and baseline operations lack independent Karma agreement: " + str(case.get("id")))
    return errors


def lock_errors(data, selected, documents, scopes, scope_lock_sha256=None):
    expected = {case["id"]: case for case in selected}
    if {case.get("id") for case in data["cases"]} != set(expected):
        return ["adapter cases differ from the source-owned original 19-case inventory"]
    errors = []
    source_pids = set()
    for case in data["cases"]:
        source, locked = case["source"], expected[case["id"]]
        change = source["perturbation"]
        before = [float(value.strip()) for value in change["before"].split(",")]
        after = [float(value.strip()) for value in change["after"].split(",")]
        if locked["type"] == "displacementshader":
            correct = change["category"] == "displacement" and change["input"] == "scale" and before == [1.] and after == [0.]
        elif change["category"] in {"ifgreater", "ifequal", "ifgreatereq"}:
            size = 9 if locked["type"] == "matrix33" else 16
            correct = change["input"] == "in1" and before == [1.] * size and after == [.25] * size
        else:
            size = {"vector3": 3, "vector4": 4}.get(change.get("type"), 0)
            correct = size > 0 and change["category"] == "creatematrix" and change["input"] == "in1" and before == [1.] + [0.] * (size - 1) and after == [.25] + [0.] * (size - 1)
        if (source["type"] != locked["type"] or source["selected_output"] != locked["element_path"] or
                source["source_sha256"] != documents[locked["document"]]["sha256"] or not correct):
            errors.append("adapter ablation does not change the locked original operand: " + case["id"])
        variant_values = []
        for variant, wanted in (("baseline", before), ("ablation", after)):
            entry = source["variants"][variant]
            native = entry["native"]
            contract, independent = native["source_contract"], native["independent_check"]
            paths = contract["authored_paths"]
            scope = native.get("custom_library", {})
            fields = ("category", "name", "node_def", "target", "source_asset", "semantic_sha256")
            declarations = [{key: item[key] for key in fields} for item in scope.get("declarations", [])]
            author_scope = native.get("authoring_scope", {})
            source_pids.add(author_scope.get("source_pid"))
            declaration_sha = hashlib.sha256(json.dumps(declarations, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if (not sha_valid(entry["sha256"]) or not sha_valid(native["scene_sha256"]) or
                    not all(contract.get(flag) is True for flag in SOURCE_FLAGS) or
                    not independent["reachable_original_nodes"] or change["node"] not in independent["reachable_original_nodes"] or
                    independent["selected_value"] != wanted or
                    any(paths.get(node) != path for node, path in independent["reachable_original_nodes"].items()) or
                    native.get("authoring_process_scope_verified") is not True or
                    native.get("asset_contract", {}).get("verified") is not True or scope.get("asset_contract", {}).get("verified") is not True or
                    declarations != scopes[locked["document"]] or not sha_valid(scope.get("sha256")) or
                    scope.get("source_document_sha256") != documents[locked["document"]]["sha256"] or
                    (scope_lock_sha256 is not None and (declarations or
                     author_scope.get("mode") != "identical_empty_custom_scope_batch" or
                     author_scope.get("scope_lock_sha256") != scope_lock_sha256 or
                     author_scope.get("document") != locked["document"] or
                     author_scope.get("declarations_sha256") != declaration_sha or scope.get("declarations_sha256") != declaration_sha))):
                errors.append("adapter original typed USD closure or native definition scope is unverified: " + case["id"])
            if locked["type"] == "displacementshader" and (native["tessellation"]["steps"] < 2 or native["tessellation"]["scene_sha256"] != native["scene_sha256"]):
                errors.append("adapter displacement has no actual refined geometry witness: " + case["id"])
            variant_values.append((entry["sha256"], native["scene_sha256"]))
        if any(variant_values[0][index] == variant_values[1][index] for index in (0, 1)):
            errors.append("adapter original source or USD scene did not change: " + case["id"])
    if scope_lock_sha256 is not None and (len(source_pids) != 1 or not all(type(pid) is int and pid > 0 for pid in source_pids)):
        errors.append("adapter identical-empty-scope batch lacks one actual native SDK process")
    return errors


def translation_checker():
    """Load only reviewed pure verifier functions, never Python from a packet."""
    path = ROOT / "tests/e2e_husk/materialx_corpus_runtime.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    namespace = {"Path": Path}
    for name in ("source_identity_matches", "node_source_verified", "verify_translation"):
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["verify_translation"]


def library_lock_errors(data, lock):
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    corpus = data["corpus"]
    if (lock.get("identity_schema") != "element_v1" or lock.get("revision") != corpus["revision"] or
            lock.get("materialx_version") != corpus["materialx_version"] or lock.get("corpus_tree_sha256") != corpus["tree_sha256"] or
            hashlib.sha256(canonical(lock["assets"])).hexdigest() != lock["assets_sha256"] or
            hashlib.sha256(canonical(lock["declarations"])).hexdigest() != lock["declarations_sha256"]):
        return ["independent standard-library declaration lock is inconsistent"]
    observed = {asset["path"]: asset for asset in corpus["assets"]}
    assets = {asset["path"]: asset for asset in lock["assets"]}
    if any(observed.get(path) != asset for path, asset in assets.items()):
        return ["adapter actual official library assets differ from independently pinned bytes"]
    errors = []
    for case in data["cases"]:
        for variant in case["source"]["variants"].values():
            for node in variant["native"]["expected_nodes"]:
                identities = [(node["expected_definition"], {"nodedef"})] + [(identity, {"nodegraph", "implementation"}) for identity in node.get("expected_implementations", [])]
                for identity, categories in identities:
                    matching = [declaration for declaration in lock["declarations"] if declaration["category"] in categories and
                        declaration["name"] == identity["name"] and declaration["semantic_sha256"] == identity["semantic_sha256"] and
                        normalized_path(identity["source_uri"]).endswith("/" + normalized_path(declaration["source_asset"])) and
                        assets[declaration["source_asset"]]["sha256"] == identity["document_sha256"]]
                    if len(matching) != 1 or node.get("custom_definition"):
                        errors.append("adapter expected standard definition/implementation is not the independently locked official body: " + case["id"])
    source = ROOT / "tests/e2e_husk/materialx_library_contract.py"
    spec = importlib.util.spec_from_file_location("qualification_materialx_library_contract", source)
    contract = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(contract)  # Reviewed source, never packet-supplied Python.
    elements = [variant["native"] for case in data["cases"] for variant in case["source"]["variants"].values()]
    try:
        contract.verify_library_declarations(elements, corpus, lock)
    except (RuntimeError, KeyError, ValueError, TypeError) as error:
        errors.append("adapter official unit/definition contract differs: " + str(error))
    return errors


def artifact_errors(data, directory, library_lock=None):
    try:
        return _artifact_errors(data, directory, library_lock)
    except (OSError, ValueError, KeyError, TypeError, IndexError, StopIteration, ET.ParseError, struct.error, zlib.error) as error:
        return ["adapter retained native artifact is malformed or missing: " + str(error)]


def _artifact_errors(data, directory, library_lock):
    errors = []
    verify = translation_checker()
    def retained(recorded, expected):
        name = str(recorded).replace("\\", "/").rsplit("/", 1)[-1]
        files = [path for path in directory.rglob(name) if hashlib.sha256(path.read_bytes()).hexdigest() == expected]
        if len(files) != 1:
            raise ValueError("adapter retained artifact is absent or ambiguous: " + name)
        return files[0]
    for case in data["cases"]:
        source = case["source"]
        prefix = hashlib.sha256(case["id"].encode()).hexdigest()[:20]
        if library_lock is not None:
            assets = {asset["path"]: asset for asset in library_lock["assets"]}
            required = set()
            for variant in source["variants"].values():
                identities = []
                for node in variant["native"]["expected_nodes"]:
                    identities += [node["expected_definition"]] + node.get("expected_implementations", [])
                for operand in variant["native"]["source_contract"].get("literals", []):
                    identities += (operand.get("unit_conversion") or {}).get("definitions", [])
                for identity in identities:
                    matches = [path for path in assets if normalized_path(identity["source_uri"]).endswith("/" + normalized_path(path))]
                    if len(matches) != 1:
                        raise ValueError("resolved standard library identity has no unique official asset")
                    required.add(matches[0])
            retained_sources = source["definition_source_artifacts"]
            if len(retained_sources) != len(required) or {entry["source_asset"] for entry in retained_sources} != required:
                raise ValueError("retained official definition documents omit a resolved identity")
            for entry in retained_sources:
                path = directory / "authoring" / prefix / "definition_sources" / entry["source_asset"]
                if not path.resolve().is_relative_to(directory.resolve()):
                    raise ValueError("retained library document escaped packet directory")
                content = path.read_bytes()
                pinned = assets[entry["source_asset"]]
                observed_sha = hashlib.sha256(content).hexdigest()
                observed_git = hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
                if (len(content) != pinned["bytes"] or observed_git != pinned["git_blob_sha1"] or observed_sha != pinned["sha256"] or
                        any(entry[key] != value for key, value in (("bytes", len(content)), ("git_blob_sha1", observed_git), ("sha256", observed_sha)))):
                    errors.append("adapter retained official definition document bytes differ from the source-owned Git asset: " + case["id"])
        original = directory / "authoring" / prefix / "original_source.mtlx"
        if hashlib.sha256(original.read_bytes()).hexdigest() != source["source_sha256"]:
            errors.append("adapter retained original official source bytes differ: " + case["id"])
        original_xml = ET.fromstring(original.read_bytes())
        original_node = original_xml
        for part in source["perturbation"]["node"].split("/"):
            original_node = next(child for child in original_node if child.get("name") == part)
        def canonical_element(element):
            return (element.tag, sorted(element.attrib.items()), (element.text or "").strip(), [canonical_element(child) for child in element])
        normalized = []
        for variant, entry in source["variants"].items():
            path = directory / "authoring" / prefix / (variant + ".mtlx")
            scene = directory / "authoring" / prefix / variant / str(entry["native"]["scene"]).replace("\\", "/").rsplit("/", 1)[-1]
            if (hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"] or
                    hashlib.sha256(scene.read_bytes()).hexdigest() != entry["native"]["scene_sha256"]):
                errors.append("adapter retained original variant or native scene differs: " + case["id"])
            xml = ET.fromstring(path.read_bytes())
            node = xml
            for part in source["perturbation"]["node"].split("/"):
                node = next(child for child in node if child.get("name") == part)
            if variant == "baseline" and canonical_element(node) != canonical_element(original_node):
                errors.append("adapter baseline replaces the independently locked original computation: " + case["id"])
            port = next(child for child in node if child.tag == "input" and child.get("name") == source["perturbation"]["input"])
            wanted = source["perturbation"]["before" if variant == "baseline" else "after"]
            if [float(item.strip()) for item in port.get("value", "").split(",")] != [float(item.strip()) for item in wanted.split(",")]:
                errors.append("adapter retained original operand differs from the declared perturbation: " + case["id"])
            port.set("value", "__selected_original_operand__")
            normalized.append(ET.tostring(xml))
            library = entry["native"]["custom_library"]
            library_file = directory / "authoring" / prefix / variant / "libraries" / str(library["path"]).replace("\\", "/").rsplit("/", 1)[-1]
            if hashlib.sha256(library_file.read_bytes()).hexdigest() != library["sha256"]:
                errors.append("adapter retained custom definition scope differs: " + case["id"])
        if normalized[0] != normalized[1]:
            errors.append("adapter ablation changes more than the one original source operand: " + case["id"])
        decoded = {}
        for name, result in case["delegates"].items():
            images = {}
            for variant, run in result["runs"].items():
                native = source["variants"]["baseline" if variant == "repeat" else variant]["native"]
                images[variant] = read_exr(retained(run["image"], run["image_sha256"]))
                observed_means = images[variant].stats()["Avg"]
                if len(observed_means) != len(run["stats"]["avg"]) or any(abs(first - second) > max(1e-6, abs(first) * 1e-5)
                        for first, second in zip(observed_means, run["stats"]["avg"])):
                    errors.append("adapter actual EXR pixels differ from native image statistics: " + case["id"])
                text = retained(run["command"]["log_path"], run["log_sha256"]).read_text(encoding="utf-8", errors="replace")
                argv = run["command"].get("command", [])
                if (not argv or "-o" not in argv or argv[-1] != native["scene"] or
                        normalized_path(argv[argv.index("-o") + 1]) != normalized_path(run["image"])):
                    errors.append("adapter native command is not bound to the retained scene and image: " + case["id"])
                if run["scene_sha256"] != native["scene_sha256"]:
                    errors.append("adapter native scene identity differs: " + case["id"])
                stats = run["stats"]
                if [normalized_path(value) for value in stats["command"].get("command", [])[1:]] != ["--stats", normalized_path(run["image"])]:
                    errors.append("adapter statistics command inspected another image: " + case["id"])
                stats_name = str(stats["command"]["log_path"]).replace("\\", "/").rsplit("/", 1)[-1]
                stats_file = directory / prefix / stats_name
                stats_text = stats_file.read_text(errors="replace")
                for label in ("Avg", "Min", "Max", "NanCount", "InfCount"):
                    match = re.search(r"Stats " + label + r":\s*(.*)", stats_text)
                    observed = [float(value) for value in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", match[1])] if match else []
                    if observed != stats[label.lower()]:
                        errors.append("adapter retained image finiteness statistics differ: " + case["id"])
                if name != "karma":
                    actual = {field: [dict(re.findall(r"(\w+)=(\S+)", line)) for line in text.splitlines() if line.startswith(marker + " ")]
                              for field, marker in (("nodes", "HDCYCLES_MATERIAL_NODE"), ("edges", "HDCYCLES_MATERIAL_EDGE"), ("terminals", "HDCYCLES_MATERIAL_TERMINAL"))}
                    if (any(actual[field] != run[field] for field in actual) or verify(native, actual) != run["translation_evidence"] or
                            not verify(native, actual)["pass"] or not re.search(r"HDCYCLES_MATERIAL_GRAPH .*translator=MaterialX\b", text) or
                            re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", text) != [tuple(pair) for pair in run["active_render"]]):
                        errors.append("adapter retained native translation/backend trace differs: " + case["id"] + " " + name)
                elif "Karma" not in text and "BRAY_HdKarma" not in text:
                    errors.append("adapter retained independent Karma renderer attestation is absent: " + case["id"])
            for kind in ("noise", "signal"):
                difference = result[kind]
                if not comparison_inputs(difference["command"], result["runs"]["baseline"]["image"], result["runs"]["repeat" if kind == "noise" else "ablation"]["image"]):
                    errors.append("adapter causal comparison command inspected other images: " + case["id"])
                observed_rms = rms(images["baseline"], images["repeat" if kind == "noise" else "ablation"])
                if abs(observed_rms - difference["rms"]) > max(1e-6, observed_rms * 1e-4):
                    errors.append("adapter actual EXR pixel difference differs from native comparison: " + case["id"])
                text = (directory / prefix / (name + "_" + kind + ".log")).read_text(errors="replace")
                match = re.search(r"RMS error\s*=\s*([-+\d.eE]+)", text)
                if not match or float(match[1]) != difference["rms"]:
                    errors.append("adapter retained causal image difference differs: " + case["id"])
            if rms(images["baseline"], images["ablation"]) <= max(.005, 3 * rms(images["baseline"], images["repeat"])):
                errors.append("adapter actual EXR pixels have no original-operand signal above repeat noise: " + case["id"])
            decoded[name] = images
        karma = decoded["karma"]
        for name, result in case["delegates"].items():
            if name == "karma":
                continue
            for variant in ("baseline", "ablation"):
                comparison = result["karma_comparisons"][variant]
                difference = comparison["difference"]
                actual_rms = rms(decoded[name][variant], karma[variant])
                scale = max(.05, max(abs(value) for value in karma[variant].stats()["Avg"][:3]))
                if (actual_rms / scale > .15 or abs(actual_rms - difference["rms"]) > max(1e-6, actual_rms * 1e-4) or
                        abs(comparison["reference_scale"] - scale) > max(1e-6, scale * 1e-5) or
                        not comparison_inputs(difference["command"], result["runs"][variant]["image"], case["delegates"]["karma"]["runs"][variant]["image"])):
                    errors.append("adapter actual original-operand operation differs from independent Karma: " + case["id"] + " " + name + " " + variant)
    return errors
