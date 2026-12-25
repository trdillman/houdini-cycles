"""Resolve package-discovered Houdini assets without persisting build paths."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable


def _node_type_is_available(hou: Any, type_name: str) -> bool:
    try:
        categories = hou.nodeTypeCategories()
    except (AttributeError, TypeError):
        return False
    for category in categories.values():
        try:
            if type_name in category.nodeTypes():
                return True
        except (AttributeError, TypeError):
            continue
    return False


def ensure_node_type_available(
    hou: Any,
    type_name: str,
    hda_path: str | Path,
    *,
    force: bool = False,
) -> bool:
    """Install an HDA only when package discovery did not register its type."""
    if not force and _node_type_is_available(hou, type_name):
        return False

    resolved = Path(hda_path)
    if not resolved.is_file():
        raise RuntimeError(f"Cycles HDA is missing: {resolved}")
    hou.hda.installFile(
        str(resolved),
        change_oplibraries_file=False,
        force_use_assets=True,
    )
    return True


def embed_hda_definitions(
    hou: Any,
    hda_paths: Iterable[str | Path],
    *,
    require_files: bool = True,
) -> tuple[str, ...]:
    """Embed selected package definitions and bind matching scene instances."""
    embedded: set[str] = set()
    for hda_path in hda_paths:
        resolved = Path(hda_path)
        if require_files and not resolved.is_file():
            raise RuntimeError(f"Cycles HDA is missing: {resolved}")
        for definition in hou.hda.definitionsInFile(str(resolved)):
            type_name = str(definition.nodeTypeName())
            if type_name in embedded:
                continue
            definition.copyToHDAFile("Embedded")
            embedded.add(type_name)

    root = hou.node("/")
    if root is not None:
        for node in root.allSubChildren():
            if node.type().name() in embedded:
                node.matchCurrentDefinition()
    return tuple(sorted(embedded))
