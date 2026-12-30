# SPDX-License-Identifier: Apache-2.0
"""Shared hpath root for the native and legacy Houdini package layouts."""
from pathlib import Path


def houdini_root() -> Path:
    library = Path(__file__).resolve().parents[1]
    if library.name == "python" and library.parent.name == "scripts":
        return library.parent.parent
    return library.parent
