# SPDX-License-Identifier: Apache-2.0
"""Actual small EXR controls for transferred full-corpus image packets."""
from copy import deepcopy
import hashlib
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import materialx_corpus_qualification as corpus
from test_materialx_adapter_qualification import retained_fixture, library_lock_fixture, library_asset_fixture, synthetic_exr


def fixture(directory, backend="OPTIX"):
    data = retained_fixture(directory, backend)
    case = data["cases"][0]
    native = case["source"]["variants"]["baseline"]["native"]
    native["id"] = case["id"]
    native["document"] = "original.mtlx"
    data["corpus"] = {"revision": "1" * 40, "materialx_version": "1.39.3", "tree_sha256": "2" * 64,
                       "assets": [library_asset_fixture()[1]]}
    library = library_lock_fixture(data["corpus"])
    assets = []
    for entry in case["source"]["definition_source_artifacts"]:
        source = Path(entry["path"])
        target = directory / "definition_sources" / entry["source_asset"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        assets.append({**entry, "path": str(target)})
    karma = case["delegates"]["karma"]["runs"]["baseline"]
    runs = []
    for name, result in case["delegates"].items():
        if name == "karma":
            continue
        actual = result["runs"]["baseline"]
        comparison = result["karma_comparisons"]["baseline"]
        runs.append({"id": native["id"] + "@" + result["backend"] + "/" + result["shading"],
            "renderable_id": native["id"], "backend": result["backend"], "shading": result["shading"],
            "actual": actual, "karma": karma, **comparison,
            "translation_evidence": actual["translation_evidence"]})
    clean = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}}
    return {"inventory": {"renderables": [native]}, "runs": runs, "controls": [], "corpus": data["corpus"],
            "authoring_command": clean, "authoring_processes": [{"document": native["document"], "command": clean}],
            "authored_sha256": {}, "definition_source_artifacts": assets}, library


def test_actual_retained_corpus_images_and_official_bodies_are_replayed(tmp_path):
    data, library = fixture(tmp_path)
    assert not corpus.artifact_errors(data, tmp_path, library)
    assert not corpus.contract_errors(data, {"documents": [{"id": "original.mtlx", "declarations": []}]}, library)


@pytest.mark.parametrize("flag", corpus.SOURCE_FLAGS)
def test_every_original_source_semantic_guard_is_mandatory(tmp_path, flag):
    data, library = fixture(tmp_path)
    data["inventory"]["renderables"][0]["source_contract"][flag] = False
    assert corpus.contract_errors(data, {"documents": [{"id": "original.mtlx", "declarations": []}]}, library)


def test_four_component_output_requires_actual_four_component_panels(tmp_path):
    data, library = fixture(tmp_path)
    data["inventory"]["renderables"][0].update(type="color4", display_adapter="color3")
    assert corpus.contract_errors(data, {"documents": [{"id": "original.mtlx", "declarations": []}]}, library)


@pytest.mark.parametrize("mutation", ["unreadable", "wrong_pixels", "wrong_library", "wrong_trace", "foreign_image", "timeout"])
def test_rehashed_wrong_images_library_trace_and_native_process_fail(tmp_path, mutation):
    data, library = fixture(tmp_path)
    run = data["runs"][0]
    if mutation in {"unreadable", "wrong_pixels"}:
        image = Path(run["actual"]["image"])
        image.write_bytes(b"not EXR" if mutation == "unreadable" else synthetic_exr((.8, .8, .8, 1.)))
        run["actual"]["image_sha256"] = hashlib.sha256(image.read_bytes()).hexdigest()
    elif mutation == "wrong_library":
        artifact = data["definition_source_artifacts"][0]
        path = Path(artifact["path"])
        path.write_bytes(b"another library")
        artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif mutation == "wrong_trace":
        run["actual"]["nodes"][0]["native_reachable"] = "0"
    elif mutation == "foreign_image":
        run["difference"]["command"]["command"][2] = "another.exr"
    else:
        run["actual"]["command"]["timed_out"] = True
    assert corpus.artifact_errors(data, tmp_path, library)
