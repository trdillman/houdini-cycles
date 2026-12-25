from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest


MODULE_PATH = Path(__file__).with_name("build_h21_direct_candidate.py")
SPEC = importlib.util.spec_from_file_location("build_h21_direct_candidate", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _sha256_bytes(payload: bytes) -> str:
    """Independent of the module's own streaming hasher, including its casing."""
    return hashlib.sha256(payload).hexdigest().upper()


class H21DirectCandidateTests(unittest.TestCase):
    def test_cache_parser_and_required_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "CMakeCache.txt"
            cache.write_text(
                "// comment\nWITH_CYCLES_STANDALONE:BOOL=OFF\n"
                "WITH_CYCLES_CUDA_BINARIES:BOOL=ON\n"
                "CYCLES_CUDA_BINARIES_ARCH:STRING=sm_89\n",
                encoding="utf-8",
            )
            values = MODULE._cache_values(cache)
        self.assertEqual(values["WITH_CYCLES_STANDALONE"], "OFF")
        self.assertEqual(values["WITH_CYCLES_CUDA_BINARIES"], "ON")
        self.assertEqual(values["CYCLES_CUDA_BINARIES_ARCH"], "sm_89")

    def test_missing_files_reports_absent_and_empty_payloads(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "present.dll").write_bytes(b"MZpayload")
            (root / "empty.dll").touch()
            missing = MODULE._missing_files(
                root, ("present.dll", "empty.dll", "absent.dll")
            )
        self.assertEqual(
            [Path(item).name for item in missing], ["empty.dll", "absent.dll"]
        )

    def test_preflight_defines_the_exact_gpu_package_boundary(self) -> None:
        self.assertEqual(MODULE.EXPECTED_CACHE["WITH_CYCLES_STANDALONE"], "OFF")
        self.assertEqual(MODULE.EXPECTED_CACHE["WITH_CYCLES_CUDA_BINARIES"], "ON")
        self.assertEqual(
            MODULE.REQUIRED_KERNELS,
            (
                "kernel_sm_89.cubin.zst",
                "kernel_optix.ptx.zst",
                "kernel_optix_shader_raytrace.ptx.zst",
            ),
        )


class DsoCurrencyTests(unittest.TestCase):
    """The install root is prepared by copying a previous revision's root and
    dropping the rebuilt DSO in. A copy that silently did not happen leaves the
    previous binary in place, and every other preflight check still passes."""

    def _trees(self, directory: str, built: bytes | None, installed: bytes | None):
        root = Path(directory)
        build_dir = root / "build"
        install_root = root / "install"
        for base, payload in ((build_dir, built), (install_root, installed)):
            if payload is None:
                continue
            path = base / Path(MODULE.DIRECT_DSO_RELATIVE)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        return build_dir, install_root

    def test_matching_dso_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            build_dir, install_root = self._trees(directory, b"MZrebuilt", b"MZrebuilt")
            self.assertEqual(MODULE._check_dso_is_current(build_dir, install_root), [])

    def test_stale_dso_is_reported_with_both_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            build_dir, install_root = self._trees(
                directory, b"MZrebuilt", b"MZprevious-revision"
            )
            errors = MODULE._check_dso_is_current(build_dir, install_root)
        self.assertEqual(len(errors), 1)
        self.assertIn("stale DSO", errors[0])
        self.assertIn(_sha256_bytes(b"MZprevious-revision"), errors[0])
        self.assertIn(_sha256_bytes(b"MZrebuilt"), errors[0])

    def test_absent_installed_dso_is_left_to_the_presence_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            build_dir, install_root = self._trees(directory, b"MZrebuilt", None)
            self.assertEqual(MODULE._check_dso_is_current(build_dir, install_root), [])

    def test_absent_built_dso_is_reported_rather_than_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, install_root = self._trees(directory, None, b"MZanything")
            errors = MODULE._check_dso_is_current(
                Path(directory) / "no-such-build", install_root
            )
        self.assertEqual(len(errors), 1)
        self.assertIn("missing built DSO", errors[0])


if __name__ == "__main__":
    unittest.main()
