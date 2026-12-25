"""Cycles renderer controls for standard Solaris light nodes."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


VERSION = "1"
MARKER = "cycles_light_controls_version"
FOLDER = "cycles_light_controls"
LIGHT_TYPES = ("light", "distantlight", "domelight")


@dataclass(frozen=True)
class InstallResult:
    node_path: str
    changed: bool
    property_names: tuple[str, ...]


def _type_name(node: Any) -> str:
    try:
        return str(node.type().name()).split("::", 1)[0]
    except Exception:
        return ""


def _source_templates(hou: Any) -> tuple[tuple[Any, str, str], ...]:
    return (
        (
            hou.StringParmTemplate(
                "cycles_light_group", "Light Group", 1, default_value=("",)
            ),
            "token",
            "inputs:cycles:light_group",
        ),
        (
            hou.IntParmTemplate(
                "cycles_light_set",
                "Light Set (0 = All)",
                1,
                default_value=(0,),
                min=0,
                max=63,
                min_is_strict=True,
                max_is_strict=True,
            ),
            "int",
            "inputs:cycles:light_set",
        ),
        (
            hou.ToggleParmTemplate(
                "cycles_light_camera_visibility",
                "Visible to Camera",
                default_value=False,
            ),
            "bool",
            "inputs:visibleInPrimaryRay",
        ),
    )


def install_cycles_light_controls(
    node: Any, *, hou_module: Any | None = None
) -> InstallResult:
    if _type_name(node) not in LIGHT_TYPES:
        raise ValueError("Select a standard Solaris Light, Distant Light, or Dome Light LOP")
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    group = node.parmTemplateGroup()
    sources = _source_templates(hou)
    names = [source.name() for source, _, _ in sources]
    expected = [name for value in names for name in (f"{value}_control", value)]
    present = [group.find(name) is not None for name in expected]
    if all(present):
        changed = node.userData(MARKER) != VERSION
        if changed:
            node.setUserData(MARKER, VERSION)
        return InstallResult(node.path(), changed, tuple(prop for _, _, prop in sources))
    if any(present):
        raise RuntimeError("Light LOP has a partial Cycles control interface")
    folder = hou.FolderParmTemplate(FOLDER, "Cycles")
    for source, usd_type, property_name in sources:
        generated = hou.lop.createParmsForParameter(
            source,
            source.name(),
            usd_type,
            True,
            propertyname=property_name,
        )
        for template in generated.parmTemplates():
            folder.addParmTemplate(template)
    group.append(folder)
    node.setParmTemplateGroup(group)
    node.setUserData(MARKER, VERSION)
    return InstallResult(node.path(), True, tuple(prop for _, _, prop in sources))


def install_cycles_light_controls_on_context(
    kwargs: dict[str, Any] | None = None, *, hou_module: Any | None = None
) -> InstallResult:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    context = kwargs if isinstance(kwargs, dict) else {}
    node = context.get("node")
    if node is None and hasattr(hou, "selectedNodes"):
        selected = tuple(hou.selectedNodes())
        node = selected[0] if len(selected) == 1 else None
    result = install_cycles_light_controls(node, hou_module=hou)
    if hasattr(hou, "ui") and hasattr(hou.ui, "setStatusMessage"):
        hou.ui.setStatusMessage(f"Cycles light controls: {result.node_path}")
    return result
