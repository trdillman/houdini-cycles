# SPDX-License-Identifier: Apache-2.0
"""The public package must not silently inherit unapproved NGX runtime binaries."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
from package_provenance import ProvenanceError
from stage_monorepo_package import reject_ngx_runtime, stage_runtime


@pytest.mark.parametrize("name", ["nvngx.dll", "_nvngx.dll", "nvngx_dlss.dll", "nvngx_dlssd.dll",
                                  "NVNGX_DLSSG.DLL", "libnvidia-ngx-dlss.so.1", "libnvidia-ngx.dylib"])
def test_rejects_driver_and_feature_binaries(name):
    with pytest.raises(ProvenanceError, match="redistribution is not approved"):
        reject_ngx_runtime([Path("dependencies") / name])


def test_keeps_ordinary_cuda_optix_dependencies():
    reject_ngx_runtime(map(Path, ["cudart64_12.dll", "nvoptix.dll", "OpenImageIO.dll", "libcuda.so.1"]))


def test_contaminated_runtime_provider_fails_before_copying(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "OpenImageIO.dll").write_bytes(b"ordinary runtime")
    (runtime / "nvngx_dlssd.dll").write_bytes(b"unapproved feature")
    output = tmp_path / "package"
    with pytest.raises(ProvenanceError, match="nvngx_dlssd.dll"):
        stage_runtime(ROOT, output, tmp_path, runtime, None, tmp_path, "windows")
    assert not output.exists()
