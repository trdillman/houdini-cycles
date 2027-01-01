# SPDX-License-Identifier: Apache-2.0
"""Exercise native layout/provenance without claiming native binary execution."""

import argparse
import json
from pathlib import Path

import pytest

from package_provenance import ProvenanceError, marker, record_build, source_identity, verify_staged_package
from platform_layout import plugin_paths, python_layout
from stage_monorepo_package import stage
import test_package_provenance as fixture_helpers


@pytest.mark.parametrize("platform,suffix,python_version,usd_version", [
    ("linux", ".so", "3.11", 2505),
    ("macos", ".dylib", "3.13", 2605),
])
def test_native_stage_preserves_layout_hashes_and_sdk_activation(platform, suffix, python_version, usd_version):
    fixture = fixture_helpers.PackageProvenanceTests()
    fixture.setUp()
    try:
        descriptor = fixture.repo / "houdini/packages/cycles.json"
        descriptor.write_text(json.dumps({"env": [{"PYTHONPATH": {"method": "prepend", "value": "old"}}]}))
        fixture.git(fixture.repo, "add", ".")
        fixture.commit(fixture.repo, "native descriptor fixture")
        stamp = marker(source_identity(fixture.repo)) + b"\0"
        plugins = []
        for target in plugin_paths(platform):
            path = fixture.build / f"{target}{suffix}"
            path.write_bytes(target.encode() + stamp)
            plugins.append((target, str(path)))
        (fixture.runtime / f"libnative{suffix}").write_bytes(b"native runtime fixture")
        compiler = fixture.provider / "osl/bin/oslc"
        compiler.parent.mkdir(parents=True)
        compiler.write_bytes(b"compiler fixture")
        compiler.chmod(0o755)
        record_build(argparse.Namespace(
            repo_root=fixture.repo, build_dir=fixture.build, plugin=plugins,
            discovery_dir=fixture.build / "discovery_resources", config="Release",
            project_version="0.3.2", houdini_version="22.0.429" if usd_version == 2605 else "21.0.440",
            platform=platform, python_version=python_version, usd_version=usd_version,
            cuda_arch=[], optix=False, osl_shader=[],
        ))
        manifest = stage(fixture.repo, fixture.build, fixture.package)
        verify_staged_package(fixture.repo, fixture.package)
        assert manifest["build"]["platform"] == platform
        paths = manifest["files"]
        assert set(plugin_paths(platform).values()).issubset(paths)
        root = fixture.package / "cycles/runtime_stage"
        assert (root / "houdini" / python_layout(python_version) / "module.py").is_file()
        assert not (root / "bin/runtime.dll").exists()
        assert (root / "bin/oslc").read_bytes() == b"compiler fixture"
        plugin = json.loads((root / "sdrCycles/sdrCycles/resources/plugInfo.json").read_text())["Plugins"][0]
        assert plugin["LibraryPath"] == f"../sdrCycles{suffix}"
        assert plugin["Info"]["Types"]["SdrCyclesDiscoveryPlugin"]["bases"] == ["SdrDiscoveryPlugin" if usd_version >= 2605 else "NdrDiscoveryPlugin"]
        descriptor = json.loads((fixture.package / "cycles.json").read_text())
        assert descriptor["enable"] == f"$HOUDINI_VERSION == '{manifest['build']['houdini_version']}'"
        assert descriptor["env"][0]["PYTHONPATH"]["value"].endswith(python_layout(python_version))
        binary = fixture.package / plugin_paths(platform)["hdCycles"]
        binary.write_bytes(binary.read_bytes() + b"changed")
        with pytest.raises(ProvenanceError, match="hash or size mismatch"):
            verify_staged_package(fixture.repo, fixture.package)
    finally:
        fixture.doCleanups()


@pytest.mark.parametrize("version", ["", "3", "3.13libs", "../3.13", "3.13/escape"])
def test_python_layout_rejects_invalid_versions(version):
    with pytest.raises(ValueError):
        python_layout(version)
