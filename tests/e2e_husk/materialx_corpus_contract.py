# SPDX-License-Identifier: Apache-2.0
"""Bounded complete-corpus authoring workload shared by producer and scheduler."""
AUTHOR_DOCUMENT_TIMEOUT_SECONDS = 300
AUTHOR_INVENTORY_TIMEOUT_SECONDS = 300
AUTHOR_CHILD_CLEANUP_ALLOWANCE_SECONDS = 10


def author_timeout_seconds(document_count: int) -> int:
    if not isinstance(document_count, int) or document_count <= 0:
        raise ValueError("A complete positive document denominator is required")
    return AUTHOR_INVENTORY_TIMEOUT_SECONDS + document_count * (
        AUTHOR_DOCUMENT_TIMEOUT_SECONDS + AUTHOR_CHILD_CLEANUP_ALLOWANCE_SECONDS)
