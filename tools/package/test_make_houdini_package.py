from __future__ import annotations

import importlib.util
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import struct
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parent / "make_houdini_package.py"
ARTIST_TOOLS_SOURCE = SCRIPT.parents[2] / "houdini"
SPEC = importlib.util.spec_from_file_location("make_houdini_package", SCRIPT)
assert SPEC is not None
package_module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(package_module)


def fake_windows_dll_payload(name: str) -> bytes:
    payload = bytearray(2048)
    payload[:2] = b"MZ"
    struct.pack_into("<I", payload, 0x3C, 0x80)
    payload[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", payload, 0x84, 0x8664)
    struct.pack_into("<H", payload, 0x86, 0)
    struct.pack_into("<H", payload, 0x94, 0xF0)
    struct.pack_into("<H", payload, 0x98, 0x20B)
    payload[0x180 : 0x180 + len(name)] = name.encode("ascii")
    return bytes(payload)


def current_head() -> str:
    return subprocess.run(
        ["git", "-C", str(SCRIPT.parents[2]), "rev-parse", "HEAD"],
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def write_dependency_family(root: Path, invalid_name: str | None = None) -> None:
    for parts, names in package_module.DEPENDENCY_FAMILY_DLLS.items():
        source_dir = root.joinpath(*parts)
        source_dir.mkdir(parents=True, exist_ok=True)
        for name in names:
            payload = b"not-a-real-dll" if name == invalid_name else fake_windows_dll_payload(name)
            (source_dir / name).write_bytes(payload)


def write_prebuilt_gpu_kernels(root: Path) -> None:
    lib_root = root / "lib"
    lib_root.mkdir(parents=True, exist_ok=True)
    for name in package_module.REQUIRED_DIRECT_GPU_KERNELS:
        (lib_root / name).write_bytes(
            package_module.ZSTD_FRAME_MAGIC + f"prebuilt:{name}\n".encode("ascii")
        )


def git_object_ids(root: Path) -> dict[str, str]:
    """Create commit, tree, blob, and annotated-tag object IDs for validation."""
    for args in (
        ("init",),
        ("config", "user.email", "package-test@example.invalid"),
        ("config", "user.name", "Package Test"),
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    tracked = root / "tracked.txt"
    tracked.write_text("payload\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "tracked.txt"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", "fixture"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "tag", "-a", "fixture-tag", "-m", "fixture"],
        check=True,
        capture_output=True,
    )
    return {
        "commit": subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], text=True, capture_output=True, check=True).stdout.strip(),
        "tree": subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], text=True, capture_output=True, check=True).stdout.strip(),
        "blob": subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD:tracked.txt"], text=True, capture_output=True, check=True).stdout.strip(),
        "tag": subprocess.run(["git", "-C", str(root), "rev-parse", "fixture-tag^{tag}"], text=True, capture_output=True, check=True).stdout.strip(),
    }


