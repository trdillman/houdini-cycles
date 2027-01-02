#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pure-Python unit tests for tools/ci/check_dll_abi.py across Windows/Linux/macOS parsers."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys


_MOD_PATH = Path(__file__).resolve().parents[2] / "tools" / "ci" / "check_dll_abi.py"
_SPEC = importlib.util.spec_from_file_location("check_dll_abi", _MOD_PATH)
assert _SPEC is not None and _SPEC.loader is not None
abi = importlib.util.module_from_spec(_SPEC)
sys.modules["check_dll_abi"] = abi
_SPEC.loader.exec_module(abi)


# --- Windows parser tests ---

def test_cop_resolver_shares_only_the_exact_houdini_til_library():
    assert abi.is_allowed_hfs_import("libTIL.dll")
    assert abi.is_allowed_hfs_import(r"C:\Houdini\bin\libTIL.dll")
    assert not abi.is_allowed_hfs_import("libTIL_custom.dll")
    assert not abi.is_allowed_hfs_import("libTIL2.dll")
    assert not abi.is_allowed_hfs_import("OpenImageIO.dll")


def test_windows_dumpbin_imports():
    sample = """
Dump of file hdCycles.dll

File Type: DLL

  Image has the following dependencies:

    KERNEL32.dll
    libpxr_hd.dll
    sycl7.dll
    embree4.dll

  Summary
        1000 .text
"""
    imps = abi.parse_dumpbin_imports(sample)
    assert imps == ["KERNEL32.dll", "libpxr_hd.dll", "sycl7.dll", "embree4.dll"]
    assert abi.is_allowed_hfs_import("KERNEL32.dll")
    assert abi.is_allowed_hfs_import("libpxr_hd.dll")
    assert abi.is_forbidden_runtime_import("sycl7.dll")
    assert abi.is_forbidden_runtime_import("embree4.dll")
    assert not abi.is_forbidden_runtime_import("tbb12.dll")


def test_windows_dumpbin_exports():
    sample = """
  Section contains the following exports for hdCycles.dll

    ordinal hint RVA      name

          1    0 00012340 TfTypeRegistration
          2    1 00012400 rtcNewDevice
          3    2 00012500 ?embree_init@@YAXXZ
          4    3 00012600 [NONAME]

  Summary
        1000 .rdata
"""
    exps = abi.parse_dumpbin_exports(sample)
    assert exps == ["TfTypeRegistration", "rtcNewDevice", "?embree_init@@YAXXZ"]
    assert abi.match_forbidden_embree_export("rtcNewDevice") == "rtc*"
    assert abi.match_forbidden_embree_export("?rtcNewScene@@YAXPEAX@Z") == "rtc*"
    assert abi.match_forbidden_embree_export("?embree_init@@YAXXZ") == "embree"
    assert abi.match_forbidden_embree_export("TfTypeRegistration") is None


# --- Linux parser tests ---

def test_linux_ldd_and_readelf_parsers():
    ldd_sample = """
\tlinux-vdso.so.1 (0x00007fff12345000)
\tlibpxr_hd.so => /opt/hfs21.0/dsolib/libpxr_hd.so (0x00007f0000100000)
\tlibsycl.so.7 => not found
\tlibembree4.so.4 => /usr/lib/libembree4.so.4 (0x00007f0000200000)
\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f0000300000)
"""
    ldd_imps = abi.parse_ldd_output(ldd_sample)
    assert ldd_imps == ["libpxr_hd.so", "libsycl.so.7", "libembree4.so.4", "libc.so.6"]
    assert abi.is_forbidden_runtime_import("libsycl.so.7")
    assert abi.is_forbidden_runtime_import("libembree4.so.4")
    assert abi.is_allowed_hfs_import("libpxr_hd.so")

    readelf_sample = """
Dynamic section at offset 0x1234 contains 24 entries:
  Tag        Type                         Name/Value
 0x0000000000000001 (NEEDED)             Shared library: [libpxr_hd.so]
 0x0000000000000001 (NEEDED)             Shared library: [libsycl.so.7]
 0x0000000000000001 (NEEDED)             Shared library: [libtbb.so.12]
 0x000000000000000e (SONAME)             Library soname: [libhdCycles.so]
"""
    needed = abi.parse_readelf_needed(readelf_sample)
    assert needed == ["libpxr_hd.so", "libsycl.so.7", "libtbb.so.12"]


def test_linux_nm_exports_parser():
    nm_sample = """
0000000000001230 T TfTypeDefine
0000000000001240 W weak_helper@@VER_1.0
0000000000001250 t local_static_func
                 U external_undefined
0000000000001260 T rtcCommitScene
"""
    exps = abi.parse_nm_exports(nm_sample)
    assert exps == ["TfTypeDefine", "weak_helper", "rtcCommitScene"]
    assert abi.match_forbidden_embree_export("rtcCommitScene") == "rtc*"


# --- macOS parser tests ---

