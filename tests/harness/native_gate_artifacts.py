# SPDX-License-Identifier: Apache-2.0
"""Read native candidate identity and complete image statistics for runtime gates."""
from __future__ import annotations
import hashlib
import math
from pathlib import Path
import re
import sys


def renderer_binary_hashes(package: Path) -> dict[str, str]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/package"))
    from platform_layout import plugin_paths
    relative = plugin_paths(sys.platform)["hdCycles"]
    binary = package.resolve() / relative
    value = hashlib.sha256()
    with binary.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            value.update(block)
    return {relative: value.hexdigest()}


def image_statistics(info: str, returncode: int | None) -> dict:
    size = re.search(r"(\d+)\s*x\s*(\d+),?\s*(\d+)\s+channel", info)
    width, height, channels = map(int, size.groups()) if size else (0, 0, 0)
    finite = re.search(r"Stats Finite\s*Count:\s*([^\r\n]+)", info)
    counts = [int(value) for value in re.findall(r"\d+", finite[1].split("(")[0])] if finite else []
    ranges = [re.search(r"Stats " + label + r":\s*([^\r\n]+)", info) for label in ("Min", "Max")]
    numeric = []
    for match in ranges:
        if match:
            try:
                numeric.extend(float(value) for value in match[1].split("(")[0].split())
            except ValueError:
                numeric = [math.nan]
                break
    complete = (returncode == 0 and width > 0 and height > 0 and channels > 0 and len(counts) == channels
                and all(count == width * height for count in counts) and len(numeric) == channels * 2
                and all(math.isfinite(value) for value in numeric))
    return {"returncode": returncode, "width": width, "height": height, "channels": channels,
            "finite_counts": counts, "all_components_finite": complete}
