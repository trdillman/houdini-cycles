# SPDX-License-Identifier: Apache-2.0
"""Package-byte binding controls; no live artist/renderer claim."""
import hashlib
import json
from pathlib import Path
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import artist_runtime_qualification as artist
from package_provenance import HOUDINI_CONFIG


def test_classic_actual_hda_and_catalog_must_be_the_delivered_files(tmp_path):
    root = tmp_path / "rgb_identity"
    root.mkdir()
    record = {"runtime": "C:/original/cycles/runtime_stage", "definitions": [
        {"path": "C:/original/cycles/runtime_stage/houdini/otls/node.hda", "sha256": "a" * 64}]}
    (root / "fixture_receipt.json").write_text(json.dumps(record))
    data = {"catalog_sha256": "b" * 64, "renders": [{"case": root.name}]}
    files = {"cycles/runtime_stage/houdini/otls/node.hda": {"sha256": "a" * 64},
             HOUDINI_CONFIG + "/cycles_node_catalog.json": {"sha256": "b" * 64}}
    assert not artist.classic_package_errors(data, tmp_path, files)
    files["cycles/runtime_stage/houdini/otls/node.hda"]["sha256"] = "c" * 64
    assert artist.classic_package_errors(data, tmp_path, files)


@pytest.mark.parametrize("mutation", [None, "wrong_bytes", "wrong_manifest", "outside_package"])
def test_phase2_only_extracts_exact_attested_implementations(tmp_path, monkeypatch, mutation):
    original = "C:/original/package"
    plugin = "cycles/runtime_stage/hdCycles/hdCycles.dll"
    mixer = "cycles/runtime_stage/houdini/python3.11libs/cycles_houdini/light_mixer.py"
    contents = {plugin: b"explicit byte-binding unit DLL", mixer: b"explicit byte-binding unit Python"}
    hashes = {name: {"sha256": hashlib.sha256(content).hexdigest()} for name, content in contents.items()}
    observed = {"identity": {"renderer_binary": {"path": original + "/" + plugin, "sha256": hashes[plugin]["sha256"]},
        "mixer_implementation": original + "/" + mixer, "mixer_sha256": hashes[mixer]["sha256"]}}
    if mutation == "outside_package":
        observed["identity"]["renderer_binary"]["path"] = "C:/foreign/hdCycles.dll"
    if mutation == "wrong_manifest":
        hashes[plugin]["sha256"] = "f" * 64
    (tmp_path / "artist_observations.json").write_text(json.dumps(observed))
    archive = tmp_path / "release.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for name, content in contents.items():
            output.writestr(name, b"changed" if mutation == "wrong_bytes" and name == plugin else content)
    visited = []
    def inspect_binding(data, directory, package):
        # Deliberately test extraction only; actual GUI behavior is checked by
        # the independent Phase2 transcript/pixel suite, never this unit mock.
        visited.append(package)
        assert (package / plugin).read_bytes() == contents[plugin]
        assert (package / mixer).read_bytes() == contents[mixer]
        return []
    monkeypatch.setattr(artist, "phase2_artifact_errors", inspect_binding)
    errors = artist.phase2_zip_errors({"package_dir": original}, tmp_path, archive, hashes)
    assert bool(errors) == (mutation is not None)
    assert bool(visited) == (mutation is None)
