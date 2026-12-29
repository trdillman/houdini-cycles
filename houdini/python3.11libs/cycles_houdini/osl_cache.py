# SPDX-License-Identifier: Apache-2.0
"""Live out-of-process OSL compilation cache & dynamic .oso parameter inspector.

Compiles .osl files to .oso using the staged `oslc.exe` binary (keeping `oslcomp.dll`
out of the houdini.exe address space), caches preprocessed shader content under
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
from threading import Lock


_STATS = {"hits": 0, "misses": 0, "errors": 0}
_STATS_LOCK = Lock()


def get_osl_cache_stats() -> dict[str, int]:
    with _STATS_LOCK:
        return dict(_STATS)


def reset_osl_cache_stats() -> None:
    with _STATS_LOCK:
        _STATS.update(hits=0, misses=0, errors=0)


def _count(event: str) -> None:
    with _STATS_LOCK:
        _STATS[event] += 1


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


def _is_cached(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _compiler_error(proc: subprocess.CompletedProcess[bytes]) -> str:
    diagnostic = (proc.stderr or proc.stdout).decode(errors="replace").strip()
    if diagnostic:
        return diagnostic
    return f"oslc exited {proc.returncode}" if proc.returncode else "oslc produced no output"


def _compile_osl_to_oso(src: Path, include_dirs: list[Path]) -> tuple[Path | None, str]:
    if not src.is_file():
        return None, f"OSL source not found: {src}"
    bin_dir = find_runtime_bin_dir()
    if bin_dir is None:
        return None, "Staged oslc.exe not found in CYCLES_HOUDINI_ROOT/runtime_stage/bin"
    bin_dir = bin_dir.resolve()
    oslc = bin_dir / "oslc.exe"

    env = os.environ.copy()
    hfs = os.environ.get("HFS", r"C:\Program Files\Side Effects Software\Houdini 21.0.440")
    env["PATH"] = os.pathsep.join([str(bin_dir), str(Path(hfs) / "bin"), env.get("PATH", "")])

    cmd = [str(oslc), "-q", "-O2", f"-I{src.parent}"]
    osl_dir = bin_dir.parent / "osl"
    if osl_dir.is_dir():
        cmd.append(f"-I{osl_dir}")
    cmd.extend(f"-I{Path(inc).resolve()}" for inc in include_dirs)

    # Let oslc resolve macros, conditional and nested includes, and stdosl.h.
    pp = subprocess.run([*cmd, "-E", str(src)], env=env, capture_output=True, timeout=30)
    if pp.returncode != 0 or not pp.stdout:
        return None, _compiler_error(pp)

    key = hashlib.sha256(b"osl-cache-v2\0")
    for arg in cmd:
        key.update(os.fsencode(arg) + b"\0")
    for path in (oslc, bin_dir / "oslcomp.dll"):
        if path.is_file():
            stat = path.stat()
            key.update(f"{stat.st_size}:{stat.st_mtime_ns}\0".encode())
    key.update(pp.stdout)

    cache_dir = get_osl_cache_dir().resolve()
    oso_path = cache_dir / f"{src.stem}_{key.hexdigest()[:24]}.oso"
    if _is_cached(oso_path):
        _count("hits")
        return oso_path, ""

    _count("misses")
    with tempfile.TemporaryDirectory(prefix=".compile-", dir=cache_dir) as scratch:
        source_snapshot = Path(scratch) / src.name
        tmp_oso = Path(scratch) / "shader.oso"
        source_snapshot.write_bytes(pp.stdout)
        # The snapshot already includes the standard header. Compiling it also
        # prevents a source edit during compilation from poisoning this key.
        proc = subprocess.run(
            [*cmd, "-DSTDOSL_H", "-o", str(tmp_oso), str(source_snapshot)],
            env=env,
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0 or not _is_cached(tmp_oso):
            return None, _compiler_error(proc)
        if not _is_cached(oso_path):
            try:
                tmp_oso.replace(oso_path)
            except OSError:
                if not _is_cached(oso_path):
                    raise
    return oso_path, ""


def compile_osl_to_oso(osl_path: str | Path, include_dirs: list[Path] | None = None) -> tuple[Path | None, str]:
    """Compile an .osl file to a cached .oso file out-of-process.

    Returns (oso_path, error_message). On a hit, only preprocessing is needed.
    """
    try:
        result, error = _compile_osl_to_oso(Path(osl_path).resolve(), include_dirs or [])
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        result, error = None, str(exc)
    if result is None:
        _count("errors")
    return result, error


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
