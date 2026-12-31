"""Validate the device-mask grammar consumed by the Cycles render delegate.

SPDX-License-Identifier: Apache-2.0
"""
from __future__ import annotations

DEVICE_BACKENDS = ("CPU", "CUDA", "OPTIX", "HIP", "HIPRT", "METAL", "ONEAPI")
MAX_DEVICE_INDEX = 2**31 - 1


def normalize_device_spec(value: str) -> str:
    """Normalize explicit device masks without guessing hardware availability.

    ``OPTIX:0,1+CPU`` selects GPU indices 0 and 1 plus CPU. Availability is
    checked by the actual delegate; an explicit unavailable GPU never silently
    becomes a CPU render.
    """
    if not isinstance(value, str):
        raise ValueError("Render device must be a string")
    spec = value.strip().upper()
    if spec == "AUTO":
        return spec
    if not spec:
        raise ValueError("Select a render device or enter a device mask")
    tokens = spec.replace(",", "+").split("+")
    last_backend = ""
    normalized: list[str] = []
    for raw_token in tokens:
        token = raw_token.strip()
        if not token:
            raise ValueError("A device mask cannot contain an empty selection")
        index_text: str | None = None
        if token.isascii() and token.isdecimal():
            if not last_backend:
                raise ValueError("A device index needs a preceding backend, for example OPTIX:0,1")
            backend = last_backend
            index_text = token
        else:
            backend, separator, index = token.partition(":")
            if backend not in DEVICE_BACKENDS:
                raise ValueError(f"Unknown Cycles device backend: {backend}")
            if separator:
                index_text = index
        if index_text is not None:
            if (not index_text or not index_text.isascii() or not index_text.isdecimal()
                    or len(index_text.lstrip("0")) > 10):
                raise ValueError(f"Invalid device index: {index_text}")
            index = int(index_text)
            if index > MAX_DEVICE_INDEX:
                raise ValueError(f"Device index exceeds {MAX_DEVICE_INDEX}")
            selection = f"{backend}:{index}"
        else:
            selection = backend
        if selection not in normalized:
            normalized.append(selection)
        last_backend = backend
    return "+".join(normalized)
