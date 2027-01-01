# SPDX-License-Identifier: Apache-2.0
"""Synthetic controls for complete original-operand native adapter receipts."""
from copy import deepcopy
import hashlib
import json
import importlib.util
from pathlib import Path
import sys
import struct

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import materialx_adapter_qualification as adapter


def library_asset_fixture():
    content = b'<materialx><nodedef name="ND_original" type="color3"/></materialx>'
    return content, {"path": "libraries/synthetic.mtlx", "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                     "git_blob_sha1": hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()}


def library_lock_fixture(corpus):
    _, asset = library_asset_fixture()
    declarations = [{"category": "nodedef", "name": "ND_original", "node_def": "", "target": "",
                     "source_asset": asset["path"], "semantic_sha256": "a" * 64}]
    digest = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"identity_schema": "element_v1", "revision": corpus["revision"], "materialx_version": corpus["materialx_version"],
            "corpus_tree_sha256": corpus["tree_sha256"], "assets": [asset], "declarations": declarations,
            "assets_sha256": digest([asset]), "declarations_sha256": digest(declarations),
            "unit_scales": [], "node_units": [], "unit_scales_sha256": digest([]), "node_units_sha256": digest([])}


def original_xml(value):
    return ('<materialx><ifgreater name="original"><input name="in1" value="' + value + '"/></ifgreater></materialx>').encode()


def synthetic_exr(values, width=1, height=1):
    """An explicit constant FLOAT RGBA scanline EXR for pure decoder controls."""
    def attribute(name, kind, value):
        return name.encode() + b"\0" + kind.encode() + b"\0" + struct.pack("<I", len(value)) + value
    channel_list = b"".join(name.encode() + b"\0" + struct.pack("<iB3xii", 2, 0, 1, 1) for name in ("R", "G", "B", "A")) + b"\0"
    header = struct.pack("<II", 20000630, 2) + attribute("channels", "chlist", channel_list)
    header += attribute("compression", "compression", b"\0") + attribute("dataWindow", "box2i", struct.pack("<4i", 0, 0, width - 1, height - 1)) + b"\0"
    chunk_size = 8 + width * 16
    offsets = struct.pack("<" + "Q" * height, *(len(header) + height * 8 + row * chunk_size for row in range(height)))
    pixels = b"".join(struct.pack("<" + "f" * width, *([value] * width)) for value in values)
    return header + offsets + b"".join(struct.pack("<iI", row, len(pixels)) + pixels for row in range(height))


def example(backend="OPTIX"):
    clean = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}, "log_path": "/synthetic/native.log"}
    identifier = "original.mtlx#matrix"
    selected = [{"id": identifier, "document": "original.mtlx", "element_path": "matrix", "type": "matrix33"}]
    original_sha = hashlib.sha256(original_xml(",".join(["1"] * 9))).hexdigest()
    documents = {"original.mtlx": {"sha256": original_sha}}
    scope = {"original.mtlx": []}
    variants = {}
    for variant, value, sha in (("baseline", 1., "b"), ("ablation", .25, "c")):
        variants[variant] = {"sha256": sha * 64, "native": {"scene_sha256": sha * 64,
            "usd_material_path": "/M", "source_contract": {**{key: True for key in adapter.SOURCE_FLAGS},
                "authored_paths": {"original": "/M/original"}},
            "independent_check": {"reachable_original_nodes": {"original": "/M/original"}, "selected_value": [value] * 9},
            "authoring_process_scope_verified": True,
            "asset_contract": {"verified": True},
            "custom_library": {"declarations": [], "sha256": "d" * 64, "source_document_sha256": original_sha,
                "declarations_sha256": hashlib.sha256(b"[]").hexdigest(), "asset_contract": {"verified": True}},
            "authoring_scope": {"mode": "identical_empty_custom_scope_batch", "document": "original.mtlx", "source_pid": 42,
                "scope_lock_sha256": "f" * 64, "declarations_sha256": hashlib.sha256(b"[]").hexdigest()}}}
    source = {"id": identifier, "type": "matrix33", "source_sha256": original_sha, "selected_output": "matrix",
        "perturbation": {"node": "original", "category": "ifgreater", "input": "in1", "before": ",".join(["1"] * 9),
                         "after": ",".join([".25"] * 9)}, "variants": variants}
    results = {}
    for name, (device, shading) in adapter.delegates(backend).items():
        runs = {}
        for variant in ("baseline", "repeat", "ablation"):
            scene = variants["baseline" if variant == "repeat" else variant]["native"]
            runs[variant] = {"pass": True, "command": deepcopy(clean), "attested": True,
                "failures": [], "image_sha256": "e" * 64, "log_sha256": "f" * 64, "scene_sha256": scene["scene_sha256"],
                "stats": {"finite": True, "command": deepcopy(clean), "avg": [.1] * 3, "min": [0.] * 3, "max": [1.] * 3,
                          "nancount": [0] * 3, "infcount": [0] * 3},
                "active_render": [[device, shading]], "translated": True, "original_source_verified": True,
                "translation_evidence": {key: True for key in adapter.TRANSLATION_FLAGS}}
        results[name] = {"backend": device, "shading": shading, "pass": True, "runs": runs,
            "noise": {"valid": True, "rms": .001, "command": deepcopy(clean)},
            "signal": {"valid": True, "rms": .01, "command": deepcopy(clean)}, "minimum_rms": .005}
        if name != "karma":
            results[name]["karma_comparisons"] = {variant: {"difference": {"valid": True, "rms": 0., "command": deepcopy(clean)},
                "reference_scale": .3, "relative_rms": 0., "max_relative_rms": .15} for variant in ("baseline", "ablation")}
    data = {"status": "pass", "device": backend, "errors": [], "authoring": deepcopy(clean),
        "renderer_sha256": {"synthetic/hdCycles.dll": "a" * 64}, "kernel_sha256": {"kernel": "b" * 64},
        "husk_sha256": "c" * 64, "gate_sha256": "d" * 64,
        "cases": [{"id": identifier, "status": "pass", "source": source, "delegates": results}]}
    return data, selected, documents, scope


