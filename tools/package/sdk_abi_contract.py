# SPDX-License-Identifier: Apache-2.0
"""Exact build-declared SDK ABI boundary; never a filename allowlist.

HdMtlx exchanges SDK MaterialX objects. The selected Ptex::v2_4 loader uses
Houdini's declared provider. Private Cycles OSL/OIIO/Embree remain outside this
contract. No SDK library is copied into the redistributable package.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct

SCHEMA = "cycles_houdini.houdini_sdk_abi.v1"
PACKAGE_PATH = "cycles/runtime_stage/config/houdini_sdk_abi.json"
PTEX_REVISION = "4aa2c35f9f25f025014fbbbf41cef669881b4172"


def sha(path):
    state = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            state.update(block)
    return state.hexdigest()


def identity(path):
    path = Path(path).resolve(strict=True)
    return {"path": str(path), "sha256": sha(path)}


def capture(hfs, version, libraries, ptex_include=None):
    hfs = Path(hfs).resolve(strict=True)
    includes = hfs / "toolkit/include"
    version_header = includes / "SYS/SYS_Version.h"
    native_version = re.search(r'#define\s+SYS_VERSION_FULL\s+"([^"]+)"', version_header.read_text())
    if not native_version or native_version[1] != version:
        raise ValueError("Build Houdini version differs from the actual selected SDK headers")
    generated = (includes / "MaterialXCore/Generated.h").read_text()
    namespace = re.search(r"#define\s+MATERIALX_NAMESPACE_BEGIN\s+namespace\s+(\w+)", generated)
    if not namespace or not re.fullmatch(r"MaterialX_v\d+_\d+_\d+", namespace[1]):
        raise ValueError("SDK MaterialX headers have no versioned ABI namespace")
    specifications = [
        ("MaterialXCore", "MaterialXCore.dll", "MaterialXCore", namespace[1], ["hdcycles.dll"]),
        ("MaterialXFormat", "MaterialXFormat.dll", "MaterialXFormat", namespace[1], ["hdcycles.dll"]),
        ("HdMtlx", "libpxr_hdMtlx.dll", "pxr/imaging/hdMtlx", None, ["hdcycles.dll"]),
    ]
    files, components = {str(version_header.resolve()): identity(version_header)}, []
    for name, runtime, header_directory, token, consumers in specifications:
        library = Path(libraries[name]).resolve(strict=True)
        filename = "libpxr_hdMtlx.lib" if name == "HdMtlx" else name + ".lib"
        if library != (hfs / "custom/houdini/dsolib" / filename).resolve(strict=True):
            raise ValueError("MaterialX ABI import library is outside the selected SDK: " + str(library))
        headers = sorted((includes / header_directory).rglob("*.h"))
        if not headers:
            raise ValueError("SDK ABI header set is missing: " + header_directory)
        component = {"name": name, "runtime_name": runtime, "runtime": identity(hfs / "bin" / runtime),
                     "import_library": identity(library), "headers": [identity(path) for path in headers],
                     "namespace_token": token, "consumers": consumers}
        components.append(component)
    if "Ptex" in libraries:
        library = Path(libraries["Ptex"]).resolve(strict=True)
        if library != (hfs / "custom/houdini/dsolib/Ptex_sidefx.lib").resolve(strict=True):
            raise ValueError("SDK Ptex boundary requires the exact selected Ptex_sidefx import library")
        include = Path(ptex_include).resolve(strict=True)
        lock = include.parent / "ptex-headers.json"
        header_lock = json.loads(lock.read_bytes())
        if (header_lock.get("revision") != PTEX_REVISION or header_lock.get("version") != "2.4.3" or
                header_lock.get("abi_namespace") != "Ptex::v2_4"):
            raise ValueError("Ptex headers do not identify the reviewed official v2_4 ABI")
        headers = sorted(include.glob("*.h"))
        for path in headers:
            if header_lock["files"].get(path.relative_to(include.parent).as_posix()) != sha(path):
                raise ValueError("Ptex header bytes differ from the pinned native provider contract")
        if not {"Ptexture.h", "PtexVersion.h", "PtexExports.h"} <= {path.name for path in headers}:
            raise ValueError("Ptex public ABI headers are incomplete")
        components.append({"name": "Ptex", "runtime_name": "Ptex_sidefx.dll",
            "runtime": identity(hfs / "bin/Ptex_sidefx.dll"), "import_library": identity(library),
            "headers": [identity(path) for path in headers] + [identity(lock)], "namespace_token": "@v2_4@Ptex@@",
            "consumers": ["hdcycles.dll", "cycles_houdini_rop.dll"], "ptex_include": str(include)})
    for component in components:
        for item in (component["runtime"], component["import_library"], *component["headers"]):
            files[item["path"]] = item
    return {"schema": SCHEMA, "sdk_root": str(hfs), "houdini_version": version,
            "components": components, "files": [files[name] for name in sorted(files)]}


def verify(data, hfs, version):
    if (data.get("schema") != SCHEMA or data.get("houdini_version") != version or
            Path(data["sdk_root"]).resolve() != Path(hfs).resolve()):
        raise ValueError("SDK ABI contract identifies another Houdini install/version")
    components = data["components"]
    libraries = {item["name"]: item["import_library"]["path"] for item in components}
    ptex = next((item for item in components if item["name"] == "Ptex"), {})
    expected = capture(hfs, version, libraries, ptex.get("ptex_include"))
    if expected != data:
        raise ValueError("SDK ABI libraries, complete headers, runtime bytes or consumer policy changed after configure")


def package_contract(package, hfs):
    path = Path(package) / PACKAGE_PATH
    if not path.is_file():
        return None
    manifest = json.loads((Path(package) / "cycles/package_manifest.json").read_bytes())
    build = manifest["build"]
    data = json.loads(path.read_bytes())
    digest = sha(path)
    dependencies = [item for item in build.get("dependency_receipts", []) if item.get("data", {}).get("schema") == SCHEMA]
    artifacts = [item for item in build["artifacts"] if PACKAGE_PATH in item["package_paths"]]
    if (len(dependencies) != 1 or dependencies[0]["data"] != data or dependencies[0]["sha256"].lower() != digest or
            len(artifacts) != 1 or artifacts[0]["sha256"].lower() != digest or
            manifest["files"][PACKAGE_PATH]["sha256"].lower() != digest):
        raise ValueError("SDK ABI contract is not independently retained by build and package provenance")
    verify(data, hfs, build["houdini_version"])
    names = {item["runtime_name"].lower() for item in data["components"]}
    if any(item.name.lower() in names for item in Path(package).rglob("*") if item.is_file()):
        raise ValueError("SDK ABI runtime has a bundled/shadow copy")
    return data


def attest(data, binary, imported, symbols, package, exports):
    if data is None:
        raise ValueError("no build-declared SDK ABI contract")
    matches = [item for item in data["components"] if item["runtime_name"].lower() == imported.lower()]
    if len(matches) != 1:
        raise ValueError("dependency is not a declared SDK object ABI boundary")
    component = matches[0]
    if Path(binary).name.lower() not in component["consumers"]:
        raise ValueError("SDK ABI boundary is imported by an undeclared consumer")
    if any(path.name.lower() == imported.lower() for path in Path(package).rglob("*") if path.is_file()):
        raise ValueError("SDK ABI runtime has a bundled/shadow copy")
    linked = import_library_symbols(Path(component["import_library"]["path"]), imported)
    if (not symbols or len(set(symbols)) != len(symbols) or
            any(symbol.startswith("#") or symbol not in exports or symbol not in linked for symbol in symbols)):
        raise ValueError("actual imported SDK symbols do not resolve in the declared runtime")
    token = component["namespace_token"]
    if token and any(token not in symbol for symbol in symbols):
        raise ValueError("actual SDK imports use another C++ ABI namespace")
    return {"component": component["name"], "runtime_sha256": component["runtime"]["sha256"],
            "import_library_sha256": component["import_library"]["sha256"],
            "headers_sha256": hashlib.sha256(json.dumps(component["headers"], sort_keys=True).encode()).hexdigest(),
            "symbols": sorted(symbols)}


def import_library_symbols(path, runtime):
    """Read COFF short-import members; require each symbol's declared provider."""
    blob = Path(path).read_bytes()
    if not blob.startswith(b"!<arch>\n"):
        raise ValueError("SDK import library is not a COFF archive")
    position, symbols = 8, set()
    while position < len(blob):
        header = blob[position:position + 60]
        if len(header) != 60 or header[58:] != b"`\n":
            raise ValueError("Malformed SDK import library archive")
        size = int(header[48:58])
        member = blob[position + 60:position + 60 + size]
        if len(member) != size:
            raise ValueError("Truncated SDK import library archive")
        if len(member) >= 20 and member[:4] == b"\0\0\xff\xff":
            size_data = struct.unpack_from("<I", member, 12)[0]
            fields = member[20:20 + size_data].split(b"\0")
            if len(fields) < 3 or len(member) < 20 + size_data:
                raise ValueError("Malformed SDK short-import member")
            symbol, dll = fields[:2]
            if dll.decode("ascii").lower() != runtime.lower():
                raise ValueError("SDK import library short-import member targets another runtime")
            symbols.add(symbol.decode("ascii"))
        position += 60 + size + (size % 2)
    if not symbols:
        raise ValueError("SDK import library has no named short-import members")
    return symbols


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hfs", required=True, type=Path)
    parser.add_argument("--houdini-version", required=True)
    for flag in ("materialx-core", "materialx-format", "hdmtlx"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--ptex-library", type=Path)
    parser.add_argument("--ptex-include", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    libraries = {"MaterialXCore": args.materialx_core, "MaterialXFormat": args.materialx_format, "HdMtlx": args.hdmtlx}
    if args.ptex_library:
        libraries["Ptex"] = args.ptex_library
    data = capture(args.hfs, args.houdini_version, libraries, args.ptex_include)
    encoded = (json.dumps(data, indent=2) + "\n").encode()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not args.output.is_file() or args.output.read_bytes() != encoded:
        args.output.write_bytes(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
