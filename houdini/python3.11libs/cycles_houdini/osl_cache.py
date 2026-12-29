# SPDX-License-Identifier: Apache-2.0
"""Live out-of-process OSL compilation cache & dynamic .oso parameter inspector.

Compiles .osl files to .oso using the staged `oslc.exe` binary (keeping `oslcomp.dll`
out of the houdini.exe address space), caches by SHA-256 content hash under
$HOUDINI_TEMP_DIR/cycles_osl_cache (or CYCLES_OSL_CACHE_DIR), and parses compiled
.oso shader parameters via `oslinfo.exe` for dynamic VOP parameter authoring.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile


_STATS = {"hits": 0, "misses": 0, "errors": 0}


def get_osl_cache_stats() -> dict[str, int]:
    return dict(_STATS)


def reset_osl_cache_stats() -> None:
    _STATS["hits"] = 0
    _STATS["misses"] = 0
    _STATS["errors"] = 0


def get_osl_cache_dir() -> Path:
    override = os.environ.get("CYCLES_OSL_CACHE_DIR", "").strip()
    if override:
        d = Path(override)
    else:
        tmp = os.environ.get("HOUDINI_TEMP_DIR", "").strip() or tempfile.gettempdir()
        d = Path(tmp) / "cycles_osl_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_runtime_bin_dir() -> Path | None:
    root = os.environ.get("CYCLES_HOUDINI_ROOT", "").strip()
    candidates = []
    if root:
        candidates.append(Path(root) / "bin")
        candidates.append(Path(root) / "runtime_stage" / "bin")
    pkg = os.environ.get("HOUDINI_PACKAGE_DIR", "").strip()
    if pkg:
        candidates.append(Path(pkg) / "cycles" / "runtime_stage" / "bin")
    candidates.append(Path(__file__).resolve().parents[2] / "bin")
    candidates.append(Path(__file__).resolve().parents[3] / "runtime_stage" / "bin")
    for c in candidates:
        if (c / "oslc.exe").is_file():
            return c
    return None


def compile_osl_to_oso(osl_path: str | Path, include_dirs: list[Path] | None = None) -> tuple[Path | None, str]:
    """Compile an .osl file to a cached .oso file out-of-process.

    Returns (oso_path, error_message). On cache hit, oslc.exe is not invoked.
    """
    src = Path(osl_path).resolve()
    if not src.is_file():
        _STATS["errors"] += 1
        return None, f"OSL source not found: {src}"

    content = src.read_bytes()
    digest = hashlib.sha256(content).hexdigest()[:24]
    cache_dir = get_osl_cache_dir()
    oso_path = cache_dir / f"{src.stem}_{digest}.oso"

    if oso_path.is_file() and oso_path.stat().st_size > 0:
        _STATS["hits"] += 1
        return oso_path, ""

    bin_dir = find_runtime_bin_dir()
    if bin_dir is None:
        _STATS["errors"] += 1
        return None, "Staged oslc.exe not found in CYCLES_HOUDINI_ROOT/runtime_stage/bin"

    _STATS["misses"] += 1
    oslc = bin_dir / "oslc.exe"
    tmp_oso = cache_dir / f"{src.stem}_{digest}.{os.getpid()}.tmp.oso"

    env = os.environ.copy()
    path_parts = [str(bin_dir)]
    hfs = os.environ.get("HFS", r"C:\Program Files\Side Effects Software\Houdini 21.0.440")
    path_parts.append(str(Path(hfs) / "bin"))
    env["PATH"] = ";".join(path_parts + [env.get("PATH", "")])

    cmd = [str(oslc), "-q", "-O2", f"-I{src.parent}"]
    osl_dir = bin_dir.parent / "osl"
    if osl_dir.is_dir():
        cmd.append(f"-I{osl_dir}")
    for inc in include_dirs or []:
        cmd.append(f"-I{inc}")
    cmd.extend(["-o", str(tmp_oso), str(src)])

    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode != 0 or not tmp_oso.is_file():
        tmp_oso.unlink(missing_ok=True)
        _STATS["errors"] += 1
        return None, (proc.stderr or proc.stdout or f"oslc exited {proc.returncode}").strip()

    tmp_oso.replace(oso_path)
    return oso_path, ""


def inspect_oso_params(oso_path: str | Path) -> list[dict]:
    """Parse shader input parameters from a compiled .oso file via oslinfo.exe."""
    oso = Path(oso_path).resolve()
    if not oso.is_file():
        return []
    bin_dir = find_runtime_bin_dir()
    if bin_dir is None or not (bin_dir / "oslinfo.exe").is_file():
        return []

    env = os.environ.copy()
    hfs = os.environ.get("HFS", r"C:\Program Files\Side Effects Software\Houdini 21.0.440")
    env["PATH"] = ";".join([str(bin_dir), str(Path(hfs) / "bin"), env.get("PATH", "")])

    proc = subprocess.run(
        [str(bin_dir / "oslinfo.exe"), str(oso)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return []

    params: list[dict] = []
    # Matches lines like: "float Frequency  4" or "color ColorA  [ 1 0 0 ]"
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if not line or line.startswith(("shader ", "output ")):
            continue
        m = re.match(r'^([A-Za-z_][A-Za-z0-9_\[\]]*)\s+([A-Za-z_][A-Za-z0-9_]*)\s+(.+)$', line)
        if not m:
            continue
        params.append({"type": m.group(1), "name": m.group(2), "default": m.group(3).strip()})
    return params
