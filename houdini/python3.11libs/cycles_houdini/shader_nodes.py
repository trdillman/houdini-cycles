"""Package-owned native Cycles shader VOPs and editable material context."""
from __future__ import annotations

from pathlib import Path
import json

from cycles_houdini.package_paths import houdini_root
from typing import Any

from . import node_catalog, solaris_authoring


HDA_FILE_NAME = "cycles_shader_nodes.hda"
MATERIAL_BUILDER_TYPE_NAME = "cycles::material_builder::1.0"
# The legacy portable LOP wrapper shares the type name; only the category tells
# the native builder apart.
MATERIAL_BUILDER_CATEGORY = "Vop"
MATERIAL_BUILDER_LABEL = "Cycles Material Builder"
MATERIAL_ICON = "Cycles_Material.svg"

_VOP_DATA_TYPES = {
    "boolean": "int",
    "closure": "surface",
    "color": "color",
    "color_array": "colora",
    "enum": "string",
    "float": "float",
    "float_array": "floata",
    "int": "int",
    "int_array": "inta",
    "uint": "string",
    "normal": "normal",
    "point": "vector",
    "string": "string",
    "transform": "matrix",
    "vector": "vector",
    "vector_array": "vectora",
}
_ARRAY_SOCKET_TYPES = {"color_array", "float_array", "int_array", "vector_array"}
_AUTO_INPUT_SOURCES = {
    "LINK_TEXTURE_GENERATED": "Texture Coordinate / Generated",
    "LINK_TEXTURE_NORMAL": "Texture Coordinate / Normal",
    "LINK_TEXTURE_UV": "Texture Coordinate / UV",
    "LINK_TEXTURE_INCOMING": "object-space incoming direction",
    "LINK_INCOMING": "Geometry / Incoming",
    "LINK_NORMAL": "Geometry / Normal (surface shading normal)",
    "LINK_POSITION": "Geometry / Position (world-space shading position)",
    "LINK_TANGENT": "Geometry / Tangent",
}


def is_material_builder(node: Any) -> bool:
    """Return whether ``node`` is the native VOP Cycles Material Builder."""
    if node is None:
        return False
    node_type = node.type()
    return (
        node_type.name() == MATERIAL_BUILDER_TYPE_NAME
        and node_type.category().name() == MATERIAL_BUILDER_CATEGORY
    )


