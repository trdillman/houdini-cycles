# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
import sys
import subprocess
import pytest
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "houdini" / "python3.11libs"))

from cycles_houdini.solaris_primary_ux import export_tx_cache  # noqa: E402


def test_cycles_package_json_valid():
    pkg = REPO_ROOT / "houdini" / "packages" / "cycles.json"
    data = json.loads(pkg.read_text(encoding="utf-8"))
    assert "21.0.440" in data["enable"]
    env_keys = {next(iter(item.keys())) for item in data["env"]}
    assert {"PXR_PLUGINPATH_NAME", "CYCLES_KERNEL_PATH", "CYCLES_OSL_PATH", "PYTHONPATH"} <= env_keys


def test_solaris_shelf_xml_well_formed():
    shelf = REPO_ROOT / "houdini" / "toolbar" / "cycles_solaris.shelf"
    root = ET.parse(shelf).getroot()
    tool_names = {t.attrib["name"] for t in root.findall("tool")}
    assert {"cycles_switch_solaris", "cycles_create_matlib", "cycles_export_tx_cache", "cycles_launch_direct_ipr"} <= tool_names


@pytest.mark.parametrize("tool,flag,target", [
    ("imaketx", "-c", "scene_linear"),
    ("maketx", "--colorconvert", "linear"),
])
def test_export_tx_cache_dry_run(tmp_path: Path, monkeypatch, tool, flag, target):
    monkeypatch.setenv("HOUDINI_TEMP_DIR", str(tmp_path))
    exe = tmp_path / (tool + ".exe")
    exe.touch()
    src = tmp_path / "albedo.png"
    src.write_bytes(b"png")
    res = export_tx_cache([src], colorspace="sRGB", maketx_executable=str(exe), dry_run=True)
    assert len(res) == 1
    assert res[0]["status"] == "dry_run"
    assert res[0]["tx"].endswith(".tx")
    assert res[0]["tool"] == tool
    cmd = res[0]["cmd"]
    i = cmd.index(flag)
    assert cmd[i:i+3] == [flag, "sRGB", target]


def test_transform_error_never_publishes_unconverted_pixels(tmp_path, monkeypatch):
    monkeypatch.setenv("HOUDINI_TEMP_DIR", str(tmp_path))
    exe = tmp_path / "imaketx.exe"
    exe.touch()
    src = tmp_path / "gray.png"
    src.write_bytes(b"input")

    def failed_transform(cmd, **kwargs):
        Path(cmd[2]).write_bytes(b"unconverted")
        return subprocess.CompletedProcess(cmd, 0, "", "Unable to create OCIO transform")

    monkeypatch.setattr(subprocess, "run", failed_transform)
    result, = export_tx_cache([src], "sRGB", str(exe))
    assert result["status"] == "error"
    assert not list(tmp_path.rglob("*.tx"))
