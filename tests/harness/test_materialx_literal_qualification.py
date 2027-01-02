# SPDX-License-Identifier: Apache-2.0
"""Small real EXR controls for literal color evidence; no renderer execution."""
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import materialx_literal_qualification as literal
from test_materialx_adapter_qualification import synthetic_exr


def metadata():
    clean = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}}
    pairs = [{"a": a, "b": b, key: threshold} for a, b, key, threshold in literal.COMPARISONS]
    canonical = [value ** 2.2 for value in (.2, .5, .8)]
    values = {name: ([.2, .5, .8] if name in {"linear3", "raw3"} else
                    [value * (.81 if name == "alpha4" else .37) for value in canonical] if name.endswith("4") else canonical)
              for name in literal.CASES}
    cases = [{"id": name, "path": "fixtures/" + name + ".usda", "library_default": name == "library_default3",
              "constant_identifier": "ND_hdcycles_literal_color3_default" if name == "library_default3" else
                  "ND_constant_color4" if name.endswith("4") else "ND_constant_color3"} for name in sorted(literal.CASES)]
    data = {"schema": literal.SCHEMA, "status": "pass", "gpu_used": False, "prepare": clean,
        "backends": ["SVM", "OSL"], "original_rgb": [.2, .5, .8], "canonical_rgb": canonical,
        "fixture_manifest": {"schema": literal.SCHEMA, "cases": cases, "comparisons": pairs},
        "renders": [{**deepcopy(clean), "id": name, "backend": shading, "pixel_reader": deepcopy(clean),
                     "backend_verified": True, "translator_verified": True, "constant_verified": True,
                     "finite_components": 160 * 120 * 3, "image_sha256": "a" * 64, "fixture_sha256": "b" * 64}
                    for shading in ("SVM", "OSL") for name in sorted(literal.CASES)],
        "comparisons": [{**pair, "backend": shading, "rms": math.sqrt(sum((a - b) ** 2 for a, b in zip(values[pair["a"]], values[pair["b"]])) / 3)}
                        for shading in ("SVM", "OSL") for pair in pairs]}
    return data, values


def packet(directory):
    data, values = metadata()
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return hashlib.sha256(content).hexdigest()
    fixtures = directory / "fixtures"
    data["fixture_manifest_sha256"] = write(fixtures / "manifest.json", json.dumps(data["fixture_manifest"]).encode())
    data["ocio_config_sha256"] = write(fixtures / "literal.ocio", b"explicit unit OCIO profile")
    library = (ROOT / "tests/fixtures/materialx_trace/literal_colors.mtlx").read_bytes()
    data["library_sha256"] = write(fixtures / "libraries/literal_colors.mtlx", library)
    for run in data["renders"]:
        case = next(case for case in data["fixture_manifest"]["cases"] if case["id"] == run["id"])
        scene = fixtures / (run["id"] + ".usda")
        run["fixture_sha256"] = write(scene, ("explicit unit scene " + run["id"]).encode())
        image = directory / run["backend"] / (run["id"] + ".exr")
        run["image_sha256"] = write(image, synthetic_exr(values[run["id"]] + [1.], 160, 120))
        run["command"] = ["husk", "-o", str(image), str(scene)]
        run["pixel_reader"]["command"] = ["oiiotool", str(image), "--ch", "R,G,B", "-o", str(image.with_suffix(".pfm"))]
        log = ("HDCYCLES_ACTIVE_RENDER backend=CPU shading=" + run["backend"] + "\n"
               "HDCYCLES_MATERIAL_GRAPH material=/World/Material translator=MaterialX\n"
               "HDCYCLES_MATERIAL_NODE material=/World/Material node=/World/Material/Constant identifier=" + case["constant_identifier"] +
               " phase=translation evaluation=eval representation=constant definition_document_sha256=" + data["library_sha256"] +
               " implementation_document_sha256=" + data["library_sha256"] + " implementation_kind=nodegraph\n")
        write(image.with_suffix(".log"), log.encode())
    return data


def test_actual_literal_exrs_replay_nonlinear_color_alpha_and_library_defaults(tmp_path):
    data = packet(tmp_path)
    assert not literal.receipt_errors(data)
    assert not literal.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("mutation", ["missing_case", "missing_pair", "raw_reference", "timeout", "false_constant", "short_pixels"])
def test_literal_native_denominator_and_semantics_cannot_be_omitted(mutation):
    data, _ = metadata()
    if mutation == "missing_case":
        data["renders"].pop()
    elif mutation == "missing_pair":
        data["comparisons"].pop()
    elif mutation == "raw_reference":
        data["canonical_rgb"] = data["original_rgb"]
    elif mutation == "timeout":
        data["renders"][0]["pixel_reader"]["timed_out"] = True
    elif mutation == "false_constant":
        data["renders"][0]["constant_verified"] = False
    else:
        data["renders"][0]["finite_components"] = 3
    assert literal.receipt_errors(data)


def test_rehashed_wrong_literal_image_cannot_keep_old_equivalence_claim(tmp_path):
    data = packet(tmp_path)
    run = next(item for item in data["renders"] if item["id"] == "canonical3")
    image = tmp_path / run["backend"] / "canonical3.exr"
    image.write_bytes(synthetic_exr([.2, .5, .8, 1.], 160, 120))
    run["image_sha256"] = hashlib.sha256(image.read_bytes()).hexdigest()
    assert literal.artifact_errors(data, tmp_path)
