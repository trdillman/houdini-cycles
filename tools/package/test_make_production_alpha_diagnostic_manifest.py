from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parent / "make_production_alpha_diagnostic_manifest.py"
REPO_ROOT = SCRIPT.parents[2]
SPEC = importlib.util.spec_from_file_location(
    "make_production_alpha_diagnostic_manifest", SCRIPT
)
assert SPEC is not None
manifest_module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(manifest_module)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def git_object_ids(root: Path) -> dict[str, str]:
    for args in (
        ("init",),
        ("config", "user.email", "package-test@example.invalid"),
        ("config", "user.name", "Package Test"),
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    tracked = root / "tracked.txt"
    tracked.write_text("payload\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "tracked.txt"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "tag", "-a", "fixture-tag", "-m", "fixture"], check=True, capture_output=True)
    def resolve(revision: str) -> str:
        return subprocess.run(["git", "-C", str(root), "rev-parse", revision], text=True, capture_output=True, check=True).stdout.strip()
    return {
        "commit": resolve("HEAD"),
        "tree": resolve("HEAD^{tree}"),
        "blob": resolve("HEAD:tracked.txt"),
        "tag": resolve("fixture-tag^{tag}"),
    }


def shipping_files(runtime: Path) -> list[dict[str, str]]:
    return [
        {"path": path.relative_to(runtime).as_posix(), "sha256": sha256(path)}
        for path in sorted(runtime.rglob("*"))
        if path.is_file()
    ]


class DirectPackageManifestTest(unittest.TestCase):
    def test_direct_manifest_rejects_non_commit_source_ids(self) -> None:
        """Catches a tag, tree, or blob rebinding a selected source revision."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = Path(tmp_dir) / "git-fixture"
            repo.mkdir()
            objects = git_object_ids(repo)
            self.assertEqual(
                manifest_module.resolve_exact_git_commit(repo, objects["commit"], "renderer"),
                objects["commit"],
            )
            for label in ("tree", "blob", "tag"):
                with self.assertRaisesRegex(SystemExit, "commit object"):
                    manifest_module.resolve_exact_git_commit(repo, objects[label], "renderer")

    def test_direct_manifest_binds_exact_hdk_and_direct_payload_hashes(self) -> None:
        """Catches a manifest that drops direct payload identity after packaging."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            package = Path(tmp_dir) / "package"
            runtime = package / "cycles_houdini" / "runtime_stage"
            hpath = runtime / "houdini"
            hda_root = hpath / "otls"
            dso_root = hpath / "dso"
            catalog_root = hpath / "config"
            scripts_root = hpath / "scripts" / "python" / "cycles_houdini"
            hda_root.mkdir(parents=True)
            dso_root.mkdir()
            catalog_root.mkdir()
            scripts_root.mkdir(parents=True)
            icon = catalog_root / "Cycles_RenderSetup.svg"
            icon.write_text("<svg/>", encoding="utf-8")
            direct_dso = dso_root / "cycles_houdini_rop.dll"
            direct_dso.write_bytes(b"renderer")
            (runtime / "runtime.dll").write_bytes(b"runtime")
            direct_hdas = {}
            for name in (
                "cycles_direct_render_setup.hda",
                "cycles_direct_render_target.hda",
                "cycles_direct_light.hda",
            ):
                path = hda_root / name
                path.write_bytes(name.encode("ascii"))
                direct_hdas[name] = {
                    "path": path.relative_to(runtime).as_posix(),
                    "sha256": sha256(path),
                }
            node_catalog = {}
            for name in (
                "cycles_node_catalog.json",
                "cycles_node_ui_annotations.json",
                "cycles_shader_nodes_manifest.json",
            ):
                path = catalog_root / name
                path.write_text("{}", encoding="utf-8")
                node_catalog[name] = {
                    "path": path.relative_to(runtime).as_posix(),
                    "sha256": sha256(path),
                }
            script = scripts_root / "direct_product_graph.py"
            script.write_text("# direct", encoding="utf-8")
            descriptor = package / "cycles_houdini.json"
            descriptor.write_text("{}", encoding="utf-8")
            head = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            identity_path = package / "direct_package_identity.json"
            identity_path.write_text(
                json.dumps(
                    {
                        "schema": "cycles_houdini.direct_package_identity.v1",
                        "houdini": {"build": "20.5.278", "hdk_abi": "20.5.278"},
                        "control": {"selected_commit": head},
                        "renderer": {"selected_commit": head},
                        "package_descriptor": {
                            "path": "cycles_houdini.json",
                            "sha256": sha256(descriptor),
                        },
                        "direct_hdas": direct_hdas,
                        "node_catalog": node_catalog,
                        "scripts": [
                            {
                                "path": script.relative_to(runtime).as_posix(),
                                "sha256": sha256(script),
                            }
                        ],
                        "artist_assets": [
                            {
                                "path": icon.relative_to(runtime).as_posix(),
                                "sha256": sha256(icon),
                            }
                        ],
                        "runtime_dlls": [
                            {
                                "path": path.relative_to(runtime).as_posix(),
                                "sha256": sha256(path),
                            }
                            for path in sorted(runtime.rglob("*.dll"))
                        ],
                        "shipping_files": shipping_files(runtime),
                    }
                ),
                encoding="utf-8",
            )
            output = package / "package_manifest.json"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--package-root",
                    str(package),
                    "--control-repo",
                    str(REPO_ROOT),
                    "--control-commit",
                    head,
                    "--renderer-repo",
                    str(REPO_ROOT),
                    "--renderer-commit",
                    head,
                    "--renderer-dll-sha256",
                    sha256(direct_dso),
                    "--houdini-build",
                    "20.5.278",
                    "--runtime-relative",
                    "cycles_houdini/runtime_stage",
                    "--direct-package-identity",
                    str(identity_path),
                    "--output",
                    str(output),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(manifest["package_kind"], "direct_exact_build")
        self.assertEqual(manifest["hdk_abi"], "20.5.278")
        self.assertEqual(
            manifest["direct_package_identity"]["direct_hdas"], direct_hdas
        )

    def test_direct_manifest_rejects_post_generation_payload_tampering(self) -> None:
        """Catches changed or newly added shipping payload after identity generation."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            package = Path(tmp_dir) / "package"
            runtime = package / "cycles_houdini" / "runtime_stage"
            hda_root = runtime / "houdini" / "otls"
            dso_root = runtime / "houdini" / "dso"
            catalog_root = runtime / "houdini" / "config"
            scripts_root = runtime / "houdini" / "scripts" / "python" / "cycles_houdini"
            hda_root.mkdir(parents=True)
            dso_root.mkdir()
            catalog_root.mkdir()
            scripts_root.mkdir(parents=True)
            hda = hda_root / "cycles_direct_render_setup.hda"
            target_hda = hda_root / "cycles_direct_render_target.hda"
            light_hda = hda_root / "cycles_direct_light.hda"
            for path in (hda, target_hda, light_hda):
                path.write_bytes(path.name.encode("ascii"))
            catalog = {}
            for name in (
                "cycles_node_catalog.json",
                "cycles_node_ui_annotations.json",
                "cycles_shader_nodes_manifest.json",
            ):
                path = catalog_root / name
                path.write_text("{}", encoding="utf-8")
                catalog[name] = {"path": path.relative_to(runtime).as_posix(), "sha256": sha256(path)}
            script = scripts_root / "direct_product_graph.py"
            script.write_text("# direct", encoding="utf-8")
            asset = catalog_root / "Cycles_RenderSetup.svg"
            asset.write_text("<svg/>", encoding="utf-8")
            renderer = dso_root / "cycles_houdini_rop.dll"
            support = dso_root / "cycles_support.dll"
            renderer.write_bytes(b"renderer")
            support.write_bytes(b"support")
            descriptor = package / "cycles_houdini.json"
            descriptor.write_text("{}", encoding="utf-8")
            head = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True, capture_output=True, check=True).stdout.strip()
            identity_path = package / "direct_package_identity.json"
            identity_path.write_text(
                json.dumps(
                    {
                        "schema": "cycles_houdini.direct_package_identity.v1",
                        "houdini": {"build": "20.5.278", "hdk_abi": "20.5.278"},
                        "control": {"selected_commit": head},
                        "renderer": {"selected_commit": head},
                        "package_descriptor": {"path": "cycles_houdini.json", "sha256": sha256(descriptor)},
                        "direct_hdas": {
                            path.name: {"path": path.relative_to(runtime).as_posix(), "sha256": sha256(path)}
                            for path in (hda, target_hda, light_hda)
                        },
                        "node_catalog": catalog,
                        "scripts": [{"path": script.relative_to(runtime).as_posix(), "sha256": sha256(script)}],
                        "artist_assets": [{"path": asset.relative_to(runtime).as_posix(), "sha256": sha256(asset)}],
                        "runtime_dlls": [
                            {"path": path.relative_to(runtime).as_posix(), "sha256": sha256(path)}
                            for path in (support, renderer)
                        ],
                        "shipping_files": shipping_files(runtime),
                    }
                ),
                encoding="utf-8",
            )
            command = [
                sys.executable, str(SCRIPT), "--package-root", str(package),
                "--control-repo", str(REPO_ROOT), "--control-commit", head,
                "--renderer-repo", str(REPO_ROOT), "--renderer-commit", head,
                "--renderer-dll-sha256", sha256(renderer), "--houdini-build", "20.5.278",
                "--runtime-relative", "cycles_houdini/runtime_stage",
                "--direct-package-identity", str(identity_path), "--output",
            ]
            for label, path in (("hda", hda), ("script", script), ("asset", asset), ("dll", support)):
                original = path.read_bytes()
                path.write_bytes(original + b" tampered")
                result = subprocess.run(
                    [*command, str(package / "package_manifest.json")],
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn("hash mismatch", result.stderr)
                path.write_bytes(original)

            for label, path, content in (
                (
                    "undeclared added shipping script",
                    scripts_root / "post_identity_shipping_script.py",
                    b"# added after identity\n",
                ),
                (
                    "undeclared added shipping asset",
                    catalog_root / "post_identity_shipping_asset.svg",
                    b"<svg/>",
                ),
                (
                    "undeclared added shipping DLL",
                    dso_root / "post_identity_shipping.dll",
                    b"runtime DLL",
                ),
            ):
                path.write_bytes(content)
                result = subprocess.run(
                    [*command, str(package / "package_manifest.json")],
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0, f"{label}: {result.stderr}")
                self.assertIn("shipping runtime file inventory", result.stderr)
                path.unlink()

    def test_shipping_runtime_file_policy_excludes_only_caches_and_backups(self) -> None:
        """Keeps the direct identity exclusion policy explicit and limited."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            runtime = Path(tmp_dir)
            included = runtime / "houdini" / "scripts" / "live.py"
            included.parent.mkdir(parents=True)
            included.write_text("live = True\n", encoding="utf-8")
            root_backup_named_file = runtime / "backup-notes.txt"
            root_backup_named_file.write_text("ship me\n", encoding="utf-8")
            cached = runtime / "houdini" / "scripts" / "__pycache__" / "live.pyc"
            cached.parent.mkdir()
            cached.write_bytes(b"cache")
            backup = runtime / "houdini" / "otls" / "backup" / "old.hda"
            backup.parent.mkdir(parents=True)
            backup.write_bytes(b"backup")
            bytecode = runtime / "orphan.pyo"
            bytecode.write_bytes(b"bytecode")

            records = manifest_module.shipping_runtime_file_records(runtime)

        self.assertEqual(
            {record["path"] for record in records},
            {"backup-notes.txt", "houdini/scripts/live.py"},
        )

    def test_direct_manifest_rejects_identity_for_a_different_houdini_build(self) -> None:
        """Catches a package manifest rebinding an H20 payload as an H21 package."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            package = Path(tmp_dir) / "package"
            runtime = package / "cycles_houdini" / "runtime_stage"
            hpath = runtime / "houdini"
            dso_root = hpath / "dso"
            dso_root.mkdir(parents=True)
            direct_dso = dso_root / "cycles_houdini_rop.dll"
            direct_dso.write_bytes(b"renderer")
            (package / "cycles_houdini.json").write_text("{}", encoding="utf-8")
            (package / "direct_package_identity.json").write_text(
                json.dumps(
                    {
                        "schema": "cycles_houdini.direct_package_identity.v1",
                        "houdini": {"build": "20.5.278", "hdk_abi": "20.5.278"},
                        "direct_hdas": {},
                        "node_catalog": {},
                        "runtime_dlls": [],
                    }
                ),
                encoding="utf-8",
            )
            head = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--package-root",
                    str(package),
                    "--control-repo",
                    str(REPO_ROOT),
                    "--control-commit",
                    head,
                    "--renderer-repo",
                    str(REPO_ROOT),
                    "--renderer-commit",
                    head,
                    "--renderer-dll-sha256",
                    sha256(direct_dso),
                    "--houdini-build",
                    "21.0.440",
                    "--runtime-relative",
                    "cycles_houdini/runtime_stage",
                    "--direct-package-identity",
                    str(package / "direct_package_identity.json"),
                    "--output",
                    str(package / "package_manifest.json"),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match requested Houdini build", result.stderr)