@pytest.mark.parametrize("backend", ["CUDA", "OPTIX", "HIP", "METAL"])
def test_every_native_delegate_and_original_operand_is_required(backend):
    data, selected, documents, scopes = example(backend)
    assert not adapter.receipt_errors(data, backend)
    assert not adapter.lock_errors(data, selected, documents, scopes)
    data["cases"][0]["delegates"].pop("cycles_CPU_OSL")
    assert adapter.receipt_errors(data, backend)


@pytest.mark.parametrize("mutation", [
    lambda data: data["cases"][0]["delegates"]["cycles_OPTIX_OSL"]["runs"]["ablation"].update(active_render=[["CPU", "OSL"]]),
    lambda data: data["cases"][0]["delegates"]["cycles_CPU_OSL"]["runs"]["repeat"]["command"].update(timed_out=True),
    lambda data: data["cases"][0]["delegates"]["karma"]["runs"]["baseline"]["stats"].update(nancount=[1, 0, 0]),
    lambda data: data["cases"][0]["delegates"]["cycles_CPU_SVM"]["runs"]["baseline"]["translation_evidence"].update(definition_provenance_verified=False),
    lambda data: data["cases"][0]["delegates"]["karma"]["noise"].update(rms=.01),
])
def test_backend_timeout_nonfinite_provenance_and_noise_only_controls_fail(mutation):
    data, _, _, _ = example()
    mutation(data)
    assert adapter.receipt_errors(data, "OPTIX")


@pytest.mark.parametrize("mutation", [
    lambda source: source.update(source_sha256="e" * 64),
    lambda source: source["variants"]["ablation"]["native"]["independent_check"].update(selected_value=[1.] * 9),
    lambda source: source["variants"]["baseline"]["native"]["source_contract"].update(selections_verified=False),
    lambda source: source["variants"]["baseline"]["native"]["source_contract"].update(geometric_defaults_verified=False),
    lambda source: source["variants"]["baseline"]["native"]["source_contract"].update(units_verified=False),
    lambda source: source["variants"]["baseline"]["native"]["source_contract"].update(colorspaces_verified=False),
    lambda source: source["variants"]["baseline"]["native"]["asset_contract"].update(verified=False),
    lambda source: source["variants"]["baseline"]["native"]["custom_library"].update(declarations=[dict.fromkeys(
        ("category", "name", "node_def", "target", "source_asset", "semantic_sha256"), "wrong_scope")]),
    lambda source: source["variants"]["ablation"].update(sha256=source["variants"]["baseline"]["sha256"]),
])
def test_wrong_original_document_operand_selection_scope_and_identical_sources_fail(mutation):
    data, selected, documents, scopes = example()
    mutation(data["cases"][0]["source"])
    assert adapter.lock_errors(data, selected, documents, scopes)


