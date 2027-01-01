# SPDX-License-Identifier: Apache-2.0
import importlib.util
import io
from pathlib import Path
import sys
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import houdini_runtime as runtime


def load_clean_install():
    path = Path(__file__).resolve().parents[1] / "e2e_husk/gate_clean_install_zip.py"
    spec = importlib.util.spec_from_file_location("native_clean_install", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("platform,suffix", [("win32", ".exe"), ("linux", ""), ("darwin", "")])
def test_selected_sdk_controls_native_executable_paths(tmp_path, platform, suffix):
    env = {"HFS": str(tmp_path / "selected"), "HOUDINI_ROOT": str(tmp_path / "other"), "PATH": ""}
    assert Path(runtime.houdini_executable("husk", env, platform)) == tmp_path / "selected/bin" / ("husk" + suffix)


def test_houdini_root_fallback_and_native_path_resolution(tmp_path):
    env = {"HOUDINI_ROOT": str(tmp_path), "PATH": ""}
    assert Path(runtime.houdini_executable("hython", env, "linux")) == tmp_path / "bin/hython"
    assert runtime.houdini_executable("husk", {"PATH": ""}, "linux") == "husk"


def test_sdk_python_preferences_use_observed_version(tmp_path, monkeypatch):
    header = tmp_path / "toolkit/include/SYS/SYS_Version.h"
    header.parent.mkdir(parents=True)
    header.write_text("#define SYS_VERSION_MAJOR_INT 22\n#define SYS_VERSION_MINOR_INT 0\n")
    monkeypatch.setenv("HFS", str(tmp_path))
    assert runtime.houdini_major_minor() == "22.0"


def test_backend_selection_is_explicit_and_never_cpu_for_gpu_gates():
    assert runtime.gpu_backend({}, "darwin") == "METAL"
    assert runtime.gpu_backend({"HC_TEST_DEVICE": "HIP"}, "linux") == "HIP"
    with pytest.raises(ValueError):
        runtime.gpu_backend({"CYCLES_DEVICE": "CPU"}, "linux")


@pytest.mark.parametrize("name,family", [
    ("hdCycles.dll", "hdcycles"), ("libOpenImageDenoise.so.2.2.2", "openimagedenoise"),
    ("liboslexec.1.15.dylib", "oslexec"), ("libepoxy.so.0", "epoxy"),
    ("epoxy-0.dll", "epoxy"), ("libembree4.so.4", "embree4"),
])
def test_native_loaded_module_families(name, family):
    assert load_clean_install().native_module_family(name) == family


def test_clean_zip_rejects_escape_and_symlink_entries(tmp_path):
    module = load_clean_install()
    for filename, mode in [("../escaped", 0o100644), ("link", 0o120777)]:
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            info = zipfile.ZipInfo(filename)
            info.external_attr = mode << 16
            archive.writestr(info, b"fixture")
        data.seek(0)
        with zipfile.ZipFile(data) as archive, pytest.raises(ValueError):
            module.extract_native_zip(archive, tmp_path)
    assert not (tmp_path.parent / "escaped").exists()


def test_clean_install_probe_is_valid_python_on_all_hosts():
    module = load_clean_install()
    compile(module.HYTHON_DLL_PROBE, "clean_install_probe", "exec")
    assert "/proc/self/maps" in module.HYTHON_DLL_PROBE
    assert "_dyld_get_image_name" in module.HYTHON_DLL_PROBE


def test_viewport_driver_script_remains_valid_python():
    path = Path(__file__).resolve().parents[1] / "e2e_viewport/gate3_viewport_ipr.py"
    spec = importlib.util.spec_from_file_location("native_gate3", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    compile(module.GUI_DRIVER_SCRIPT, "viewport_driver", "exec")


def test_package_enable_lock_matches_actual_build_metadata(tmp_path):
    import json
    from run_release_gates import verify_package_json
    package = tmp_path / "cycles.json"
    package.write_text(json.dumps({"enable": "$HOUDINI_VERSION == '22.0.429'", "env": [{key: "value"} for key in ("PXR_PLUGINPATH_NAME", "CYCLES_KERNEL_PATH", "PYTHONPATH")]}))
    assert verify_package_json(package) == []
    manifest = tmp_path / "cycles/package_manifest.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"build": {"houdini_version": "21.0.440"}}))
    assert "differs" in verify_package_json(package)[0]
    package.write_text(json.dumps({"enable": "$HOUDINI_VERSION >= '21.0'"}))
    assert any("exact" in error for error in verify_package_json(package))
