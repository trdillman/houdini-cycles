# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
import sys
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


def test_export_tx_cache_dry_run(tmp_path: Path):
    src = tmp_path / "albedo.png"
    src.write_bytes(b"png")
    res = export_tx_cache([src], colorspace="sRGB", dry_run=True)
    assert len(res) == 1
    assert res[0]["status"] == "dry_run"
    assert res[0]["tx"].endswith(".tx")
    assert "--colorconvert" in res[0]["cmd"]
