#!/usr/bin/env python3
"""Validate staged Windows DLL closure for a Houdini package runtime."""
from __future__ import annotations

import argparse
import json
import os
import struct
from collections import deque
from pathlib import Path
from typing import Any


SYSTEM_DLLS = {
    "advapi32.dll",
    "bcrypt.dll",
    "cfgmgr32.dll",
    "comdlg32.dll",
    "comctl32.dll",
    "crypt32.dll",
    "dbghelp.dll",
    "gdi32.dll",
    "imm32.dll",
    "kernel32.dll",
    "msvcrt.dll",
    "ntdll.dll",
    "ole32.dll",
    "oleaut32.dll",
    "opengl32.dll",
    "powrprof.dll",
    "rpcrt4.dll",
    "secur32.dll",
    "setupapi.dll",
    "shell32.dll",
    "shlwapi.dll",
    "user32.dll",
    "userenv.dll",
    "version.dll",
    "winmm.dll",
    "wintrust.dll",
    "ws2_32.dll",
}


def is_system_import(name: str) -> bool:
    lower = name.lower()
    return lower in SYSTEM_DLLS or lower.startswith(("api-ms-", "ext-ms-"))


def read_package(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise SystemExit(f"package JSON root must be an object: {path}")
    return data


def cstring(blob: bytes, offset: int) -> str:
    end = blob.find(b"\0", offset)
    if end < 0:
        end = len(blob)
    return blob[offset:end].decode("ascii", errors="replace")


def parse_sections(blob: bytes, pe_offset: int, section_count: int, optional_size: int) -> list[dict[str, int]]:
    section_offset = pe_offset + 24 + optional_size
    sections: list[dict[str, int]] = []
    for index in range(section_count):
        offset = section_offset + index * 40
        if offset + 40 > len(blob):
            break
        virtual_size, virtual_address, raw_size, raw_pointer = struct.unpack_from("<IIII", blob, offset + 8)
        sections.append(
            {
                "virtual_address": virtual_address,
                "virtual_size": max(virtual_size, raw_size),
                "raw_pointer": raw_pointer,
                "raw_size": raw_size,
            }
        )
    return sections


def rva_to_offset(rva: int, sections: list[dict[str, int]]) -> int | None:
    for section in sections:
        start = section["virtual_address"]
        end = start + section["virtual_size"]
        if start <= rva < end:
            delta = rva - start
            if delta >= section["raw_size"]:
                return None
            return section["raw_pointer"] + delta
    return rva if rva > 0 else None


def imported_dlls(path: Path) -> list[str]:
    blob = path.read_bytes()
    if len(blob) < 0x40 or blob[:2] != b"MZ":
        raise ValueError(f"not a PE image: {path}")
    pe_offset = struct.unpack_from("<I", blob, 0x3C)[0]
    if pe_offset + 24 > len(blob) or blob[pe_offset : pe_offset + 4] != b"PE\0\0":
        raise ValueError(f"missing PE signature: {path}")

    section_count = struct.unpack_from("<H", blob, pe_offset + 6)[0]
    optional_size = struct.unpack_from("<H", blob, pe_offset + 20)[0]
    optional_offset = pe_offset + 24
    magic = struct.unpack_from("<H", blob, optional_offset)[0]
    data_directory_offset = optional_offset + (112 if magic == 0x20B else 96 if magic == 0x10B else -1)
    if data_directory_offset < optional_offset:
        raise ValueError(f"unsupported PE optional header magic {magic:#x}: {path}")

    import_rva, import_size = struct.unpack_from("<II", blob, data_directory_offset + 8)
    if import_rva == 0 or import_size == 0:
        return []

    sections = parse_sections(blob, pe_offset, section_count, optional_size)
    import_offset = rva_to_offset(import_rva, sections)
    if import_offset is None:
        raise ValueError(f"cannot map import table RVA {import_rva:#x}: {path}")

    names: list[str] = []
    descriptor = import_offset
    while descriptor + 20 <= len(blob):
        original_first_thunk, timestamp, forwarder, name_rva, first_thunk = struct.unpack_from("<IIIII", blob, descriptor)
        if not any((original_first_thunk, timestamp, forwarder, name_rva, first_thunk)):
            break
        name_offset = rva_to_offset(name_rva, sections)
        if name_offset is not None:
            dll = cstring(blob, name_offset)
            if dll:
                names.append(dll)
        descriptor += 20
    return sorted(set(names), key=str.lower)


def dll_index(dirs: list[Path]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for directory in dirs:
        if not directory.is_dir():
            continue
        for item in directory.iterdir():
            if item.is_file() and item.suffix.lower() == ".dll":
                found.setdefault(item.name.lower(), item.resolve())
    return found


def package_root_from_json(package_json: Path, package: dict[str, Any]) -> Path:
    value = str(package.get("path", ""))
    for token in ("$HOUDINI_PACKAGE_PATH", "${HOUDINI_PACKAGE_PATH}"):
        value = value.replace(token, str(package_json.parent))
    return Path(value).resolve()


def descriptor_path_dirs(
    package_json: Path, package: dict[str, Any]
) -> list[Path]:
    directories: list[Path] = []
    for entry in package.get("env", []):
        if not isinstance(entry, dict) or "PATH" not in entry:
            continue
        setting = entry["PATH"]
        if not isinstance(setting, dict) or not setting.get("value"):
            continue
        value = str(setting["value"])
        for token in ("$HOUDINI_PACKAGE_PATH", "${HOUDINI_PACKAGE_PATH}"):
            value = value.replace(token, str(package_json.parent))
        directories.append(Path(value).resolve())
    return directories


def package_dll_dirs(
    package_root: Path, package_json: Path, package: dict[str, Any]
) -> list[Path]:
    return [
        package_root / "houdini" / "dso",
        package_root / "usd_plugins" / "hydra",
        package_root / "hydra",
        *descriptor_path_dirs(package_json, package),
    ]


def default_entrypoints(package_root: Path) -> list[Path]:
    entrypoints = [
        *(package_root / "houdini" / "dso").glob("*.dll"),
        *(package_root / "usd_plugins" / "hydra").glob("*.dll"),
        *(package_root / "hydra").glob("*.dll"),
    ]
    return sorted(entrypoints, key=lambda item: item.name.lower())


def validate_images(
    entrypoints: list[Path], package_dirs: list[Path], external_dirs: list[Path]
) -> dict[str, Any]:
    entrypoints = [path.resolve() for path in entrypoints]
    package_dirs = [path.resolve() for path in package_dirs]
    external_dirs = [path.resolve() for path in external_dirs]
    package_dlls = dll_index(package_dirs)
    external_dlls = dll_index(external_dirs)

    visited: set[str] = set()
    queue: deque[Path] = deque(entrypoints)
    records: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []
    parse_errors: list[dict[str, str]] = []
    missing_entrypoints = [str(path) for path in entrypoints if not path.is_file()]
    queue = deque(path for path in entrypoints if path.is_file())

    while queue:
        current = queue.popleft().resolve()
        current_key = os.path.normcase(str(current))
        if current_key in visited:
            continue
        visited.add(current_key)
        try:
            imports = imported_dlls(current)
        except ValueError as exc:
            records.append({"image": str(current), "error": str(exc), "imports": []})
            parse_errors.append({"image": str(current), "error": str(exc)})
            continue

        resolved_imports: list[dict[str, str]] = []
        for dll in imports:
            lower = dll.lower()
            if is_system_import(lower):
                resolved_imports.append({"name": dll, "source": "system"})
            elif lower in package_dlls:
                target = package_dlls[lower]
                resolved_imports.append({"name": dll, "source": "package", "path": str(target)})
                queue.append(target)
            elif lower in external_dlls:
                resolved_imports.append({"name": dll, "source": "houdini", "path": str(external_dlls[lower])})
            else:
                missing.append({"image": str(current), "name": dll})
                resolved_imports.append({"name": dll, "source": "missing"})
        records.append({"image": str(current), "imports": resolved_imports})

    return {
        "status": (
            "PASS"
            if not missing and not parse_errors and not missing_entrypoints and entrypoints
            else "FAIL"
        ),
        "entrypoints": [str(path.resolve()) for path in entrypoints],
        "missing_entrypoints": missing_entrypoints,
        "package_dirs": [str(path) for path in package_dirs],
        "external_dirs": [str(path) for path in external_dirs],
        "visited_image_count": len(visited),
        "package_dll_count": len(package_dlls),
        "missing": missing,
        "parse_errors": parse_errors,
        "records": records,
        "non_claims": [
            "Validates import-table closure for staged DLLs only.",
            "Does not claim release readiness, production readiness, renderer parity, or material correctness.",
        ],
    }


def validate(package_json: Path, houdini_bin_dir: Path, output_json: Path | None = None) -> dict[str, Any]:
    package_json = package_json.resolve()
    package = read_package(package_json)
    package_root = package_root_from_json(package_json, package)
    payload = validate_images(
        default_entrypoints(package_root),
        package_dll_dirs(package_root, package_json, package),
        [houdini_bin_dir.resolve()],
    )
    payload.update(
        {
            "package_json": str(package_json),
            "package_root": str(package_root),
            "houdini_bin_dir": str(houdini_bin_dir.resolve()),
        }
    )
    if output_json:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--package-json")
    mode.add_argument("--entrypoint", action="append")
    parser.add_argument("--runtime-dir", action="append", default=[])
    parser.add_argument("--external-dir", action="append", default=[])
    parser.add_argument(
        "--houdini-bin-dir",
        default=r"C:\Program Files\Side Effects Software\Houdini 20.5.278\bin",
    )
    parser.add_argument("--output-json")
    args = parser.parse_args()

    output_json = Path(args.output_json) if args.output_json else None
    if args.package_json:
        payload = validate(Path(args.package_json), Path(args.houdini_bin_dir), output_json)
    else:
        if not args.runtime_dir:
            parser.error("--runtime-dir is required with --entrypoint")
        payload = validate_images(
            [Path(path) for path in args.entrypoint],
            [Path(path) for path in args.runtime_dir],
            [Path(args.houdini_bin_dir), *(Path(path) for path in args.external_dir)],
        )
        if output_json:
            output_json.parent.mkdir(parents=True, exist_ok=True)
            output_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {key: payload[key] for key in ("status", "visited_image_count", "package_dll_count", "missing", "parse_errors")},
            indent=2,
        )
    )
    return 0 if payload["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
