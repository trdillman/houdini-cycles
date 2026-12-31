# SPDX-License-Identifier: Apache-2.0
"""A changed magenta missing-texture image must never qualify a live COP."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e_viewport"))
import gate3_viewport_ipr as gate


@pytest.mark.parametrize("mode,expected", [
    ("checker", True), ("magenta", False), ("unchanged", False),
    ("one_cache", False), ("missing_diagnostic", False),
])
def test_live_cop_requires_real_pattern_and_in_place_edit(tmp_path, monkeypatch, mode, expected):
    frames = {}
    for name in ("off", "on", "changed"):
        p = tmp_path / (name + ".png")
        p.touch()
        frames["frame_cop_op_" + name] = str(p)
    cache = tmp_path / "cache"
    cache.mkdir()
    for i in range(1 if mode == "one_cache" else 2):
        (cache / f"hdcycles_op_{i}.exr").touch()

    def pixels(path):
        result = []
        for y in range(16):
            for x in range(16):
                if path.stem == "on" and mode == "magenta":
                    value = (255, 0, 255)
                elif path.stem == "changed" and mode != "unchanged":
                    value = (255, 0, 0) if (x + y) % 2 else (0, 255, 0)
                else:
                    value = (255, 255, 255) if (x + y) % 2 else (0, 0, 0)
                result.extend(value)
        return 16, 16, bytes(result)

    monkeypatch.setattr(gate, "_read_png_rgb", pixels)
    monkeypatch.setattr(gate, "oiio_mean_cropped", lambda path: 128)
    monkeypatch.setattr(gate, "oiio_rms", lambda a, b: 0 if mode == "unchanged" and a.stem == "changed" else 0.3)
    log = "event=materialized_houdini_op_texture source=op:/obj/cycles_cop_test/texture/chk"
    if mode == "missing_diagnostic":
        # No cache files either: the original native failure showed magenta
        # despite a large ON/OFF RMS. Image change alone is insufficient.
        log = ""
        for p in cache.iterdir():
            p.unlink()
    result = gate._verify_cop_op_check({"frames": frames, "cop_category": "Cop"}, log, cache, [])
    assert (result["status"] == "pass") is expected
