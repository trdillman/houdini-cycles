"""Cycles Quick Material SOP HDA and native MAT material bridge."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
import re
from typing import Any

from cycles_houdini import material_workflow
from cycles_houdini.artist_messages import ArtistCancelled, ArtistRefusal
from cycles_houdini import shader_nodes
from cycles_houdini import solaris_authoring


HDA_TYPE_NAME = "cycles::quick_material::1.0"
HDA_LABEL = "Cycles Quick Material Assignment (SOP)"
HDA_FILE_NAME = "cycles_quick_material.hda"

TEXTURE_CHANNEL_KEYWORDS = {
    "base_color": ("basecolor", "base_color", "albedo", "diffuse", "color"),
    "metallic": ("metallic", "metalness", "metal"),
    "roughness": ("roughness", "rough"),
    "alpha": ("opacity", "alpha", "mask"),
    "emission": ("emission", "emissive", "emit"),
    "normal": ("normal", "normalmap", "nrm"),
    "bump": ("bump",),
    "displacement": ("displacement", "displace", "height", "disp"),
}
COLOR_TEXTURE_CHANNELS = frozenset(("base_color", "emission"))
IMAGE_EXTENSIONS = frozenset((".bmp", ".exr", ".hdr", ".jpeg", ".jpg", ".png", ".tif", ".tiff"))
PREVIEW_ORIGINAL_PATH = "cycles_preview_original_path"
PREVIEW_ACTIVE_PATH = "cycles_preview_active_path"
PREVIEW_NODE_NAME = "_cycles_preview_emission"


@dataclass(frozen=True)
class TextureSetResult:
    channels: tuple[str, ...]
    node_paths: dict[str, str]


def _texture_tokens(path: Path) -> tuple[set[str], str]:
    stem = path.stem.lower()
    tokens = {token for token in re.split(r"[^a-z0-9]+", stem) if token}
    return tokens, re.sub(r"[^a-z0-9]+", "", stem)


def _classify_texture(path: Path) -> str | None:
    tokens, compact = _texture_tokens(path)
    matches: list[tuple[int, str]] = []
    for channel, keywords in TEXTURE_CHANNEL_KEYWORDS.items():
        score = max(
            (
                len(re.sub(r"[^a-z0-9]+", "", keyword))
                for keyword in keywords
                if keyword in tokens
                or re.sub(r"[^a-z0-9]+", "", keyword) in compact
            ),
            default=0,
        )
        if score:
            matches.append((score, channel))
    if not matches:
        return None
    matches.sort(key=lambda item: (-item[0], tuple(TEXTURE_CHANNEL_KEYWORDS).index(item[1])))
    return matches[0][1]


def classify_texture_set(texture_paths: Any) -> dict[str, Path]:
    """Classify a texture set deterministically and reject ambiguous duplicates."""
    classified: dict[str, Path] = {}
    for value in sorted((Path(path) for path in texture_paths), key=lambda path: str(path).casefold()):
        path = value.resolve()
        if path.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        if not path.is_file():
            raise ArtistRefusal(f"Cycles texture does not exist: {path}")
        channel = _classify_texture(path)
        if channel is None:
            continue
        if channel in classified:
            raise ArtistRefusal(
                f"Multiple textures match Cycles {channel}: "
                f"{classified[channel].name}, {path.name}"
            )
        classified[channel] = path
    if not classified:
        raise ArtistRefusal("No supported Cycles texture channels were found")
    return {
        channel: classified[channel]
        for channel in TEXTURE_CHANNEL_KEYWORDS
        if channel in classified
    }


def _set_required_parm(node: Any, name: str, value: Any) -> None:
    solaris_authoring.set_parameter(node, name, value, label=name)


def _node_of_type(parent: Any, name: str, type_name: str) -> Any:
    node = parent.node(name)
    if node is None:
        return solaris_authoring.ensure_node(
            parent,
            solaris_authoring.NodeRequest(name, (type_name,), name),
        )
    if node.type().name() != type_name:
        raise RuntimeError(f"{node.path()} exists but is not {type_name}")
    return node


def _connect_named(target: Any, input_name: str, source: Any, output_index: int = 0) -> None:
    solaris_authoring.connect(target, input_name, source, output_index)


def apply_texture_set(builder: Any, texture_paths: Any) -> TextureSetResult:
    """Create and connect a bounded PBR texture set in a native Cycles builder."""
    if not shader_nodes.is_material_builder(builder):
        raise ArtistRefusal("Select a Cycles Material Builder before importing textures")
    if (
        hasattr(builder, "matchesCurrentDefinition")
        and builder.matchesCurrentDefinition()
        and hasattr(builder, "allowEditingOfContents")
    ):
        builder.allowEditingOfContents()
    principled = builder.node("cycles_principled_surface")
    if principled is None:
        raise ArtistRefusal(f"{builder.path()} has no Cycles Principled Surface")

    classified = classify_texture_set(texture_paths)
    images: dict[str, Any] = {}
    for channel, path in classified.items():
        image = _node_of_type(
            builder,
            f"cycles_tex_{channel}",
            "cycles::image_texture::1.0",
        )
        _set_required_parm(image, "filename", path.as_posix())
        _set_required_parm(
            image,
            "colorspace",
            "sRGB" if channel in COLOR_TEXTURE_CHANNELS else "raw",
        )
        images[channel] = image

    for channel, principled_input in (
        ("base_color", "base_color"),
        ("metallic", "metallic"),
        ("roughness", "roughness"),
        ("alpha", "alpha"),
        ("emission", "emission_color"),
    ):
        if channel in images:
            _connect_named(principled, principled_input, images[channel])
    if "emission" in images:
        _set_required_parm(principled, "emission_strength", 1.0)

    normal_map = None
    if "normal" in images:
        normal_map = _node_of_type(
            builder, "cycles_normal_map", "cycles::normal_map::1.0"
        )
        _connect_named(normal_map, "color", images["normal"])
    if "bump" in images:
        bump = _node_of_type(builder, "cycles_bump", "cycles::bump::1.0")
        _connect_named(bump, "height", images["bump"])
        if normal_map is not None:
            _connect_named(bump, "normal", normal_map)
        _connect_named(principled, "normal", bump)
    elif normal_map is not None:
        _connect_named(principled, "normal", normal_map)

    if "displacement" in images:
        displacement = _node_of_type(
            builder, "cycles_displacement", "cycles::displacement::1.0"
        )
        _connect_named(displacement, "height", images["displacement"])
        terminal = _node_of_type(
            builder, "cycles_displacement_output", "subnetconnector"
        )
        for name, value in (
            ("parmname", "displacement"),
            ("parmlabel", "Displacement"),
            ("parmtype", 25),
            ("connectorkind", 1),
            ("useasparmdefiner", 0),
        ):
            _set_required_parm(terminal, name, value)
        terminal.setInput(0, displacement, 0)

    if hasattr(builder, "layoutChildren"):
        builder.layoutChildren()
    return TextureSetResult(
        channels=tuple(classified),
        node_paths={channel: node.path() for channel, node in images.items()},
    )


def _cycles_builder_for_node(node: Any) -> Any | None:
    current = node
    while current is not None:
        try:
            if shader_nodes.is_material_builder(current):
                return current
        except Exception:
            return None
        current = current.parent() if hasattr(current, "parent") else None
    return None


def import_texture_set_from_context(
    kwargs: dict[str, Any] | None = None,
    *,
    texture_paths: Any | None = None,
    hou_module: Any | None = None,
) -> TextureSetResult:
    """Resolve the selected native builder, choose images, and wire the texture set."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    context = kwargs if isinstance(kwargs, dict) else {}
    candidates = [context.get("node")]
    candidates.extend(context.get("items") or ())
    if hasattr(hou, "selectedNodes"):
        candidates.extend(reversed(tuple(hou.selectedNodes())))
    editor = context.get("editor") or context.get("networkeditor")
    if editor is not None and hasattr(editor, "pwd"):
        candidates.append(editor.pwd())
    builder = next(
        (resolved for node in candidates if (resolved := _cycles_builder_for_node(node)) is not None),
        None,
    )
    if builder is None:
        raise ArtistRefusal("Select a node inside a Cycles Material Builder")

    selected_paths = texture_paths
    if selected_paths is None:
        selected = hou.ui.selectFile(
            title="Select Cycles Texture Set",
            multiple_select=True,
            file_type=hou.fileType.Image,
        )
        if not selected:
            raise ArtistCancelled("No Cycles textures were selected")
        selected_paths = tuple(path for path in selected.split(";") if path.strip())
    result = apply_texture_set(builder, selected_paths)
    if hasattr(hou, "ui") and hasattr(hou.ui, "setStatusMessage"):
        hou.ui.setStatusMessage(
            f"Cycles texture setup: {', '.join(result.channels)}"
        )
    return result


