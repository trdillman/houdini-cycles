# SPDX-License-Identifier: Apache-2.0
"""Guard frontend wiring that single-frame husk and host tests cannot exercise."""
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"


def test_frame_number_alone_cannot_invalidate_static_scene_content():
    adapter = (SRC / "hdk_bridge/cycles_scene_session_adapter.cpp").read_text()
    for name in ("non_camera", "geometry_object", "material", "light_environment"):
        function = adapter.split(f"uint64_t {name}_fingerprint(", 1)[1].split("\n}", 1)[0]
        assert "snapshot.frame" not in function
        if name != "non_camera":
            assert "non_camera_fingerprint(snapshot)" in function
    update = adapter.split("if (content_update) {", 1)[1].split("return IprUpdateResult", 1)[0]
    assert "if (geometry_changed || materials_changed)" in update
    assert "if (materials_changed)" in update and "if (lights_changed)" in update
    assert "configure_camera(" in update


def test_shutter_only_edit_revisits_all_deforming_primitives():
    render_pass = (SRC / "hdCycles/render_pass.cpp").read_text()
    refresh = render_pass.split("const bool midpointChanged", 1)[1].split("if (", 1)[1]
    assert "shutterChanged" in refresh and "midpointChanged" in refresh
    for prim in ("mesh", "curves", "points"):
        assert f"{prim}->RefreshMotionForShutter(delegate, shutterOpen, shutterClose, scene)" in refresh
