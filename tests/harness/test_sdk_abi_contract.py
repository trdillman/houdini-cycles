# SPDX-License-Identifier: Apache-2.0
"""Causal controls for exact host ABI evidence, never generic filename trust."""
import copy
import importlib.util
import json
from pathlib import Path
import struct
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import sdk_abi_contract as contract
spec = importlib.util.spec_from_file_location("sdk_abi_auditor", ROOT / "tools/ci/check_dll_abi.py")
abi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(abi)


def archive(symbol, runtime):
    body = symbol.encode() + b"\0" + runtime.encode() + b"\0"
    member = struct.pack("<HHHHIIHH", 0, 65535, 0, 0x8664, 0, len(body), 0, 4) + body
    header = ("import/".ljust(16) + "0".ljust(12) + "0".ljust(6) + "0".ljust(6) +
              "0".ljust(8) + str(len(member)).ljust(10) + "`\n").encode()
    return b"!<arch>\n" + header + member + (b"\n" if len(member) % 2 else b"")


@pytest.fixture
def sdk(tmp_path):
    hfs = tmp_path / "hfs"
    includes = hfs / "toolkit/include"
    (includes / "SYS").mkdir(parents=True)
    (includes / "SYS/SYS_Version.h").write_text('#define SYS_VERSION_FULL "21.0.440"\n')
    (hfs / "bin").mkdir()
    libs = hfs / "custom/houdini/dsolib"
    libs.mkdir(parents=True)
    selected = {}
    for name, dll, directory in (("MaterialXCore", "MaterialXCore.dll", "MaterialXCore"),
            ("MaterialXFormat", "MaterialXFormat.dll", "MaterialXFormat"),
            ("HdMtlx", "libpxr_hdMtlx.dll", "pxr/imaging/hdMtlx")):
        (includes / directory).mkdir(parents=True)
        (includes / directory / "public.h").write_text("public SDK API")
        (hfs / "bin" / dll).write_bytes(b"native runtime " + name.encode())
        selected[name] = libs / ("libpxr_hdMtlx.lib" if name == "HdMtlx" else name + ".lib")
        selected[name].write_bytes(archive("?method@MaterialX_v1_39_3@@", dll))
    (includes / "MaterialXCore/Generated.h").write_text(
        "#define MATERIALX_NAMESPACE_BEGIN namespace MaterialX_v1_39_3 {\n")
    data = contract.capture(hfs, "21.0.440", selected)
    return hfs, data


def test_sdk_names_never_enter_generic_allowlist():
    for name in ("MaterialXCore.dll", "MaterialXFormat.dll", "Ptex_sidefx.dll"):
        assert not abi.is_allowed_hfs_import(name)


@pytest.mark.parametrize("mutation", ["sdk", "version", "header", "runtime", "import", "incomplete", "consumer"])
def test_contract_rejects_changed_or_wrong_sdk(sdk, tmp_path, mutation):
    hfs, data = sdk
    changed = copy.deepcopy(data)
    if mutation == "sdk":
        changed["sdk_root"] = str(tmp_path)
    elif mutation == "version":
        changed["houdini_version"] = "22.0.440"
    elif mutation in ("header", "runtime", "import"):
        key = {"header": "headers", "runtime": "runtime", "import": "import_library"}[mutation]
        entry = changed["components"][0][key]
        entry = entry[0] if isinstance(entry, list) else entry
        Path(entry["path"]).write_bytes(b"changed after configure")
    elif mutation == "incomplete":
        changed["components"][0]["headers"].pop()
    else:
        changed["components"][0]["consumers"].append("untrusted.dll")
    with pytest.raises((ValueError, KeyError)):
        contract.verify(changed, hfs, "21.0.440")


def test_real_named_symbols_must_resolve_in_both_declared_import_library_and_runtime(sdk, tmp_path):
    hfs, data = sdk
    tmp_path = tmp_path / "package"
    tmp_path.mkdir()
    symbol = "?method@MaterialX_v1_39_3@@"
    evidence = contract.attest(data, "hdCycles.dll", "MaterialXCore.dll", [symbol], tmp_path, {symbol})
    assert evidence["component"] == "MaterialXCore"
    for name, symbols, exports in (("hdCycles.dll", [symbol], set()),
            ("hdCycles.dll", ["?other@MaterialX_v1_39_3@@"], {"?other@MaterialX_v1_39_3@@"}),
            ("unknown.dll", [symbol], {symbol}), ("hdCycles.dll", ["#1"], {"#1"}),
            ("hdCycles.dll", [], {symbol})):
        with pytest.raises(ValueError):
            contract.attest(data, name, "MaterialXCore.dll", symbols, tmp_path, exports)
    # Even an otherwise correct import must fail when any shadow is bundled.
    (tmp_path / "MaterialXCore.dll").write_bytes(b"shadow")
    with pytest.raises(ValueError, match="shadow"):
        contract.attest(data, "hdCycles.dll", "MaterialXCore.dll", [symbol], tmp_path, {symbol})


def test_wrong_archive_provider_and_malformed_archive_rejected(tmp_path):
    path = tmp_path / "wrong.lib"
    path.write_bytes(archive("symbol", "another.dll"))
    with pytest.raises(ValueError, match="another runtime"):
        contract.import_library_symbols(path, "MaterialXCore.dll")
    path.write_bytes(b"not an archive")
    with pytest.raises(ValueError):
        contract.import_library_symbols(path, "MaterialXCore.dll")