def retained_fixture(directory, backend="OPTIX"):
    data = example(backend)[0]
    case = data["cases"][0]
    prefix = hashlib.sha256(case["id"].encode()).hexdigest()[:20]
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return hashlib.sha256(content).hexdigest()
    for variant, entry in case["source"]["variants"].items():
        base = directory / "authoring" / prefix
        native = entry["native"]
        entry["document"] = str(base / (variant + ".mtlx"))
        value = case["source"]["perturbation"]["before" if variant == "baseline" else "after"]
        entry["sha256"] = write(Path(entry["document"]), original_xml(value))
        native["scene"] = str(base / variant / "scene.usda")
        native["scene_sha256"] = write(Path(native["scene"]), (variant + " USD").encode())
        native["custom_library"]["path"] = str(base / variant / "libraries/corpus_definitions.mtlx")
        native["custom_library"]["sha256"] = write(Path(native["custom_library"]["path"]), b"empty scope")
        library_content, library_asset = library_asset_fixture()
        origin = str(base / "official" / library_asset["path"])
        native["expected_nodes"] = [{"path": "/M/original", "identifier": "ND_original", "expected_definition": {
            "name": "ND_original", "source_uri": origin, "semantic_sha256": "a" * 64, "document_sha256": library_asset["sha256"]}}]
        native["expected_edges"] = []
        native["expected_terminals"] = [{"terminal": "surface", "node": "/M/original", "output": "out"}]
    original = directory / "authoring" / prefix / "original_source.mtlx"
    case["source"]["source_sha256"] = write(original, Path(case["source"]["variants"]["baseline"]["document"]).read_bytes())
    case["source"]["original_source_artifact"] = str(original)
    library_path = directory / "authoring" / prefix / "definition_sources" / library_asset["path"]
    write(library_path, library_content)
    case["source"]["definition_source_artifacts"] = [dict(library_asset, source_asset=library_asset["path"], path=str(library_path))]
    for name, result in case["delegates"].items():
        for variant, run in result["runs"].items():
            native = case["source"]["variants"]["baseline" if variant == "repeat" else variant]["native"]
            origin = native["expected_nodes"][0]["expected_definition"]["source_uri"]
            actual = {"nodes": [{"material": "/M", "node": "/M/original", "identifier": "ND_original",
                "phase": "translation", "evaluation": "eval", "representation": "native", "native_reachable": "1",
                "resolved_identifier": "ND_original", "identity_schema": "element_v1", "definition_uri_hex": origin.encode().hex(),
                "definition_sha256": "a" * 64, "definition_document_sha256": library_asset["sha256"],
                "implementation_kind": "native_builtin", "implementation": "none", "implementation_uri_hex": "none",
                "implementation_sha256": "none", "implementation_document_sha256": "none"}], "edges": [],
                "terminals": [dict(native["expected_terminals"][0], material="/M", phase="translation")]}
            lines = ["HDCYCLES_ACTIVE_RENDER backend=" + result["backend"] + " shading=" + result["shading"],
                     "HDCYCLES_MATERIAL_GRAPH material=/M translator=MaterialX"]
            if name == "karma":
                lines.append("Karma independent renderer host fixture")
            for field, marker in (("nodes", "NODE"), ("edges", "EDGE"), ("terminals", "TERMINAL")):
                lines.extend("HDCYCLES_MATERIAL_" + marker + " " + " ".join(key + "=" + value for key, value in item.items()) for item in actual[field])
            log = directory / prefix / (name + "_" + variant + ".log")
            run["command"]["log_path"] = str(log)
            run["log_sha256"] = write(log, "\n".join(lines).encode())
            run["image"] = str(log.with_suffix(".exr"))
            run["command"]["command"] = ["husk", "-o", run["image"], native["scene"]]
            value = .1 + {"baseline": 0., "repeat": .001, "ablation": .02}[variant]
            run["image_sha256"] = write(Path(run["image"]), synthetic_exr([value, .2, .3, 1.]))
            pixels = adapter.read_exr(Path(run["image"]))
            run["stats"].update(avg=pixels.stats()["Avg"], min=pixels.values, max=pixels.values, nancount=[0] * 4, infcount=[0] * 4)
            run["scene_sha256"] = native["scene_sha256"]
            run.update(actual)
            run["translation_evidence"] = adapter.translation_checker()(native, actual)
            stats_log = log.with_suffix(".stats.log")
            write(stats_log, "\n".join("Stats " + label + ": " + " ".join(str(value) for value in run["stats"][label.lower()])
                for label in ("Avg", "Min", "Max", "NanCount", "InfCount")).encode())
            run["stats"]["command"]["log_path"] = str(stats_log)
            run["stats"]["command"]["command"] = ["oiiotool", "--stats", run["image"]]
        for kind in ("noise", "signal"):
            first = adapter.read_exr(Path(result["runs"]["baseline"]["image"]))
            second = adapter.read_exr(Path(result["runs"]["repeat" if kind == "noise" else "ablation"]["image"]))
            result[kind]["rms"] = adapter.rms(first, second)
            path = directory / prefix / (name + "_" + kind + ".log")
            write(path, ("RMS error = " + str(result[kind]["rms"])).encode())
            result[kind]["command"]["log_path"] = str(path)
            result[kind]["command"]["command"] = ["oiiotool", "-v", result["runs"]["baseline"]["image"],
                result["runs"]["repeat" if kind == "noise" else "ablation"]["image"], "--diff"]
        result["minimum_rms"] = max(.005, 3 * result["noise"]["rms"])
    for name, result in case["delegates"].items():
        if name == "karma":
            continue
        for variant, comparison in result["karma_comparisons"].items():
            comparison["difference"]["command"]["command"] = ["oiiotool", "-v", result["runs"][variant]["image"],
                case["delegates"]["karma"]["runs"][variant]["image"], "--diff"]
    return data


