# SPDX-License-Identifier: Apache-2.0
"""Actual byte retention plus pinned classic-stream typed operand replay."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import materialx_source_evidence as source


def test_six_actual_helper_bytes_bind_git_code_with_windows_checkout_endings(tmp_path):
    blobs = {name: b"# reviewed source\nvalue=1\n" for name in source.DEPENDENCIES}
    original = tmp_path / "original"
    hashes = {}
    for name, content in blobs.items():
        path = original / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = content.replace(b"\n", b"\r\n")
        path.write_bytes(raw)
        hashes[name] = hashlib.sha256(raw).hexdigest()
    output = tmp_path / "packet"
    data = {"source_file_sha256": hashes, "author_source_sha256": hashes[source.DEPENDENCIES[0]],
            "contract_source_sha256": hashes[source.DEPENDENCIES[1]],
            "source_dependency_artifacts": source.retain_sources(original, output, hashes)}
    child = {key: data[key] for key in ("source_file_sha256", "author_source_sha256", "contract_source_sha256")}
    child.update(source_stable=True, status="pass", isolated_process=True, document="original.mtlx")
    path = output / "authoring/documents/one/document_authoring.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(child))
    data["authoring_processes"] = [{"document": "original.mtlx", "receipt": "/original/packet/authoring/documents/one/document_authoring.json",
                                   "receipt_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}]
    data["inventory"] = {"documents": [{"id": "original.mtlx"}]}
    parent = dict(child, authoring_processes=data["authoring_processes"])
    (output / "authoring/authoring.json").write_text(json.dumps(parent))
    assert not source.source_errors(data, output, blobs)
    # A fresh SDK child with another helper cohort cannot qualify even if the
    # changed child JSON and its receipt hash are consistently rewritten.
    child["source_file_sha256"] = dict(hashes, **{source.DEPENDENCIES[2]: "a" * 64})
    path.write_text(json.dumps(child))
    data["authoring_processes"][0]["receipt_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    parent["authoring_processes"] = data["authoring_processes"]
    (output / "authoring/authoring.json").write_text(json.dumps(parent))
    assert source.source_errors(data, output, blobs)
    child["source_file_sha256"] = hashes
    path.write_text(json.dumps(child))
    data["authoring_processes"][0]["receipt_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (output / "authoring/authoring.json").write_text(json.dumps(parent))
    wrong = output / "source_dependencies" / source.DEPENDENCIES[0]
    wrong.write_bytes(b"# different native source\n")
    data["source_file_sha256"][source.DEPENDENCIES[0]] = hashlib.sha256(wrong.read_bytes()).hexdigest()
    data["source_dependency_artifacts"][0]["sha256"] = data["source_file_sha256"][source.DEPENDENCIES[0]]
    data["author_source_sha256"] = data["source_file_sha256"][source.DEPENDENCIES[0]]
    assert source.source_errors(data, output, blobs)


@pytest.mark.parametrize("mutation", ["missing", "extra", "changed"])
def test_incomplete_or_changed_source_cohort_cannot_be_retained(tmp_path, mutation):
    hashes = {}
    for name in source.DEPENDENCIES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"source")
        hashes[name] = hashlib.sha256(b"source").hexdigest()
    if mutation == "missing":
        hashes.pop(source.DEPENDENCIES[0])
    elif mutation == "extra":
        hashes["other.py"] = "a" * 64
    else:
        (tmp_path / source.DEPENDENCIES[0]).write_bytes(b"changed")
    with pytest.raises(ValueError):
        source.retain_sources(tmp_path, tmp_path / "packet", hashes)


def operand(native_value=.5):
    raw = "1,0,0,0,0,1,0,0,0,0.5.0,1,0,0,0,0,1"
    values = [1, 0, 0, 0, 0, 1, 0, 0, 0, native_value, 1, 0, 0, 0, 0, 1]
    return {"source_contract": {"authored_paths": {"original": "/M/original"}, "literals": [
        {"to": "original", "input": "in", "type": "matrix44", "value": raw,
         "numeric_interpretation": {"policy": "MaterialX_1_39_3_classic_stream", "raw_value": raw,
                                    "native_values": values}}]},
        "expected_literals": [{"to": "/M/original", "input": "in", "value": values}]}


def test_official_malformed_matrix_token_replays_native_prefix_value():
    assert not source.literal_errors(operand(), source.literal_checker())


@pytest.mark.parametrize("mutation", ["native_value", "missing_evidence", "usd_value", "missing_operand"])
def test_malformed_source_token_cannot_authorize_fabricated_native_values(mutation):
    element = operand(.25 if mutation == "native_value" else .5)
    if mutation == "missing_evidence":
        element["source_contract"]["literals"][0].pop("numeric_interpretation")
    elif mutation == "usd_value":
        element["expected_literals"][0]["value"] = [0] * 16
    elif mutation == "missing_operand":
        element["expected_literals"] = []
    assert source.literal_errors(element, source.literal_checker())
