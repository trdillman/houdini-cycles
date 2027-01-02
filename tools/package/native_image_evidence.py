# SPDX-License-Identifier: Apache-2.0
"""Read retained ordinary scanline EXR pixels without launching any executable.

Qualification fixtures use RGBA HALF/FLOAT with uncompressed, ZIPS or ZIP
scanlines. Other EXR storage modes fail closed rather than trusting statistics.
An explicit layer selects exactly its four qualified channels (for example the
classic ROP's Combined.R/G/B/A); the returned Image retains canonical RGBA names.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import re
import struct
import zlib

MAX_EXR_BYTES = 128 * 1024 * 1024


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def normalized_path(path: str) -> str:
    value = path.replace("\\", "/").rstrip("/")
    return value.casefold() if re.match(r"^[a-zA-Z]:/", value) else value


def render_log_errors(text: str, renderer: str, shading: str) -> list[str]:
    errors = []
    paths = re.findall(r"^HDCYCLES_GPU_DIAGNOSTICS plugin_library path=([^\r\n]+)$", text, re.M)
    if not paths or any(normalized_path(path) != normalized_path(renderer) for path in paths):
        errors.append("actual mapped plugin library path is missing or differs")
    active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\S+) shading=(\S+)", text)
    if not active or set(active) != {("CPU", shading)}:
        errors.append("actual CPU/shading dispatch markers are missing or differ")
    if re.search(r"HDCYCLES_(?:MATERIAL_REJECTED|SHADER_FALLBACK|OSL_FALLBACK|RENDER_ERROR)|"
                 r"Could not (?:create node|find parameter)|unsupported.*shader", text, re.I):
        errors.append("native render log contains a material/backend failure")
    return errors


def clean_process(job: dict, *, difference: bool = False) -> bool:
    code = job.get("returncode")
    return (type(code) is int and code in ((0, 1, 2) if difference else (0,)) and
            job.get("timed_out") is False and job.get("launch_error") is False and
            job.get("cleanup") is None)


@dataclass
class Image:
    width: int
    height: int
    channels: tuple[str, ...]
    values: list[float]

    def pixel(self, x: int, y: int) -> list[float]:
        if not 0 <= x < self.width or not 0 <= y < self.height:
            raise ValueError("image witness is outside the actual image")
        start = (y * self.width + x) * len(self.channels)
        return self.values[start:start + len(self.channels)]

    def stats(self) -> dict:
        count = self.width * self.height
        means = [sum(self.values[c::len(self.channels)]) / count for c in range(len(self.channels))]
        variance = [sum((v - means[c]) ** 2 for v in self.values[c::len(self.channels)]) / count
                    for c in range(len(self.channels))]
        return dict(Avg=means, StdDev=[math.sqrt(v) for v in variance])


def rms(first: Image, second: Image) -> float:
    if (first.width, first.height, first.channels) != (second.width, second.height, second.channels):
        raise ValueError("actual image dimensions/channels differ")
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(first.values, second.values)) / len(first.values))


def _read_exr(path: Path, layer: str | None = None) -> Image:
    # Bound the read itself: a transferred file may be arbitrarily large or grow
    # between a size check and the read. Never allocate its entire contents.
    with path.open("rb") as stream:
        raw = stream.read(MAX_EXR_BYTES + 1)
    if len(raw) > MAX_EXR_BYTES or len(raw) < 16:
        raise ValueError("retained EXR is truncated or exceeds the qualification bound")
    magic, version = struct.unpack_from("<II", raw)
    if magic != 20000630 or version != 2:
        raise ValueError("qualification requires ordinary single-part scanline EXR version 2")
    offset = 8

    def string() -> str:
        nonlocal offset
        end = raw.find(b"\0", offset)
        if end < offset or end - offset > 255:
            raise ValueError("invalid EXR header string")
        value = raw[offset:end].decode("ascii"); offset = end + 1
        return value

    attributes = {}
    while name := string():
        kind = string()
        size, = struct.unpack_from("<I", raw, offset); offset += 4
        if size > 1024 * 1024 or offset + size > len(raw) or name in attributes:
            raise ValueError("invalid or duplicate EXR header attribute")
        attributes[name] = (kind, raw[offset:offset + size]); offset += size
    window = attributes["dataWindow"]
    if window[0] != "box2i" or len(window[1]) != 16:
        raise ValueError("invalid EXR data window")
    x0, y0, x1, y1 = struct.unpack("<iiii", window[1])
    width, height = x1 - x0 + 1, y1 - y0 + 1
    if x0 or y0 or not 0 < width <= 2048 or not 0 < height <= 2048 or width * height > 262144:
        raise ValueError("unexpected qualification EXR origin or dimensions")
    compression = attributes["compression"]
    if compression[0] != "compression" or compression[1] not in (b"\0", b"\x02", b"\x03"):
        raise ValueError("qualification EXR compression must be NONE, ZIPS or ZIP")
    lines_per_chunk = 16 if compression[1] == b"\x03" else 1
    channel_blob = attributes["channels"]
    if channel_blob[0] != "chlist":
        raise ValueError("invalid EXR channel list")
    channels, cursor = [], 0
    while channel_blob[1][cursor:cursor + 1] != b"\0":
        end = channel_blob[1].index(b"\0", cursor)
        name = channel_blob[1][cursor:end].decode("ascii"); cursor = end + 1
        if layer is not None:
            if not name.startswith(layer + "."):
                raise ValueError("qualification EXR channel is outside the selected layer")
            name = name[len(layer) + 1:]
        pixel_type, linear, xs, ys = struct.unpack_from("<iB3xii", channel_blob[1], cursor); cursor += 16
        if name in {c[0] for c in channels} or pixel_type not in (1, 2) or xs != 1 or ys != 1:
            raise ValueError("unsupported/duplicate EXR channel")
        channels.append((name, 2 if pixel_type == 1 else 4, "e" if pixel_type == 1 else "f"))
    canonical = tuple(name for name in ("R", "G", "B", "A") if name in {c[0] for c in channels})
    if set(canonical) != {c[0] for c in channels} or canonical != ("R", "G", "B", "A"):
        raise ValueError("qualification image must contain exactly RGBA")
    count = (height + lines_per_chunk - 1) // lines_per_chunk
    offsets = struct.unpack_from("<" + "Q" * count, raw, offset)
    header_end = offset + count * 8
    values, visited = [0.0] * (width * height * 4), set()
    stride = sum(c[1] for c in channels) * width
    for position in offsets:
        if position < header_end or position + 8 > len(raw):
            raise ValueError("invalid EXR scanline offset")
        y, size = struct.unpack_from("<iI", raw, position)
        if y < 0 or y >= height or y % lines_per_chunk or position + 8 + size > len(raw):
            raise ValueError("invalid EXR scanline chunk")
        lines = min(lines_per_chunk, height - y)
        expected = stride * lines
        block = raw[position + 8:position + 8 + size]
        if size < expected and compression[1] != b"\0":
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(block, expected + 1)
            if len(decoded) != expected or not decoder.eof or decoder.unused_data:
                raise ValueError("invalid or oversized EXR ZIP scanline")
            decoded = bytearray(decoded)
            for index in range(1, len(decoded)):
                decoded[index] = (decoded[index - 1] + decoded[index] - 128) & 255
            split = (len(decoded) + 1) // 2
            block = bytearray(len(decoded))
            block[0::2] = decoded[:split]; block[1::2] = decoded[split:]
        if len(block) != expected:
            raise ValueError("invalid EXR uncompressed scanline size")
        cursor = 0
        for row in range(y, y + lines):
            if row in visited:
                raise ValueError("duplicate EXR scanline")
            visited.add(row)
            for name, size, code in channels:
                components = struct.unpack_from("<" + code * width, block, cursor); cursor += size * width
                channel = canonical.index(name)
                for x, value in enumerate(components):
                    if not math.isfinite(value):
                        raise ValueError("non-finite actual EXR pixel")
                    values[(row * width + x) * 4 + channel] = value
    if len(visited) != height:
        raise ValueError("missing EXR scanlines")
    return Image(width, height, canonical, values)


def read_exr(path: Path, *, layer: str | None = None) -> Image:
    try:
        if layer is not None and (not isinstance(layer, str) or not re.fullmatch(r"[A-Za-z0-9_]+", layer)):
            raise ValueError("invalid selected qualification EXR layer")
        return _read_exr(Path(path), layer)
    except (OSError, UnicodeError, struct.error, zlib.error, OverflowError, IndexError, KeyError) as error:
        raise ValueError("invalid retained EXR: " + str(error)) from error