def package(tmp_path, data):
    root = tmp_path / "package"
    path = root / contract.PACKAGE_PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data))
    digest = contract.sha(path)
    build = {"houdini_version": "21.0.440", "dependency_receipts": [{"data": data, "sha256": digest}],
        "artifacts": [{"package_paths": [contract.PACKAGE_PATH], "sha256": digest}]}
    manifest = {"build": build, "files": {contract.PACKAGE_PATH: {"sha256": digest}}}
    (root / "cycles/package_manifest.json").write_text(json.dumps(manifest))
    return root, manifest


def test_package_requires_both_build_and_payload_provenance(sdk, tmp_path):
    hfs, data = sdk
    root, manifest = package(tmp_path, data)
    assert contract.package_contract(root, hfs) == data
    manifest["build"]["dependency_receipts"] = []
    (root / "cycles/package_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="provenance"):
        contract.package_contract(root, hfs)


def test_build_recorder_rechecks_sdk_inputs_and_registers_config_artifact(sdk, tmp_path):
    import argparse
    import package_provenance as provenance
    hfs, data = sdk
    source = tmp_path / "build/generated/houdini_sdk_abi.json"
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(data))
    receipt = {"path": str(source), "sha256": contract.sha(source).upper(), "data": data}
    provenance.verify_dependency_receipts([receipt])
    args = argparse.Namespace(plugin=[(name, tmp_path / name) for name in provenance.PLUGINS],
        platform="windows", discovery_dir=tmp_path, sdk_abi_contract=source,
        build_dir=tmp_path, cuda_arch=[], optix=False, osl_shader=[])
    assert (source, [contract.PACKAGE_PATH]) in provenance.artifact_paths(args)
    Path(data["components"][0]["runtime"]["path"]).write_bytes(b"new SDK runtime")
    with pytest.raises(provenance.ProvenanceError, match="changed after configure"):
        provenance.verify_dependency_receipts([receipt])


def test_auditor_only_accepts_exact_attested_boundary(sdk, tmp_path, monkeypatch):
    hfs, data = sdk
    root, _ = package(tmp_path, data)
    dll = root / "cycles/runtime_stage/hdCycles/hdCycles.dll"
    dll.parent.mkdir()
    dll.write_bytes(b"plugin")
    symbol = "?method@MaterialX_v1_39_3@@"
    monkeypatch.setattr(abi, "parse_binary_imports_and_exports", lambda p: (["MaterialXCore.dll"], []))
    monkeypatch.setattr(abi, "parse_pe_import_symbols", lambda p: {"materialxcore.dll": [symbol]})
    monkeypatch.setattr(abi, "parse_pe_imports_and_exports", lambda p: ([], [symbol]))
    monkeypatch.setattr(abi, "get_git_head", lambda p: "synthetic")
    receipt = abi.audit_package(root, hfs, tmp_path)
    assert receipt["status"] == "pass" and len(receipt["sdk_abi_attestations"]) == 1
    (root / contract.PACKAGE_PATH).unlink()
    receipt = abi.audit_package(root, hfs, tmp_path)
    assert receipt["status"] == "fail" and len(receipt["forbidden_collisions"]) == 1


def test_ptex_requires_pinned_headers_and_exact_sdk_import_provider(sdk, tmp_path):
    hfs, data = sdk
    include = tmp_path / "ptex/include"
    include.mkdir(parents=True)
    for name in ("Ptexture.h", "PtexVersion.h", "PtexExports.h"):
        (include / name).write_text("official header " + name)
    lock = {"revision": contract.PTEX_REVISION, "version": "2.4.3", "abi_namespace": "Ptex::v2_4",
            "files": {"include/" + p.name: contract.sha(p) for p in include.glob("*.h")}}
    (include.parent / "ptex-headers.json").write_text(json.dumps(lock))
    library = hfs / "custom/houdini/dsolib/Ptex_sidefx.lib"
    library.write_bytes(archive("?open@v2_4@Ptex@@", "Ptex_sidefx.dll"))
    (hfs / "bin/Ptex_sidefx.dll").write_bytes(b"SDK Ptex")
    libraries = {c["name"]: c["import_library"]["path"] for c in data["components"]}
    libraries["Ptex"] = library
    captured = contract.capture(hfs, "21.0.440", libraries, include)
    contract.verify(captured, hfs, "21.0.440")
    (include / "Ptexture.h").write_text("changed ABI")
    with pytest.raises(ValueError, match="pinned"):
        contract.capture(hfs, "21.0.440", libraries, include)


def test_pe_parser_reads_actual_named_and_ordinal_thunks(tmp_path):
    blob = bytearray(2048)
    blob[:2] = b"MZ"
    struct.pack_into("<I", blob, 60, 128)
    blob[128:132] = b"PE\0\0"
    struct.pack_into("<H", blob, 134, 1)
    struct.pack_into("<H", blob, 148, 240)
    struct.pack_into("<H", blob, 152, 0x20B)
    struct.pack_into("<II", blob, 152 + 120, 0x1000, 40)
    struct.pack_into("<IIII", blob, 152 + 240 + 8, 1536, 0x1000, 1536, 512)
    struct.pack_into("<IIIII", blob, 512, 0x1100, 0, 0, 0x1080, 0x1100)
    blob[640:640 + len(b"MaterialXCore.dll\0")] = b"MaterialXCore.dll\0"
    struct.pack_into("<QQQ", blob, 768, 0x1180, (1 << 63) | 7, 0)
    blob[898:908] = b"actualAPI\0"
    path = tmp_path / "fixture.dll"
    path.write_bytes(blob)
    assert abi.parse_pe_import_symbols(path) == {"materialxcore.dll": ["actualAPI", "#7"]}
    struct.pack_into("<Q", blob, 768, 0x999999)
    path.write_bytes(blob)
    with pytest.raises(ValueError):
        abi.parse_pe_import_symbols(path)
