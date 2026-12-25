from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("install_cycles_houdini.ps1")


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest().upper()


def provider_identity(packages: Path) -> str:
    payload = packages / "cycles_houdini"
    paths = {
        "PACKAGE_JSON_SHA256": packages / "cycles_houdini.json",
        "RENDER_TARGET_SHA256": payload / "runtime_stage" / "houdini" / "otls" / "cycles_render_setup.hda",
        "RENDERER_DLL_SHA256": payload / "runtime_stage" / "hydra" / "hdCycles.dll",
        "DISCOVERY_DLL_SHA256": payload / "runtime_stage" / "hydra" / "hdCyclesDiscovery.dll",
        "ARTIST_TOOLS_SHA256": payload / "runtime_stage" / "houdini" / "scripts" / "python" / "cycles_houdini" / "artist_tools.py",
    }
    identity = "".join(
        f"{label}={digest(path.read_bytes()) if path.is_file() else 'missing'}\n"
        for label, path in paths.items()
    )
    return digest(identity.encode("utf-8"))


def write_bundle(root: Path) -> Path:
    bundle = root / "bundle"
    payload = {
        "cycles_houdini.json": b'{"path":"./cycles_houdini"}\n',
        "direct_package_identity.json": b'{"schema":"direct-package-test"}\n',
        "runtime_dll_closure.json": b'{"status":"PASS"}\n',
        "cycles_houdini/runtime_stage/hydra/hdCycles.dll": b"current-renderer",
        "cycles_houdini/runtime_stage/hydra/hdCyclesDiscovery.dll": b"current-discovery",
        "cycles_houdini/runtime_stage/houdini/otls/cycles_render_setup.hda": b"current-render-target",
        "cycles_houdini/runtime_stage/houdini/scripts/python/cycles_houdini/artist_tools.py": b"current-tools",
    }
    for relative, data in payload.items():
        path = bundle / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    manifest = bundle / "package_manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "files": [
                    {"path": relative, "bytes": len(data), "sha256": digest(data)}
                    for relative, data in sorted(payload.items())
                ]
            }
        ),
        encoding="utf-8",
    )
    shutil.copy2(SCRIPT, bundle / SCRIPT.name)
    (bundle / "README.md").write_text("# Test bundle\n", encoding="utf-8")
    ledger_paths = sorted(
        [*payload, "package_manifest.json", SCRIPT.name, "README.md"]
    )
    (bundle / "MANIFEST.sha256").write_text(
        "".join(
            f"{hashlib.sha256((bundle / relative).read_bytes()).hexdigest().upper()}  {relative}\n"
            for relative in ledger_paths
        ),
        encoding="utf-8",
    )
    return bundle


