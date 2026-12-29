# SPDX-License-Identifier: Apache-2.0
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "houdini" / "python3.11libs"))

from cycles_houdini import osl_cache  # noqa: E402


@pytest.fixture
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    staged_root = Path(
        os.environ.get("CYCLES_HOUDINI_ROOT") or REPO_ROOT / "dist" / "h21" / "cycles"
    )
    monkeypatch.setenv("CYCLES_HOUDINI_ROOT", str(staged_root))
    if osl_cache.find_runtime_bin_dir() is None:
        pytest.skip("requires a staged oslc.exe")
    cache = tmp_path / "OSL cache & results"
    monkeypatch.setenv("CYCLES_OSL_CACHE_DIR", str(cache))
    osl_cache.reset_osl_cache_stats()
    return cache


def _shader(path: Path, include: str = "", default: str = "4.0") -> Path:
    path.write_text(
        f"{include}\n"
        f"surface cache_test(float strength = {default}, output closure color BSDF = 0)\n"
        "{\n"
        "    BSDF = strength * emission();\n"
        "}\n",
        encoding="ascii",
    )
    return path


def _compiled(shader: Path, include_dirs: list[Path] | None = None) -> Path:
    result, error = osl_cache.compile_osl_to_oso(shader, include_dirs)
    assert result is not None, error
    return result


def _parameter(oso: Path) -> float:
    for line in oso.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if fields[:3] == ["param", "float", "strength"]:
            return float(fields[3])
    pytest.fail(f"strength parameter missing in {oso}")


def test_nested_include_contents_invalidate_even_when_mtime_is_restored(cache_dir: Path, tmp_path: Path):
    root = tmp_path / "shader assets & headers"
    root.mkdir()
    shader = _shader(root / "test.osl", '#include "top.h"', "STRENGTH")
    (root / "top.h").write_text('#define CONFIG "value.h"\n#include CONFIG\n')
    value = root / "value.h"
    value.write_text("#define STRENGTH 4.0\n")
    stat = value.stat()

    cold = _compiled(shader)
    assert _parameter(cold) == 4.0
    assert _compiled(shader) == cold

    value.write_text("#define STRENGTH 9.0\n")
    os.utime(value, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    updated = _compiled(shader)
    assert updated != cold
    assert _parameter(updated) == 9.0
    assert _parameter(cold) == 4.0
    assert set(cache_dir.iterdir()) == {cold, updated}
    assert osl_cache.get_osl_cache_stats() == {"hits": 1, "misses": 2, "errors": 0}


def test_include_search_order_and_new_shadowing_header(cache_dir: Path, tmp_path: Path):
    shader = _shader(tmp_path / "test.osl", "#include <cache_test_value.h>", "STRENGTH")
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    basename = "cache_test_value.h"
    (right / basename).write_text("#define STRENGTH 4.0\n")

    inherited = _compiled(shader, [left, right])
    (left / basename).write_text("#define STRENGTH 8.0\n")
    shadowed = _compiled(shader, [left, right])
    reversed_order = _compiled(shader, [right, left])
    assert [_parameter(p) for p in (inherited, shadowed, reversed_order)] == [4.0, 8.0, 4.0]
    assert set(cache_dir.iterdir()) == {inherited, shadowed, reversed_order}


def test_concurrent_threads_compile_to_private_outputs(
    cache_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    shader = _shader(tmp_path / "test.osl")
    workers = 4
    compile_barrier = Barrier(workers, timeout=30)
    run = subprocess.run

    def start_together(args, *positional, **kwargs):
        if "-o" in args:
            compile_barrier.wait()
        return run(args, *positional, **kwargs)

    monkeypatch.setattr(osl_cache.subprocess, "run", start_together)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        paths = list(pool.map(_compiled, [shader] * workers))
    assert len(set(paths)) == 1
    assert _parameter(paths[0]) == 4.0
    assert list(cache_dir.iterdir()) == paths[:1]
    assert osl_cache.get_osl_cache_stats()["errors"] == 0


def test_compile_error_does_not_publish_and_retry_succeeds(cache_dir: Path, tmp_path: Path):
    shader = _shader(tmp_path / "test.osl", default="does_not_exist()")
    result, error = osl_cache.compile_osl_to_oso(shader)
    assert result is None
    assert "does_not_exist" in error
    assert not list(cache_dir.iterdir())

    _shader(shader)
    result = _compiled(shader)
    assert _parameter(result) == 4.0
    assert list(cache_dir.iterdir()) == [result]