def _number_text(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    return format(float(value), ".9g")


def _default_text(socket: node_catalog.CatalogSocket) -> str:
    value = socket.default
    if socket.type in {"string", "enum"}:
        import json

        return json.dumps("" if value is None else str(value), ensure_ascii=False)
    if socket.type == "transform":
        rows = [list(row) for row in value]
        if len(rows) == 3 and all(len(row) == 4 for row in rows):
            rows.append([0, 0, 0, 1])
            # Reflection contains Cycles' column-vector 3x4 transform. USD/Houdini
            # matrix parameters use row vectors, matching the Hydra native setter.
            rows = [list(column) for column in zip(*rows)]
        return " ".join(_number_text(item) for row in rows for item in row)
    if isinstance(value, list):
        return " ".join(_number_text(item) for item in value)
    return _number_text(value)


def _parm_spec(node_id: str, socket: node_catalog.CatalogSocket) -> dict[str, Any] | None:
    annotation = UI_ANNOTATIONS.sockets.get((node_id, socket.name))
    if socket.type in _ARRAY_SOCKET_TYPES:
        ramp_types = {
            "color_curve": "ramp_rgb",
            "color_ramp": "ramp_rgb",
            "float_curve": "ramp_flt",
            "vector_curve": "ramp_rgb",
        }
        parm_type = ramp_types.get(annotation.widget if annotation is not None else "")
        if annotation is not None and annotation.widget == "integer_array":
            return {
                "name": socket.authoring_name,
                "label": socket.label,
                "parm_type": "multiparm_int",
                "size": 1,
                "shader_type": "intarray",
                "default": "0",
                "runtime_name": socket.name,
                "menu": (),
            }
        if parm_type is None:
            return None
        shader_type = {
            "color_array": "colorarray",
            "float_array": "floatarray",
            "vector_array": "vectorarray",
        }[socket.type]
        return {
            "name": socket.authoring_name,
            "label": socket.label,
            "parm_type": parm_type,
            "size": 1,
            "shader_type": shader_type,
            "default": '"2"',
            "runtime_name": socket.name,
            "menu": (),
        }
    if socket.default is None or socket.type == "closure":
        return None
    if socket.type == "boolean":
        parm_type, size, shader_type = "toggle", 1, "int"
    elif socket.type == "int":
        parm_type, size, shader_type = "int", 1, "int"
    elif socket.type == "float":
        parm_type, size, shader_type = "float", 1, "float"
    elif socket.type == "color":
        parm_type, size, shader_type = "color", 3, "color3f"
    elif socket.type == "normal":
        parm_type, size, shader_type = "direction", 3, "normal3f"
    elif socket.type == "point":
        parm_type, size, shader_type = "float", 3, "point3f"
    elif socket.type == "vector":
        parm_type, size, shader_type = "float", 3, "vector3f"
    elif socket.type == "transform":
        parm_type, size, shader_type = "float", 16, "matrix4f"
    elif socket.type in {"string", "enum", "uint"}:
        is_asset = socket.type == "string" and annotation is not None and annotation.widget == "asset"
        parm_type, size, shader_type = ("image" if is_asset else "string"), 1, (
            "asset" if is_asset else "string"
        )
    else:
        raise node_catalog.CatalogError(f"unsupported Houdini parameter type: {socket.type}")
    # ShaderGraph::default_inputs supplies these inputs from geometry/texture
    # coordinates even if a stored fallback value was authored. Keep the input
    # pin and stored parameter for extraction, but hide the ineffective editor.
    # OSL-internal inputs are backend-specific and are not unconditional here.
    automatic_input = next((source for flag, source in _AUTO_INPUT_SOURCES.items()
                            if flag in socket.flags), "") if "OSL_INTERNAL" not in socket.flags else ""
    help_text = ("Unsigned 32-bit value: decimal 0..4294967295 or hexadecimal "
                 "0x00000000..0xFFFFFFFF. All 32 bits are preserved.") if socket.type == "uint" else ""
    if automatic_input:
        help_text = (f"Connection-only input. When unconnected, uses {automatic_input}. "
                     "Connect a compatible shader output to override.")
        if node_id == "raycast" and socket.name == "direction":
            help_text += " For a constant direction, connect Combine XYZ."
    return {
        "name": socket.authoring_name,
        "label": socket.label,
        "parm_type": parm_type,
        "size": size,
        "shader_type": shader_type,
        "default": json.dumps(str(socket.default)) if socket.type == "uint" else _default_text(socket),
        "runtime_name": socket.name,
        "menu": tuple(item["name"] for item in socket.enum_values),
        "ui": annotation,
        "help": help_text,
        "automatic_input": automatic_input,
    }


def _shader_node_spec(operator: node_catalog.OperatorSpec, catalog_hash: str) -> dict[str, Any]:
    parms = tuple(
        parm
        for socket in operator.inputs
        if (parm := _parm_spec(operator.node_id, socket)) is not None
    )
    shadertype = (
        "vopmaterial"
        if operator.synthetic or any(socket.type == "closure" for socket in operator.outputs)
        else "generic"
    )
    return {
        "type": operator.type_name,
        "label": operator.label,
        "shader": operator.shader_id,
        "shadertype": shadertype,
        "inputs": tuple(
            (_VOP_DATA_TYPES[socket.type], socket.authoring_name, socket.label)
            for socket in operator.inputs
        ),
        "outputs": tuple(
            (_VOP_DATA_TYPES[socket.type], socket.authoring_name, socket.label)
            for socket in operator.outputs
        ),
        "parms": parms,
        "socket_map": {socket.authoring_name: socket.name for socket in operator.inputs},
        "catalog_node_id": operator.node_id,
        "catalog_sha256": catalog_hash,
        "category": operator.category,
        "synthetic": operator.synthetic,
    }


CATALOG = node_catalog.load_catalog()
CATALOG_SHA256 = CATALOG.catalog_sha256
UI_ANNOTATIONS = node_catalog.load_ui_annotations(CATALOG)
NODE_SPECS = tuple(
    _shader_node_spec(operator, CATALOG_SHA256)
    for operator in node_catalog.build_operator_specs(CATALOG)
)

MATERIAL_BUILDER_VERSION = "2"
MATERIAL_BUILDER_NODE_TYPES = tuple(spec["type"] for spec in NODE_SPECS) + (
    "parameter",
    "constant",
    "collect",
    "null",
    "subnet",
    "subnetconnector",
    "suboutput",
    "subinput",
)
MATERIAL_BUILDER_TAB_MASK = " ".join(MATERIAL_BUILDER_NODE_TYPES)


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _operator_name(type_name: str) -> str:
    return type_name.replace("::1.0", "").replace("cycles::", "cycles_")


def _parm_block(parm: dict[str, Any]) -> str:
    if parm["parm_type"] == "multiparm_int":
        return f'''    multiparm {{
        name "{parm["name"]}"
        label "{parm["label"]}"
        default 0
        parmtag {{ cycles::socket_name "{parm["runtime_name"]}" }}
        parmtag {{ cycles::array_type "int" }}

        parm {{
            name "{parm["name"]}_item#"
            label "Item"
            type integer
            default {{ "1001" }}
        }}
    }}'''
    menu = ""
    if parm["menu"]:
        items = " ".join(f'"{item}" "{item.replace("_", " ").title()}"' for item in parm["menu"])
        menu = f"\n        menu {{ {items} }}"
    ramp_range = "\n        range { 1! 10 }" if parm["parm_type"].startswith("ramp_") else ""
    ui = parm.get("ui")
    automatic_input = parm.get("automatic_input", "")
    invisible = "\n        invisible" if automatic_input else ""
    automatic_tag = ("\n        parmtag { cycles::automatic_input " + json.dumps(automatic_input) + " }") if automatic_input else ""
    help_text = "\n        help " + json.dumps(parm["help"], ensure_ascii=True) if parm.get("help") else ""
    if ui is not None:
        if ui.minimum is not None:
            lower = _number_text(ui.minimum) + ("!" if ui.strict_minimum else "")
            upper = _number_text(ui.maximum) + ("!" if ui.strict_maximum else "")
            ramp_range = f"\n        range {{ {lower} {upper} }}"
        if ui.help:
            text = ui.help + (" " + parm["help"] if automatic_input else "")
            help_text = "\n        help " + json.dumps(text, ensure_ascii=True)
    return f'''    parm {{
        name "{parm["name"]}"
        label "{parm["label"]}"
        type {parm["parm_type"]}
        size {parm["size"]}{invisible}
        parmtag {{ sidefx::shader_parmtype "{parm["shader_type"]}" }}
        parmtag {{ cycles::socket_name "{parm["runtime_name"]}" }}{automatic_tag}
        default {{ {parm["default"]} }}{ramp_range}{menu}{help_text}
    }}'''


def _dialog_script(spec: dict[str, Any]) -> str:
    inputs = "\n".join(
        f'    input {data_type} {name} "{label}"'
        for data_type, name, label in spec["inputs"]
    )
    outputs = "\n".join(
        f'    output {data_type} {name} "{label}"'
        for data_type, name, label in spec["outputs"]
    )
    parms = "\n\n".join(_parm_block(parm) for parm in spec["parms"])
    return f'''{{
    name "{_operator_name(spec["type"])}"
    script "{spec["shader"]}"
    label "{spec["label"]}"
    rendermask cycles
    shadertype {spec["shadertype"]}
    externalshader 1

{inputs}
{outputs}

{parms}
}}
'''


def _node_help(spec: dict[str, Any]) -> str:
    lines = [f'= {spec["label"]} =', "#type: node", "#context: vop", "",
             "Native Cycles shader. Connect its inputs and outputs in a Cycles material graph."]
    automatic = [parm for parm in spec["parms"] if parm.get("automatic_input")]
    if automatic:
        lines += ["", "== Automatic inputs ==", "",
                  "These inputs keep their connection pins. Their unconnected values come from the shader geometry:", ""]
        for parm in automatic:
            lines += [f'{parm["label"]}:', "    " + parm["help"], ""]
    return "\n".join(lines) + "\n"


def _definition_for_type(hou: Any, hda_path: Path, type_name: str) -> Any:
    for definition in hou.hda.definitionsInFile(str(hda_path)):
        if definition.nodeTypeName() == type_name:
            return definition
    raise RuntimeError(f"Definition {type_name} was not created in {hda_path}")


def create_material_builder_source(hou: Any, parent: Any) -> Any:
    """Create the one native Principled-to-Output material subnet source."""
    import voptoolutils

    def create_in_parent(_kwargs: Any, node_type: str, node_name: str | None = None, **_options: Any) -> Any:
        return parent.createNode(node_type, node_name)

    original_generic_tool = voptoolutils.genericTool
    try:
        voptoolutils.genericTool = create_in_parent
        builder = voptoolutils.createMaskedUsdPreviewSubnet(
            {"autoplace": True},
            "cyclesmaterial",
            MATERIAL_BUILDER_TAB_MASK,
            MATERIAL_BUILDER_LABEL,
        )
    finally:
        voptoolutils.genericTool = original_generic_tool

    preview = builder.node("usdpreviewsurface")
    suboutput = next(
        (child for child in builder.children() if child.type().name() == "suboutput"),
        None,
    )
    if preview is None or suboutput is None:
        raise RuntimeError("Houdini did not create the expected material subnet terminals")

    principled = builder.createNode(
        "cycles::principled_surface::1.0",
        "cycles_principled_surface",
    )
    output = builder.createNode(
        "cycles::material_output::1.0",
        "cycles_material_output",
    )
    output.setInput(list(output.inputNames()).index("Closure1"), principled, 0)
    connected = False
    for index, input_node in enumerate(suboutput.inputs()):
        if input_node == preview:
            suboutput.setInput(index, output, 0)
            connected = True
    if not connected:
        raise RuntimeError("Houdini did not expose the material subnet surface terminal")
    principled.setPosition(preview.position())
    output.setPosition(preview.position() + hou.Vector2(2.0, 0.0))
    preview.destroy()
    builder.setUserData("cycles_native_material_builder_version", MATERIAL_BUILDER_VERSION)
    return builder


def build_cycles_shader_nodes_hda(
    output_path: str | Path,
    *,
    hou_module: Any | None = None,
) -> dict[str, Any]:
    """Build the native external-shader VOP definitions."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    backup_dir = output.parent / "backup"
    backup_pattern = f"{output.stem}_bak*.hda"
    existing_backups = set(backup_dir.glob(backup_pattern)) if backup_dir.is_dir() else set()
    if output.exists():
        output.unlink()

    mat = hou.node("/mat")
    if mat is None:
        raise RuntimeError("Houdini /mat context is unavailable")
    base = mat.createNode("usdpreviewsurface", "cycles_shader_definition_source")
    base_definition = base.type().definition()
    if base_definition is None:
        raise RuntimeError("USD Preview Surface definition is unavailable")

    for spec in NODE_SPECS:
        base_definition.copyToHDAFile(
            str(output),
            spec["type"],
            spec["label"],
        )
        definition = _definition_for_type(hou, output, spec["type"])
        definition.setIcon(MATERIAL_ICON)
        definition.sections()["DialogScript"].setContents(_dialog_script(spec))
        definition.addSection("Help", _node_help(spec))

    hou.hda.installFile(str(output), change_oplibraries_file=False, force_use_assets=True)
    hou.hda.reloadFile(str(output))

    stage = hou.node("/stage") or solaris_authoring.ensure_stage(hou)
    old_library = stage.node("cycles_material_builder_definition_library")
    if old_library is not None:
        old_library.destroy()
    library = stage.createNode(
        "materiallibrary",
        "cycles_material_builder_definition_library",
    )
    builder = create_material_builder_source(hou, library)
    builder_asset = builder.createDigitalAsset(
        name=MATERIAL_BUILDER_TYPE_NAME,
        hda_file_name=str(output),
        description=MATERIAL_BUILDER_LABEL,
        min_num_inputs=0,
        max_num_inputs=0,
        ignore_external_references=True,
        create_backup=False,
    )
    builder_definition = builder_asset.type().definition()
    if builder_definition is None:
        raise RuntimeError("Cycles Material Builder definition was not created")
    builder_definition.setIcon(MATERIAL_ICON)
    parm_group = builder_definition.parmTemplateGroup()
    tab_mask_template = parm_group.find("tabmenumask")
    if tab_mask_template is None:
        tab_mask_template = hou.StringParmTemplate(
            "tabmenumask",
            "Tab Menu Mask",
            1,
            default_value=(MATERIAL_BUILDER_TAB_MASK,),
        )
        tab_mask_template.hide(True)
        parm_group.append(tab_mask_template)
    if parm_group.find("cycles_material") is None:
        action = (
            "from cycles_houdini import material_workflow; "
            "material_workflow.run_material_builder_action_from_button(kwargs, {!r})"
        )
        parm_group.append(
            hou.FolderParmTemplate(
                "cycles_material",
                "Cycles Material",
                (
                    hou.LabelParmTemplate(
                        "cycles_material_help",
                        "Edit the native shader graph, assign this material to geometry, or build it from a texture set.",
                    ),
                    hou.ButtonParmTemplate(
                        "cycles_edit_graph",
                        "Edit Shader Graph",
                        script_callback=action.format("edit"),
                        script_callback_language=hou.scriptLanguage.Python,
                    ),
                    hou.StringParmTemplate(
                        "cycles_assign_target",
                        "Geometry",
                        1,
                        string_type=hou.stringParmType.NodeReference,
                        help="OBJ geometry or SOP node that should receive this material.",
                    ),
                    hou.ButtonParmTemplate(
                        "cycles_assign_material",
                        "Assign This Material",
                        script_callback=action.format("assign"),
                        script_callback_language=hou.scriptLanguage.Python,
                    ),
                    hou.ButtonParmTemplate(
                        "cycles_load_textures",
                        "Load Texture Set...",
                        script_callback=action.format("textures"),
                        script_callback_language=hou.scriptLanguage.Python,
                    ),
                ),
            )
        )
    builder_definition.setParmTemplateGroup(parm_group)
    builder_definition.addSection(
        "OnCreated",
        (
            "node = kwargs['node']\n"
            f"node.setUserData('cycles_native_material_builder_version', {MATERIAL_BUILDER_VERSION!r})\n"
            "node.setMaterialFlag(True)\n"
            "tab_mask = node.parm('tabmenumask')\n"
            f"tab_mask.set({MATERIAL_BUILDER_TAB_MASK!r}) if tab_mask is not None else None\n"
            "node.allowEditingOfContents()\n"
        ),
    )
    builder_definition.setExtraFileOption("OnCreated/IsPython", True)
    library.destroy()
    hou.hda.reloadFile(str(output))

    if backup_dir.is_dir():
        for generated_backup in set(backup_dir.glob(backup_pattern)) - existing_backups:
            generated_backup.unlink()

    return {
        "hda_path": str(output),
        "shader_types": [spec["type"] for spec in NODE_SPECS],
        "material_builder_type": MATERIAL_BUILDER_TYPE_NAME,
    }


def create_cycles_material_builder(kwargs: dict[str, Any]) -> Any:
    """Create the editable filtered native Cycles builder in a material context."""
    import voptoolutils

    builder = voptoolutils.genericTool(
        kwargs,
        MATERIAL_BUILDER_TYPE_NAME,
        nodename="cyclesmaterial",
    )
    if builder is None:
        raise RuntimeError("Houdini did not create the Cycles Material Builder")
    if builder.matchesCurrentDefinition():
        builder.allowEditingOfContents()
    builder.setUserData("cycles_native_material_builder_version", MATERIAL_BUILDER_VERSION)
    return builder


def audit_cycles_material_builder(builder: Any) -> list[dict[str, str]]:
    """Reject nodes outside the native Cycles core family and builder utilities."""
    unsupported = sorted(
        (
            {"path": child.path(), "type": child.type().name()}
            for child in builder.allSubChildren()
            if child.type().name() not in MATERIAL_BUILDER_NODE_TYPES
        ),
        key=lambda item: item["path"],
    )
    if unsupported:
        details = "; ".join(
            f"{item['path']} [{item['type']}]" for item in unsupported
        )
        raise RuntimeError(f"Cycles Material Builder unsupported children: {details}")
    return unsupported


def create_cycles_shader_graph(
    *,
    hou_module: Any | None = None,
    node_name: str = "cycles_material_output",
    show_message: bool = True,
) -> Any:
    """Create an editable native Cycles shader graph and return its terminal."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    hda_path = package_hda_path()
    if not hda_path.is_file():
        raise RuntimeError(f"Cycles shader-node HDA is missing: {hda_path}")
    hou.hda.installFile(str(hda_path), change_oplibraries_file=False, force_use_assets=True)
    mat = hou.node("/mat")
    if mat is None:
        raise RuntimeError("Houdini /mat context is unavailable")
    output = mat.node(node_name)
    if output is None:
        principled = mat.node("cycles_principled_surface")
        if principled is None:
            principled = mat.createNode(
                "cycles::principled_surface::1.0",
                "cycles_principled_surface",
            )
        output = mat.createNode("cycles::material_output::1.0", node_name)
        output.setInput(list(output.inputNames()).index("Closure1"), principled, 0)
        principled.setPosition(hou.Vector2(-1.5, 0.0))
        output.setPosition(hou.Vector2(1.5, 0.0))
        network_box = mat.createNetworkBox()
        network_box.setComment(MATERIAL_BUILDER_LABEL)
        network_box.addItem(principled)
        network_box.addItem(output)
        network_box.fitAroundContents()
    output.setSelected(True, clear_all_selected=True)
    output.setCurrent(True)
    if show_message and hasattr(hou, "ui"):
        hou.ui.displayMessage(
            f"Cycles Material Builder: use {output.path()} as the Material Library shader."
        )
    return output
