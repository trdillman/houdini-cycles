#!/usr/bin/env python3
"""Attribute unresolved imported procedures for staged Windows DLLs."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from validate_runtime_dll_closure import is_system_import, read_package


IMPORT_DLL_RE = re.compile(r"^\s{4}([A-Za-z0-9_.+-]+\.dll)\s*$", re.IGNORECASE)
IMPORT_SYMBOL_RE = re.compile(r"^\s+[0-9A-Fa-f]+\s+(.+?)\s*$")
EXPORT_SYMBOL_RE = re.compile(r"^\s*\d+\s+[0-9A-Fa-f]+\s+[0-9A-Fa-f]+\s+(.+?)\s*$")


def run_dumpbin(dumpbin: Path, mode: str, image: Path) -> str:
    result = subprocess.run(
        [str(dumpbin), mode, str(image)],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        details = (result.stdout or "").strip()
        raise RuntimeError(
            f"dumpbin {mode} failed for {image} with exit code {result.returncode}: "
            f"{details[-2000:] if details else 'no output'}"
        )
    return result.stdout


def parse_imports(text: str) -> dict[str, list[str]]:
    imports: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        dll_match = IMPORT_DLL_RE.match(line)
        if dll_match:
            current = dll_match.group(1)
            imports.setdefault(current, [])
            continue
        if not current:
            continue
        stripped = line.strip()
        if not stripped or "Import Address Table" in line or "Import Name Table" in line:
            continue
        if "time date stamp" in line or "Index of first forwarder" in line:
            continue
        symbol_match = IMPORT_SYMBOL_RE.match(line)
        if symbol_match:
            symbol = symbol_match.group(1).strip()
            if symbol and not symbol.startswith("Summary"):
                imports[current].append(symbol)
    return {dll: sorted(set(symbols)) for dll, symbols in imports.items()}


def parse_exports(text: str) -> set[str]:
    exports: set[str] = set()
    in_exports = False
    for line in text.splitlines():
        if "ordinal hint RVA" in line:
            in_exports = True
            continue
        if not in_exports:
            continue
        if line.strip().startswith("Summary"):
            break
        match = EXPORT_SYMBOL_RE.match(line)
        if match:
            exports.add(match.group(1).split()[0])
    return exports


def dll_index(dirs: list[Path]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for directory in dirs:
        if directory.is_dir():
            for item in directory.iterdir():
                if item.is_file() and item.suffix.lower() == ".dll":
                    found.setdefault(item.name.lower(), item.resolve())
    return found


def resolve_dependency(
    name: str, package_root: Path, houdini_bin_dir: Path, search_dirs: list[Path] | None = None
) -> tuple[str, Path | None]:
    lower = name.lower()
    if is_system_import(lower):
        return "system", None
    if search_dirs:
        search_index = dll_index(search_dirs)
        if lower in search_index:
            return "search_order", search_index[lower]
    package_index = dll_index([package_root / "usd_plugins" / "hydra", package_root / "bin"])
    houdini_index = dll_index([houdini_bin_dir])
    if lower in package_index:
        return "package", package_index[lower]
    if lower in houdini_index:
        return "houdini", houdini_index[lower]
    return "missing", None


def attribute(args: argparse.Namespace) -> dict[str, Any]:
    package = read_package(Path(args.package_json))
    package_root = Path(str(package.get("path", ""))).resolve()
    houdini_bin_dir = Path(args.houdini_bin_dir).resolve()
    image = Path(args.image).resolve()
    dumpbin = Path(args.dumpbin).resolve()
    output_dir = Path(args.output_dir).resolve()
    search_dirs = [Path(value).resolve() for value in (args.search_dir or [])]
    exports_dir = output_dir / "dumpbin_exports_for_dependencies"
    exports_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    imports_text = run_dumpbin(dumpbin, "/imports", image)
    imports_path = output_dir / f"dumpbin_imports_{image.stem}.txt"
    imports_path.write_text(imports_text, encoding="utf-8")
    imports = parse_imports(imports_text)

    dependency_records: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for dll, symbols in sorted(imports.items(), key=lambda item: item[0].lower()):
        source, provider = resolve_dependency(dll, package_root, houdini_bin_dir, search_dirs)
        record: dict[str, Any] = {
            "dll": dll,
            "source": source,
            "path": str(provider) if provider else None,
            "import_count": len(symbols),
        }
        if provider:
            exports_text = run_dumpbin(dumpbin, "/exports", provider)
            export_path = exports_dir / f"{provider.name}.exports.txt"
            export_path.write_text(exports_text, encoding="utf-8")
            exports = parse_exports(exports_text)
            record["export_count"] = len(exports)
            missing_symbols = [symbol for symbol in symbols if symbol not in exports]
            record["missing_import_count"] = len(missing_symbols)
            record["missing_imports"] = missing_symbols[:200]
            for symbol in missing_symbols:
                unresolved.append(
                    {
                        "importing_image": str(image),
                        "dll": dll,
                        "provider_source": source,
                        "provider_path": str(provider),
                        "symbol": symbol,
                    }
                )
        else:
            record["missing_import_count"] = 0 if source == "system" else len(symbols)
            if source == "missing":
                for symbol in symbols:
                    unresolved.append(
                        {
                            "importing_image": str(image),
                            "dll": dll,
                            "provider_source": source,
                            "provider_path": None,
                            "symbol": symbol,
                        }
                    )
        dependency_records.append(record)

    payload = {
        "status": "FAIL" if unresolved else "PASS",
        "image": str(image),
        "package_json": str(Path(args.package_json).resolve()),
        "package_root": str(package_root),
        "houdini_bin_dir": str(houdini_bin_dir),
        "search_dirs": [str(path) for path in search_dirs],
        "dumpbin": str(dumpbin),
        "imports_text": str(imports_path),
        "dependency_exports_dir": str(exports_dir),
        "dependency_records": dependency_records,
        "unresolved_imports": unresolved,
        "non_claims": [
            "Compares dumpbin import names against exports from package and Houdini DLLs only.",
            "Does not prove runtime initialization, viewport pixels, renderer parity, or release readiness.",
        ],
    }
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-json", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--dumpbin", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument(
        "--houdini-bin-dir",
        default=r"C:\Program Files\Side Effects Software\Houdini 20.5.278\bin",
    )
    parser.add_argument(
        "--search-dir",
        action="append",
        help="Optional ordered DLL search directory. Repeat to model runtime loader order.",
    )
    parser.add_argument("--output-json", required=True)
    args = parser.parse_args()

    payload = attribute(args)
    output_json = Path(args.output_json)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": payload["status"],
                "dependency_count": len(payload["dependency_records"]),
                "unresolved_import_count": len(payload["unresolved_imports"]),
                "output_json": str(output_json),
            },
            indent=2,
        )
    )
    return 0 if payload["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
