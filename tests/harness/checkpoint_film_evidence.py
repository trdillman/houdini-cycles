# SPDX-License-Identifier: Apache-2.0
"""Read sampling evidence from the shipped v2 raw-film storage format.

This bounded structural reader does not replace the renderer's full checksum,
state-chunk and scene-identity validation. Pixel hashes exclude every header,
identity, layout and auxiliary-state byte.
"""
from __future__ import annotations
import hashlib
import math
from pathlib import Path
import struct

HEADER = struct.Struct("<8sIIIIQQfIIIQI")


def film_evidence(path: Path) -> dict:
    size = path.stat().st_size
    with path.open("rb") as stream:
        raw = stream.read(HEADER.size)
        if len(raw) != HEADER.size or size < 76:
            raise ValueError("Raw film is shorter than its v2 header/checksum")
        (magic, version, width, height, stride, samples, offset, threshold,
         finished, identity_size, layout_size, count, states) = HEADER.unpack(raw)
        payload = HEADER.size + identity_size + layout_size
        if (magic != b"HCYCCP02" or version != 2 or not width or not height or not stride or
                not 0 < samples <= 2147483647 or offset > 2147483647 - samples or
                not math.isfinite(threshold) or threshold < 0 or finished not in (0, 1) or
                not 0 < identity_size <= 1048576 or not 0 < layout_size <= 1048576 or
                count != width * height * stride or states > 16 or payload + 4 * count > size - 8):
            raise ValueError("Raw film has an invalid v2 sampling header or truncated pixel payload")
        stream.seek(payload)
        remaining = count * 4
        digest = hashlib.sha256()
        while remaining:
            block = stream.read(min(remaining, 1 << 20))
            if not block:
                raise ValueError("Raw film pixel payload was truncated during evidence read")
            digest.update(block)
            remaining -= len(block)
    return {"width": width, "height": height, "pass_stride": stride,
            "rendered_samples": samples, "sample_offset": offset,
            "adaptive_sampling_threshold": threshold, "path_trace_finished": bool(finished),
            "pixel_count": count, "raw_pixels_sha256": digest.hexdigest()}