class MakeHoudiniPackageTest(unittest.TestCase):
    def test_exact_direct_package_stages_built_gpu_kernels_at_runtime_root(self) -> None:
        """Catches leaving CMake-installed kernels under Hydra resources where direct mode cannot find them."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            install_root = Path(tmp_dir) / "stage"
            cmake_resource_root = install_root / "hdCycles" / "resources"
            write_prebuilt_gpu_kernels(cmake_resource_root)

            staged = package_module.stage_direct_gpu_kernels(install_root)

            self.assertEqual(
                {path.name for path in staged},
                set(package_module.REQUIRED_DIRECT_GPU_KERNELS),
            )
            for name in package_module.REQUIRED_DIRECT_GPU_KERNELS:
                self.assertEqual(
                    (install_root / "lib" / name).read_bytes(),
                    (cmake_resource_root / "lib" / name).read_bytes(),
                )

    def test_exact_direct_package_requires_prebuilt_cuda_and_optix_kernels(self) -> None:
        """Catches shipping an install-to-render package that still needs nvcc or an OptiX SDK."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            install_root = Path(tmp_dir) / "stage"
            write_prebuilt_gpu_kernels(install_root)

            package_module.validate_direct_gpu_kernels(install_root)

            missing = install_root / "lib" / "kernel_optix_shader_raytrace.ptx.zst"
            missing.unlink()
            with self.assertRaisesRegex(
                SystemExit,
                "kernel_optix_shader_raytrace.ptx.zst",
            ):
                package_module.validate_direct_gpu_kernels(install_root)

    def test_exact_direct_package_rejects_non_commit_source_ids(self) -> None:
        """Catches accepting a tree/blob/tag object as exact source provenance."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = Path(tmp_dir) / "git-fixture"
            repo.mkdir()
            objects = git_object_ids(repo)
            self.assertEqual(
                package_module.resolve_exact_git_commit(repo, objects["commit"], "control"),
                objects["commit"],
            )
            for label in ("tree", "blob", "tag"):
                with self.assertRaisesRegex(SystemExit, "commit object"):
                    package_module.resolve_exact_git_commit(repo, objects[label], "control")

    def test_exact_direct_package_rejects_series_only_houdini_build(self) -> None:
        """Catches accepting an ABI-ambiguous 20.5 package request."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "hydra").mkdir(parents=True)
            (install_root / "hydra" / "hdCycles.dll").write_bytes(b"renderer")
            (install_root / "runtime.dll").write_bytes(b"runtime")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--houdini-version",
                    "20.5",
                    "--hdk-abi",
                    "20.5.278",
                    "--exact-direct-package",
                    "--include-artist-tools",
                    "--portable-bundle-dir",
                    str(tmp / "package"),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("exact supported Houdini build", result.stderr)

    def test_exact_direct_package_records_hdk_abi_and_direct_payload(self) -> None:
        """Catches an exact package that omits its ABI or direct authoring assets."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            install_root.mkdir()
            (install_root / "runtime.dll").write_bytes(fake_windows_dll_payload("runtime"))
            direct_dso = install_root / "houdini" / "dso" / "cycles_houdini_rop.dll"
            direct_dso.parent.mkdir(parents=True)
            direct_dso.write_bytes(fake_windows_dll_payload("direct"))
            (install_root / "cycles.exe").write_bytes(b"standalone-not-part-of-direct-package")
            bin_root = install_root / "bin"
            bin_root.mkdir()
            (bin_root / "cycles.exe").write_bytes(
                b"standalone-bin-cli-not-part-of-direct-package"
            )
            houdini_bin = tmp / "houdini" / "bin"
            houdini_bin.mkdir(parents=True)
            dependency_root = tmp / "dependencies"
            write_dependency_family(dependency_root)
            kernel_source_root = tmp / "renderer" / "src"
            kernel = kernel_source_root / "kernel" / "device" / "cuda" / "kernel.cu"
            kernel.parent.mkdir(parents=True)
            kernel.write_text("// exact-package CUDA kernel fixture\n", encoding="utf-8")
            installed_kernel = (
                install_root / "source" / "kernel" / "device" / "cuda" / "kernel.cu"
            )
            installed_kernel.parent.mkdir(parents=True)
            installed_kernel.write_bytes(kernel.read_bytes())
            write_prebuilt_gpu_kernels(install_root)
            bundle = tmp / "package"
            head = current_head()
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--houdini-version",
                    "20.5.278",
                    "--hdk-abi",
                    "20.5.278",
                    "--control-repo",
                    str(SCRIPT.parents[2]),
                    "--control-commit",
                    head,
                    "--renderer-repo",
                    str(SCRIPT.parents[2]),
                    "--renderer-commit",
                    head,
                    "--exact-direct-package",
                    "--include-artist-tools",
                    "--houdini-bin-dir",
                    str(houdini_bin),
                    "--stage-oiio-openexr-family",
                    "--dependency-family-root",
                    str(dependency_root),
                    "--cycles-kernel-source-root",
                    str(kernel_source_root),
                    "--portable-bundle-dir",
                    str(bundle),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            identity = json.loads(
                (bundle / "direct_package_identity.json").read_text(encoding="utf-8")
            )
            descriptor_hash = hashlib.sha256(
                (bundle / "cycles_houdini.json").read_bytes()
            ).hexdigest().upper()
            descriptor = json.loads(
                (bundle / "cycles_houdini.json").read_text(encoding="utf-8")
            )
            runtime = bundle / "cycles_houdini" / "runtime_stage"
            expected_shipping_paths = {
                path.relative_to(runtime).as_posix()
                for path in runtime.rglob("*")
                if path.is_file()
            }
            packaged_kernel_text = (
                runtime / "source" / "kernel" / "device" / "cuda" / "kernel.cu"
            ).read_text(encoding="utf-8")
            packaged_standalone_exists = (runtime / "cycles.exe").exists()
            packaged_bin_standalone_exists = (
                runtime / "bin" / "cycles.exe"
            ).exists()
            packaged_rop_hda_exists = (
                runtime / "houdini" / "otls" / "cycles_rop.hda"
            ).exists()
            packaged_hydra_dso_exists = any(runtime.rglob("hdCycles.dll"))
            packaged_usd_renderer_config_exists = (
                runtime / "houdini" / "UsdRenderers.json"
            ).exists()

        self.assertEqual(
            identity["schema"], "cycles_houdini.direct_package_identity.v1"
        )
        self.assertEqual(identity["houdini"], {"build": "20.5.278", "hdk_abi": "20.5.278"})
        self.assertEqual(identity["control"]["selected_commit"], head)
        self.assertEqual(identity["renderer"]["selected_commit"], head)
        self.assertEqual(
            identity["package_descriptor"]["sha256"],
            descriptor_hash,
        )
        self.assertIn("cycles_direct_render_setup.hda", identity["direct_hdas"])
        self.assertIn("cycles_direct_render_target.hda", identity["direct_hdas"])
        self.assertNotIn("cycles_rop.hda", identity["direct_hdas"])
        self.assertFalse(
            packaged_rop_hda_exists,
            "The native DSO must be the sole cycles::rop::2.0 authority",
        )
        self.assertIn("cycles_node_catalog.json", identity["node_catalog"])
        self.assertFalse(packaged_standalone_exists)
        self.assertFalse(packaged_bin_standalone_exists)
        self.assertTrue(identity["runtime_dlls"])
        self.assertEqual(
            {record["path"] for record in identity["shipping_files"]},
            expected_shipping_paths,
        )
        self.assertEqual(descriptor["enable"], "$HOUDINI_VERSION == '20.5.278'")
        emitted_env = {
            name: value["value"]
            for entry in descriptor["env"]
            for name, value in entry.items()
        }
        self.assertNotIn("PXR_PLUGINPATH_NAME", emitted_env)
        self.assertFalse(packaged_hydra_dso_exists)
        self.assertFalse(packaged_usd_renderer_config_exists)
        self.assertEqual(
            emitted_env["CYCLES_KERNEL_PATH"],
            "$HOUDINI_PACKAGE_PATH/cycles_houdini/runtime_stage/source",
        )
        self.assertEqual(packaged_kernel_text, "// exact-package CUDA kernel fixture\n")
        self.assertEqual(identity["runtime_dll_closure"]["status"], "PASS")

    def test_packaged_scene_portability_rejects_machine_local_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            scenes = Path(tmp_dir)
            (scenes / "good.hip").write_bytes(b"$HIP/render/beauty.exr")
            (scenes / "bad.hip").write_bytes(
                b"C:/Users/Tyler/project/.tmp/task197/preview.exr"
            )
            with self.assertRaisesRegex(
                SystemExit, "bad.hip: c:/users/, .tmp/task"
            ):
                package_module.validate_packaged_scene_portability(scenes)

    def test_current_packaged_scenes_are_machine_path_free(self) -> None:
        package_module.validate_packaged_scene_portability(
            ARTIST_TOOLS_SOURCE / "scenes"
        )

    def test_legacy_package_resolves_its_own_artist_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            hpath = package_module.install_artist_tools_payload(Path(tmp_dir), None)
            self.assertFalse((hpath / "packages").exists())
            self.assertFalse((hpath / "python3.11libs").exists())
            # A fresh interpreter must not inherit the builder's imports.
            probe = """
