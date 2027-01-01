# SPDX-License-Identifier: Apache-2.0
"""Independent literal OCIO/color4/default witness denominator and pixel replay."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import struct
import zlib

from native_image_evidence import read_exr

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "cycles_houdini.materialx_literal_colors.v1"
CASES = {"gamma3", "canonical3", "linear3", "raw3", "gamma4", "canonical4", "alpha4", "library_default3"}
COMPARISONS = (("gamma3", "canonical3", "maximum_rms", .0002),
               ("linear3", "raw3", "maximum_rms", .0002),
               ("gamma4", "canonical4", "maximum_rms", .0002),
               ("gamma3", "linear3", "minimum_rms", .005),
               ("gamma4", "alpha4", "minimum_rms", .005),
               ("library_default3", "canonical3", "maximum_rms", .0002))


def clean(record):
    return (type(record.get("returncode")) is int and record["returncode"] == 0 and
            record.get("timed_out") is False and record.get("cleanup", {}).get("errors") == [])


def pair(item):
    keys = [key for key in ("minimum_rms", "maximum_rms") if key in item]
    return (item["a"], item["b"], keys[0], item[keys[0]]) if len(keys) == 1 else None


def receipt_errors(data):
    try:
        errors = []
        manifest = data["fixture_manifest"]
        if (data.get("schema") != SCHEMA or manifest.get("schema") != SCHEMA or data.get("status") != "pass" or
                data.get("gpu_used") is not False or data.get("backends") != ["SVM", "OSL"] or
                len(manifest["cases"]) != 8 or {case["id"] for case in manifest["cases"]} != CASES or
                len(manifest["comparisons"]) != 6 or {pair(item) for item in manifest["comparisons"]} != set(COMPARISONS) or
                len(data["renders"]) != 16 or len(data["comparisons"]) != 12 or not clean(data["prepare"])):
            errors.append("literal color witness requires all eight native cases and six comparisons in CPU SVM and OSL")
        if (data["original_rgb"] != [0.2, 0.5, 0.8] or len(data["canonical_rgb"]) != 3 or
                any(not math.isfinite(actual) or abs(actual - value ** 2.2) > 2e-5 for actual, value in zip(data["canonical_rgb"], data["original_rgb"]))):
            errors.append("literal canonical OCIO reference differs from independent gamma-2.2 conversion")
        for shading in ("SVM", "OSL"):
            renders = [item for item in data["renders"] if item["backend"] == shading]
            checks = [item for item in data["comparisons"] if item["backend"] == shading]
            if (len(renders) != 8 or {item["id"] for item in renders} != CASES or len(checks) != 6 or
                    {pair(item) for item in checks} != set(COMPARISONS)):
                errors.append("literal shading-system denominator differs: " + shading)
            for item in renders:
                if (not clean(item) or not clean(item.get("pixel_reader", {})) or
                        any(item.get(field) is not True for field in ("backend_verified", "translator_verified", "constant_verified")) or
                        item.get("finite_components") != 160 * 120 * 3 or
                        any(not re.fullmatch(r"[a-f0-9]{64}", item.get(field, "")) for field in ("image_sha256", "fixture_sha256"))):
                    errors.append("literal render did not establish bounded native pixel/translation evidence: " + item["id"])
            for item in checks:
                value = item["rms"]
                if (type(value) not in (int, float) or not math.isfinite(value) or
                        value > item.get("maximum_rms", math.inf) or value < item.get("minimum_rms", 0)):
                    errors.append("literal native equivalence or operand/alpha effect failed")
        return errors
    except (KeyError, TypeError, ValueError, IndexError) as error:
        return ["literal color witness is malformed or incomplete: " + str(error)]


def rgb_rms(first, second):
    if (first.width, first.height, first.channels) != (second.width, second.height, second.channels):
        raise ValueError("literal witness dimensions/channels differ")
    return math.sqrt(sum((a - b) ** 2 for index, (a, b) in enumerate(zip(first.values, second.values)) if index % 4 != 3) /
                     (first.width * first.height * 3))


def artifact_errors(data, directory):
    try:
        return _artifact_errors(data, Path(directory))
    except (OSError, ValueError, TypeError, KeyError, IndexError, struct.error, zlib.error) as error:
        return ["literal color retained evidence is missing or malformed: " + str(error)]


def _artifact_errors(data, directory):
    errors = []
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = data["fixture_manifest"]
    fixtures = directory / "fixtures"
    if (digest(fixtures / "manifest.json") != data["fixture_manifest_sha256"] or
            digest(fixtures / "literal.ocio") != data["ocio_config_sha256"] or
            digest(fixtures / "libraries/literal_colors.mtlx") != data["library_sha256"] or
            (fixtures / "libraries/literal_colors.mtlx").read_bytes().replace(b"\r\n", b"\n") !=
                (ROOT / "tests/fixtures/materialx_trace/literal_colors.mtlx").read_bytes().replace(b"\r\n", b"\n")):
        raise ValueError("independent OCIO fixture/default library bytes differ")
    for shading in ("SVM", "OSL"):
        images = {}
        for item in (run for run in data["renders"] if run["backend"] == shading):
            case = next(case for case in manifest["cases"] if case["id"] == item["id"])
            scene = fixtures / (case["id"] + ".usda")
            image = directory / shading / (case["id"] + ".exr")
            if digest(scene) != item["fixture_sha256"] or digest(image) != item["image_sha256"]:
                raise ValueError("actual literal scene/image bytes differ")
            argv = [str(value).replace("\\", "/") for value in item["command"]]
            if ("-o" not in argv or Path(argv[-1]).name != scene.name or
                    Path(argv[argv.index("-o") + 1]).name != image.name):
                raise ValueError("literal native command used another scene/image")
            reader = [str(value).replace("\\", "/") for value in item["pixel_reader"]["command"]]
            if len(reader) != 6 or reader[1] != argv[argv.index("-o") + 1] or reader[2:5] != ["--ch", "R,G,B", "-o"]:
                raise ValueError("literal native pixel reader inspected another image")
            text = (directory / shading / (case["id"] + ".log")).read_text(errors="replace")
            active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", text)
            nodes = [dict(re.findall(r"(\w+)=(\S+)", line)) for line in text.splitlines() if line.startswith("HDCYCLES_MATERIAL_NODE ")]
            constant = [node for node in nodes if node.get("material") == "/World/Material" and
                node.get("node") == "/World/Material/Constant" and node.get("identifier") == case["constant_identifier"] and
                node.get("phase") == "translation" and node.get("evaluation") == "eval" and node.get("representation") == "constant"]
            if (not active or any(pair != ("CPU", shading) for pair in active) or not constant or
                    "HDCYCLES_MATERIAL_GRAPH material=/World/Material translator=MaterialX" not in text or
                    "HDCYCLES_MATERIAL_REJECTED" in text or "HDCYCLES_OSL_FALLBACK" in text):
                raise ValueError("literal actual backend/constant evaluation trace differs")
            if case["library_default"] and not any(node.get("definition_document_sha256") == data["library_sha256"] and
                node.get("implementation_document_sha256") == data["library_sha256"] and node.get("implementation_kind") == "nodegraph" for node in constant):
                raise ValueError("literal actual unauthored default selected another library body")
            images[case["id"]] = read_exr(image)
            if (images[case["id"]].width, images[case["id"]].height) != (160, 120):
                raise ValueError("literal actual image dimensions differ")
        for check in (item for item in data["comparisons"] if item["backend"] == shading):
            observed = rgb_rms(images[check["a"]], images[check["b"]])
            if (abs(observed - check["rms"]) > max(1e-6, observed * 1e-4) or
                    observed > check.get("maximum_rms", math.inf) or observed < check.get("minimum_rms", 0)):
                errors.append("actual literal EXR pixels fail equivalence/causality: " + check["a"])
    return errors
