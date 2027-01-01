# SPDX-License-Identifier: Apache-2.0
"""Exercise staging and release provenance with isolated Git checkouts."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from build_release_zip import build_release
from package_provenance import (
    BUILD_RECEIPT,
    DISCOVERY_FILES,
    DISCOVERY_RESOURCES,
    HOUDINI_CONFIG,
    CATALOG_FILES,
    PACKAGE_MANIFEST,
    PLUGINS,
    ProvenanceError,
    file_identity,
    marker,
    record_build,
    sha256_file,
    source_identity,
    verify_staged_package,
)
from stage_monorepo_package import stage, stage_catalog_config
from test_hda_provenance import fixture as hda_fixture
from hda_provenance import LOCK as HDA_LOCK
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/harness"))
from run_all_gates import final_package_identity


class PackageProvenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name) / "repo"
        self.engine = self.repo / "third_party" / "cycles"
        self.build = self.repo / "build"
        self.package = self.repo / "dist" / "h21"
        self.receipts = self.repo / "receipts"
        self.release = self.repo / "dist" / "releases"
        self.provider = Path(scratch.name) / "provider"
        self.runtime = Path(scratch.name) / "runtime"
        self.provider.mkdir()
        self.runtime.mkdir()
        self.receipts.mkdir(parents=True)
        (self.runtime / "runtime.dll").write_bytes(b"test runtime")

        (self.repo / ".gitignore").write_text("/build/\n/dist/\n/receipts/\n/third_party/cycles/\n__pycache__/\n", encoding="utf-8")
        (self.repo / "render.cpp").write_bytes(b"outer source")
        houdini = self.repo / "houdini"
        (houdini / "packages").mkdir(parents=True)
        (houdini / "packages" / "cycles.json").write_text("{}\n", encoding="utf-8")
        python = houdini / "python3.11libs"
        (python / "__pycache__").mkdir(parents=True)
        (python / "__pycache__" / "module.pyc").write_bytes(b"cache")
        (python / "module.py").write_bytes(b"test Python module")
        hda_fixture(self.repo)
        for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.txt"):
            (self.repo / name).write_text(name, encoding="utf-8")
        self.init_git(self.repo)
        self.engine.mkdir(parents=True)
        (self.engine / "kernel.cpp").write_bytes(b"original engine")
        self.init_git(self.engine)
        (self.engine / "kernel.cpp").write_bytes(b"engine logging patch")

        self.build.mkdir()
        (self.build / "CMakeCache.txt").write_text(
            f"HOUDINI_CYCLES_SHADER_DEPS_DIR:PATH={self.provider.as_posix()}\n"
            f"HOUDINI_CYCLES_RUNTIME_BIN_DIR:PATH={self.runtime.as_posix()}\n",
            encoding="utf-8",
        )
        self.record()

    @staticmethod
    def git(path: Path, *args: str) -> None:
        subprocess.run(["git", "-C", str(path), *args], capture_output=True, check=True)

    @classmethod
    def init_git(cls, path: Path) -> None:
        cls.git(path, "init", "-q")
        cls.git(path, "add", ".")
        cls.commit(path, "fixture")

    @classmethod
    def commit(cls, path: Path, message: str) -> None:
        cls.git(path, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", message, "--allow-empty")

    def record(self, engine_source_dir: Path | None = None, dependency_receipt: list[Path] | None = None) -> None:
        stamp = marker(source_identity(self.repo, engine_source_dir)) + b"\0"
        plugins = []
        for name in PLUGINS:
            path = self.build / f"{name}.dll"
            path.write_bytes(name.encode("ascii") + stamp)
            plugins.append((name, str(path)))
        discovery = self.build / "discovery_resources"
        for name in DISCOVERY_FILES:
            path = discovery / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name in CATALOG_FILES:
                path.write_bytes((self.repo / "src/hdCycles/resources" / name).read_bytes())
            else:
                path.write_text(name, encoding="utf-8")
        record_build(argparse.Namespace(
            repo_root=self.repo,
            engine_source_dir=engine_source_dir,
            dependency_receipt=dependency_receipt or [],
            build_dir=self.build,
            plugin=plugins,
            discovery_dir=discovery,
            config="Release",
            project_version="0.2.0",
            houdini_version="21.0.440",
            cuda_arch=[],
            optix=False,
            osl_shader=[],
        ))

    def stage(self) -> dict:
        return stage(self.repo, self.build, self.package)

    def bundle(self) -> dict:
        return build_release(argparse.Namespace(
            repo_root=self.repo,
            package_dir=self.package,
            receipts_dir=self.receipts,
            out_dir=self.release,
            version="0.2.0",
            houdini_version="h21.0",
            platform="win64-optix",
        ))

    def test_zip_attests_build_payload_and_matching_receipts(self) -> None:
        staged = self.stage()
        for name in CATALOG_FILES:
            source = (self.repo / "src/hdCycles/resources" / name).read_bytes()
            self.assertEqual((self.package / HOUDINI_CONFIG / name).read_bytes(), source)
            self.assertEqual((self.package / DISCOVERY_RESOURCES / name).read_bytes(), source)
        self.assertFalse((self.package / "cycles/runtime_stage/config").exists())
        self.assertTrue(staged["build"]["engine"]["git_dirty"])
        self.assertFalse(staged["build"]["source"]["git_dirty"])
        manifest_sha = sha256_file(self.package / PACKAGE_MANIFEST)
        matching = {"git_head": staged["build"]["source"]["git_head"], "package_manifest_sha256": manifest_sha.lower()}
        (self.receipts / "gate_1.json").write_text(json.dumps(matching), encoding="utf-8")
        (self.receipts / "gate_2.json").write_text(json.dumps({**matching, "package_manifest_sha256": "stale"}), encoding="utf-8")
        (self.receipts / "gate_clean_install.json").write_text(json.dumps(matching), encoding="utf-8")

        result = self.bundle()
        self.assertEqual(result["receipts_included"], ["gate_1.json"])
        self.assertEqual(result["package_manifest_sha256"], manifest_sha)
        with zipfile.ZipFile(result["zip_path"]) as archive:
            manifest = json.loads(archive.read("release_manifest.json"))
            self.assertEqual(manifest["build"], staged["build"])
            self.assertEqual(set(manifest_entry["path"] for manifest_entry in manifest["files"]), set(archive.namelist()) - {"SHA256SUMS.txt", "release_manifest.json"})
            self.assertTrue(any(name.endswith("shaders/shaderDefs.usda") for name in archive.namelist()))
            self.assertFalse(any(name.endswith(".pyc") for name in archive.namelist()))

    def test_new_head_or_engine_change_invalidates_build_and_zip(self) -> None:
        self.stage()
        self.commit(self.repo, "new HEAD, same files")
        with self.assertRaisesRegex(ProvenanceError, "Build source Git identity differs"):
            self.stage()
        with self.assertRaisesRegex(ProvenanceError, "Build source Git identity differs"):
            self.bundle()

        self.record()
        self.stage()
        (self.engine / "kernel.cpp").write_bytes(b"different dirty engine patch")
        with self.assertRaisesRegex(ProvenanceError, "Build engine Git identity differs"):
            self.stage()
        with self.assertRaisesRegex(ProvenanceError, "Build engine Git identity differs"):
            self.bundle()

    def test_external_engine_build_ignores_original_engine_and_detects_selected_changes(self) -> None:
        external = self.repo.parent / "external-cycles"
        external.mkdir()
        (external / "kernel.cpp").write_bytes(b"selected engine")
        self.init_git(external)
        self.record(external)
        staged = self.stage()
        self.assertEqual(staged["build"]["engine_source_dir"], str(external.resolve()))
        (self.engine / "kernel.cpp").write_bytes(b"unrelated original dirty engine")
        self.stage()
        (external / "kernel.cpp").write_bytes(b"changed selected engine")
        with self.assertRaisesRegex(ProvenanceError, "Build engine Git identity differs"):
            self.stage()

    def test_dependency_receipt_tracks_native_provider_and_sdk(self) -> None:
        archive = self.provider / "openpgl.lib"
        sdk = self.provider / "tbb12.dll"
        archive.write_bytes(b"rebuilt official provider")
        sdk.write_bytes(b"selected SDK runtime")
        proof = self.provider / "openpgl_build_provenance.json"
        data = {"source_pin": "official pinned source", "files": [
            {"path": str(path), "sha256": sha256_file(path)} for path in (archive, sdk)
        ], "native_test": {"passed": True}}
        proof.write_text(json.dumps(data), encoding="utf-8")
        self.record(dependency_receipt=[proof])
        staged = self.stage()
        self.assertEqual(staged["build"]["dependency_receipts"][0]["data"], data)
        sdk.write_bytes(b"different SDK runtime")
        with self.assertRaisesRegex(ProvenanceError, "Dependency input changed"):
            self.stage()
        with self.assertRaisesRegex(ProvenanceError, "Dependency input changed"):
            self.bundle()
        sdk.write_bytes(b"selected SDK runtime")
        self.stage()
        proof.write_text(json.dumps({**data, "native_test": {"passed": False}}), encoding="utf-8")
        with self.assertRaisesRegex(ProvenanceError, "Dependency input changed"):
            self.stage()

    def test_modified_build_artifact_cannot_replace_staged_package(self) -> None:
        self.stage()
        manifest = sha256_file(self.package / PACKAGE_MANIFEST)
        with (self.build / "hdCycles.dll").open("ab") as stream:
            stream.write(b"changed after build")
        with self.assertRaisesRegex(ProvenanceError, "Artifact hash or size mismatch"):
            self.stage()
        self.assertEqual(sha256_file(self.package / PACKAGE_MANIFEST), manifest)
        (self.build / BUILD_RECEIPT).unlink()
        with self.assertRaisesRegex(ProvenanceError, "Cannot read provenance"):
            self.stage()

    def test_zip_rejects_extra_or_modified_payload(self) -> None:
        manifest = self.stage()
        extra = self.package / "cycles" / "added.txt"
        extra.write_text("extra", encoding="utf-8")
        with self.assertRaisesRegex(ProvenanceError, "Staged payload file set differs"):
            self.bundle()
        extra.unlink()

        relative = PLUGINS["hdCycles"]
        binary = self.package / relative
        with binary.open("ab") as stream:
            stream.write(b"changed after staging")
        with self.assertRaisesRegex(ProvenanceError, "Artifact hash or size mismatch"):
            self.bundle()
        manifest["files"][relative] = file_identity(binary)
        (self.package / PACKAGE_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ProvenanceError, "Staged artifact does not match its build receipt"):
            self.bundle()
        self.assertFalse(self.release.exists())

    def test_stager_rejects_stale_hda_even_after_rebuilding_current_binaries(self) -> None:
        self.stage()
        hda = self.repo / "houdini/otls/cycles_shader_nodes.hda"
        hda.write_bytes(b"old shader HDA with missing new sockets")
        self.git(self.repo, "add", ".")
        self.commit(self.repo, "stale HDA committed alongside new code")
        self.record()
        with self.assertRaisesRegex(ValueError, "Generated HDA library differs"):
            self.stage()

    def test_stager_rejects_generator_change_even_with_current_binary_stamp(self) -> None:
        source = self.repo / "houdini/python3.11libs/cycles_houdini/synthetic.py"
        source.write_text("# controls changed but HDA was not rebuilt\n")
        self.git(self.repo, "add", ".")
        self.commit(self.repo, "new authoring generator with old HDA")
        self.record()
        with self.assertRaisesRegex(ValueError, "generation inputs differ"):
            self.stage()

    def test_final_gate_rechecks_external_engine_and_complete_payload(self) -> None:
        external = self.repo.parent / "external-engine"
        external.mkdir()
        (external / "kernel.cpp").write_bytes(b"external native source")
        self.init_git(external)
        self.record(external)
        self.stage()
        manifest_sha = sha256_file(self.package / PACKAGE_MANIFEST)
        plugins = {name: sha256_file(self.package / name).lower() for name in PLUGINS.values()}
        result = final_package_identity(self.repo, self.package, manifest_sha, plugins)
        self.assertEqual(result["build"]["engine_source_dir"], str(external.resolve()))

        def changed_while_hashing(*args):
            observed = verify_staged_package(*args)
            (external / "kernel.cpp").write_bytes(b"engine changed while full payload was hashing")
            return observed

        with patch("run_all_gates.verify_staged_package", side_effect=changed_while_hashing):
            with self.assertRaisesRegex(ProvenanceError, "Build engine Git identity differs"):
                final_package_identity(self.repo, self.package, manifest_sha, plugins)
        (external / "kernel.cpp").write_bytes(b"source changed during clean-install gate")
        with self.assertRaisesRegex(ProvenanceError, "Build engine Git identity differs"):
            final_package_identity(self.repo, self.package, manifest_sha, plugins)
        (external / "kernel.cpp").write_bytes(b"external native source")
        (self.package / "cycles/runtime_stage/houdini/otls/cycles_render_setup.hda").write_bytes(b"payload changed")
        with self.assertRaisesRegex(ProvenanceError, "Artifact hash or size mismatch"):
            final_package_identity(self.repo, self.package, manifest_sha, plugins)

    def test_catalog_artist_copy_requires_matching_compiled_discovery(self) -> None:
        payload = self.repo / "build/catalog-layout-control"
        for name in CATALOG_FILES:
            path = payload / DISCOVERY_RESOURCES / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((self.repo / "src/hdCycles/resources" / name).read_bytes())
        stage_catalog_config(self.repo, payload)
        catalog = payload / HOUDINI_CONFIG / CATALOG_FILES[0]
        self.assertTrue(catalog.is_file())
        discovery = payload / DISCOVERY_RESOURCES / CATALOG_FILES[0]
        discovery.write_bytes(b"old native discovery catalog")
        with self.assertRaisesRegex(ProvenanceError, "Artifact hash or size mismatch"):
            stage_catalog_config(self.repo, payload)
        discovery.unlink()
        with self.assertRaisesRegex(ProvenanceError, "Expected a regular file"):
            stage_catalog_config(self.repo, payload)

    def test_packaged_python_catalog_resolves_artist_config(self) -> None:
        self.stage()
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "houdini/python3.11libs"))
        from cycles_houdini import node_catalog
        hpath = self.package / "cycles/runtime_stage/houdini"
        with patch("cycles_houdini.package_paths.houdini_root", return_value=hpath):
            self.assertEqual(node_catalog.package_catalog_path(), hpath / "config/cycles_node_catalog.json")
            self.assertEqual(node_catalog.package_ui_annotations_path(), hpath / "config/cycles_node_ui_annotations.json")


if __name__ == "__main__":
    unittest.main()
