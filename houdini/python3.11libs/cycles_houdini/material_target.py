"""Graph-visible Cycles material publication and assignment LOP."""

from __future__ import annotations

from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any

from cycles_houdini import artist_tools, hda_registry, shader_nodes, solaris_authoring


HDA_TYPE_NAME = "cycles::material::1.0"
HDA_LABEL = "Legacy Solaris Cycles Material"
HDA_FILE_NAME = "cycles_material.hda"
HDA_ICON = "Cycles_Material.svg"
HDA_NODE_NAME = "cycles_material"
SOURCE_NODE_NAME = "cycles_material_source"
MATERIAL_LIBRARY_NODE_NAME = "cycles_material_library"
MATERIAL_BUILDER_NODE_NAME = "cycles_material_builder"
PRINCIPLED_NODE_NAME = "cycles_principled_surface"
ASSIGN_NODE_NAME = "cycles_material_assignment"
OUTPUT_NODE_NAME = "output0"
DEFAULT_MATERIAL_PATH = "/World/Looks/CyclesMaterial"
DEFAULT_TARGET_PRIM_PATTERN = "/World/geo/**"
HDA_PARAMETER_NAMES = (
    "material_path",
    "target_prim_pattern",
    "material_preset",
    "base_color",
    "metallic",
    "roughness",
    "transmission_weight",
    "emission_color",
    "emission_strength",
)


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _button(
    hou: Any,
    name: str,
    label: str,
    callback: str,
    help_text: str,
) -> Any:
    template = hou.ButtonParmTemplate(name, label)
    template.setScriptCallback(callback)
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    template.setHelp(help_text)
    return template


