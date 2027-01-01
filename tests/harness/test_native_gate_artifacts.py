# SPDX-License-Identifier: Apache-2.0
"""Host parser/hash controls; synthetic payloads do not qualify a renderer."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_gate_artifacts import image_statistics, renderer_binary_hashes

INFO = "image.exr : 2 x 2, 4 channel, half openexr\nStats Min: 0.1 0.2 0.3 1\nStats Max: 1 1 1 1\nStats Finite Count: 4 4 4 4 (of 4)\n"


def test_image_statistics_require_success_and_every_finite_component():
    assert image_statistics(INFO, 0)["all_components_finite"] is True
    for text, code in ((INFO, 1), (INFO.replace("4 4 4 4 (of 4)", "4 4 3 4 (of 4)"), 0),
                       (INFO.replace("Stats Finite Count:", "Other:"), 0),
                       (INFO.replace("Stats Min: 0.1", "Stats Min: nan"), 0),
                       (INFO.replace("Stats Max: 1", "Stats Max: inf"), 0), ("", 0)):
        assert image_statistics(text, code)["all_components_finite"] is False


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_renderer_hash_uses_native_primary_plugin(tmp_path, monkeypatch, platform):
    from platform_layout import plugin_paths
    import hashlib
    relative = plugin_paths(platform)["hdCycles"]
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(b"host-test synthetic binary")
    monkeypatch.setattr(sys, "platform", platform)
    assert renderer_binary_hashes(tmp_path) == {relative: hashlib.sha256(path.read_bytes()).hexdigest()}
    path.unlink()
    with pytest.raises(FileNotFoundError):
        renderer_binary_hashes(tmp_path)