def test_retained_translation_source_and_causal_image_logs_are_rechecked(tmp_path):
    data = retained_fixture(tmp_path)
    assert not adapter.artifact_errors(data, tmp_path)
    run = data["cases"][0]["delegates"]["cycles_CPU_OSL"]["runs"]["ablation"]
    path = Path(run["command"]["log_path"])
    path.write_text(path.read_text().replace("native_reachable=1", "native_reachable=0"))
    run["log_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert adapter.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("artifact", ["stats", "difference", "operand"])
def test_retained_native_evidence_cannot_be_replaced_by_pass_flags(tmp_path, artifact):
    data = retained_fixture(tmp_path)
    case = data["cases"][0]
    result = case["delegates"]["cycles_CPU_SVM"]
    if artifact == "stats":
        path = Path(result["runs"]["baseline"]["stats"]["command"]["log_path"])
        path.write_text(path.read_text().replace("Stats NanCount: 0 0 0", "Stats NanCount: 1 0 0"))
    elif artifact == "difference":
        Path(result["signal"]["command"]["log_path"]).write_text("RMS error = 0.0")
    else:
        entry = case["source"]["variants"]["ablation"]
        path = Path(entry["document"])
        path.write_text(path.read_text().replace('.25', '1'))
        entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert adapter.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("replacement", [b"unreadable EXR substitution", synthetic_exr([.1, .2, .3, 1.])])
def test_identical_or_unreadable_rehashed_images_cannot_keep_old_causal_statistics(tmp_path, replacement):
    data = retained_fixture(tmp_path)
    for delegate in data["cases"][0]["delegates"].values():
        for run in delegate["runs"].values():
            image = Path(run["image"])
            image.write_bytes(replacement)
            run["image_sha256"] = hashlib.sha256(replacement).hexdigest()
    assert adapter.artifact_errors(data, tmp_path)


def test_wrong_perturbed_operation_cannot_qualify_with_only_its_own_causal_signal(tmp_path):
    data = retained_fixture(tmp_path)
    result = data["cases"][0]["delegates"]["cycles_CPU_SVM"]
    run = result["runs"]["ablation"]
    path = Path(run["image"])
    path.write_bytes(synthetic_exr([.9, .2, .3, 1.]))
    run["image_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    pixels = adapter.read_exr(path)
    run["stats"].update(avg=pixels.stats()["Avg"], min=pixels.values, max=pixels.values)
    Path(run["stats"]["command"]["log_path"]).write_text("\n".join("Stats " + label + ": " + " ".join(
        str(value) for value in run["stats"][label.lower()]) for label in ("Avg", "Min", "Max", "NanCount", "InfCount")))
    signal = adapter.rms(adapter.read_exr(Path(result["runs"]["baseline"]["image"])), pixels)
    result["signal"]["rms"] = signal
    Path(result["signal"]["command"]["log_path"]).write_text("RMS error = " + str(signal))
    assert not adapter.receipt_errors(data, "OPTIX")
    assert any("independent Karma" in error for error in adapter.artifact_errors(data, tmp_path))


def test_self_consistent_foreign_library_hashes_cannot_replace_source_owned_definitions(tmp_path):
    data = retained_fixture(tmp_path)
    data["corpus"] = {"revision": "1" * 40, "materialx_version": "1.39.3", "tree_sha256": "2" * 64,
                      "assets": [library_asset_fixture()[1]]}
    lock = library_lock_fixture(data["corpus"])
    assert not adapter.library_lock_errors(data, lock)
    assert not adapter.artifact_errors(data, tmp_path, lock)
    node = data["cases"][0]["source"]["variants"]["baseline"]["native"]["expected_nodes"][0]
    node["expected_definition"]["semantic_sha256"] = "e" * 64
    assert adapter.library_lock_errors(data, lock)


def test_rehashed_foreign_library_document_is_rejected_by_independent_git_bytes(tmp_path):
    data = retained_fixture(tmp_path)
    data["corpus"] = {"revision": "1" * 40, "materialx_version": "1.39.3", "tree_sha256": "2" * 64,
                      "assets": [library_asset_fixture()[1]]}
    lock = library_lock_fixture(data["corpus"])
    entry = data["cases"][0]["source"]["definition_source_artifacts"][0]
    path = Path(entry["path"])
    path.write_bytes(b"foreign library with the same declared NodeDef name")
    content = path.read_bytes()
    entry.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                 git_blob_sha1=hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest())
    assert adapter.artifact_errors(data, tmp_path, lock)