def apply_triplanar_from_context(
    kwargs: dict[str, Any] | None = None,
    *,
    blend: float = 0.2,
    hou_module: Any | None = None,
) -> tuple[str, ...]:
    """Enable Cycles box projection on selected native Image Texture nodes."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    if not 0.0 <= float(blend) <= 1.0:
        raise ArtistRefusal("Cycles triplanar blend must be between 0 and 1")
    context = kwargs if isinstance(kwargs, dict) else {}
    candidates = [context.get("node")]
    candidates.extend(context.get("items") or ())
    if hasattr(hou, "selectedNodes"):
        candidates.extend(hou.selectedNodes())
    textures: list[Any] = []
    for node in candidates:
        if node is None or node in textures:
            continue
        try:
            is_texture = node.type().name() == "cycles::image_texture::1.0"
        except Exception:
            is_texture = False
        if is_texture:
            textures.append(node)
    if not textures:
        raise ArtistRefusal("Select one or more Cycles Image Texture nodes")
    for texture in textures:
        _set_required_parm(texture, "projection", "box")
        _set_required_parm(texture, "projection_blend", float(blend))
    if hasattr(hou, "ui") and hasattr(hou.ui, "setStatusMessage"):
        hou.ui.setStatusMessage(
            f"Enabled Cycles triplanar projection on {len(textures)} texture(s)"
        )
    return tuple(texture.path() for texture in textures)


def _preview_builder_and_node(
    context: dict[str, Any], hou: Any
) -> tuple[Any | None, Any | None]:
    candidates = [context.get("node")]
    candidates.extend(context.get("items") or ())
    if hasattr(hou, "selectedNodes"):
        candidates.extend(reversed(tuple(hou.selectedNodes())))
    selected = next((node for node in candidates if node is not None), None)
    builder = _cycles_builder_for_node(selected)
    if builder is None:
        editor = context.get("editor") or context.get("networkeditor")
        pwd = editor.pwd() if editor is not None and hasattr(editor, "pwd") else None
        builder = _cycles_builder_for_node(pwd)
    return builder, selected


def _restore_preview(builder: Any, hou: Any) -> str:
    output = builder.node("cycles_material_output")
    if output is None:
        raise ArtistRefusal(f"{builder.path()} has no Cycles Material Output")
    original_path = builder.userData(PREVIEW_ORIGINAL_PATH)
    original = hou.node(original_path) if original_path and hasattr(hou, "node") else None
    if original is None:
        raise ArtistRefusal(
            "The original Cycles preview connection no longer exists; connect a surface manually"
        )
    _connect_named(output, "Closure1", original)
    preview = builder.node(PREVIEW_NODE_NAME)
    if preview is not None:
        preview.destroy()
    for key in (PREVIEW_ORIGINAL_PATH, PREVIEW_ACTIVE_PATH):
        if hasattr(builder, "destroyUserData"):
            builder.destroyUserData(key)
    return "restored"


def toggle_preview_from_context(
    kwargs: dict[str, Any] | None = None,
    *,
    hou_module: Any | None = None,
) -> str:
    """Preview a selected Cycles shader/texture, or restore the original surface."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    context = kwargs if isinstance(kwargs, dict) else {}
    builder, selected = _preview_builder_and_node(context, hou)
    if builder is None:
        raise ArtistRefusal("Open a Cycles Material Builder and select a node to preview")
    active_path = builder.userData(PREVIEW_ACTIVE_PATH)
    if selected is None or (active_path and selected.path() == active_path):
        state = _restore_preview(builder, hou)
    else:
        output = builder.node("cycles_material_output")
        if output is None:
            raise ArtistRefusal(f"{builder.path()} has no Cycles Material Output")
        closure_index = tuple(output.inputNames()).index("Closure1")
        inputs = tuple(output.inputs()) if hasattr(output, "inputs") else ()
        current = inputs[closure_index] if closure_index < len(inputs) else None
        if not active_path:
            if current is None:
                raise ArtistRefusal("Cycles Material Output has no surface to restore")
            builder.setUserData(PREVIEW_ORIGINAL_PATH, current.path())

        selected_type = selected.type().name()
        if selected_type == "cycles::image_texture::1.0":
            preview = _node_of_type(
                builder, PREVIEW_NODE_NAME, "cycles::emission::1.0"
            )
            _connect_named(preview, "color", selected)
            _set_required_parm(preview, "strength", 1.0)
            preview_surface = preview
        else:
            if selected is output or selected_type == "cycles::material_output::1.0":
                raise ArtistRefusal("Select a Cycles surface shader or Image Texture to preview")
            output_types = tuple(selected.outputDataTypes()) if hasattr(selected, "outputDataTypes") else ()
            if output_types and "surface" not in output_types:
                raise ArtistRefusal("Select a Cycles surface shader or Image Texture to preview")
            preview_surface = selected
        _connect_named(output, "Closure1", preview_surface)
        builder.setUserData(PREVIEW_ACTIVE_PATH, selected.path())
        state = "preview"
    if hasattr(hou, "ui") and hasattr(hou.ui, "setStatusMessage"):
        hou.ui.setStatusMessage(f"Cycles material preview: {state}")
    return state


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _eval(node: Any, name: str, default: Any = "") -> Any:
    parm = node.parm(name) if hasattr(node, "parm") else None
    return parm.eval() if parm is not None else default