def _material_parm_group(hou: Any) -> Any:
    group = hou.ParmTemplateGroup()
    group.append(
        hou.LabelParmTemplate(
            "cycles_material_header",
            "CYCLES MATERIAL — native shader graph and direct USD assignment.",
        )
    )
    group.append(
        _button(
            hou,
            "edit_material_graph",
            "Edit Material Graph",
            "from cycles_houdini import material_target; "
            "material_target.edit_material_graph(kwargs['node'])",
            "Enter the filtered Cycles Material Builder and use the visible native Cycles node palette.",
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_material_identity",
            "Material & Assignment",
            (
                hou.StringParmTemplate(
                    "material_path",
                    "Material",
                    1,
                    default_value=(DEFAULT_MATERIAL_PATH,),
                    help="USD material prim authored by the internal native Cycles Material Builder.",
                ),
                hou.StringParmTemplate(
                    "target_prim_pattern",
                    "Assign To",
                    1,
                    default_value=(DEFAULT_TARGET_PRIM_PATTERN,),
                    help="Solaris primitive pattern receiving this material through a direct binding.",
                ),
                hou.StringParmTemplate(
                    "material_preset",
                    "Preset",
                    1,
                    default_value=("surface",),
                    menu_items=("surface", "glass", "emission"),
                    menu_labels=("Principled Surface", "Glass", "Emission"),
                    menu_type=hou.menuType.Normal,
                    script_callback=(
                        "from cycles_houdini import material_target; "
                        "material_target.apply_material_preset(kwargs['node'])"
                    ),
                    script_callback_language=hou.scriptLanguage.Python,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_material_surface",
            "Surface",
            (
                hou.FloatParmTemplate(
                    "base_color",
                    "Base Color",
                    3,
                    default_value=(0.8, 0.8, 0.8),
                    min=0.0,
                    max=1.0,
                    naming_scheme=hou.parmNamingScheme.RGBA,
                ),
                hou.FloatParmTemplate(
                    "metallic",
                    "Metallic",
                    1,
                    default_value=(0.0,),
                    min=0.0,
                    max=1.0,
                ),
                hou.FloatParmTemplate(
                    "roughness",
                    "Roughness",
                    1,
                    default_value=(0.5,),
                    min=0.0,
                    max=1.0,
                ),
                hou.FloatParmTemplate(
                    "transmission_weight",
                    "Transmission",
                    1,
                    default_value=(0.0,),
                    min=0.0,
                    max=1.0,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_material_emission",
            "Emission",
            (
                hou.FloatParmTemplate(
                    "emission_color",
                    "Color",
                    3,
                    default_value=(1.0, 1.0, 1.0),
                    min=0.0,
                    naming_scheme=hou.parmNamingScheme.RGBA,
                ),
                hou.FloatParmTemplate(
                    "emission_strength",
                    "Strength",
                    1,
                    default_value=(0.0,),
                    min=0.0,
                ),
            ),
        )
    )
    return group


def _set_expression(node: Any, parm_name: str, expression: str, hou: Any) -> None:
    parm = node.parm(parm_name) if node is not None else None
    if parm is None:
        raise RuntimeError(f"{node.path()} has no {parm_name} parameter")
    parm.deleteAllKeyframes()
    parm.setExpression(expression, language=hou.exprLanguage.Hscript)


def _set_tuple_expressions(
    node: Any,
    parm_name: str,
    expressions: tuple[str, ...],
    hou: Any,
) -> None:
    parm_tuple = node.parmTuple(parm_name) if node is not None else None
    if parm_tuple is None or len(parm_tuple) != len(expressions):
        raise RuntimeError(f"{node.path()} has no compatible {parm_name} tuple")
    for parm, expression in zip(parm_tuple, expressions, strict=True):
        parm.deleteAllKeyframes()
        parm.setExpression(expression, language=hou.exprLanguage.Hscript)


def _bind_material_controls(
    source: Any,
    material_library: Any,
    builder: Any,
    assignment: Any,
    hou: Any,
) -> None:
    material_library.parm("materials").set(1)
    # Keep the reference relative to the HDA instance. An absolute builder
    # path captures the temporary source subnet used while the definition is
    # built and silently stops publishing the material in real instances.
    material_library.parm("matnode1").set(MATERIAL_BUILDER_NODE_NAME)
    _set_expression(material_library, "matpath1", 'chs("../material_path")', hou)
    material_library.parm("assign1").set(0)

    assignment.parm("nummaterials").set(1)
    _set_expression(assignment, "primpattern1", 'chs("../target_prim_pattern")', hou)
    assignment.parm("matspecmethod1").set("path")
    _set_expression(assignment, "matspecpath1", 'chs("../material_path")', hou)
    assignment.parm("bindstrength1").set("strong")
    assignment.parm("bindmethod1").set("direct")

    principled = builder.node(PRINCIPLED_NODE_NAME)
    if principled is None:
        raise RuntimeError("Cycles Material Builder has no Principled Surface")
    _set_tuple_expressions(
        principled,
        "base_color",
        (
            'ch("../../../base_colorr")',
            'ch("../../../base_colorg")',
            'ch("../../../base_colorb")',
        ),
        hou,
    )
    _set_expression(principled, "metallic", 'ch("../../../metallic")', hou)
    _set_expression(principled, "roughness", 'ch("../../../roughness")', hou)
    _set_expression(
        principled,
        "transmission_weight",
        'ch("../../../transmission_weight")',
        hou,
    )
    _set_tuple_expressions(
        principled,
        "emission_color",
        (
            'ch("../../../emission_colorr")',
            'ch("../../../emission_colorg")',
            'ch("../../../emission_colorb")',
        ),
        hou,
    )
    _set_expression(
        principled,
        "emission_strength",
        'ch("../../../emission_strength")',
        hou,
    )


def build_cycles_material_hda(
    output_path: str | Path,
    *,
    hou_module: Any | None = None,
) -> dict[str, str]:
    """Build the package-owned graph-visible Cycles Material LOP."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    shader_hda = shader_nodes.package_hda_path()
    if not shader_hda.is_file():
        raise RuntimeError(f"Cycles shader-node HDA is missing: {shader_hda}")
    hou.hda.installFile(
        str(shader_hda),
        change_oplibraries_file=False,
        force_use_assets=True,
    )

    stage = solaris_authoring.ensure_stage(hou)
    source = stage.node(SOURCE_NODE_NAME)
    if source is not None:
        source.destroy()
    source = stage.createNode("subnet", SOURCE_NODE_NAME)
    source.setParmTemplateGroup(_material_parm_group(hou))
    indirect_inputs = (
        tuple(source.indirectInputs()) if hasattr(source, "indirectInputs") else ()
    )
    upstream = indirect_inputs[0] if indirect_inputs else None

    material_library = source.createNode("materiallibrary", MATERIAL_LIBRARY_NODE_NAME)
    if upstream is not None:
        material_library.setInput(0, upstream)
    builder = material_library.createNode(
        shader_nodes.MATERIAL_BUILDER_TYPE_NAME,
        MATERIAL_BUILDER_NODE_NAME,
    )
    if (
        hasattr(builder, "matchesCurrentDefinition")
        and builder.matchesCurrentDefinition()
        and hasattr(builder, "allowEditingOfContents")
    ):
        builder.allowEditingOfContents()
    shader_nodes.audit_cycles_material_builder(builder)

    assignment = source.createNode("assignmaterial", ASSIGN_NODE_NAME)
    assignment.setInput(0, material_library)
    _bind_material_controls(source, material_library, builder, assignment, hou)

    output_node = source.node(OUTPUT_NODE_NAME)
    if output_node is None:
        output_node = source.createNode("output", OUTPUT_NODE_NAME)
    output_node.setInput(0, assignment)
    source.layoutChildren()

    parm_group = source.parmTemplateGroup()
    hda_node = source.createDigitalAsset(
        name=HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=HDA_LABEL,
        min_num_inputs=0,
        max_num_inputs=1,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = hda_node.type().definition()
    if definition is None:
        raise RuntimeError("Cycles Material HDA definition was not created")
    definition.setParmTemplateGroup(parm_group)
    definition.setIcon(HDA_ICON)
    return {
        "hda_path": str(output),
        "node_path": hda_node.path(),
        "type_name": hda_node.type().name(),
        "builder_path": f"{hda_node.path()}/{MATERIAL_LIBRARY_NODE_NAME}/{MATERIAL_BUILDER_NODE_NAME}",
        "assignment_path": f"{hda_node.path()}/{ASSIGN_NODE_NAME}",
    }


def apply_material_preset(node: Any) -> str:
    preset_parm = node.parm("material_preset")
    preset = preset_parm.evalAsString().strip().lower() if preset_parm is not None else "surface"
    values = {
        "surface": (0.0, 0.5, 0.0),
        "glass": (1.0, 0.05, 0.0),
        "emission": (0.0, 0.5, 1.0),
    }
    if preset not in values:
        raise RuntimeError(f"Unsupported Cycles material preset: {preset}")
    transmission, roughness, emission = values[preset]
    node.parm("transmission_weight").set(transmission)
    node.parm("roughness").set(roughness)
    node.parm("emission_strength").set(emission)
    return preset


def edit_material_graph(node: Any, *, hou_module: Any | None = None) -> Any:
    """Unlock the material container and enter its filtered native builder."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    if (
        hasattr(node, "matchesCurrentDefinition")
        and node.matchesCurrentDefinition()
        and hasattr(node, "allowEditingOfContents")
    ):
        node.allowEditingOfContents()
    builder = node.node(
        f"{MATERIAL_LIBRARY_NODE_NAME}/{MATERIAL_BUILDER_NODE_NAME}"
    )
    if builder is None:
        raise RuntimeError("Cycles Material has no native Material Builder")
    if (
        hasattr(builder, "matchesCurrentDefinition")
        and builder.matchesCurrentDefinition()
        and hasattr(builder, "allowEditingOfContents")
    ):
        builder.allowEditingOfContents()
    builder.setSelected(True, clear_all_selected=True)
    builder.setCurrent(True)
    network_type = getattr(getattr(hou, "paneTabType", None), "NetworkEditor", None)
    panes = hou.ui.paneTabs() if hasattr(hou, "ui") else ()
    pane = next(
        (
            candidate
            for candidate in panes
            if hasattr(candidate, "setPwd")
            and (
                network_type is None
                or not hasattr(candidate, "type")
                or candidate.type() == network_type
            )
        ),
        None,
    )
    if pane is None:
        raise RuntimeError("No Houdini Network Editor is available for the Cycles material")
    pane.setPwd(builder)
    principled = builder.node(PRINCIPLED_NODE_NAME)
    artist_tools.focus_network_editor(
        hou,
        builder,
        principled if principled is not None else builder,
        fit_all=True,
    )
    return builder


def _install_hda(hou: Any, hda_path: Path) -> None:
    hda_registry.ensure_node_type_available(
        hou,
        HDA_TYPE_NAME,
        hda_path,
    )


def create_cycles_material_node(
    *,
    hda_path: str | Path | None = None,
    hou_module: Any | None = None,
    node_name: str = HDA_NODE_NAME,
    show_message: bool = True,
) -> Any:
    """Install, create/reuse, and focus the graph-visible Cycles Material LOP."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    resolved = Path(hda_path) if hda_path is not None else package_hda_path()
    _install_hda(hou, resolved)
    stage = solaris_authoring.ensure_stage(hou)
    node = stage.node(node_name)
    if node is None:
        node = stage.createNode(HDA_TYPE_NAME, node_name)
    node.setSelected(True, clear_all_selected=True)
    node.setCurrent(True)
    if hasattr(node, "moveToGoodPosition"):
        node.moveToGoodPosition()
    artist_tools.focus_network_editor(hou, stage, node)
    if show_message and hasattr(hou, "ui"):
        hou.ui.displayMessage(f"Cycles Material: {node.path()}")
    return node
