# SPDX-License-Identifier: Apache-2.0
"""Independent replay of MaterialX 1.39.3 classic-stream numeric literals.

Pinned MaterialXCore/Value.cpp stringToData accepts a numeric prefix without an
end-of-token check. Its official vector_math.mtlx contains the token ``0.5.0``.
Do not edit that source: preserve raw bytes and replay its actual native value.
"""
from __future__ import annotations

import math
import re

POLICY = "MaterialX_1_39_3_classic_stream"


def numeric_values(raw: str, kind: str) -> list[float]:
    counts = {"float": 1, "integer": 1, "color3": 3, "color4": 4,
              "vector2": 2, "vector3": 3, "vector4": 4, "matrix33": 9, "matrix44": 16}
    if kind not in counts:
        raise RuntimeError("No numeric source interpretation for " + kind)
    tokens = [value for value in re.split(r"[\s,]+", raw.strip()) if value]
    if len(tokens) != counts[kind]:
        raise RuntimeError("MaterialX numeric literal has the wrong element count")
    pattern = r"[+-]?\d+" if kind == "integer" else r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    values = []
    for token in tokens:
        match = re.match(pattern, token)
        if not match or kind != "integer" and token[match.end():].startswith(("e", "E")):
            raise RuntimeError("MaterialX classic stream rejects numeric token " + token)
        value = float(match[0])
        if not math.isfinite(value):
            raise RuntimeError("MaterialX source literal is not finite")
        values.append(value)
    return values


def verify_numeric_interpretation(source: dict) -> list[float]:
    expected = numeric_values(source["value"], source["type"])
    evidence = source.get("numeric_interpretation")
    try:
        [float(value) for value in re.split(r"[\s,]+", source["value"].strip()) if value]
    except ValueError:
        if evidence is None:
            raise RuntimeError("Permissive source numeric parsing lacks native evidence")
    if evidence is not None:
        native = evidence.get("native_values", [])
        if (evidence.get("policy") != POLICY or evidence.get("raw_value") != source["value"] or
                len(native) != len(expected) or any(not isinstance(value, (int, float)) or
                not math.isfinite(value) or abs(value - reference) > 2e-6 * max(1, abs(value), abs(reference))
                for value, reference in zip(native, expected))):
            raise RuntimeError("Native numeric interpretation differs from pinned MaterialX semantics")
    return expected
