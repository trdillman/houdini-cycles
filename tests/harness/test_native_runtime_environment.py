# SPDX-License-Identifier: Apache-2.0
"""Host checks for explicit selected SDK/provider loader search paths."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from native_runtime_environment import configure_native_runtime


def manifest(tmp_path):
    directories = [tmp_path / name for name in ("sdk", "configured/runtime_stage/bin", "provider/osl/bin")]
    for path in directories:
        path.mkdir(parents=True)
    data = {"schema": 1, "sdk_directory_count": 1, "directories": [str(path.resolve()) for path in directories]}
    path = tmp_path / "build/generated/qualification/Release/native_runtime_paths.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data))
    package = tmp_path / "package"
    (package / "cycles/runtime_stage/bin").mkdir(parents=True)
    return path, package, data


def test_native_tools_preserve_sdk_then_candidate_then_selected_providers(tmp_path):
    path, package, data = manifest(tmp_path)
    env = {"PATH": "ambient"}
    selected = configure_native_runtime(env, tmp_path / "build", "Release", package_directory=package, platform="win32")
    assert selected == [data["directories"][0], str((package / "cycles/runtime_stage/bin").resolve()), *data["directories"][1:]]
    assert env["PATH"] == ";".join(selected + ["ambient"])
    assert env["HOUDINI_CYCLES_TEST_PACKAGE_DIR"] == str(package.resolve())


@pytest.mark.parametrize("platform,library", [("linux", "LD_LIBRARY_PATH"), ("darwin", "DYLD_FALLBACK_LIBRARY_PATH")])
def test_native_library_environment_is_explicit_on_other_platforms(tmp_path, platform, library):
    path, _, data = manifest(tmp_path)
    env = {library: "ambient"}
    configure_native_runtime(env, tmp_path / "build", "Release", platform=platform)
    assert env[library] == ":".join(data["directories"] + ["ambient"])


def test_unix_candidate_can_use_its_native_library_directory(tmp_path):
    _, _, data = manifest(tmp_path)
    package = tmp_path / "unix-package"
    native_library = package / "cycles/runtime_stage/lib"
    native_library.mkdir(parents=True)
    selected = configure_native_runtime({}, tmp_path / "build", "Release", package_directory=package, platform="linux")
    assert selected[1] == str(native_library.resolve())


@pytest.mark.parametrize("change", ["duplicate", "missing", "priority"])
def test_missing_or_ambiguous_selected_paths_are_fatal(tmp_path, change):
    path, _, data = manifest(tmp_path)
    if change == "duplicate":
        data["directories"].append(data["directories"][0])
    elif change == "missing":
        data["directories"].append(str(tmp_path / "absent"))
    else:
        data.pop("sdk_directory_count")
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        configure_native_runtime({}, tmp_path / "build", "Release")


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("candidate", [False, True])
def test_actual_cmake_ctest_applies_paths_to_early_and_late_native_tests(tmp_path, nested, candidate):
    sdk, runtime, provider, cuda = [tmp_path / name for name in ("hfs", "runtime", "provider", "cuda")]
    for path in (sdk / "bin", sdk / "dsolib", runtime, provider / "bin", cuda):
        path.mkdir(parents=True)
    epoxy = tmp_path / "epoxy"
    (epoxy / "lib").mkdir(parents=True)
    (epoxy / "bin").mkdir()
    (epoxy / "lib/epoxy.lib").write_bytes(b"fixture import library")
    (epoxy / "bin/epoxy-0.dll").write_bytes(b"fixture runtime")
    project, build = tmp_path / "source", tmp_path / "build"
    project.mkdir()
    script = project / "capture.py"
    script.write_text("import json,os,sys; json.dump(os.environ['PATH'].split(os.pathsep),open(sys.argv[1],'w'))")
    cmake = f'''cmake_minimum_required(VERSION 3.24)
project(NativeEnvironment NONE)
enable_testing()
set(HOUDINI_CYCLES_HAS_HDK ON)
set(HOUDINI_ROOT "{sdk.as_posix()}")
set(HOUDINI_CYCLES_RUNTIME_BIN_DIR "{runtime.as_posix()}")
set(HDCYCLES_EPOXY_LIBRARY "{epoxy.as_posix()}/lib/epoxy.lib")
set(HOUDINI_CYCLES_OSLC_RUNTIME_DIRS "{provider.as_posix()}/bin;{sdk.as_posix()}/bin")
add_test(NAME early COMMAND "{Path(sys.executable).as_posix()}" "{script.as_posix()}" "{(tmp_path / 'early.json').as_posix()}")
set_tests_properties(early PROPERTIES ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:{cuda.as_posix()};PATH=path_list_prepend:{runtime.as_posix()}")
include("{(ROOT / 'cmake/NativeRuntimeEnvironment.cmake').as_posix()}")
add_test(NAME late COMMAND "{Path(sys.executable).as_posix()}" "{script.as_posix()}" "{(tmp_path / 'late.json').as_posix()}")
'''
    if nested:
        child = project / "tests"
        child.mkdir()
        (project / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.24)\nproject(NativeEnvironment NONE)\nenable_testing()\nadd_subdirectory(tests)\n")
        (child / "CMakeLists.txt").write_text(cmake)
    else:
        (project / "CMakeLists.txt").write_text(cmake)
    configured = subprocess.run(["cmake", "-S", str(project), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release"], capture_output=True, text=True)
    assert configured.returncode == 0, configured.stdout + configured.stderr
    environment = os.environ.copy()
    environment.pop("HOUDINI_CYCLES_TEST_PACKAGE_DIR", None)
    if candidate:
        candidate_bin = tmp_path / "candidate/cycles/runtime_stage/bin"
        candidate_bin.mkdir(parents=True)
        environment["HOUDINI_CYCLES_TEST_PACKAGE_DIR"] = str(tmp_path / "candidate")
    executed = subprocess.run(["ctest", "--test-dir", str(build), "-C", "Release", "--output-on-failure"],
                              capture_output=True, text=True, env=environment, timeout=30)
    assert executed.returncode == 0, executed.stdout + executed.stderr
    generated = json.loads((build / "generated/qualification/Release/native_runtime_paths.json").read_bytes())
    expected = [sdk / "bin", sdk / "dsolib", runtime, provider / "bin", epoxy / ("bin" if sys.platform == "win32" else "lib")]
    assert [Path(path).resolve() for path in generated["directories"]] == [path.resolve() for path in expected]
    assert generated["sdk_directory_count"] == 2
    for name in ("early", "late"):
        actual = json.loads((tmp_path / (name + ".json")).read_bytes())
        normalized = [Path(path).resolve() for path in actual]
        # SDK-only test modifiers may repeat the SDK prefix, but no bootstrap
        # provider may precede the explicitly selected staged candidate.
        assert normalized[:2] == [path.resolve() for path in expected[:2]]
        runtime_index = normalized.index(runtime.resolve())
        assert runtime_index < normalized.index((provider / "bin").resolve())
        if candidate:
            assert normalized.index(candidate_bin.resolve()) < runtime_index
    assert cuda.resolve() in [Path(path).resolve() for path in json.loads((tmp_path / "early.json").read_bytes())]


def test_actual_ctest_rejects_missing_explicit_candidate(tmp_path):
    sdk = tmp_path / "sdk/bin"
    sdk.mkdir(parents=True)
    source = tmp_path / "source"
    source.mkdir()
    (source / "CMakeLists.txt").write_text(f"""cmake_minimum_required(VERSION 3.24)
project(MissingCandidate NONE)
enable_testing()
set(HOUDINI_CYCLES_HAS_HDK ON)
set(HOUDINI_ROOT "{sdk.parent.as_posix()}")
include("{(ROOT / 'cmake/NativeRuntimeEnvironment.cmake').as_posix()}")
add_test(NAME denoiser_setting_tests COMMAND "{Path(sys.executable).as_posix()}" -c "raise SystemExit(0)")
""")
    build = tmp_path / "build"
    subprocess.run(["cmake", "-S", str(source), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release"], check=True, capture_output=True)
    env = os.environ.copy()
    env["HOUDINI_CYCLES_TEST_PACKAGE_DIR"] = str(tmp_path / "absent")
    result = subprocess.run(["ctest", "--test-dir", str(build), "-C", "Release", "--output-on-failure"],
                            env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode != 0
    assert "candidate package is missing" in result.stdout + result.stderr
    testfile = next(build.rglob("CTestTestfile.cmake")).read_text()
    assert 'TIMEOUT "60"' in testfile
