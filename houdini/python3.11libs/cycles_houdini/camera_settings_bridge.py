"""Cycles panorama and fisheye controls for standard Solaris camera nodes."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


VERSION = "1"
MARKER = "cycles_camera_controls_version"
FOLDER = "cycles_camera_controls"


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
                "cycles_camera_type",
                "Cycles Camera Type",
                1,
                default_value=("standard",),
                menu_items=("standard", "panorama"),
                menu_labels=("Standard Perspective / Orthographic", "Panorama / Fisheye"),
            ),
            "token",
            "cycles:camera:type",
        ),
        (
            hou.StringParmTemplate(
                "cycles_panorama_type",
                "Panorama Projection",
                1,
                default_value=("equirectangular",),
                menu_items=(
                    "equirectangular",
                    "fisheye_equidistant",
                    "fisheye_equisolid",
                ),
                menu_labels=("Equirectangular", "Fisheye Equidistant", "Fisheye Equisolid"),
            ),
            "token",
            "cycles:camera:panorama_type",
        ),
        (
            hou.FloatParmTemplate(
                "cycles_fisheye_fov",
                "Fisheye Field of View",
                1,
                default_value=(180.0,),
                min=1.0,
                max=360.0,
                min_is_strict=True,
                max_is_strict=True,
            ),
            "float",
            "cycles:camera:fisheye_fov",
        ),
    )


def install_cycles_camera_controls(
    node: Any, *, hou_module: Any | None = None
) -> InstallResult:
    if _type_name(node) != "camera":
        raise ValueError("Select a standard Solaris Camera LOP")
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
        raise RuntimeError("Camera LOP has a partial Cycles control interface")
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


def install_cycles_camera_controls_on_context(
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
    result = install_cycles_camera_controls(node, hou_module=hou)
    if hasattr(hou, "ui") and hasattr(hou.ui, "setStatusMessage"):
        hou.ui.setStatusMessage(f"Cycles camera controls: {result.node_path}")
    return result