def invoke(
    bundle: Path,
    *arguments: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(bundle / SCRIPT.name),
            "-BundleRoot",
            str(bundle),
            *arguments,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


@unittest.skipUnless(os.name == "nt", "Windows installer test")
class AtomicCyclesInstallerTest(unittest.TestCase):
    def _declare_build(self, bundle: Path, build: str, *, diagnostics: bool = False) -> None:
        manifest_path = bundle / "package_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["houdini_build"] = build
        if diagnostics:
            for name in ("diagnostic_inventory.json", "TASK321_SOURCE_OVERLAY.json"):
                data = b'{"purpose":"archive metadata only"}\n'
                (bundle / name).write_bytes(data)
                manifest["files"].append(
                    {"path": name, "bytes": len(data), "sha256": digest(data)}
                )
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        paths = sorted(p for p in bundle.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256")
        (bundle / "MANIFEST.sha256").write_text(
            "".join(f"{digest(p.read_bytes())}  {p.relative_to(bundle).as_posix()}\n" for p in paths),
            encoding="utf-8",
        )

    def test_declared_build_rejects_wrong_profile_version_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = write_bundle(root)
            self._declare_build(bundle, "21.0.440")
            pref = root / "isolated" / "houdini20.5"
            result = invoke(bundle, "-HoudiniUserPrefDir", str(pref), "-HoudiniVersion", "20.5",
                            "-HoudiniProcessNames", "__cycles_test_no_process__")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Package requires Houdini 21.0", result.stdout + result.stderr)
            self.assertFalse((pref / "packages").exists())

    def test_invalid_declared_build_fails_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = write_bundle(root)
            self._declare_build(bundle, "21.0.invalid")
            pref = root / "isolated" / "houdini21.0"
            result = invoke(bundle, "-HoudiniUserPrefDir", str(pref), "-HoudiniVersion", "21.0",
                            "-HoudiniProcessNames", "__cycles_test_no_process__")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Invalid package Houdini build", result.stdout + result.stderr)
            self.assertFalse((pref / "packages").exists())

    def test_matching_build_installs_payload_without_diagnostic_archive_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = write_bundle(root)
            self._declare_build(bundle, "21.0.440", diagnostics=True)
            pref = root / "isolated" / "houdini21.0"
            result = invoke(bundle, "-HoudiniUserPrefDir", str(pref), "-HoudiniVersion", "21.0",
                            "-HoudiniProcessNames", "__cycles_test_no_process__")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((pref / "packages/cycles_houdini.json").is_file())
            for name in ("diagnostic_inventory.json", "TASK321_SOURCE_OVERLAY.json"):
                self.assertEqual((bundle / name).read_bytes(), b'{"purpose":"archive metadata only"}\n')
                self.assertFalse(any(pref.rglob(name)))

    def test_audit_ignores_backup_payload_without_active_package_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            packages = pref / "packages"
            orphan_hda = (
                packages
                / "cycles_houdini_rejected_backup"
                / "runtime_stage"
                / "houdini"
                / "otls"
                / "cycles_render_setup.hda"
            )
            orphan_hda.parent.mkdir(parents=True)
            orphan_hda.write_bytes(b"preserved-backup")
            (packages / "cycles_houdini_rejected_backup.json.disabled").write_text(
                '{"path":"./cycles_houdini_rejected_backup"}\n', encoding="utf-8"
            )

            audited = invoke(
                bundle,
                "-AuditOnly",
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )

            self.assertEqual(audited.returncode, 0, audited.stderr + audited.stdout)
            self.assertIn("DISCOVERED_PROVIDER_COUNT=0", audited.stdout)
            self.assertIn("AUDIT_CONFLICT_COUNT=0", audited.stdout)
            self.assertEqual(orphan_hda.read_bytes(), b"preserved-backup")

    def test_audit_finds_third_provider_from_houdini_package_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            profile = root / "profile"
            preferences = (
                profile / "houdini20.5",
                profile / "Documents" / "houdini20.5",
            )
            for pref in preferences:
                packages = pref / "packages"
                shutil.copytree(bundle / "cycles_houdini", packages / "cycles_houdini")
                shutil.copy2(bundle / "cycles_houdini.json", packages / "cycles_houdini.json")

            external_packages = root / "external-packages"
            external_payload = external_packages / "other_cycles"
            external_hda = (
                external_payload
                / "runtime_stage"
                / "houdini"
                / "otls"
                / "cycles_render_setup.hda"
            )
            external_hda.parent.mkdir(parents=True)
            external_hda.write_bytes(b"external-render-target")
            (external_packages / "other_cycles.json").write_text(
                '{"path":"./other_cycles","renderer":"hdCycles"}\n',
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["HOME"] = str(profile)
            env["USERPROFILE"] = str(profile)
            env["HOUDINI_USER_PREF_DIR"] = ""
            env["HOUDINI_PACKAGE_DIR"] = str(external_packages)

            audited = invoke(
                bundle,
                "-AuditOnly",
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
                env=env,
            )
            self.assertEqual(audited.returncode, 0, audited.stderr + audited.stdout)
            self.assertIn("DISCOVERED_PROVIDER_COUNT=3", audited.stdout)
            self.assertIn(str(external_packages / "other_cycles.json"), audited.stdout)
            self.assertIn("AUDIT_CONFLICT_COUNT=1", audited.stdout)

            blocked = invoke(
                bundle,
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
                env=env,
            )
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("External Cycles provider is active", blocked.stderr + blocked.stdout)
            self.assertTrue(external_hda.is_file())

    def test_backup_move_failure_restores_complete_primary_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            arguments = (
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )
            first = invoke(bundle, *arguments)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            packages = pref / "packages"
            before = {
                path.relative_to(packages).as_posix(): digest(path.read_bytes())
                for path in packages.rglob("*")
                if path.is_file() and ".backup-" not in path.as_posix()
            }

            failed = invoke(bundle, *arguments, "-TestFaultAfter", "backup_payload")

            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("Injected test failure after backup payload move", failed.stderr + failed.stdout)
            after = {
                path.relative_to(packages).as_posix(): digest(path.read_bytes())
                for path in packages.rglob("*")
                if path.is_file()
                and ".backup-" not in path.as_posix()
                and ".failed-" not in path.as_posix()
                and ".installing-" not in path.as_posix()
            }
            self.assertEqual(after, before)
            self.assertTrue((packages / "cycles_houdini").is_dir())
            self.assertTrue((packages / "cycles_houdini.json").is_file())
            self.assertTrue((packages / ".cycles_houdini.install-receipt.json").is_file())

    def test_complete_unreceipted_provider_requires_explicit_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            packages = pref / "packages"
            shutil.copytree(bundle / "cycles_houdini", packages / "cycles_houdini")
            shutil.copy2(bundle / "cycles_houdini.json", packages / "cycles_houdini.json")

            installed = invoke(
                bundle,
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )

            self.assertNotEqual(installed.returncode, 0)
            self.assertIn(
                "Unreceipted Cycles provider requires explicit reconciliation",
                installed.stderr + installed.stdout,
            )
            self.assertTrue((packages / "cycles_houdini").is_dir())
            self.assertTrue((packages / "cycles_houdini.json").is_file())
            self.assertFalse(list(packages.glob(".cycles_houdini.backup-*")))

    def test_default_primary_matches_houdini_home_preference_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            profile = root / "profile"
            home_pref = profile / "houdini20.5"
            documents_pref = profile / "Documents" / "houdini20.5"
            home_pref.mkdir(parents=True)
            documents_pref.mkdir(parents=True)
            env = os.environ.copy()
            env["HOME"] = str(profile)
            env["USERPROFILE"] = str(profile)
            env["HOUDINI_USER_PREF_DIR"] = ""

            installed = invoke(
                bundle,
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
                env=env,
            )

            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            self.assertIn(f"HOUDINI_USER_PREF_DIR={home_pref}", installed.stdout)
            self.assertTrue((home_pref / "packages" / "cycles_houdini.json").is_file())
            self.assertFalse(
                (documents_pref / "packages" / "cycles_houdini.json").exists()
            )

    def test_audit_only_reports_both_standard_roots_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            profile = root / "profile"
            preferences = (
                profile / "houdini20.5",
                profile / "Documents" / "houdini20.5",
            )
            for index, pref in enumerate(preferences, start=1):
                packages = pref / "packages"
                stale_payload = packages / "cycles_houdini"
                stale_hda = (
                    stale_payload
                    / "runtime_stage"
                    / "houdini"
                    / "otls"
                    / "cycles_render_setup.hda"
                )
                stale_hda.parent.mkdir(parents=True, exist_ok=True)
                stale_hda.write_bytes(f"audit-provider-{index}".encode())
                (packages / "cycles_houdini.json").write_text(
                    '{"path":"./cycles_houdini"}\n', encoding="utf-8"
                )

            env = os.environ.copy()
            env["HOME"] = str(profile)
            env["USERPROFILE"] = str(profile)
            env["HOUDINI_USER_PREF_DIR"] = ""
            audited = invoke(
                bundle,
                "-AuditOnly",
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
                env=env,
            )

            self.assertEqual(audited.returncode, 0, audited.stderr + audited.stdout)
            self.assertIn("PASS: Cycles provider audit", audited.stdout)
            self.assertIn("DISCOVERED_PROVIDER_COUNT=2", audited.stdout)
            for index, pref in enumerate(preferences, start=1):
                self.assertEqual(
                    (
                        pref
                        / "packages"
                        / "cycles_houdini"
                        / "runtime_stage"
                        / "houdini"
                        / "otls"
                        / "cycles_render_setup.hda"
                    ).read_bytes(),
                    f"audit-provider-{index}".encode(),
                )
                self.assertFalse(list((pref / "packages").glob(".cycles_houdini.backup-*")))

    def test_receipt_allows_generated_python_cache_but_not_source_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            arguments = (
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )
            first = invoke(bundle, *arguments)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)

            python_root = (
                pref
                / "packages"
                / "cycles_houdini"
                / "runtime_stage"
                / "houdini"
                / "scripts"
                / "python"
                / "cycles_houdini"
            )
            cache = python_root / "__pycache__" / "artist_tools.cpython-311.pyc"
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(b"runtime-generated-bytecode")

            repeated = invoke(bundle, *arguments)
            self.assertEqual(repeated.returncode, 0, repeated.stderr + repeated.stdout)

            (python_root / "artist_tools.py").write_bytes(b"modified-source")
            dirty = invoke(bundle, *arguments)
            self.assertNotEqual(dirty.returncode, 0)
            self.assertIn(
                "Dirty Cycles provider does not match its install receipt",
                dirty.stderr + dirty.stdout,
            )

    def test_reinstall_rejects_dirty_receipted_provider_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            arguments = (
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )
            first = invoke(bundle, *arguments)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)

            packages = pref / "packages"
            receipt = packages / ".cycles_houdini.install-receipt.json"
            self.assertTrue(receipt.is_file())
            installed_hda = (
                packages
                / "cycles_houdini"
                / "runtime_stage"
                / "houdini"
                / "otls"
                / "cycles_render_setup.hda"
            )
            installed_hda.write_bytes(b"locally-modified-render-target")

            repeated = invoke(bundle, *arguments)

            self.assertNotEqual(repeated.returncode, 0)
            self.assertIn(
                "Dirty Cycles provider does not match its install receipt",
                repeated.stderr + repeated.stdout,
            )
            self.assertEqual(installed_hda.read_bytes(), b"locally-modified-render-target")
            self.assertTrue(receipt.is_file())
            self.assertFalse(list(packages.glob(".cycles_houdini.backup-*")))

    def test_uninstall_removes_complete_packages_from_both_standard_roots_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            profile = root / "profile"
            preferences = (
                profile / "houdini20.5",
                profile / "Documents" / "houdini20.5",
            )
            unrelated_files: list[Path] = []
            for pref in preferences:
                packages = pref / "packages"
                packages.mkdir(parents=True, exist_ok=True)
                shutil.copytree(
                    bundle / "cycles_houdini", packages / "cycles_houdini"
                )
                shutil.copy2(
                    bundle / "cycles_houdini.json", packages / "cycles_houdini.json"
                )
                unrelated = packages / "keep_me.json"
                unrelated.write_text("keep", encoding="utf-8")
                unrelated_files.append(unrelated)

            env = os.environ.copy()
            env["HOME"] = str(profile)
            env["USERPROFILE"] = str(profile)
            env["HOUDINI_USER_PREF_DIR"] = ""
            identities = [provider_identity(pref / "packages") for pref in preferences]
            removed = invoke(
                bundle,
                "-Uninstall",
                "-ReconcileProviderIdentity",
                ";".join(identities),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
                env=env,
            )

            self.assertEqual(removed.returncode, 0, removed.stderr + removed.stdout)
            self.assertIn("REMOVED_PROVIDER_COUNT=2", removed.stdout)
            for pref, unrelated in zip(preferences, unrelated_files):
                self.assertFalse((pref / "packages" / "cycles_houdini").exists())
                self.assertFalse((pref / "packages" / "cycles_houdini.json").exists())
                self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")

    def test_reports_exact_installed_provider_paths_and_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"

            installed = invoke(
                bundle,
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )

            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            expected = {
                "PACKAGE_JSON": pref / "packages" / "cycles_houdini.json",
                "PACKAGE_MANIFEST": pref / "packages" / "cycles_houdini" / "package_manifest.json",
                "RENDERER_DLL": pref / "packages" / "cycles_houdini" / "runtime_stage" / "hydra" / "hdCycles.dll",
                "DISCOVERY_DLL": pref / "packages" / "cycles_houdini" / "runtime_stage" / "hydra" / "hdCyclesDiscovery.dll",
                "RENDER_TARGET_HDA": pref / "packages" / "cycles_houdini" / "runtime_stage" / "houdini" / "otls" / "cycles_render_setup.hda",
                "ARTIST_TOOLS": pref / "packages" / "cycles_houdini" / "runtime_stage" / "houdini" / "scripts" / "python" / "cycles_houdini" / "artist_tools.py",
            }
            for label, path in expected.items():
                self.assertIn(f"{label}_PATH={path}", installed.stdout)
                self.assertIn(f"{label}_SHA256={digest(path.read_bytes())}", installed.stdout)

            installed_manifest = expected["PACKAGE_MANIFEST"]
            self.assertEqual(
                installed_manifest.read_bytes(),
                (bundle / "package_manifest.json").read_bytes(),
            )
            receipt = json.loads(
                (pref / "packages" / ".cycles_houdini.install-receipt.json").read_text(
                    encoding="utf-8-sig"
                )
            )
            receipt_files = {entry["path"]: entry for entry in receipt["files"]}
            self.assertEqual(
                receipt_files["cycles_houdini/package_manifest.json"],
                {
                    "path": "cycles_houdini/package_manifest.json",
                    "bytes": installed_manifest.stat().st_size,
                    "sha256": digest(installed_manifest.read_bytes()),
                },
            )

    def test_reconciles_complete_packages_across_both_standard_preference_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            profile = root / "profile"
            primary_pref = profile / "houdini20.5"
            secondary_pref = profile / "Documents" / "houdini20.5"

            for index, pref in enumerate((primary_pref, secondary_pref), start=1):
                packages = pref / "packages"
                stale_payload = packages / "cycles_houdini"
                stale_hda = (
                    stale_payload
                    / "runtime_stage"
                    / "houdini"
                    / "otls"
                    / "cycles_render_setup.hda"
                )
                stale_hda.parent.mkdir(parents=True, exist_ok=True)
                stale_hda.write_bytes(f"stale-render-target-{index}".encode())
                (packages / "cycles_houdini.json").write_text(
                    '{"path":"./cycles_houdini"}\n', encoding="utf-8"
                )

            env = os.environ.copy()
            env["HOME"] = str(profile)
            env["USERPROFILE"] = str(profile)
            env["HOUDINI_USER_PREF_DIR"] = ""
            identities = [
                provider_identity(pref / "packages")
                for pref in (primary_pref, secondary_pref)
            ]
            installed = invoke(
                bundle,
                "-ReconcileProviderIdentity",
                ";".join(identities),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
                env=env,
            )

            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            self.assertIn("DISCOVERED_PROVIDER_COUNT=2", installed.stdout)
            self.assertIn(f"HOUDINI_USER_PREF_DIR={primary_pref}", installed.stdout)
            self.assertFalse((secondary_pref / "packages" / "cycles_houdini").exists())
            self.assertFalse((secondary_pref / "packages" / "cycles_houdini.json").exists())
            self.assertEqual(
                (
                    primary_pref
                    / "packages"
                    / "cycles_houdini"
                    / "runtime_stage"
                    / "houdini"
                    / "otls"
                    / "cycles_render_setup.hda"
                ).read_bytes(),
                b"current-render-target",
            )
            for index, pref in enumerate((primary_pref, secondary_pref), start=1):
                backups = list((pref / "packages").glob(".cycles_houdini.backup-*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(
                    (
                        backups[0]
                        / "cycles_houdini"
                        / "runtime_stage"
                        / "houdini"
                        / "otls"
                        / "cycles_render_setup.hda"
                    ).read_bytes(),
                    f"stale-render-target-{index}".encode(),
                )

    def test_rejects_incomplete_provider_without_mutating_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            orphan_hda = (
                pref
                / "packages"
                / "cycles_houdini"
                / "runtime_stage"
                / "houdini"
                / "otls"
                / "cycles_render_setup.hda"
            )
            orphan_hda.parent.mkdir(parents=True, exist_ok=True)
            orphan_hda.write_bytes(b"unknown-local-provider")

            installed = invoke(
                bundle,
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )

            self.assertNotEqual(installed.returncode, 0)
            self.assertIn(
                "Incomplete or unknown Cycles provider found",
                installed.stderr + installed.stdout,
            )
            self.assertEqual(orphan_hda.read_bytes(), b"unknown-local-provider")
            self.assertFalse(
                list((pref / "packages").glob(".cycles_houdini.backup-*"))
            )

    def test_uninstall_removes_only_active_cycles_package_and_is_idempotent(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"installer is missing: {SCRIPT}")
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            packages = pref / "packages"
            unrelated = packages / "keep_me.json"

            installed = invoke(
                bundle,
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            unrelated.write_text("keep", encoding="utf-8")

            process_guard = invoke(
                bundle,
                "-Uninstall",
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                Path(sys.executable).stem,
            )
            self.assertNotEqual(process_guard.returncode, 0)
            self.assertIn("Close Houdini", process_guard.stderr + process_guard.stdout)
            self.assertTrue((packages / "cycles_houdini").is_dir())
            self.assertTrue((packages / "cycles_houdini.json").is_file())

            removed = invoke(
                bundle,
                "-Uninstall",
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )
            self.assertEqual(removed.returncode, 0, removed.stderr + removed.stdout)
            self.assertIn("PASS: Cycles for Houdini uninstalled", removed.stdout)
            self.assertFalse((packages / "cycles_houdini").exists())
            self.assertFalse((packages / "cycles_houdini.json").exists())
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")

            repeated = invoke(
                bundle,
                "-Uninstall",
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )
            self.assertEqual(repeated.returncode, 0, repeated.stderr + repeated.stdout)
            self.assertIn("ALREADY_UNINSTALLED=true", repeated.stdout)
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")

    def test_repeat_installs_prune_to_the_backup_retention_and_keep_the_newest(self) -> None:
        """Every install backs the old provider up in full, so a profile reinstalled often
        grows one payload copy per install and never sheds any. Retention keeps the newest
        few -- which must always include the rollback target just written -- and prunes the
        rest only after the new install is receipted."""
        self.assertTrue(SCRIPT.is_file(), f"installer is missing: {SCRIPT}")
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            packages = pref / "packages"

            def install(*extra: str) -> subprocess.CompletedProcess[str]:
                result = invoke(
                    bundle,
                    "-HoudiniUserPrefDir",
                    str(pref),
                    "-HoudiniProcessNames",
                    "__cycles_test_no_process__",
                    *extra,
                )
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertIn("PASS: Cycles for Houdini installed", result.stdout)
                return result

            def backups() -> list[str]:
                return sorted(
                    path.name for path in packages.glob(".cycles_houdini.backup-*")
                )

            # An unrelated directory and a legacy pre-retention leftover: neither matches
            # the name the installer itself writes, so neither may ever be pruned.
            first = install()
            self.assertIn("BACKUP=none", first.stdout)
            bystander = packages / "cycles_houdini_r34_previous"
            bystander.mkdir()
            (bystander / "keep.txt").write_bytes(b"not ours")

            for _ in range(4):
                install("-BackupRetention", "0")
            kept_all = backups()
            self.assertEqual(len(kept_all), 4, kept_all)

            pruned = install("-BackupRetention", "2")
            kept = set(backups())
            written = Path(
                next(
                    line for line in pruned.stdout.splitlines() if line.startswith("BACKUP=")
                ).split("=", 1)[1]
            ).name
            self.assertEqual(len(kept), 2, kept)
            # The rollback target this install just wrote is never the one pruned, and
            # everything pruned came from the earlier installs.
            self.assertIn(written, kept)
            self.assertEqual(len(set(kept_all) - kept), 3, kept)
            self.assertIn("BACKUP_RETENTION=2", pruned.stdout)
            self.assertNotIn("BACKUP_PRUNED=none", pruned.stdout)
            self.assertNotIn("BACKUP_PRUNE_WARNING=", pruned.stdout)

            # A second retained install is idempotent: it prunes its own predecessor down
            # to the same count rather than growing again.
            self.assertEqual(len(set(backups())), 2)
            install("-BackupRetention", "2")
            self.assertEqual(len(set(backups())), 2)

            self.assertTrue((bystander / "keep.txt").is_file())
            self.assertTrue(
                (packages / "cycles_houdini" / "runtime_stage" / "hydra" / "hdCycles.dll").is_file()
            )

    def test_replaces_stale_payload_preserves_backup_and_fails_closed(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"installer is missing: {SCRIPT}")
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bundle = write_bundle(root)
            pref = root / "explicit-pref" / "houdini20.5"
            live = pref / "packages" / "cycles_houdini"
            stale_dll = live / "runtime_stage" / "hydra" / "hdCycles.dll"
            stale_extra = live / "runtime_stage" / "stale.pyc"
            stale_dll.parent.mkdir(parents=True, exist_ok=True)
            stale_dll.write_bytes(b"stale-renderer")
            stale_extra.write_bytes(b"stale-extra")
            (pref / "packages" / "cycles_houdini.json").write_bytes(
                (bundle / "cycles_houdini.json").read_bytes()
            )

            process_guard = invoke(
                bundle,
                "-HoudiniUserPrefDir",
                str(pref),
                "-HoudiniProcessNames",
                Path(sys.executable).stem,
            )
            self.assertNotEqual(process_guard.returncode, 0)
            self.assertIn("Close Houdini", process_guard.stderr + process_guard.stdout)
            self.assertEqual(stale_dll.read_bytes(), b"stale-renderer")

            installed = invoke(
                bundle,
                "-HoudiniUserPrefDir",
                str(pref),
                "-ReconcileProviderIdentity",
                provider_identity(pref / "packages"),
                "-HoudiniProcessNames",
                "__cycles_test_no_process__",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            self.assertIn("PASS: Cycles for Houdini installed", installed.stdout)

            source_root = bundle / "cycles_houdini"
            source_files = {
                path.relative_to(source_root).as_posix(): digest(path.read_bytes())
                for path in source_root.rglob("*")
                if path.is_file()
            }
            source_files["package_manifest.json"] = digest(
                (bundle / "package_manifest.json").read_bytes()
            )
            installed_files = {
                path.relative_to(live).as_posix(): digest(path.read_bytes())
                for path in live.rglob("*")
                if path.is_file()
            }
            self.assertEqual(installed_files, source_files)
            self.assertFalse(stale_extra.exists())
            self.assertEqual(
                (pref / "packages" / "cycles_houdini.json").read_bytes(),
                (bundle / "cycles_houdini.json").read_bytes(),
            )

            backups = list((pref / "packages").glob(".cycles_houdini.backup-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(
                (backups[0] / "cycles_houdini" / "runtime_stage" / "hydra" / "hdCycles.dll").read_bytes(),
                b"stale-renderer",
            )
            self.assertTrue(
                (backups[0] / "cycles_houdini" / "runtime_stage" / "stale.pyc").is_file()
            )


if __name__ == "__main__":
    unittest.main()
