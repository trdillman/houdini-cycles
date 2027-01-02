# SPDX-License-Identifier: Apache-2.0
"""Host checks for the ramp translator packaging boundary; no runtime claim."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import stage_monorepo_package as staging


@pytest.mark.parametrize("python_version", ["3.11", "3.12"])
def test_staging_preserves_husd_plugin_and_python_module(tmp_path, monkeypatch, python_version):
    files = ("houdini/husdplugins/shadertranslators/cycles.py",
             "houdini/python3.11libs/cycles_houdini/usd_shader_translator.py")
    monkeypatch.setattr(staging, "git", lambda *_: b"\0".join(path.encode() for path in files))
    staging.stage_houdini_assets(ROOT, tmp_path, python_version)
    assert (tmp_path / "husdplugins/shadertranslators/cycles.py").read_bytes() == (ROOT / files[0]).read_bytes()
    assert (tmp_path / f"python{python_version}libs/cycles_houdini/usd_shader_translator.py").read_bytes() == (ROOT / files[1]).read_bytes()
