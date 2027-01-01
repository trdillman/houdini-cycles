#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build pinned static OpenPGL against the exact Houdini SDK's oneTBB."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

REVISION = "bf1ed3608001b7066d6168942ff81bfe3aefccaa"  # Official v0.6.0.
REPOSITORY = "https://github.com/OpenPathGuidingLibrary/openpgl.git"
ROOT = Path(__file__).resolve().parents[2]


def run(*command: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(command, capture_output=True, text=True, env=env)
    if result.returncode:
        raise RuntimeError(f"{command[0]} exited {result.returncode}:\n{result.stdout}\n{result.stderr}")
    return result.stdout


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_source(source: Path) -> None:
    if Path(run("git", "-C", str(source), "rev-parse", "--show-toplevel").strip()).resolve() != source.resolve():
        raise RuntimeError("OpenPGL source must be an independent checkout")
    if run("git", "-C", str(source), "rev-parse", "HEAD").strip() != REVISION:
        raise RuntimeError(f"OpenPGL requires official v0.6.0 commit {REVISION}")
    if run("git", "-C", str(source), "status", "--porcelain").strip():
        raise RuntimeError("OpenPGL source has undeclared modifications")


def check(install: Path, hfs: Path) -> dict:
    receipt = json.loads((install / "openpgl_build_provenance.json").read_text())
    if receipt["revision"] != REVISION or Path(receipt["houdini_root"]).resolve() != hfs.resolve():
        raise RuntimeError("OpenPGL receipt does not match the pinned source and selected SDK")
    for entry in receipt["files"]:
        path = Path(entry["path"])
        if not path.is_file() or sha256(path) != entry["sha256"]:
            raise RuntimeError(f"OpenPGL dependency or artifact changed: {path}")
    return receipt


def build(args: argparse.Namespace) -> dict:
    source, build_dir, install, hfs = (getattr(args, key).resolve() for key in ("source", "build", "install", "hfs"))
    if not (hfs / "toolkit/cmake/HoudiniConfig.cmake").is_file():
        raise RuntimeError("--hfs must identify the exact installed Houdini SDK")
    if not source.exists():
        run("git", "clone", "--depth", "1", "--branch", "v0.6.0", REPOSITORY, str(source))
    verify_source(source)
    build_dir.mkdir(parents=True, exist_ok=True)
    tbb_config = build_dir / "sdk-tbb"
    tbb_config.mkdir(exist_ok=True)
    # The installed legacy OpenPGL archive uses pre-oneTBB symbols. A fresh
    # static build avoids loading an incompatible second TBB into Houdini.
    sdk = f'''find_package(Houdini CONFIG REQUIRED PATHS "{hfs.as_posix()}/toolkit/cmake" NO_DEFAULT_PATH)
if(TARGET Houdini::Dep::tbb12)
  set(_pgl_sdk_tbb Houdini::Dep::tbb12)
elseif(TARGET Houdini::Dep::tbb)
  set(_pgl_sdk_tbb Houdini::Dep::tbb)
else()
  message(FATAL_ERROR "Selected Houdini SDK exports no oneTBB target")
endif()
add_library(TBB::tbb INTERFACE IMPORTED GLOBAL)
set_target_properties(TBB::tbb PROPERTIES
  INTERFACE_LINK_LIBRARIES "${{_pgl_sdk_tbb}}"
  INTERFACE_INCLUDE_DIRECTORIES "{hfs.as_posix()}/toolkit/include")
set(TBB_FOUND TRUE)
set(TBB_tbb_FOUND TRUE)
'''
    (tbb_config / "TBBConfig.cmake").write_text(sdk)
    configure = ["cmake", "-S", str(source), "-B", str(build_dir / "provider"), "-G", "Ninja",
                 "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_INSTALL_PREFIX={install.as_posix()}",
                 "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON", f"-DTBB_DIR={tbb_config.as_posix()}",
                 "-DOPENPGL_BUILD_STATIC=ON", "-DOPENPGL_BUILD_TOOLS=OFF",
                 "-DOPENPGL_ISA_AVX512=OFF", "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"]
    log = run(*configure)
    log += run("cmake", "--build", str(build_dir / "provider"), "--parallel", str(args.jobs))
    log += run("cmake", "--install", str(build_dir / "provider"))
    probe = build_dir / "native-probe"
    probe.mkdir(exist_ok=True)
    config_dir = install / "lib/cmake/openpgl-0.6.0"
    (probe / "CMakeLists.txt").write_text(f'''cmake_minimum_required(VERSION 3.22)
project(openpgl_native_proof LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
{sdk}
find_package(openpgl 0.6 REQUIRED CONFIG PATHS "{config_dir.as_posix()}" NO_DEFAULT_PATH)
add_executable(openpgl_runtime_tests "{ROOT.as_posix()}/tests/cpp/openpgl_runtime_tests.cpp")
target_link_libraries(openpgl_runtime_tests PRIVATE openpgl::openpgl)
''')
    log += run("cmake", "-S", str(probe), "-B", str(probe / "build"), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release")
    log += run("cmake", "--build", str(probe / "build"), "--parallel", str(args.jobs))
    environment = dict(os.environ)
    if os.name == "nt":
        environment["PATH"] = str(hfs / "bin") + os.pathsep + environment.get("PATH", "")
    else:
        variable = "DYLD_LIBRARY_PATH" if os.uname().sysname == "Darwin" else "LD_LIBRARY_PATH"
        environment[variable] = str(hfs / "dsolib") + os.pathsep + environment.get(variable, "")
    output = run(str(probe / "build" / ("openpgl_runtime_tests.exe" if os.name == "nt" else "openpgl_runtime_tests")), env=environment)
    log += output
    (build_dir / "build.log").write_text(log)
    artifacts = [p for p in install.rglob("*") if p.is_file() and p.name != "openpgl_build_provenance.json"]
    sdk_files = [hfs / "toolkit/include/UT/UT_Version.h", hfs / "toolkit/include/oneapi/tbb/version.h"]
    for relative in ("bin/tbb12.dll", "custom/houdini/dsolib/tbb12.lib", "dsolib/libtbb.so.12", "Libraries/libtbb.12.dylib"):
        if (hfs / relative).is_file():
            sdk_files.append(hfs / relative)
    receipt = {"repository": REPOSITORY, "revision": REVISION, "houdini_root": str(hfs),
               "static": True, "configure_command": configure, "native_cpu_test": output.strip(),
               "files": [{"path": str(p), "sha256": sha256(p)} for p in sorted(set(artifacts + sdk_files))]}
    (install / "openpgl_build_provenance.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "build", "install", "hfs"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--jobs", type=int, choices=range(1, 3), default=2)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        receipt = check(args.install, args.hfs) if args.check else build(args)
        print(receipt["native_cpu_test"])
        return 0
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        parser.exit(1, f"OpenPGL build failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