import sys
from pathlib import Path
hpath = Path(sys.argv[1])
sys.path.insert(0, str(hpath / "scripts/python"))
from cycles_houdini import node_catalog, quick_material, product_shell
catalog = node_catalog.load_catalog()
node_catalog.load_ui_annotations(catalog)
assert quick_material.package_hda_path().is_file()
assert quick_material.package_hda_path().is_relative_to(hpath)
assert product_shell.structural_studio_path().is_file()
assert (hpath / "scenes/hdri/cycles_studio_garage_1k.exr").is_file()
"""
            subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(hpath)], check=True)
            (hpath / "otls/cycles_shader_nodes.hda").write_bytes(b"stale")
            with self.assertRaisesRegex(SystemExit, "validation failed"):
                package_module.validate_artist_tools_shader_catalog(hpath)

    def test_artist_tools_payload_installs_cycles_main_menu_and_guided_demo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            install_root = Path(tmp_dir) / "stage"
            hydra_root = install_root / "usd_plugins" / "hydra"
            hydra_root.mkdir(parents=True)

            hpath = package_module.install_artist_tools_payload(install_root, hydra_root)

            menu_text = (hpath / "MainMenuCommon.xml").read_text(encoding="utf-8")
            shelf_text = (hpath / "toolbar" / "cycles_houdini.shelf").read_text(
                encoding="utf-8"
            )
            artist_tools = (
                hpath
                / "scripts"
                / "python"
                / "cycles_houdini"
                / "artist_tools.py"
            ).read_text(encoding="utf-8")
            self.assertIn('<subMenu id="render_create_submenu">', menu_text)
            self.assertIn('<scriptItem id="h.create_cycles_direct">', menu_text)
            self.assertIn("<label>Cycles Render Setup</label>", menu_text)
            self.assertNotIn("<label>Cycles (Direct)</label>", menu_text)
            self.assertIn("product_shell.create_direct_product()", menu_text)
            self.assertIn("<label>Open IPR</label>", menu_text)
            self.assertIn(
                "product_shell.open_cycles_workspace(start_ipr=True)", menu_text
            )
            self.assertIn("Open Guided Studio", menu_text)
            self.assertIn("product_shell.open_structural_studio()", menu_text)
            cycles_menu = ET.fromstring(menu_text).find(
                "./menuBar/subMenu[@id='cycles_houdini_menu']"
            )
            self.assertIsNotNone(cycles_menu)
            self.assertEqual(
                [child.tag for child in cycles_menu[:2]],
                ["label", "insertBefore"],
            )
            self.assertEqual(
                cycles_menu.findtext("./insertBefore"),
                "help_menu",
            )
            compatibility = cycles_menu.find(
                "./subMenu[@id='cycles_houdini_solaris_compatibility']"
            )
            self.assertIsNotNone(compatibility)
            assert compatibility is not None
            self.assertEqual(
                compatibility.findtext("label"), "Legacy Solaris Compatibility"
            )
            self.assertEqual(
                [item.findtext("label") for item in compatibility.findall("scriptItem")],
                ["Migrate to Direct Cycles", "Open Legacy Solaris Controls..."],
            )
            self.assertIn("cycles_houdini_guided_demo", shelf_text)
            self.assertIn("product_shell.open_structural_studio", shelf_text)
            self.assertEqual(shelf_text.count("<tool name="), 10)
            self.assertNotIn("Legacy Solaris", shelf_text)
            self.assertIn("def create_cycles_render_node_from_main_menu(", artist_tools)
            self.assertIn("def create_cycles_guided_demo(", artist_tools)
            self.assertTrue((hpath / "desktop" / "Cycles.desk").is_file())
            help_root = hpath / "help" / "cycles"
            self.assertTrue((help_root / "index.html").is_file())
            self.assertTrue((help_root / "quickstart.html").is_file())
            self.assertTrue((help_root / "reference.html").is_file())
            self.assertTrue((help_root / "known-limitations.html").is_file())
            self.assertTrue((help_root / "install.md").is_file())
            self.assertFalse(
                (hpath / "scenes" / "cycles_material_lighting_studio.hip").exists()
            )
            self.assertTrue(
                (hpath / "scenes" / "cycles_solaris_material_lighting_studio.hip").is_file()
            )
            self.assertTrue(
                (hpath / "scenes" / "cycles_structural_studio.hip").is_file()
            )
            self.assertTrue((hpath / "scripts" / "456.py").is_file())

    def test_paired_debug_runtime_dlls_only_selects_known_debug_pairs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            names = (
                "OpenImageIO.dll",
                "OpenImageIO_d.dll",
                "OpenColorIO_2_3.dll",
                "OpenColorIO_d_2_3.dll",
                "tbb.dll",
                "tbb_debug.dll",
                "boost_thread-vc142-mt-x64-1_82.dll",
                "boost_thread-vc142-mt-gyd-x64-1_82.dll",
                "sycl7.dll",
                "sycl7d.dll",
                "pi_win_proxy_loader.dll",
                "pi_win_proxy_loaderd.dll",
                "unpaired_d.dll",
            )
            for name in names:
                (root / name).write_bytes(b"placeholder")

            found = package_module.paired_debug_runtime_dlls(root)

        self.assertEqual(
            {path.name for path in found},
            {
                "OpenImageIO_d.dll",
                "OpenColorIO_d_2_3.dll",
                "tbb_debug.dll",
                "boost_thread-vc142-mt-gyd-x64-1_82.dll",
                "sycl7d.dll",
                "pi_win_proxy_loaderd.dll",
            },
        )

    def test_portable_bundle_copies_runtime_and_emits_only_package_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "source_stage"
            (install_root / "hydra").mkdir(parents=True)
            (install_root / "houdini" / "scripts" / "python").mkdir(parents=True)
            stale_cache = install_root / "houdini" / "scripts" / "python" / "__pycache__" / "stale.pyc"
            stale_cache.parent.mkdir()
            stale_cache.write_bytes(b"cache")
            backup_hda = install_root / "houdini" / "otls" / "backup" / "stale.hda"
            backup_hda.parent.mkdir(parents=True)
            backup_hda.write_bytes(b"backup")
            live_hda = install_root / "houdini" / "otls" / "cycles.hda"
            live_hda.write_bytes(b"live")
            (install_root / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "cycles_dependency.dll").write_bytes(b"placeholder")
            (install_root / "cycles.exe").write_bytes(b"standalone")
            bin_root = install_root / "bin"
            bin_root.mkdir()
            (bin_root / "cycles.exe").write_bytes(b"standalone-bin")
            bundle_dir = tmp / "portable_package_dir"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--houdini-version",
                    "20.5.278",
                    "--portable-bundle-dir",
                    str(bundle_dir),
                    "--portable-prune-standalone-cli",
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            package_path = bundle_dir / "cycles_houdini.json"
            copied_root = bundle_dir / "cycles_houdini" / "runtime_stage"
            package_text = package_path.read_text(encoding="utf-8")
            package = json.loads(package_text)
            emitted_env = {
                next(iter(item)): next(iter(item.values()))["value"]
                for item in package["env"]
            }

            self.assertTrue((copied_root / "hydra" / "hdCycles.dll").is_file())
            self.assertTrue((copied_root / "cycles_dependency.dll").is_file())
            self.assertTrue((copied_root / "houdini" / "otls" / "cycles.hda").is_file())
            self.assertFalse((copied_root / "houdini" / "scripts" / "python" / "__pycache__").exists())
            self.assertFalse((copied_root / "houdini" / "otls" / "backup").exists())
            self.assertFalse((copied_root / "cycles.exe").exists())
            self.assertFalse((copied_root / "bin" / "cycles.exe").exists())
            self.assertEqual(
                package["path"],
                "$HOUDINI_PACKAGE_PATH/cycles_houdini/runtime_stage",
            )
            self.assertEqual(
                emitted_env["PXR_PLUGINPATH_NAME"],
                "$HOUDINI_PACKAGE_PATH/cycles_houdini/runtime_stage/hydra",
            )
            self.assertEqual(
                emitted_env["PATH"],
                "$HOUDINI_PACKAGE_PATH/cycles_houdini/runtime_stage",
            )
            self.assertEqual(
                package["hpath"],
                "$HOUDINI_PACKAGE_PATH/cycles_houdini/runtime_stage/houdini",
            )
            self.assertNotIn(str(install_root), package_text)

    def test_portable_bundle_preserves_standalone_cli_without_prune_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "source_stage"
            hydra = install_root / "hydra"
            hydra.mkdir(parents=True)
            (hydra / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "cycles_dependency.dll").write_bytes(b"placeholder")
            (install_root / "cycles.exe").write_bytes(b"standalone-root")
            bin_root = install_root / "bin"
            bin_root.mkdir()
            (bin_root / "cycles.exe").write_bytes(b"standalone-bin")
            bundle_dir = tmp / "portable_package_dir"

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--houdini-version",
                    "20.5.278",
                    "--portable-bundle-dir",
                    str(bundle_dir),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            copied_root = bundle_dir / "cycles_houdini" / "runtime_stage"
            self.assertEqual(
                (copied_root / "cycles.exe").read_bytes(), b"standalone-root"
            )
            self.assertEqual(
                (copied_root / "bin" / "cycles.exe").read_bytes(), b"standalone-bin"
            )

    def test_portable_bundle_rejects_leaked_scene_from_existing_staged_hpath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "source_stage"
            (install_root / "hydra").mkdir(parents=True)
            (install_root / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "cycles_dependency.dll").write_bytes(b"placeholder")
            artist_module = (
                install_root
                / "houdini"
                / "scripts"
                / "python"
                / "cycles_houdini"
                / "artist_tools.py"
            )
            artist_module.parent.mkdir(parents=True)
            artist_module.write_text("# staged artist tools\n", encoding="utf-8")
            scenes = install_root / "houdini" / "scenes"
            scenes.mkdir(parents=True)
            (scenes / "leaked.hip").write_bytes(
                b"C:/Users/Tyler/project/.tmp/task208/proof.exr"
            )
            bundle_dir = tmp / "portable_package_dir"

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--houdini-version",
                    "20.5.278",
                    "--portable-bundle-dir",
                    str(bundle_dir),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn(
                "packaged Houdini scenes retain machine-local paths",
                result.stderr,
            )
            self.assertIn("leaked.hip: c:/users/, .tmp/task", result.stderr)
            self.assertFalse(bundle_dir.exists())

    def test_portable_bundle_refuses_nonempty_destination_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "source_stage"
            (install_root / "hydra").mkdir(parents=True)
            (install_root / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "cycles_dependency.dll").write_bytes(b"placeholder")
            bundle_dir = tmp / "occupied_bundle"
            bundle_dir.mkdir()
            sentinel = bundle_dir / "keep.txt"
            sentinel.write_text("preserve", encoding="utf-8")

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--portable-bundle-dir",
                    str(bundle_dir),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("portable bundle directory must be new or empty", result.stderr)
            self.assertEqual("preserve", sentinel.read_text(encoding="utf-8"))
            self.assertFalse((bundle_dir / "cycles_houdini.json").exists())
            self.assertFalse((bundle_dir / "cycles_houdini").exists())

    def test_portable_bundle_rejects_destination_nested_in_install_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            install_root = Path(tmp_dir) / "source_stage"
            install_root.mkdir()

            with self.assertRaisesRegex(
                SystemExit, "portable bundle directory must not overlap install root"
            ):
                package_module.reject_overlapping_portable_roots(
                    install_root, install_root / "portable_package_dir"
                )

    def test_portable_bundle_rejects_name_that_escapes_destination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "source_stage"
            (install_root / "hydra").mkdir(parents=True)
            (install_root / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "cycles_dependency.dll").write_bytes(b"placeholder")
            bundle_dir = tmp / "portable_package_dir"

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--portable-bundle-dir",
                    str(bundle_dir),
                    "--name",
                    "../escaped",
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("portable package name must be one non-traversing path segment", result.stderr)
            self.assertFalse(bundle_dir.exists())
            self.assertFalse((tmp / "escaped").exists())
            self.assertFalse((tmp / "escaped.json").exists())

    def test_missing_required_staged_runtime_paths_fail_together(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            install_root = Path(tmp_dir) / "stage"
            install_root.mkdir()
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--check-only",
                    "--install-root",
                    str(install_root),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("staged runtime is not ready", result.stderr)
        self.assertIn("PXR_PLUGINPATH_NAME", result.stderr)
        self.assertIn("usd_plugins", result.stderr)
        self.assertIn("hydra", result.stderr)
        self.assertIn("PATH", result.stderr)
        self.assertIn("bin", result.stderr)
        self.assertIn("Do not use the repo-local ./install tree", result.stderr)

    def test_check_only_passes_without_output_for_ready_staged_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            install_root = Path(tmp_dir) / "stage"
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "bin").mkdir()
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "bin" / "cycles_dependency.dll").write_bytes(b"placeholder")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--check-only",
                    "--install-root",
                    str(install_root),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("staged runtime ready", result.stdout)

    def test_generated_package_emits_only_existing_contract_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "bin").mkdir()
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "bin" / "cycles_dependency.dll").write_bytes(b"placeholder")
            output = tmp / "packages" / "cycles_houdini.json"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--houdini-version",
                    "20.5.278",
                    "--output",
                    str(output),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            package = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(package["path"], str(install_root.resolve()))
        emitted_env = {
            next(iter(item)): next(iter(item.values()))["value"]
            for item in package["env"]
        }
        self.assertEqual(emitted_env["CYCLES_HOUDINI_ROOT"], str(install_root.resolve()))
        self.assertEqual(
            emitted_env["PXR_PLUGINPATH_NAME"],
            str((install_root / "usd_plugins" / "hydra").resolve()),
        )
        self.assertEqual(emitted_env["PATH"], str((install_root / "bin").resolve()))
        self.assertNotIn("LD_LIBRARY_PATH", emitted_env)
        self.assertNotIn("hpath", package)

    def test_generated_package_accepts_current_hydra_root_runtime_layout(self) -> None:
        cache_dir = ARTIST_TOOLS_SOURCE / "python3.11libs" / "cycles_houdini" / "__pycache__"
        cache_file = cache_dir / "package_copy_race_test.cpython-311.pyc"
        pyo_file = ARTIST_TOOLS_SOURCE / "python3.11libs" / "cycles_houdini" / "package_copy_race_test.pyo"
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "hydra").mkdir(parents=True)
            (install_root / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "cycles_dependency.dll").write_bytes(b"placeholder")
            cache_dir.mkdir(exist_ok=True)
            cache_file.write_bytes(b"cache")
            pyo_file.write_bytes(b"cache")
            output = tmp / "packages" / "cycles_houdini.json"
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPT),
                        "--install-root",
                        str(install_root),
                        "--include-artist-tools",
                        "--output",
                        str(output),
                    ],
                    text=True,
                    capture_output=True,
                    check=False,
                )
            finally:
                cache_file.unlink(missing_ok=True)
                pyo_file.unlink(missing_ok=True)
                try:
                    cache_dir.rmdir()
                except OSError:
                    pass

            self.assertEqual(result.returncode, 0, result.stderr)
            package = json.loads(output.read_text(encoding="utf-8"))
            hpath = install_root / "houdini"
            emitted_env = {
                next(iter(item)): next(iter(item.values()))
                for item in package["env"]
            }
            renderer_config = json.loads((hpath / "UsdRenderers.json").read_text(encoding="utf-8"))
            copied_cache_dir = hpath / "scripts" / "python" / "cycles_houdini" / "__pycache__"
            copied_pyo_file = hpath / "scripts" / "python" / "cycles_houdini" / pyo_file.name

        self.assertEqual(emitted_env["PXR_PLUGINPATH_NAME"]["value"], str((install_root / "hydra").resolve()))
        self.assertEqual(emitted_env["PXR_PLUGINPATH_NAME"]["method"], "append")
        self.assertEqual(emitted_env["PATH"]["value"], str(install_root.resolve()))
        self.assertEqual(emitted_env["PATH"]["method"], "prepend")
        self.assertEqual(emitted_env["HDCYCLES_IPR_DEFAULT_SAMPLES"], {"method": "set", "value": "32"})
        self.assertNotIn("HDCYCLES_IPR_MAX_SAMPLES", emitted_env)
        self.assertEqual(emitted_env["HDCYCLES_IPR_MAX_SAMPLES_PER_UPDATE"], {"method": "set", "value": "4"})
        self.assertEqual(emitted_env["HDCYCLES_IPR_DISPLAY_EXPOSURE_STOPS"], {"method": "set", "value": "-2"})
        self.assertEqual(emitted_env["HDCYCLES_IPR_ENABLE_EXTRA_AOVS"], {"method": "set", "value": "0"})
        self.assertEqual(emitted_env["HDCYCLES_IPR_CYCLES_DISPLAY_DRIVER"], {"method": "set", "value": "1"})
        self.assertEqual(
            emitted_env["HDCYCLES_RENDER_BUFFER_RESOURCE_MODE"],
            {"method": "set", "value": "viewport_color_hgi"},
        )
        self.assertEqual(
            emitted_env["HDCYCLES_RENDER_BUFFER_CPU_MAP_POLICY"],
            {"method": "set", "value": "preserve_until_display_upload"},
        )
        self.assertIn("HdCyclesPlugin", renderer_config)
        self.assertNotIn("hdCycles", renderer_config)
        self.assertEqual(
            renderer_config["HdCyclesPlugin"]["preloadlibraries"],
            ["$CYCLES_HOUDINI_ROOT/hydra/hdCycles.dll"],
        )
        self.assertFalse(copied_cache_dir.exists())
        self.assertFalse(copied_pyo_file.exists())

    def test_generated_package_falls_back_to_legacy_hydra_when_current_dir_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "hydra").mkdir(parents=True)
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "bin").mkdir()
            (install_root / "bin" / "cycles_dependency.dll").write_bytes(b"placeholder")
            output = tmp / "packages" / "cycles_houdini.json"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--include-artist-tools",
                    "--output",
                    str(output),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            package = json.loads(output.read_text(encoding="utf-8"))
            hpath = install_root / "houdini"
            emitted_env = {
                next(iter(item)): next(iter(item.values()))["value"]
                for item in package["env"]
            }
            renderer_config = json.loads((hpath / "UsdRenderers.json").read_text(encoding="utf-8"))

        self.assertEqual(
            emitted_env["PXR_PLUGINPATH_NAME"],
            str((install_root / "usd_plugins" / "hydra").resolve()),
        )
        self.assertEqual(
            renderer_config["HdCyclesPlugin"]["preloadlibraries"],
            ["$CYCLES_HOUDINI_ROOT/usd_plugins/hydra/hdCycles.dll"],
        )

    def test_generated_package_advertises_existing_generic_houdini_hpath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "bin").mkdir()
            (install_root / "bin" / "cycles_dependency.dll").write_bytes(b"placeholder")
            hpath = install_root / "houdini"
            hpath.mkdir()
            (hpath / "UsdRenderers.json").write_text("{}", encoding="utf-8")
            output = tmp / "packages" / "cycles_houdini.json"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--houdini-version",
                    "20.5.278",
                    "--output",
                    str(output),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            package = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(package["hpath"], str(hpath.resolve()))

    def test_stage_oiio_openexr_family_requires_complete_dependency_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "bin").mkdir()
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            dependency_root = tmp / "deps"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--check-only",
                    "--install-root",
                    str(install_root),
                    "--stage-oiio-openexr-family",
                    "--dependency-family-root",
                    str(dependency_root),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dependency family root is incomplete", result.stderr)
        self.assertIn("OpenImageIO.dll", result.stderr)
        self.assertIn("OpenEXR.dll", result.stderr)
        self.assertIn("OpenEXRCore.dll", result.stderr)
        self.assertIn("imath.dll", result.stderr)
        self.assertIn("OpenColorIO_2_5.dll", result.stderr)
        self.assertIn("tbb12.dll", result.stderr)

    def test_stage_oiio_openexr_family_rejects_placeholder_dll_stubs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "bin").mkdir()
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            dependency_root = tmp / "deps"
            write_dependency_family(dependency_root, invalid_name="OpenColorIO_2_5.dll")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--check-only",
                    "--install-root",
                    str(install_root),
                    "--stage-oiio-openexr-family",
                    "--dependency-family-root",
                    str(dependency_root),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing or invalid", result.stderr)
        self.assertIn("OpenColorIO_2_5.dll", result.stderr)
        self.assertIn("non-placeholder Windows PE payload", result.stderr)

    def test_stage_oiio_openexr_family_copies_locked_set_and_writes_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "bin").mkdir()
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            dependency_root = tmp / "deps"
            write_dependency_family(dependency_root)
            output = tmp / "packages" / "cycles_houdini.json"
            manifest_path = tmp / "reports" / "dependency_family_manifest.json"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--output",
                    str(output),
                    "--stage-oiio-openexr-family",
                    "--dependency-family-root",
                    str(dependency_root),
                    "--dependency-family-manifest",
                    str(manifest_path),
                    "--dependency-family-label",
                    "test coherent OIIO v3.1 transitive runtime",
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            staged_names = {record["name"] for record in manifest["dlls"]}
            for record in manifest["dlls"]:
                self.assertFalse(Path(record["source"]).is_absolute())
                self.assertFalse(Path(record["destination"]).is_absolute())
                self.assertTrue((install_root / record["destination"]).is_file())
                self.assertGreater(record["bytes"], 0)
                self.assertRegex(record["sha256"], r"^[0-9A-F]{64}$")
            manifest_text = manifest_path.read_text(encoding="utf-8")
            self.assertNotIn(str(tmp), manifest_text)
            self.assertEqual(manifest["install_root"], ".")
            self.assertEqual(manifest["dependency_root"], "<external-dependency-root>")
            self.assertEqual(
                manifest["claim"],
                "test coherent OIIO v3.1 transitive runtime dependency family staged atomically",
            )
            self.assertIn("Runtime plugin loading", " ".join(manifest["limitations"]))

        self.assertEqual(
            staged_names,
            {
                name
                for names in package_module.DEPENDENCY_FAMILY_DLLS.values()
                for name in names
            },
        )

    def test_runtime_closure_stages_root_dependencies_onto_emitted_bin_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            direct = install_root / "houdini" / "dso" / "cycles_houdini_rop.dll"
            hydra = install_root / "hydra" / "hdCycles.dll"
            discovery = install_root / "hydra" / "hdCyclesDiscovery.dll"
            bin_root = install_root / "bin"
            direct.parent.mkdir(parents=True)
            hydra.parent.mkdir(parents=True)
            bin_root.mkdir()
            for path in (direct, hydra, discovery):
                path.write_bytes(fake_windows_dll_payload(path.name))
            (install_root / "embree4.dll").write_bytes(fake_windows_dll_payload("embree4"))
            (install_root / "OpenImageIO.dll").write_bytes(
                fake_windows_dll_payload("wrong-root-oiio")
            )
            selected_oiio = bin_root / "OpenImageIO.dll"
            selected_oiio_bytes = fake_windows_dll_payload("selected-bin-oiio")
            selected_oiio.write_bytes(selected_oiio_bytes)
            houdini_bin = tmp / "houdini" / "bin"
            houdini_bin.mkdir(parents=True)
            (houdini_bin / "openvdb_sesi.dll").write_bytes(
                fake_windows_dll_payload("openvdb_sesi")
            )
            manifest_path = install_root / "runtime_search_path_manifest.json"

            def fake_imports(path: Path) -> list[str]:
                if path.name == "cycles_houdini_rop.dll":
                    return ["embree4.dll", "OpenImageIO.dll", "openvdb_sesi.dll"]
                if path.name in {
                    "hdCycles.dll",
                    "hdCyclesDiscovery.dll",
                    "embree4.dll",
                    "OpenImageIO.dll",
                }:
                    return ["KERNEL32.dll"]
                self.fail(f"unexpected closure staging probe: {path}")

            with patch.object(package_module, "imported_dlls", side_effect=fake_imports):
                package_module.stage_emitted_path_runtime_closure(
                    install_root, houdini_bin, manifest_path
                )

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            staged_oiio_bytes = selected_oiio.read_bytes()

        self.assertEqual(manifest["status"], "PASS")
        self.assertEqual({record["name"] for record in manifest["copied"]}, {"embree4.dll"})
        self.assertEqual(manifest["host_provided"], ["openvdb_sesi.dll"])
        self.assertEqual(staged_oiio_bytes, selected_oiio_bytes)
        self.assertNotIn(str(tmp), json.dumps(manifest))

    def test_include_artist_tools_copies_shelf_payload_and_emits_hpath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            install_root = tmp / "stage"
            (install_root / "usd_plugins" / "hydra").mkdir(parents=True)
            (install_root / "bin").mkdir()
            (install_root / "usd_plugins" / "hydra" / "hdCycles.dll").write_bytes(b"placeholder")
            (install_root / "bin" / "cycles_dependency.dll").write_bytes(b"placeholder")
            output = tmp / "packages" / "cycles_houdini.json"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--install-root",
                    str(install_root),
                    "--include-artist-tools",
                    "--output",
                    str(output),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            package = json.loads(output.read_text(encoding="utf-8"))
            hpath = install_root / "houdini"
            emitted_env = {
                next(iter(item)): next(iter(item.values()))["value"]
                for item in package["env"]
            }

            self.assertEqual(package["hpath"], str(hpath.resolve()))
            self.assertEqual(emitted_env["CYCLES_HOUDINI_ROOT"], str(install_root.resolve()))
            self.assertEqual(
                emitted_env["PYTHONPATH"],
                str((hpath / "scripts" / "python").resolve()),
            )
            python_entry = next(
                item["PYTHONPATH"]
                for item in package["env"]
                if "PYTHONPATH" in item
            )
            self.assertEqual(python_entry["method"], "prepend")
            self.assertEqual(emitted_env["HDCYCLES_IPR_DEFAULT_SAMPLES"], "32")
            self.assertNotIn("HDCYCLES_IPR_MAX_SAMPLES", emitted_env)
            self.assertEqual(emitted_env["HDCYCLES_IPR_MAX_SAMPLES_PER_UPDATE"], "4")
            self.assertEqual(emitted_env["HDCYCLES_IPR_DISPLAY_EXPOSURE_STOPS"], "-2")
            self.assertEqual(emitted_env["HDCYCLES_IPR_ENABLE_EXTRA_AOVS"], "0")
            self.assertEqual(emitted_env["HDCYCLES_IPR_CYCLES_DISPLAY_DRIVER"], "1")
            self.assertEqual(emitted_env["HDCYCLES_GPU_DIAGNOSTICS"], "1")
            self.assertEqual(
                emitted_env["HOUDINI_MENU_PATH"],
                f"{hpath.resolve()};&",
            )
            self.assertEqual(emitted_env["HDCYCLES_RENDER_BUFFER_RESOURCE_MODE"], "viewport_color_hgi")
            self.assertEqual(
                emitted_env["HDCYCLES_RENDER_BUFFER_CPU_MAP_POLICY"],
                "preserve_until_display_upload",
            )
            renderer_config_path = hpath / "UsdRenderers.json"
            self.assertTrue(renderer_config_path.is_file())
            renderer_config = json.loads(renderer_config_path.read_text(encoding="utf-8"))
            cycles_config = renderer_config["HdCyclesPlugin"]
            self.assertEqual(cycles_config["menulabel"], "Cycles (Legacy Solaris)")
            self.assertTrue(cycles_config["showinviewportmenu"])
            self.assertTrue(cycles_config["viewportrenderer"])
            self.assertIn("geometry", cycles_config["defaultpurposes"])
            self.assertIn("$CYCLES_HOUDINI_ROOT/usd_plugins/hydra/hdCycles.dll", cycles_config["preloadlibraries"])
            self.assertNotIn("hdCycles", renderer_config)
            self.assertNotIn("HdCyclesSceneViewerPlugin", renderer_config)
            self.assertTrue((hpath / "toolbar" / "cycles_houdini.shelf").is_file())
            shelf_text = (hpath / "toolbar" / "cycles_houdini.shelf").read_text(encoding="utf-8")
            menu = hpath / "MainMenuCommon.xml"
            self.assertTrue(menu.is_file())
            menu_text = menu.read_text(encoding="utf-8")
            self.assertIn('<subMenu id="render_create_submenu">', menu_text)
            self.assertIn('<scriptItem id="h.create_cycles_direct">', menu_text)
            self.assertIn("<label>Cycles Render Setup</label>", menu_text)
            self.assertNotIn("<label>Cycles (Direct)</label>", menu_text)
            self.assertIn("product_shell.create_direct_product()", menu_text)
            compatibility = ET.fromstring(menu_text).find(
                "./menuBar/subMenu[@id='cycles_houdini_menu']/subMenu[@id='cycles_houdini_solaris_compatibility']"
            )
            self.assertIsNotNone(compatibility)
            assert compatibility is not None
            self.assertEqual(
                compatibility.findtext("label"), "Legacy Solaris Compatibility"
            )
            self.assertEqual(
                [item.get("id") for item in compatibility.findall("./scriptItem")],
                [
                    "cycles_houdini_migrate_to_direct",
                    "cycles_houdini_render_controls_menu",
                ],
            )
            self.assertIn("Open Guided Studio", menu_text)
            self.assertIn("product_shell.open_structural_studio()", menu_text)
            self.assertNotIn("Open Legacy Solaris Structural Studio", menu_text)
            shelf = ET.fromstring(shelf_text)
            shelf_set = shelf.find("./shelfSet[@name='cycles_houdini']")
            self.assertIsNotNone(shelf_set)
            assert shelf_set is not None
            self.assertEqual(
                [item.get("name") for item in shelf_set.findall("./memberToolshelf")],
                ["Cycles"],
            )
            toolshelf = shelf.find("./toolshelf[@name='Cycles']")
            self.assertIsNotNone(toolshelf)
            assert toolshelf is not None
            self.assertEqual(
                [item.get("name") for item in toolshelf.findall("./memberTool")],
                [
                    "cycles_houdini_direct_product",
                    "cycles_houdini_direct_ipr_panel",
                    "cycles_houdini_direct_light",
                    "cycles_houdini_direct_light_placer",
                    "cycles_houdini_direct_focus_picker",
                    "cycles_houdini_install_object_controls",
                    "cycles_houdini_material_creator",
                    "cycles_houdini_guided_demo",
                    "cycles_houdini_smoke_fire_gallery",
                    "cycles_houdini_particles_points_gallery",
                ],
            )
            self.assertEqual(len(shelf.findall("./tool")), 10)
            self.assertIn("product_shell.open_cycles_workspace(start_ipr=True)", shelf_text)
            self.assertIn("material_workflow.show_material_creator_from_tool(kwargs)", shelf_text)
            self.assertNotIn("cycles_houdini_queue_run_next", shelf_text)
            self.assertNotIn("cycles_houdini_native_sop_pighead_demo", shelf_text)
            self.assertTrue(
                (hpath / "scenes" / "cycles_structural_studio.hip").is_file()
            )
            self.assertTrue(
                (hpath / "scenes" / "cycles_solaris_structural_studio.hip").is_file()
            )
            self.assertFalse(
                (hpath / "scenes" / "cycles_material_lighting_studio.hip").exists()
            )
            self.assertTrue(
                (hpath / "scenes" / "cycles_solaris_material_lighting_studio.hip").is_file()
            )
            self.assertTrue((hpath / "desktop" / "Cycles.desk").is_file())
            self.assertTrue((hpath / "otls" / "cycles_direct_render_setup.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_direct_render_target.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_direct_light.hda").is_file())
            self.assertTrue((hpath / "python_panels" / "cycles_render_controls.pypanel").is_file())
            self.assertTrue((hpath / "otls" / "cycles_lookdev_stage.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_native_sop_gallery.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_glass_material.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_render_setup.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_render_target_graph.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_object_render_setup.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_rop.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_universal_light.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_material.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_material_builder.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_shader_nodes.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_quick_material.hda").is_file())
            self.assertTrue((hpath / "otls" / "cycles_vop_quick_material.hda").is_file())
            self.assertTrue(
                (hpath / "viewer_states" / "cyclesLightPlacer.py").is_file()
            )
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "material_workflow.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "quick_material.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "artist_tools.py"
                ).is_file()
            )
            artist_tools = (
                hpath
                / "scripts"
                / "python"
                / "cycles_houdini"
                / "artist_tools.py"
            ).read_text(encoding="utf-8")
            self.assertIn("def require_no_missing_controls(", artist_tools)
            self.assertIn("def create_cycles_render_node_from_main_menu(", artist_tools)
            self.assertIn("def create_cycles_guided_demo(", artist_tools)
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "render_settings_bridge.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "render_controls_panel.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "hda_tools.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "light_controls.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "queue_controls.py"
                ).is_file()
            )
            queue_controls = (
                hpath
                / "scripts"
                / "python"
                / "cycles_houdini"
                / "queue_controls.py"
            ).read_text(encoding="utf-8")
            self.assertIn("cycles_houdini.artist_queue.v1", queue_controls)
            self.assertIn("prompt_and_queue_current_scene_controls", queue_controls)
            self.assertIn("format_queue_status", queue_controls)
            self.assertIn("restart_finished", queue_controls)
            self.assertIn("active_render_cancel", queue_controls)
            self.assertTrue(
                (
                    hpath
                    / "scripts"
                    / "python"
                    / "cycles_houdini"
                    / "render_settings_bridge.py"
                ).is_file()
            )


if __name__ == "__main__":
    unittest.main()