def _eval_string(node: Any, name: str, default: str = "") -> str:
    parm = node.parm(name) if hasattr(node, "parm") else None
    if parm is None:
        return default
    if hasattr(parm, "evalAsString"):
        return str(parm.evalAsString())
    return str(parm.eval())


def create_material_for_node(
    node: Any,
    *,
    focus: bool = True,
    hou_module: Any | None = None,
) -> material_workflow.MaterialCreateResult:
    """Create/reuse the MAT material selected by a Quick Material SOP."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    result = material_workflow.create_material(
        material_workflow.MaterialCreateRequest(
            name=_eval_string(node, "material_name", "Cycles Material"),
            location="mat",
            material_type=_eval_string(node, "material_type", "surface"),
            assign=False,
            take_me_to_material=focus,
        ),
        hou_module=hou,
    )
    material_path = node.parm("material_path")
    if material_path is None:
        raise RuntimeError(f"{node.path()} has no material_path parameter")
    material_path.set(result.builder_path)
    return result


def take_me_to_material(node: Any, *, hou_module: Any | None = None) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    path = str(_eval(node, "material_path", "")).strip()
    material = hou.node(path) if path else None
    if material is None:
        return create_material_for_node(node, focus=True, hou_module=hou)
    material_workflow.focus_material(hou, material)
    return material


def _button_script(function_name: str) -> str:
    return (
        "from cycles_houdini import quick_material\n"
        f"quick_material.{function_name}(kwargs['node'])\n"
    )


def build_cycles_quick_material_hda(
    output_path: str | Path,
    *,
    hou_module: Any | None = None,
) -> dict[str, str]:
    """Build the package-owned pass-through material-assignment SOP HDA."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    obj = hou.node("/obj")
    if obj is None:
        raise RuntimeError("Houdini /obj context is unavailable")
    geo = obj.node("cycles_quick_material_definition_geo")
    if geo is None:
        geo = obj.createNode("geo", "cycles_quick_material_definition_geo")
    for child in tuple(geo.children()):
        child.destroy()
    source = geo.createNode("subnet", "cycles_quick_material_source")
    material = source.createNode("material", "assign_cycles_material")
    indirect_inputs = tuple(source.indirectInputs()) if hasattr(source, "indirectInputs") else ()
    if not indirect_inputs:
        raise RuntimeError("Houdini did not expose the Quick Material subnet input")
    material.setInput(0, indirect_inputs[0])
    if material.parm("num_materials") is not None:
        material.parm("num_materials").set(1)
    if material.parm("group1") is not None:
        material.parm("group1").set("*")
    shop_path = material.parm("shop_materialpath1")
    if shop_path is None:
        raise RuntimeError("Houdini Material SOP has no shop_materialpath1 parameter")
    shop_path.setExpression('chs("../material_path")', language=hou.exprLanguage.Hscript)
    material.setDisplayFlag(True)
    material.setRenderFlag(True)

    group = source.parmTemplateGroup()
    folder = hou.FolderParmTemplate("cycles_material", "Cycles Material")
    folder.addParmTemplate(
        hou.StringParmTemplate("material_name", "Material Name", 1, default_value=("Cycles Material",))
    )
    folder.addParmTemplate(
        hou.StringParmTemplate("material_path", "Material Path", 1, default_value=("/mat/cycles_material",))
    )
    folder.addParmTemplate(
        hou.MenuParmTemplate(
            "material_type",
            "Material Type",
            ("surface", "glass", "emission", "volume"),
            ("Surface", "Glass", "Emission", "Volume"),
            default_value=0,
        )
    )
    create_button = hou.ButtonParmTemplate("create_material", "Create / Update Material")
    create_button.setScriptCallback(_button_script("create_material_for_node"))
    create_button.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    edit_button = hou.ButtonParmTemplate("take_me_to_material", "Take Me to Material")
    edit_button.setScriptCallback(_button_script("take_me_to_material"))
    edit_button.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    folder.addParmTemplate(create_button)
    folder.addParmTemplate(edit_button)
    group.append(folder)
    source.setParmTemplateGroup(group)

    asset = source.createDigitalAsset(
        name=HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=HDA_LABEL,
        min_num_inputs=1,
        max_num_inputs=1,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = asset.type().definition()
    if definition is None:
        raise RuntimeError("Cycles Quick Material HDA definition was not created")
    definition.setIcon("Cycles_Material.svg")
    definition.setParmTemplateGroup(group)
    return {
        "hda_path": str(output),
        "node_path": asset.path(),
        "type_name": asset.type().name(),
    }


def create_quick_material_node(kwargs: dict[str, Any]) -> Any:
    """Install and create the package-delivered Quick Material SOP."""
    import soptoolutils
    import hou

    path = package_hda_path()
    if not path.is_file():
        raise RuntimeError(f"Cycles Quick Material HDA is missing: {path}")
    hou.hda.installFile(str(path), change_oplibraries_file=False, force_use_assets=True)
    node = soptoolutils.genericTool(kwargs, HDA_TYPE_NAME, node_name="cycles_quick_material")
    if node is None:
        raise RuntimeError("Houdini did not create Cycles Quick Material")
    return node
