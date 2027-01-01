# SPDX-License-Identifier: Apache-2.0
"""Exercise native layout/provenance without claiming native binary execution."""

import argparse
import json
from pathlib import Path

import pytest

from build_release_zip import build_release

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
        license_file = fixture.repo / "docs/licenses/Fixture.txt"
        license_file.parent.mkdir(parents=True)
        license_file.write_text("Native dependency license fixture")
        if platform == "macos":
            for name in ("kernel/device/metal/kernel.metal", "util/types.h"):
                source = fixture.engine / "src" / name
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text("runtime source fixture: " + name)
            fixture.git(fixture.engine, "add", ".")
            fixture.commit(fixture.engine, "runtime sources")
        if platform == "linux":
            hip_kernel = fixture.build / "third_party/cycles/src/kernel/device/hip/kernel_gfx1100.fatbin.zst"
            hip_kernel.parent.mkdir(parents=True)
            hip_kernel.write_bytes(b"compiled HIP kernel fixture")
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
            hip_arch=["gfx1100"] if platform == "linux" else [],
            runtime_kernel_source=platform == "macos",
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
        assert (fixture.package / "cycles/licenses/Fixture.txt").read_text() == "Native dependency license fixture"
        if platform == "linux":
            assert (root / "lib/kernel_gfx1100.fatbin.zst").read_bytes() == b"compiled HIP kernel fixture"
        else:
            assert (root / "source/kernel/device/metal/kernel.metal").is_file()
            assert (root / "source/util/types.h").is_file()
        plugin = json.loads((root / "sdrCycles/sdrCycles/resources/plugInfo.json").read_text())["Plugins"][0]
        assert plugin["LibraryPath"] == f"../sdrCycles{suffix}"
        assert plugin["Info"]["Types"]["SdrCyclesDiscoveryPlugin"]["bases"] == ["SdrDiscoveryPlugin" if usd_version >= 2605 else "NdrDiscoveryPlugin"]
        descriptor = json.loads((fixture.package / "cycles.json").read_text())
        assert descriptor["enable"] == f"$HOUDINI_VERSION == '{manifest['build']['houdini_version']}'"
        assert descriptor["env"][0]["PYTHONPATH"]["value"].endswith(python_layout(python_version))
        release_args = argparse.Namespace(repo_root=fixture.repo, package_dir=fixture.package,
            receipts_dir=fixture.receipts, out_dir=fixture.release, version="0.3.2",
            houdini_version=None, platform="win64-optix")
        with pytest.raises(ProvenanceError, match="conflicts with recorded build platform"):
            build_release(release_args)
        release_args.platform = None
        release_args.version = "9.9.9"
        with pytest.raises(ProvenanceError, match="conflicts with recorded project version"):
            build_release(release_args)
        release_args.version = None
        release = build_release(release_args)
        assert platform in Path(release["zip_path"]).name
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
