# SPDX-License-Identifier: Apache-2.0
"""Replay full-corpus source identity and actual retained image evidence."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import struct
import zlib

from materialx_adapter_qualification import SOURCE_FLAGS, TRANSLATION_FLAGS, translation_checker, normalized_path
from native_image_evidence import read_exr, rms
from materialx_reference_qualification import reference_errors
from materialx_source_evidence import literal_checker, literal_errors

ROOT = Path(__file__).resolve().parents[2]


def clean(command, allowed=(0,)):
    return (type(command.get("returncode")) is int and command["returncode"] in allowed and
            command.get("timed_out") is False and command.get("cleanup", {}).get("errors") == [])


def contract_errors(data, scopes, library):
    try:
        errors = []
        elements = data["inventory"]["renderables"]
        documents = {item["id"]: item["declarations"] for item in scopes["documents"]}
        processes = data["authoring_processes"]
        if ([item["document"] for item in processes] != list(documents) or
                not all(clean(item["command"]) for item in processes) or not clean(data["authoring_command"])):
            errors.append("corpus source documents were not authored in the complete isolated native process sequence")
        fields = ("category", "name", "node_def", "target", "source_asset", "semantic_sha256")
        references = []
        verify_literal = literal_checker()
        original_assets = {item["path"]: item for item in data["corpus"]["assets"]}
        for element in elements:
            custom = element["custom_library"]
            errors.extend(literal_errors(element, verify_literal))
            if (element.get("authoring_process_scope_verified") is not True or
                    any(element.get("source_contract", {}).get(field) is not True for field in SOURCE_FLAGS) or
                    element.get("asset_contract", {}).get("verified") is not True or
                    custom.get("asset_contract", {}).get("verified") is not True or
                    [{key: item[key] for key in fields} for item in custom["declarations"]] != documents[element["document"]]):
                errors.append("corpus original source semantics or independently locked custom scope differs: " + element["id"])
            if "karma_reference" in element:
                reference = element["karma_reference"]
                errors.extend(reference_errors(element, original_assets[element["document"]]["sha256"], documents[element["document"]]))
                reference_custom = reference["custom_library"]
                if (reference.get("asset_contract", {}).get("verified") is not True or
                        reference_custom.get("asset_contract", {}).get("verified") is not True or
                        reference.get("authoring_process_scope_verified") is not True or
                        [{key: item[key] for key in fields} for item in reference_custom["declarations"]] != documents[element["document"]]):
                    errors.append("Karma reference asset/custom scope differs from independently locked original source: " + element["id"])
                errors.extend(literal_errors(reference, verify_literal))
                references.append(reference)
            if element.get("type") in {"vector4", "color4"} and element.get("display_adapter") != "four_component_panels":
                errors.append("corpus four-component output drops its W/alpha display witness: " + element["id"])
        spec = importlib.util.spec_from_file_location("corpus_official_library_contract", ROOT / "tests/e2e_husk/materialx_library_contract.py")
        contract = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(contract)  # Reviewed source only; never receipt-supplied code.
        contract.verify_library_declarations(elements + references, data["corpus"], library)
        for run in data["runs"]:
            if any(run.get("translation_evidence", {}).get(field) is not True for field in TRANSLATION_FLAGS):
                errors.append("corpus actual native translation identity is incomplete: " + run["id"])
        return errors
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as error:
        return ["corpus retained source contract is malformed or incomplete: " + str(error)]


def artifact_errors(data, directory, library):
    try:
        return _artifact_errors(data, Path(directory), library)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, IndexError, struct.error, zlib.error) as error:
        return ["corpus retained native evidence is malformed or missing: " + str(error)]


def _artifact_errors(data, directory, library):
    errors = []
    directory = directory.resolve()
    by_name = {}
    for path in directory.rglob("*"):
        if path.is_file():
            by_name.setdefault(path.name, []).append(path)
    def retained(recorded, expected):
        text = str(recorded).replace("\\", "/")
        candidates = []
        for marker in ("/shards/", "/renders/", "/authoring/", "/controls/", "/definition_sources/"):
            if marker in text:
                candidate = directory / (marker.strip("/") + "/" + text.split(marker, 1)[1])
                if not candidate.resolve().is_relative_to(directory):
                    raise ValueError("retained corpus artifact escaped packet: " + text)
                candidates = [candidate]
                break
        if not candidates:
            candidates = by_name.get(text.rsplit("/", 1)[-1], [])
        matches = [path for path in candidates if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected]
        if not matches:
            raise ValueError("retained bytes differ: " + text)
        # Duplicate identical log/scene bodies are harmless; content is identical.
        return matches[0]
    pinned = {item["path"]: item for item in library["assets"]}
    assets = data["definition_source_artifacts"]
    if len(assets) != len(pinned) or {item["source_asset"] for item in assets} != set(pinned):
        raise ValueError("retained official library document denominator differs")
    for item in assets:
        expected = pinned[item["source_asset"]]
        path = directory / "definition_sources" / item["source_asset"]
        if not path.resolve().is_relative_to(directory):
            raise ValueError("official library document escaped packet")
        content = path.read_bytes()
        observed = {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                    "git_blob_sha1": hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()}
        if any(item[key] != value or expected[key] != value for key, value in observed.items()):
            raise ValueError("official library document differs from source-owned body: " + item["source_asset"])
    for recorded, expected in data["authored_sha256"].items():
        retained(recorded, expected)
    elements = {item["id"]: item for item in data["inventory"]["renderables"]}
    verify = translation_checker()
    images = {}
    def render(record, backend, shading, native=None, karma=False):
        if not clean(record["command"]) or not clean(record["stats"]["command"]):
            raise ValueError("native image/stats process did not finish cleanly")
        image = retained(record["image"], record["image_sha256"])
        if image not in images:
            images[image] = read_exr(image)
        decoded = images[image]
        text = retained(record["command"]["log_path"], record["log_sha256"]).read_text(errors="replace")
        argv = [str(item) for item in record["command"]["command"]]
        if ("-o" not in argv or normalized_path(argv[argv.index("-o") + 1]) != normalized_path(record["image"]) or
                normalized_path(record["stats"]["command"]["command"][-1]) != normalized_path(record["image"])):
            raise ValueError("native image/stats command inspected other images")
        if native is not None:
            retained(native["scene"], record["scene_sha256"])
            if normalized_path(argv[-1]) != normalized_path(native["scene"]):
                raise ValueError("native image command used another authored scene")
        if karma:
            if "BRAY_HdKarma" not in text and "Karma" not in text:
                raise ValueError("independent Karma render has no actual renderer attestation")
        else:
            active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", text)
            if not active or any(pair != (backend, shading) for pair in active):
                raise ValueError("actual native backend differs from corpus case")
            actual = {field: [dict(re.findall(r"(\w+)=(\S+)", line)) for line in text.splitlines() if line.startswith(marker + " ")]
                for field, marker in (("nodes", "HDCYCLES_MATERIAL_NODE"), ("edges", "HDCYCLES_MATERIAL_EDGE"), ("terminals", "HDCYCLES_MATERIAL_TERMINAL"))}
            if native is not None and (any(actual[field] != record[field] for field in actual) or
                    not verify(native, actual)["pass"] or not re.search(r"HDCYCLES_MATERIAL_GRAPH .*translator=MaterialX\b", text)):
                raise ValueError("actual native Eval/consumed-edge/terminal trace differs from corpus source")
        return decoded
    previous = None
    for run in data["runs"]:
        if run["renderable_id"] != previous:
            images.clear()  # At most one identity's backend images remain in memory.
            previous = run["renderable_id"]
        element = elements[run["renderable_id"]]
        actual = render(run["actual"], run["backend"], run["shading"], element)
        reference_element = element.get("karma_reference", element)
        if run["karma"].get("reference_lowering") != reference_element.get("lowering"):
            raise ValueError("Karma image does not bind the independently replayed material reference lowering")
        reference = render(run["karma"], "CPU", "SVM", reference_element, karma=True)
        difference = run["difference"]
        command = difference["command"]
        argv = [normalized_path(str(item)) for item in command["command"]]
        if (not clean(command, (0, 1, 2)) or normalized_path(run["actual"]["image"]) not in argv or
                normalized_path(run["karma"]["image"]) not in argv):
            raise ValueError("corpus image comparison inspected other inputs or failed")
        observed_rms = rms(actual, reference)
        scale = max(.05, max(abs(value) for value in reference.stats()["Avg"][:3]))
        if (not all(type(value) in (int, float) and math.isfinite(value) for value in (difference["rms"], run["reference_scale"])) or
                observed_rms / scale > .15 or run.get("max_relative_rms") != .15 or
                abs(observed_rms - difference["rms"]) > max(1e-6, observed_rms * 1e-4) or
                abs(scale - run["reference_scale"]) > max(1e-6, scale * 1e-5)):
            errors.append("actual retained corpus pixels differ from independent Karma: " + run["id"])
    for control in data["controls"]:
        if control["name"] == "invalid_nodedef_rejected":
            record = control["render"]
            text = retained(record["command"]["log_path"], record["log_sha256"]).read_text(errors="replace")
            if not clean(record["command"], tuple(range(1, 128))) or "HDCYCLES_MATERIAL_REJECTED" not in text or "ND_corpus_invalid_node_definition" not in text:
                errors.append("retained corpus invalid NodeDef was not an ordinary native rejection")
        elif control["name"] == "parameter_causality":
            baseline = render(control["baseline"], "CPU", "SVM")
            ablation = render(control["ablation"], "CPU", "SVM")
            if rms(baseline, ablation) <= .005:
                errors.append("retained corpus parameter control has no actual pixel effect")
    return errors
