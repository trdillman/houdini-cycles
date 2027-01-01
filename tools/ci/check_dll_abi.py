#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Automated ABI Collision Guard & Export Leak Auditor for Cycles for Houdini.

Scans every staged .dll in a Houdini package directory:
  1. Checks imported DLL filenames against $HFS/bin/*.dll outside an explicit allowlist.
  2. Checks PE exports of first-party plugin DLLs for leaked internal symbols
     (OIIO, CyclesOIIO, OSL::, rtcNew, rtcCommit, oidnNew, oidnExecute).
Emits a machine-readable JSON receipt (default: receipts/gate_abi_audit.json).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "package"))
import sdk_abi_contract


DEFAULT_HFS = Path(os.environ.get("HFS", os.environ.get("HOUDINI_ROOT", r"C:\Program Files\Side Effects Software\Houdini 21.0.440")))

# DLLs intentionally shared with Houdini's $HFS/bin (exact lowercase names or prefixes).
ALLOWED_HFS_EXACT = {
    "tbb12.dll",
    "python311.dll",
    "openimagedenoise.dll",
    "openimagedenoise_core.dll",
    "openvdb_sesi.dll",
    "opencolorio_sidefx.dll",
    "zstd.dll",
    "libdm.dll",
    "libre.dll",
    "libpxl.dll",
    "libtil.dll",  # Houdini's TIL_CopResolver; never a bundled image dependency.
    "libsys.dll",
    "libce.dll",
    "libgeo.dll",
    "libobj.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "concrt140.dll",
    "ucrtbase.dll",
    "nvrtc64_120_0.dll",
    "nvcuda.dll",
    "cudart64_12.dll",
}

ALLOWED_HFS_PREFIXES = (
    "libpxr_",
    "hgi",
    "libhoudini",
    "libh_",
    "libhd",
    "libut",
    "libga",
    "libgu",
    "libsop",
    "librop",
    "libop",
    "libprm",
    "libvop",
    "libch",
    "libgabc",
    "libfs",
    "libimg",
    "libvm",
    "libhom",
    "libui",
    "libdsm",
    "hboost_",
    "api-ms-",
    "ext-ms-",
)

FIRST_PARTY_DLLS = {
    "hdcycles.dll",
    "hdcyclesdiscovery.dll",
    "sdrcycles.dll",
    "cycles_houdini_rop.dll",
}

FIRST_PARTY_BASENAMES = {
    "hdcycles",
    "libhdcycles",
    "hdcyclesdiscovery",
    "libhdcyclesdiscovery",
    "sdrcycles",
    "libsdrcycles",
    "cycles_houdini_rop",
    "libcycles_houdini_rop",
}

FORBIDDEN_EXPORT_SUBSTRINGS = (
    "OIIO",
    "CyclesOIIO",
    "OSL::",
    "rtcNew",
    "rtcCommit",
    "oidnNew",
    "oidnExecute",
)

SYSTEM_DLLS = {
    "advapi32.dll", "bcrypt.dll", "cfgmgr32.dll", "comctl32.dll", "comdlg32.dll",
    "crypt32.dll", "dbghelp.dll", "gdi32.dll", "imm32.dll", "kernel32.dll",
    "msvcrt.dll", "ntdll.dll", "ole32.dll", "oleaut32.dll", "opengl32.dll",
    "powrprof.dll", "psapi.dll", "rpcrt4.dll", "secur32.dll", "setupapi.dll",
    "shell32.dll", "shlwapi.dll", "user32.dll", "userenv.dll", "version.dll",
    "winmm.dll", "wintrust.dll", "ws2_32.dll", "d3d11.dll", "dxgi.dll",
}

_BINARY_EXTS_BY_PLATFORM = {
    "windows": (".dll",),
    "linux": (".so",),
    "macos": (".dylib",),
}


def _basename(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _is_first_party_binary(path: Path) -> bool:
    low = path.name.lower()
    if low in FIRST_PARTY_DLLS:
        return True
    stem = low.split(".", 1)[0]
    return stem in FIRST_PARTY_BASENAMES


def is_allowed_hfs_import(name: str) -> bool:
    low = _basename(name).lower()
    # Broad Houdini OP-library prefixes must not accidentally allow OIIO.
    if low.startswith(("libopenimageio", "openimageio", "libopenexr", "openexr", "libimath", "imath")):
        return False
    return (
        low in ALLOWED_HFS_EXACT
        or low in SYSTEM_DLLS
        or low.startswith(ALLOWED_HFS_PREFIXES)
        or re.fullmatch(r"(?:lib)?(?:python3\.\d+|tbb|tbbmalloc|openvdb_sesi|opencolorio_sidefx)(?:\.so(?:\.\d+)*|(?:\.\d+)*\.dylib)", low) is not None
        or re.fullmatch(r"python3\d+\.dll", low) is not None
        or re.fullmatch(r"libpyb?(?:\.dll|\.so(?:\.\d+)*|(?:\.\d+)*\.dylib)", low) is not None
    )


def is_forbidden_runtime_import(name: str) -> bool:
    low = _basename(name).lower()
    # Windows
    if (low.startswith("sycl") and low.endswith(".dll")) or low == "embree4.dll":
        return True
    # Linux (e.g. libsycl.so, libsycl.so.7, libembree4.so, libembree4.so.4)
    if (low.startswith("libsycl") or low.startswith("sycl")) and (".so" in low):
        return True
    if low.startswith("libembree4.so") or low == "embree4.so":
        return True
    # macOS (e.g. libsycl.dylib, libsycl.7.dylib, libembree4.dylib)
    if (low.startswith("libsycl") or low.startswith("sycl")) and low.endswith(".dylib"):
        return True
    if low.startswith("libembree4") and low.endswith(".dylib"):
        return True
    return False


def match_forbidden_embree_export(name: str) -> str | None:
    if name.startswith("rtc") or name.startswith("?rtc") or name.startswith("_rtc"):
        return "rtc*"
    if "embree" in name.lower():
        return "embree"
    return None


def parse_dumpbin_imports(text: str) -> list[str]:
    """Parse DLL names imported from `dumpbin /dependents` output."""
    imports: list[str] = []
    in_deps = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.lower().startswith("image has the following dependencies"):
            in_deps = True
            continue
        if in_deps:
            if line.lower().startswith("summary"):
                break
            if line.lower().endswith(".dll"):
                imports.append(line)
    return imports


def parse_dumpbin_exports(text: str) -> list[str]:
    """Parse exported symbol names from `dumpbin /exports` output."""
    exports: list[str] = []
    in_table = False
    for raw in text.splitlines():
        line = raw.strip()
        if not in_table:
            if re.match(r"^ordinal\s+hint\s+RVA\s+name$", line, re.IGNORECASE):
                in_table = True
            continue
        if not line:
            continue
        if line.lower().startswith("summary"):
            break
        parts = line.split()
        if len(parts) >= 4 and parts[0].isdigit():
            name = parts[3]
            if name != "[NONAME]":
                exports.append(name)
    return exports


def parse_ldd_output(text: str) -> list[str]:
    """Parse shared library names from Linux `ldd` output."""
    imports: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("linux-vdso"):
            continue
        if "=>" in line:
            lhs = line.split("=>", 1)[0].strip()
            if lhs:
                imports.append(_basename(lhs))
        else:
            token = line.split()[0]
            if ".so" in token and "ld-linux" not in token:
                imports.append(_basename(token))
    return imports


def parse_readelf_needed(text: str) -> list[str]:
    """Parse DT_NEEDED entries from Linux `readelf -d` output."""
    needed: list[str] = []
    pattern = re.compile(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]")
    for raw in text.splitlines():
        m = pattern.search(raw)
        if m:
            needed.append(_basename(m.group(1).strip()))
    return needed


def parse_nm_exports(text: str, strip_leading_underscore: bool = False) -> list[str]:
    """Parse defined global/weak exported symbols from `nm` output."""
    exports: list[str] = []
    # Matches: [optional hex addr] <type letter> <symbol>
    pattern = re.compile(r"^(?:[0-9a-fA-F]+\s+)?([A-Za-z])\s+(\S+)")
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = pattern.match(line)
        if not m:
            continue
        sym_type, sym_name = m.group(1), m.group(2)
        # Skip undefined ('U'/'u'/'w' without definition) and local lowercase symbols.
        if sym_type in ("U", "u") or (sym_type.islower() and sym_type not in ("w", "v")):
            continue
        # Strip version suffix like foo@@GLIBC_2.2.5
        if "@" in sym_name:
            sym_name = sym_name.split("@", 1)[0]
        if strip_leading_underscore and sym_name.startswith("_"):
            sym_name = sym_name[1:]
        if sym_name:
            exports.append(sym_name)
    return exports


def parse_otool_imports(text: str) -> list[str]:
    """Parse linked dylib basenames from macOS `otool -L` output."""
    imports: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.endswith(":"):
            continue
        path_part = line.split(" (", 1)[0].strip()
        if path_part:
            imports.append(_basename(path_part))
    return imports


def parse_macos_nm_exports(text: str) -> list[str]:
    """Parse exported symbols from macOS `nm -gU` output."""
    return parse_nm_exports(text, strip_leading_underscore=True)


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]]) -> int | None:
    for vaddr, vsize, raw_ptr, raw_size in sections:
        span = max(vsize, raw_size)
        if vaddr <= rva < vaddr + span:
            return raw_ptr + (rva - vaddr)
    return None


def _cstring(blob: bytes, off: int) -> str:
    end = blob.find(b"\0", off)
    if end < 0:
        end = len(blob)
    return blob[off:end].decode("ascii", errors="replace")


def parse_pe_imports_and_exports(path: Path) -> tuple[list[str], list[str]]:
    blob = path.read_bytes()
    if len(blob) < 0x40 or blob[:2] != b"MZ":
        return [], []
    pe_off = struct.unpack_from("<I", blob, 0x3C)[0]
    if pe_off + 24 > len(blob) or blob[pe_off:pe_off + 4] != b"PE\0\0":
        return [], []

    num_sections = struct.unpack_from("<H", blob, pe_off + 6)[0]
    opt_size = struct.unpack_from("<H", blob, pe_off + 20)[0]
    opt_off = pe_off + 24
    magic = struct.unpack_from("<H", blob, opt_off)[0]
    if magic == 0x20B:  # PE32+
        dd_off = opt_off + 112
    elif magic == 0x10B:  # PE32
        dd_off = opt_off + 96
    else:
        return [], []

    sec_off = opt_off + opt_size
    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        o = sec_off + i * 40
        if o + 40 > len(blob):
            break
        vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", blob, o + 8)
        sections.append((vaddr, vsize, rptr, rsize))

    # Import Directory (index 1)
    imports: list[str] = []
    imp_rva, imp_size = struct.unpack_from("<II", blob, dd_off + 8)
    if imp_rva and imp_size:
        off = _rva_to_offset(imp_rva, sections)
        if off is not None:
            while off + 20 <= len(blob):
                ilt, ts, fwd, name_rva, iat = struct.unpack_from("<IIIII", blob, off)
                if ilt == 0 and name_rva == 0 and iat == 0:
                    break
                name_off = _rva_to_offset(name_rva, sections)
                if name_off is not None:
                    imports.append(_cstring(blob, name_off))
                off += 20

    # Export Directory (index 0)
    exports: list[str] = []
    exp_rva, exp_size = struct.unpack_from("<II", blob, dd_off)
    if exp_rva and exp_size:
        eoff = _rva_to_offset(exp_rva, sections)
        if eoff is not None and eoff + 40 <= len(blob):
            num_names = struct.unpack_from("<I", blob, eoff + 24)[0]
            names_rva = struct.unpack_from("<I", blob, eoff + 32)[0]
            names_off = _rva_to_offset(names_rva, sections)
            if names_off is not None:
                for i in range(num_names):
                    pos = names_off + i * 4
                    if pos + 4 > len(blob):
                        break
                    nrva = struct.unpack_from("<I", blob, pos)[0]
                    noff = _rva_to_offset(nrva, sections)
                    if noff is not None:
                        exports.append(_cstring(blob, noff))

    return imports, exports


def parse_pe_import_symbols(path: Path) -> dict[str, list[str]]:
    """Read actual PE import thunks, without loading an untrusted plugin."""
    blob = path.read_bytes()
    if len(blob) < 64 or blob[:2] != b"MZ":
        raise ValueError("SDK ABI attestation requires a valid PE binary")
    pe = struct.unpack_from("<I", blob, 60)[0]
    if blob[pe:pe + 4] != b"PE\0\0":
        raise ValueError("Invalid PE signature")
    count = struct.unpack_from("<H", blob, pe + 6)[0]
    opt = pe + 24
    opt_size = struct.unpack_from("<H", blob, pe + 20)[0]
    magic = struct.unpack_from("<H", blob, opt)[0]
    if magic not in (0x20B, 0x10B):
        raise ValueError("Unknown PE optional header")
    width, dd = (8, opt + 112) if magic == 0x20B else (4, opt + 96)
    sections = [struct.unpack_from("<IIII", blob, opt + opt_size + i * 40 + 8) for i in range(count)]
    sections = [(vaddr, vsize, raw, size) for vsize, vaddr, size, raw in sections]
    def offset(rva, length=1):
        pos = _rva_to_offset(rva, sections)
        if pos is None or pos < 0 or pos + length > len(blob):
            raise ValueError("PE import table points outside file")
        return pos
    def string(rva):
        pos = offset(rva)
        end = blob.find(b"\0", pos, min(len(blob), pos + 65536))
        if end < 0:
            raise ValueError("Unterminated PE import name")
        return blob[pos:end].decode("ascii")
    rva, size = struct.unpack_from("<II", blob, dd + 8)
    result = {}
    if not rva:
        return result
    descriptor = offset(rva, 20)
    end = min(len(blob), descriptor + size)
    while descriptor + 20 <= end:
        ilt, _, _, name, iat = struct.unpack_from("<IIIII", blob, descriptor)
        if not any((ilt, name, iat)):
            return result
        dll = string(name).lower()
        if dll in result:
            raise ValueError("Duplicate PE import descriptor")
        symbols = []
        thunk = offset(ilt or iat, width)
        for index in range(len(blob) // width):
            value = struct.unpack_from("<Q" if width == 8 else "<I", blob, thunk + index * width)[0]
            if not value:
                break
            symbols.append("#" + str(value & 65535) if value & (1 << (width * 8 - 1)) else string(value + 2))
        else:
            raise ValueError("Unterminated PE import thunk")
        result[dll] = symbols
        descriptor += 20
    raise ValueError("Unterminated PE import directory")


def get_git_head(repo_root: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def _inspect(command: list[str]) -> str:
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise ValueError(f"Inspection tool unavailable: {command[0]}: {exc}") from exc
    if result.returncode:
        raise ValueError(f"Inspection failed ({result.returncode}): {' '.join(command)}: {result.stderr.strip()}")
    return result.stdout


def parse_elf_imports_and_exports(path: Path) -> tuple[list[str], list[str]]:
    # readelf inspects bytes without loading the artifact (unlike some ldd
    # implementations). Missing tools or malformed binaries must fail the gate.
    imports = parse_readelf_needed(_inspect(["readelf", "-d", str(path)]))
    exports = parse_nm_exports(_inspect(["nm", "-D", "--defined-only", "--demangle", str(path)]))
    return imports, exports


def parse_macho_imports_and_exports(path: Path) -> tuple[list[str], list[str]]:
    imports = parse_otool_imports(_inspect(["otool", "-L", str(path)]))
    exports = parse_macos_nm_exports(_inspect(["nm", "-gU", "-C", str(path)]))
    return imports, exports


def parse_binary_imports_and_exports(path: Path) -> tuple[list[str], list[str]]:
    """Dispatch binary import/export parsing by extension."""
    low = path.name.lower()
    if low.endswith(".dll"):
        return parse_pe_imports_and_exports(path)
    if ".so" in low:
        return parse_elf_imports_and_exports(path)
    if low.endswith(".dylib"):
        return parse_macho_imports_and_exports(path)
    return [], []


def _collect_stage_binaries(stage_root: Path) -> list[Path]:
    # Select by artifact format, never by the auditing host. Mixed/foreign
    # binaries must be inspected (or fail explicitly), not silently omitted.
    return sorted(path for path in stage_root.rglob("*") if path.is_file() and
                  (path.suffix.lower() in {".dll", ".dylib"} or
                   re.search(r"\.so(\.|$)", path.name.lower())))


def _collect_hfs_binaries(hfs_dir: Path) -> set[str]:
    names: set[str] = set()
    for subdir, pattern in (("bin", "*.dll"), ("dsolib", "*.so*"), ("Libraries", "*.dylib"), ("dsolib", "*.dylib"), ("custom/houdini/dsolib", "*.dll")):
        d = hfs_dir / subdir
        if d.is_dir():
            for p in d.glob(pattern):
                names.add(p.name.lower())
    return names


def audit_package(package_dir: Path, hfs_dir: Path, repo_root: Path) -> dict:
    hfs_dlls = _collect_hfs_binaries(hfs_dir)

    stage_root = package_dir / "cycles" / "runtime_stage"
    if not stage_root.is_dir():
        stage_root = package_dir
    dlls = _collect_stage_binaries(stage_root)

    scanned: list[dict] = []
    forbidden_collisions: list[dict] = []
    forbidden_imports: list[dict] = []
    leaked_exports: list[dict] = []

    inspection_errors = []
    sdk_attestations = []
    contract = None
    try:
        contract = sdk_abi_contract.package_contract(package_dir, hfs_dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        inspection_errors.append({"binary": sdk_abi_contract.PACKAGE_PATH, "error": str(exc)})
    for dll in dlls:
        rel = str(dll.relative_to(package_dir)).replace("\\", "/")
        try:
            imports, exports = parse_binary_imports_and_exports(dll)
        except (OSError, ValueError, struct.error) as exc:
            inspection_errors.append({"binary": dll.relative_to(package_dir).as_posix(), "error": str(exc)})
            continue
        is_first_party = _is_first_party_binary(dll)
        bad_imps = []
        bad_rt_imps = []
        for imp in imports:
            if is_forbidden_runtime_import(imp):
                bad_rt_imps.append(imp)
                forbidden_imports.append({"binary": rel, "import": imp})
            if _basename(imp).lower() in hfs_dlls and not is_allowed_hfs_import(imp):
                if is_first_party and contract is not None:
                    try:
                        symbols = parse_pe_import_symbols(dll).get(_basename(imp).lower(), [])
                        runtime = hfs_dir / "bin" / _basename(imp)
                        evidence = sdk_abi_contract.attest(contract, dll, imp, symbols, package_dir,
                            set(parse_pe_imports_and_exports(runtime)[1]))
                        sdk_attestations.append({"binary": rel, "import": imp, **evidence})
                        continue
                    except (OSError, ValueError, KeyError, TypeError, struct.error) as exc:
                        inspection_errors.append({"binary": rel, "import": imp, "error": str(exc)})
                bad_imps.append(imp)
                forbidden_collisions.append({"binary": rel, "import": imp})

        bad_exps = []
        for exp in exports:
            embree_pat = match_forbidden_embree_export(exp)
            if embree_pat is not None:
                bad_exps.append(exp)
                leaked_exports.append({"binary": rel, "export": exp, "pattern": embree_pat})
                continue
            if is_first_party:
                for pat in FORBIDDEN_EXPORT_SUBSTRINGS:
                    if pat in exp:
                        bad_exps.append(exp)
                        leaked_exports.append({"binary": rel, "export": exp, "pattern": pat})
                        break

        scanned.append({
            "binary": rel,
            "first_party": is_first_party,
            "sha256": hashlib.sha256(dll.read_bytes()).hexdigest(),
            "import_count": len(imports),
            "export_count": len(exports),
            "forbidden_collision_count": len(bad_imps),
            "forbidden_import_count": len(bad_rt_imps),
            "leaked_export_count": len(bad_exps),
        })

    passed = (
        len(dlls) > 0
        and len(forbidden_collisions) == 0
        and len(forbidden_imports) == 0
        and len(leaked_exports) == 0
        and not inspection_errors
    )
    return {
        "gate": "gate_abi_audit",
        "status": "pass" if passed else "fail",
        "git_head": get_git_head(repo_root),
        "package_dir": str(package_dir),
        "hfs_dir": str(hfs_dir),
        "scanned_binary_count": len(dlls),
        "forbidden_collisions": forbidden_collisions,
        "forbidden_imports": forbidden_imports,
        "leaked_exports": leaked_exports,
        "scanned_binaries": scanned,
        "inspection_errors": inspection_errors,
        "sdk_abi_contract_sha256": sdk_abi_contract.sha(package_dir / sdk_abi_contract.PACKAGE_PATH) if contract else None,
        "sdk_abi_attestations": sdk_attestations,
    }


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Audit staged plugin DLLs for Houdini ABI collisions and export leaks.")
    parser.add_argument("--package-dir", type=Path, default=repo_root / "dist" / "h21")
    parser.add_argument("--hfs", type=Path, default=DEFAULT_HFS)
    parser.add_argument("--out", type=Path, default=repo_root / "receipts" / "gate_abi_audit.json")
    args = parser.parse_args()

    receipt = audit_package(args.package_dir.resolve(), args.hfs.resolve(), repo_root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    print(
        f"gate_abi_audit: {receipt['status'].upper()} | "
        f"scanned={receipt['scanned_binary_count']} | "
        f"collisions={len(receipt['forbidden_collisions'])} | "
        f"forbidden_imports={len(receipt['forbidden_imports'])} | "
        f"leaked_exports={len(receipt['leaked_exports'])}"
    )
    if receipt["forbidden_collisions"]:
        for c in receipt["forbidden_collisions"][:10]:
            print(f"  COLLISION: {c['binary']} imports {c['import']}", file=sys.stderr)
    if receipt["forbidden_imports"]:
        for f in receipt["forbidden_imports"][:10]:
            print(f"  FORBIDDEN IMPORT: {f['binary']} imports {f['import']}", file=sys.stderr)
    if receipt["leaked_exports"]:
        for e in receipt["leaked_exports"][:10]:
            print(f"  LEAKED EXPORT: {e['binary']} exports {e['export']} (matched {e['pattern']})", file=sys.stderr)
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/harness"))
    from gate_identity import run_identified_gate
    raise SystemExit(run_identified_gate(main, "gate_abi_audit.json", "--out"))