def test_macos_otool_and_nm_parsers():
    otool_sample = """/tmp/stage/libhdCycles.dylib:
\t@rpath/libpxr_hd.dylib (compatibility version 0.0.0, current version 0.0.0)
\t@rpath/libsycl.7.dylib (compatibility version 7.0.0, current version 7.0.0)
\t@rpath/libembree4.dylib (compatibility version 4.0.0, current version 4.0.0)
\t/usr/lib/libc++.1.dylib (compatibility version 1.0.0, current version 1500.0.0)
"""
    imps = abi.parse_otool_imports(otool_sample)
    assert imps == ["libpxr_hd.dylib", "libsycl.7.dylib", "libembree4.dylib", "libc++.1.dylib"]
    assert abi.is_forbidden_runtime_import("libsycl.7.dylib")
    assert abi.is_forbidden_runtime_import("libembree4.dylib")

    nm_sample = """
0000000000001000 T _TfTypeDefine
0000000000001020 T _rtcNewScene
0000000000001040 T _EmbreeInit
"""
    exps = abi.parse_macos_nm_exports(nm_sample)
    assert exps == ["TfTypeDefine", "rtcNewScene", "EmbreeInit"]
    assert abi.match_forbidden_embree_export("rtcNewScene") == "rtc*"
    assert abi.match_forbidden_embree_export("_rtcNewScene") == "rtc*"
    assert abi.match_forbidden_embree_export("EmbreeInit") == "embree"


# --- End-to-end audit_package logic with mocked parser ---

def test_audit_package_flags_collisions_forbidden_and_leaks(tmp_path, monkeypatch):
    pkg = tmp_path / "dist"
    stage = pkg / "cycles" / "runtime_stage"
    stage.mkdir(parents=True)
    dll = stage / "hdCycles.dll"
    dll.write_bytes(b"MZ")

    hfs = tmp_path / "hfs"
    hfs_bin = hfs / "bin"
    hfs_bin.mkdir(parents=True)
    (hfs_bin / "clash.dll").write_bytes(b"MZ")

    monkeypatch.setattr(
        abi,
        "parse_binary_imports_and_exports",
        lambda _p: (["clash.dll", "sycl7.dll", "kernel32.dll"], ["rtcNewDevice", "OIIO::foo"]),
    )
    monkeypatch.setattr(abi, "get_git_head", lambda _r: "deadbeef")

    receipt = abi.audit_package(pkg, hfs, tmp_path)
    assert receipt["status"] == "fail"
    assert receipt["scanned_binary_count"] == 1
    assert receipt["forbidden_collisions"] == [{"binary": "cycles/runtime_stage/hdCycles.dll", "import": "clash.dll"}]
    assert receipt["forbidden_imports"] == [{"binary": "cycles/runtime_stage/hdCycles.dll", "import": "sycl7.dll"}]
    patterns = {e["pattern"] for e in receipt["leaked_exports"]}
    assert patterns == {"rtc*", "OIIO"}


def test_audit_package_passes_clean_binary(tmp_path, monkeypatch):
    pkg = tmp_path / "dist"
    stage = pkg / "cycles" / "runtime_stage"
    stage.mkdir(parents=True)
    (stage / "hdCycles.dll").write_bytes(b"MZ")

    hfs = tmp_path / "hfs"
    (hfs / "bin").mkdir(parents=True)

    monkeypatch.setattr(
        abi,
        "parse_binary_imports_and_exports",
        lambda _p: (["libpxr_hd.dll", "kernel32.dll"], ["HdCyclesPluginRegister"]),
    )
    monkeypatch.setattr(abi, "get_git_head", lambda _r: "deadbeef")

    receipt = abi.audit_package(pkg, hfs, tmp_path)
    assert receipt["status"] == "pass"
    assert receipt["scanned_binary_count"] == 1
    assert receipt["forbidden_collisions"] == []
    assert receipt["forbidden_imports"] == []
    assert receipt["leaked_exports"] == []


def test_inspection_failure_cannot_pass_audit(tmp_path, monkeypatch):
    (tmp_path / "hdCycles.so").write_bytes(b"not an ELF")
    def failed(_path):
        raise ValueError("readelf failed")
    monkeypatch.setattr(abi, "parse_binary_imports_and_exports", failed)
    monkeypatch.setattr(abi, "get_git_head", lambda _root: "deadbeef")
    receipt = abi.audit_package(tmp_path, tmp_path / "hfs", tmp_path)
    assert receipt["status"] == "fail"
    assert receipt["inspection_errors"][0]["error"] == "readelf failed"


def test_mixed_binary_formats_are_never_silently_omitted(tmp_path):
    names = ["hdCycles.dll", "sdrCycles.so", "libfoo.so.4", "hdCyclesDiscovery.dylib"]
    for name in names:
        (tmp_path / name).write_bytes(b"fixture")
    assert {p.name for p in abi._collect_stage_binaries(tmp_path)} == set(names)


def test_native_sdk_python_and_tbb_import_names():
    for name in ("python313.dll", "libpython3.13.so.1.0", "libtbb.so.12", "libtbb.12.dylib"):
        assert abi.is_allowed_hfs_import(name)
    assert not abi.is_allowed_hfs_import("libpython3.13_hostile.so")


def test_native_oiio_collision_is_not_allowed_by_houdini_op_prefix():
    assert not abi.is_allowed_hfs_import("libOpenImageIO.so.3")
    assert not abi.is_allowed_hfs_import("@rpath/libOpenImageIO.3.dylib")
