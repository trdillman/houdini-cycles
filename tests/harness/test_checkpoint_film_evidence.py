# SPDX-License-Identifier: Apache-2.0
"""Storage-reader controls; synthetic bytes do not qualify renderer resume."""
import hashlib
from pathlib import Path
import struct
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from checkpoint_film_evidence import HEADER, film_evidence


def write_film(path, *, samples=1, identity=b"scene", finished=0, pixels=(1., 2., 3., 4.)):
    payload = struct.pack("<4f", *pixels)
    path.write_bytes(HEADER.pack(b"HCYCCP02", 2, 1, 1, 4, samples, 0, .001,
                                finished, len(identity), 6, 4, 0) + identity + b"layout" + payload + b"\0"*8)
    return payload


def test_pixel_evidence_excludes_all_header_and_identity_changes(tmp_path):
    path = tmp_path / "film"
    pixels = write_film(path)
    partial = film_evidence(path)
    write_film(path, samples=512, identity=b"a different identity of different length", finished=1)
    metadata_changed = film_evidence(path)
    assert partial["rendered_samples"] < metadata_changed["rendered_samples"]
    assert partial["raw_pixels_sha256"] == metadata_changed["raw_pixels_sha256"] == hashlib.sha256(pixels).hexdigest()
    write_film(path, samples=512, pixels=(2., 4., 6., 8.))
    assert film_evidence(path)["raw_pixels_sha256"] != partial["raw_pixels_sha256"]


@pytest.mark.parametrize("defect", ["short", "version", "count", "text_bound", "truncated_pixels"])
def test_structural_reader_rejects_invalid_payload_boundaries(tmp_path, defect):
    path = tmp_path / "film"
    write_film(path)
    raw = bytearray(path.read_bytes())
    if defect == "short": raw = raw[:67]
    elif defect == "version": struct.pack_into("<I", raw, 8, 3)
    elif defect == "count": struct.pack_into("<Q", raw, 56, 5)
    elif defect == "text_bound": struct.pack_into("<I", raw, 48, 1048577)
    elif defect == "truncated_pixels": raw = raw[:-9]
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        film_evidence(path)
