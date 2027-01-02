#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Clone and build static, no-SYCL Embree 4.3.2 for Houdini 21 ABI safety.

Produces an isolated install prefix containing static `.lib` archives with:
  - `#define EMBREE_STATIC_LIB` active
  - `#define EMBREE_SYCL_SUPPORT` absent
  - Zero `*.dll` or `*sycl*` runtime artifacts
"""

from __future__ import annotations

import argparse
import http.client
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import time
import urllib.error
import urllib.request
import zipfile


def _remove_readonly(func, path, exc_info):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def rmtree_force(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly)


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TAG = "v4.3.2"
DEFAULT_SRC = REPO_ROOT / "build" / "deps" / "embree-src"
DEFAULT_BUILD = REPO_ROOT / "build" / "deps" / "embree-build"
DEFAULT_PREFIX = REPO_ROOT / "build" / "deps" / "embree4-static-nosycl"


def is_valid_archive(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    name = path.name.lower()
    try:
        if name.endswith(".tar.gz") or name.endswith(".tgz") or name.endswith(".tar.gz.part"):
            with tarfile.open(path, "r:gz") as tf:
                members = tf.getmembers()
                return len(members) > 0
        if name.endswith(".zip") or name.endswith(".zip.part"):
            with zipfile.ZipFile(path, "r") as zf:
                return len(zf.namelist()) > 0 and zf.testzip() is None
    except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError, ValueError):
        return False
    return True


def _parse_content_range_total(header_value: str | None) -> int | None:
    if not header_value:
        return None
    m = re.match(r"bytes\s+\d+-\d+/(\d+|\*)", header_value.strip(), re.IGNORECASE)
    if not m or m.group(1) == "*":
        return None
    return int(m.group(1))


def download_resumable(
    url: str,
    dest: Path,
    max_retries: int = 25,
    chunk_size: int = 262144,
    timeout: int = 45,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if is_valid_archive(dest):
        print(f"[embree4] Reusing verified archive: {dest} ({dest.stat().st_size / (1024 * 1024):.2f} MiB)", flush=True)
        return dest

    part = dest.with_name(dest.name + ".part")
    # If an old unverified dest exists, move it to .part so we can resume/check it
    if dest.exists() and not part.exists():
        dest.replace(part)
    elif dest.exists():
        dest.unlink()

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        offset = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": "houdini-cycles-builder/1.0"}
        if offset > 0:
            headers["Range"] = f"bytes={offset}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                total_size: int | None = None
                if status == 206:
                    mode = "ab"
                    total_size = _parse_content_range_total(resp.headers.get("Content-Range"))
                    if total_size is None:
                        cl = resp.headers.get("Content-Length")
                        if cl and cl.isdigit():
                            total_size = offset + int(cl)
                    print(
                        f"[embree4] Attempt {attempt}/{max_retries}: resuming {dest.name} at "
                        f"{offset / (1024 * 1024):.2f} MiB"
                        + (f" / {total_size / (1024 * 1024):.2f} MiB" if total_size else ""),
                        flush=True,
                    )
                else:
                    mode = "wb"
                    offset = 0
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        total_size = int(cl)
                    print(
                        f"[embree4] Attempt {attempt}/{max_retries}: downloading {url} -> {part.name} (status {status}"
                        + (f", {total_size / (1024 * 1024):.2f} MiB)" if total_size else ")"),
                        flush=True,
                    )

                written = offset
                next_report = written + 4 * 1024 * 1024
                with open(part, mode) as out:
                    while True:
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        out.write(chunk)
                        out.flush()
                        written += len(chunk)
                        if written >= next_report:
                            if total_size:
                                pct = 100.0 * written / total_size
                                print(
                                    f"[embree4]   {written / (1024 * 1024):.2f} / "
                                    f"{total_size / (1024 * 1024):.2f} MiB ({pct:.1f}%)",
                                    flush=True,
                                )
                            else:
                                print(f"[embree4]   {written / (1024 * 1024):.2f} MiB downloaded", flush=True)
                            next_report = written + 4 * 1024 * 1024

            if total_size is not None and written < total_size:
                raise http.client.IncompleteRead(b"", total_size - written)

            if not is_valid_archive(part):
                print(f"[embree4] Downloaded archive {part.name} failed integrity check; restarting", flush=True)
                part.unlink(missing_ok=True)
                raise RuntimeError(f"Archive integrity check failed for {part}")

            part.replace(dest)
            print(
                f"[embree4] Download complete and verified: {dest} ({dest.stat().st_size / (1024 * 1024):.2f} MiB)",
                flush=True,
            )
            return dest
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code == 416:
                if is_valid_archive(part):
                    part.replace(dest)
                    print(f"[embree4] HTTP 416 and existing partial archive is complete/valid: {dest}", flush=True)
                    return dest
                print(f"[embree4] HTTP 416 but partial archive invalid; clearing {part.name}", flush=True)
                part.unlink(missing_ok=True)
            else:
                print(f"[embree4] Attempt {attempt}/{max_retries} HTTP {exc.code}: {exc.reason}", flush=True)
        except (urllib.error.URLError, http.client.IncompleteRead, TimeoutError, OSError, ConnectionError, RuntimeError) as exc:
            last_error = exc
            size_now = part.stat().st_size if part.exists() else 0
            print(
                f"[embree4] Attempt {attempt}/{max_retries} failed at {size_now / (1024 * 1024):.2f} MiB: {exc}",
                flush=True,
            )

        if attempt < max_retries:
            delay = min(2 * attempt, 15)
            time.sleep(delay)

    raise RuntimeError(f"Resumable download failed after {max_retries} attempts for {url}: {last_error}")


def extract_archive(archive: Path, src_dir: Path, tag: str) -> None:
    parent = src_dir.parent
    tag_no_v = tag.lstrip("v")
    expected_root = parent / f"embree-{tag_no_v}"
    if expected_root.exists() and expected_root != src_dir:
        rmtree_force(expected_root)
    if src_dir.exists():
        rmtree_force(src_dir)

    print(f"[embree4] Extracting {archive} -> {parent}", flush=True)
    name = archive.name.lower()
    if name.endswith(".tar.gz") or name.endswith(".tgz"):
        with tarfile.open(archive, "r:gz") as tf:
            tf.extractall(parent)
    elif name.endswith(".zip"):
        with zipfile.ZipFile(archive, "r") as zf:
            zf.extractall(parent)
    else:
        raise SystemExit(f"Unsupported archive format: {archive}")

    if expected_root.is_dir():
        expected_root.rename(src_dir)
    if not (src_dir / "CMakeLists.txt").is_file():
        raise SystemExit(f"Extraction did not produce {src_dir / 'CMakeLists.txt'}")


def fetch_embree_sparse_resumable(src_dir: Path, tag: str, max_retries: int = 15) -> None:
    """Fetch Embree source using resumable sparse blobless git (excludes /doc & /tutorials)."""
    src_dir.mkdir(parents=True, exist_ok=True)
    if not (src_dir / ".git").is_dir():
        run(["git", "init"], cwd=src_dir)
        run(["git", "remote", "add", "origin", "https://github.com/RenderKit/embree.git"], cwd=src_dir)
    run(["git", "config", "http.postBuffer", "524288000"], cwd=src_dir)
    run(["git", "config", "http.lowSpeedLimit", "1"], cwd=src_dir)
    run(["git", "config", "http.lowSpeedTime", "120"], cwd=src_dir)
    run(["git", "config", "http.version", "HTTP/1.1"], cwd=src_dir)

    # Keep only CMake/source/headers/kernels needed to build static Embree (tests/ is stubbed)
    run(
        [
            "git",
            "sparse-checkout",
            "set",
            "--no-cone",
            "/*",
            "!/doc",
            "!/tutorials",
            "!/tests",
            "!/man",
            "!/.github",
            "!/readme.pdf",
            "!/scripts",
        ],
        cwd=src_dir,
    )

    for attempt in range(1, max_retries + 1):
        print(f"[embree4] Sparse fetch attempt {attempt}/{max_retries} for {tag}", flush=True)
        fetch_proc = subprocess.run(
            ["git", "fetch", "--depth", "1", "--filter=blob:none", "origin", f"refs/tags/{tag}:refs/tags/{tag}"],
            cwd=src_dir,
            check=False,
        )
        if fetch_proc.returncode == 0:
            checkout_proc = subprocess.run(
                ["git", "checkout", "--force", f"refs/tags/{tag}"],
                cwd=src_dir,
                check=False,
            )
            if (
                checkout_proc.returncode == 0
                and (src_dir / "CMakeLists.txt").is_file()
                and (src_dir / "kernels" / "CMakeLists.txt").is_file()
            ):
                print(f"[embree4] Sparse checkout complete: {src_dir}", flush=True)
                return
            print(f"[embree4] Checkout attempt {attempt} incomplete (rc={checkout_proc.returncode}); retrying", flush=True)
        else:
            print(f"[embree4] Fetch attempt {attempt} failed (rc={fetch_proc.returncode}); retrying", flush=True)

        if attempt < max_retries:
            time.sleep(min(2 * attempt, 15))

    raise SystemExit(f"Sparse resumable fetch failed after {max_retries} attempts for {tag}")


def run(cmd: list[str], cwd: Path | None = None) -> None:
    print("[embree4]", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, cwd=cwd, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Command failed with exit code {proc.returncode}: {' '.join(cmd)}")


def verify_prefix(prefix: Path) -> None:
    cfg = prefix / "include" / "embree4" / "rtcore_config.h"
    if not cfg.is_file():
        raise SystemExit(f"Missing {cfg}")
    text = cfg.read_text(encoding="utf-8", errors="replace")
    if not re.search(r"(^|[\r\n])#define[ \t]+EMBREE_STATIC_LIB\b", text):
        raise SystemExit(f"EMBREE_STATIC_LIB is not defined in {cfg}")
    if re.search(r"(^|[\r\n])#define[ \t]+EMBREE_SYCL_SUPPORT\b", text):
        raise SystemExit(f"EMBREE_SYCL_SUPPORT must NOT be defined in {cfg}")

    main_lib = prefix / "lib" / "embree4.lib"
    if not main_lib.is_file():
        raise SystemExit(f"Missing static library {main_lib}")

    configs = list((prefix / "lib" / "cmake").glob("embree*/embree-config.cmake"))
    if len(configs) != 1 or not re.search(
        r"SET\s*\(\s*EMBREE_TASKING_SYSTEM\s+TBB\s*\)",
        configs[0].read_text(encoding="utf-8"), re.IGNORECASE,
    ):
        raise SystemExit("Static Embree must use Houdini's TBB tasking provider")

    bad_dlls = sorted(p for p in prefix.rglob("*.dll"))
    bad_sycl = sorted(p for p in prefix.rglob("*sycl*"))
    if bad_dlls:
        raise SystemExit(f"Unexpected DLL artifacts in static Embree prefix: {bad_dlls}")
    if bad_sycl:
        raise SystemExit(f"Unexpected SYCL artifacts in static Embree prefix: {bad_sycl}")

    libs = sorted(p.name for p in (prefix / "lib").glob("*.lib"))
    print(f"[embree4] VERIFIED static no-SYCL prefix: {prefix}", flush=True)
    print(f"[embree4] Libraries ({len(libs)}): {', '.join(libs)}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default=DEFAULT_TAG)
    parser.add_argument("--src-dir", type=Path, default=DEFAULT_SRC)
    parser.add_argument("--build-dir", type=Path, default=DEFAULT_BUILD)
    parser.add_argument("--prefix", type=Path, default=DEFAULT_PREFIX)
    parser.add_argument("--archive", type=Path, default=None, help="Optional pre-downloaded .tar.gz or .zip archive")
    parser.add_argument("--url", default=None, help="Optional static archive URL supporting HTTP Range resume")
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--tbb-dir", type=Path, default=os.environ.get("TBB_DIR"),
                        help="CMake TBB config directory importing Houdini's tbb12 provider")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()

    if args.verify_only:
        verify_prefix(args.prefix)
        return 0

    if args.tbb_dir is None or not (args.tbb_dir / "TBBConfig.cmake").is_file():
        parser.error("--tbb-dir must identify a TBBConfig.cmake importing Houdini's TBB library")

    args.src_dir.parent.mkdir(parents=True, exist_ok=True)
    if not (
        (args.src_dir / "CMakeLists.txt").is_file()
        and (args.src_dir / "kernels" / "CMakeLists.txt").is_file()
    ):
        if args.archive is not None:
            if not is_valid_archive(args.archive):
                raise SystemExit(f"Provided archive is missing or invalid: {args.archive}")
            extract_archive(args.archive, args.src_dir, args.tag)
        elif args.url is not None:
            suffix = ".zip" if args.url.lower().endswith(".zip") else ".tar.gz"
            dest = args.src_dir.parent / f"embree-{args.tag}{suffix}"
            archive = download_resumable(args.url, dest)
            extract_archive(archive, args.src_dir, args.tag)
        else:
            fetch_embree_sparse_resumable(args.src_dir, args.tag)
    else:
        print(f"[embree4] Reusing existing source tree: {args.src_dir}", flush=True)

    # Embree CMakeLists.txt unconditionally calls ADD_SUBDIRECTORY(tests) and installs readme.pdf.
    tests_cmake = args.src_dir / "tests" / "CMakeLists.txt"
    if not tests_cmake.is_file():
        tests_cmake.parent.mkdir(parents=True, exist_ok=True)
        tests_cmake.write_text("# Stubbed for static library-only build\n", encoding="utf-8")
    readme_pdf = args.src_dir / "readme.pdf"
    if not readme_pdf.is_file():
        readme_pdf.write_bytes(b"")

    run([
        "cmake",
        "-S", str(args.src_dir),
        "-B", str(args.build_dir),
        "-G", "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreadedDLL",
        f"-DCMAKE_INSTALL_PREFIX={args.prefix}",
        "-DEMBREE_STATIC_LIB=ON",
        "-DEMBREE_SYCL_SUPPORT=OFF",
        "-DEMBREE_ISPC_SUPPORT=OFF",
        "-DEMBREE_TUTORIALS=OFF",
        "-DEMBREE_TASKING_SYSTEM=TBB",
        "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON",
        f"-DCMAKE_PROJECT_TOP_LEVEL_INCLUDES={(args.tbb_dir / 'TBBConfig.cmake').resolve()}",
        f"-DTBB_DIR={args.tbb_dir.resolve()}",
        "-DEMBREE_MAX_ISA=AVX2",
        "-DEMBREE_COMPACT_POLYS=ON",
        "-DEMBREE_BACKFACE_CULLING=OFF",
        "-DEMBREE_FILTER_FUNCTION=ON",
        "-DEMBREE_GEOMETRY_TRIANGLE=ON",
        "-DEMBREE_GEOMETRY_QUAD=ON",
        "-DEMBREE_GEOMETRY_CURVE=ON",
        "-DEMBREE_GEOMETRY_SUBDIVISION=ON",
        "-DEMBREE_GEOMETRY_USER=ON",
        "-DEMBREE_GEOMETRY_INSTANCE=ON",
        "-DEMBREE_GEOMETRY_POINT=ON",
    ])
    run(["cmake", "--build", str(args.build_dir), "--parallel", str(args.jobs)])
    run(["cmake", "--install", str(args.build_dir)])
    # Remove any CRT DLLs installed into bin/ so the static prefix stays strictly DLL-free.
    bin_dir = args.prefix / "bin"
    if bin_dir.is_dir():
        rmtree_force(bin_dir)
    verify_prefix(args.prefix)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
