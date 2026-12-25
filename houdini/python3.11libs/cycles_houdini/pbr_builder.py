"""Create the approved portable Cycles PBR material starter."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cycles_houdini import artist_tools, shader_nodes


MATERIAL_LIBRARY_NAME = "cycles_pbr_material_library"
BUILDER_NAME = "cyclesmaterial"
NATIVE_BUILDER_NAME = "cyclesmaterial_native"


@dataclass(frozen=True)
class PbrMaterialResult:
    material_library_path: str
    builder_path: str
    created_material_library: bool
    created_builder: bool
    unsupported_children: list[dict[str, str]]


def _network_editor(hou: Any) -> Any:
    pane_type = getattr(getattr(hou, "paneTabType", None), "NetworkEditor", None)
    desktop = hou.ui.curDesktop() if hasattr(hou.ui, "curDesktop") else None
    if desktop is not None and hasattr(desktop, "paneTabOfType"):
        pane = desktop.paneTabOfType(pane_type)
        if pane is not None and hasattr(pane, "setPwd"):
            return pane
    panes = hou.ui.paneTabs() if hasattr(hou, "ui") and hasattr(hou.ui, "paneTabs") else ()
    for pane in panes:
        if not hasattr(pane, "setPwd"):
            continue
        current_type = pane.type() if hasattr(pane, "type") else None
        if pane_type is not None and current_type == pane_type:
            return pane
        if pane_type is None and str(current_type) == "NetworkEditor":
            return pane
    raise RuntimeError("Open a Network Editor before creating Cycles PBR Material")


def _enter_network_node(network_editor: Any, node: Any, error: str) -> None:
    if hasattr(network_editor, "setIsCurrentTab"):
        network_editor.setIsCurrentTab()
    network_editor.setPwd(node)
    if hasattr(network_editor, "pwd") and network_editor.pwd() != node:
        node.setSelected(True, clear_all_selected=True)
        node.setCurrent(True, clear_all_selected=True)
        network_editor.setPwd(node)
    if hasattr(network_editor, "pwd") and network_editor.pwd() != node:
        raise RuntimeError(error)


def create_cycles_pbr_material(*, hou_module: Any | None = None) -> PbrMaterialResult:
    """Create or reuse the named Material Library and ADR-0017 builder."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    network_editor = _network_editor(hou)
    stage = hou.node("/stage")
    if stage is None:
        raise RuntimeError("Could not find /stage for Cycles PBR Material")

    material_library = stage.node(MATERIAL_LIBRARY_NAME)
    created_material_library = material_library is None
    if material_library is None:
        material_library = stage.createNode("materiallibrary", MATERIAL_LIBRARY_NAME)

    _enter_network_node(
        network_editor,
        material_library,
        "Could not enter the Cycles PBR Material Library in the selected Network Editor",
    )
    builder = material_library.node(BUILDER_NAME)
    created_builder = builder is None
    if builder is None:
        builder = artist_tools.create_cycles_usd_material_builder(
            {"pane": network_editor, "autoplace": True}
        )
    if builder is None:
        raise RuntimeError("Could not create Cycles USD Material Builder")

    unsupported_children = artist_tools.audit_cycles_usd_material_builder(builder)
    builder.setCurrent(True, clear_all_selected=True)
    network_editor.setPwd(builder)
    if hasattr(network_editor, "pwd") and network_editor.pwd() != builder:
        raise RuntimeError(
            "Could not enter the Cycles PBR Material Builder in the selected Network Editor"
        )
    return PbrMaterialResult(
        material_library_path=material_library.path(),
        builder_path=builder.path(),
        created_material_library=created_material_library,
        created_builder=created_builder,
        unsupported_children=unsupported_children,
    )


def create_cycles_native_material(*, hou_module: Any | None = None) -> PbrMaterialResult:
    """Create or reuse the filtered native Cycles Material Builder under /mat."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    network_editor = _network_editor(hou)
    mat = hou.node("/mat")
    if mat is None:
        raise RuntimeError("Could not find /mat for Cycles Material Builder")

    builder_name = BUILDER_NAME
    builder = mat.node(builder_name)
    if (
        builder is not None
        and builder.type().name() != shader_nodes.MATERIAL_BUILDER_TYPE_NAME
    ):
        builder_name = NATIVE_BUILDER_NAME
        builder = mat.node(builder_name)
    created_builder = builder is None
    if builder is None:
        builder = mat.createNode(
            shader_nodes.MATERIAL_BUILDER_TYPE_NAME,
            builder_name,
        )

    unsupported_children = shader_nodes.audit_cycles_material_builder(builder)
    builder.setCurrent(True, clear_all_selected=True)
    _enter_network_node(
        network_editor,
        builder,
        "Could not enter the native Cycles Material Builder in the selected Network Editor",
    )
    return PbrMaterialResult(
        material_library_path=mat.path(),
        builder_path=builder.path(),
        created_material_library=False,
        created_builder=created_builder,
        unsupported_children=unsupported_children,
    )
