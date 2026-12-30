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
import json
from pathlib import Path
import struct
import subprocess
import sys


DEFAULT_HFS = Path(r"C:\Program Files\Side Effects Software\Houdini 21.0.440")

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
    "libpy",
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


def is_allowed_hfs_import(name: str) -> bool:
    low = name.lower()
    return (
        low in ALLOWED_HFS_EXACT
        or low in SYSTEM_DLLS
        or low.startswith(ALLOWED_HFS_PREFIXES)
    )


def is_forbidden_runtime_import(name: str) -> bool:
    low = name.lower()
    return (low.startswith("sycl") and low.endswith(".dll")) or low == "embree4.dll"


def match_forbidden_embree_export(name: str) -> str | None:
    if name.startswith("rtc") or name.startswith("?rtc"):
        return "rtc*"
    if "embree" in name.lower():
        return "embree"
    return None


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


def get_git_head(repo_root: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def audit_package(package_dir: Path, hfs_dir: Path, repo_root: Path) -> dict:
    hfs_bin = hfs_dir / "bin"
    hfs_dlls = {p.name.lower() for p in hfs_bin.glob("*.dll")} if hfs_bin.is_dir() else set()

    stage_root = package_dir / "cycles" / "runtime_stage"
    if not stage_root.is_dir():
        stage_root = package_dir
    dlls = sorted(stage_root.rglob("*.dll"))

    scanned: list[dict] = []
    forbidden_collisions: list[dict] = []
    forbidden_imports: list[dict] = []
    leaked_exports: list[dict] = []

    for dll in dlls:
        rel = str(dll.relative_to(package_dir)).replace("\\", "/")
        imports, exports = parse_pe_imports_and_exports(dll)
        is_first_party = dll.name.lower() in FIRST_PARTY_DLLS
        bad_imps = []
        bad_rt_imps = []
        for imp in imports:
            if is_forbidden_runtime_import(imp):
                bad_rt_imps.append(imp)
                forbidden_imports.append({"binary": rel, "import": imp})
            if imp.lower() in hfs_dlls and not is_allowed_hfs_import(imp):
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
    raise SystemExit(main())
