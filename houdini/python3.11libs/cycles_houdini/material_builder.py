"""Portable Solaris wrapper for the native Cycles Principled shader."""
from __future__ import annotations

from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any

from cycles_houdini import artist_tools, shader_nodes, solaris_authoring


# This portable wrapper is a LOP; the native builder that owns the name is a
# VOP. Houdini keys node types by category, so both definitions coexist.
HDA_TYPE_NAME = shader_nodes.MATERIAL_BUILDER_TYPE_NAME
HDA_LABEL = "Legacy Solaris Cycles Portable USD Material"
HDA_FILE_NAME = "cycles_material_builder.hda"
HDA_ICON = "Cycles_Material.svg"
HDA_NODE_NAME = "cycles_material_builder"
SHADER_ID = "cycles_principled_bsdf"
CORE_SHADER_IDS = (
    SHADER_ID,
    "cycles_image_texture",
    "cycles_normal_map",
    "cycles_bump",
    "cycles_emission",
    "cycles_mix_closure",
    "cycles_displacement",
    "cycles_principled_volume",
)
DEFAULT_MATERIAL_PATH = "/World/Looks/CyclesPrincipled"
DEFAULT_BINDING_PATH = "/World/geo"


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _authoring_script() -> str:
    return f'''from pxr import Gf, Sdf, UsdShade
node = hou.pwd()
stage = node.editableStage()
material_path = node.parm("material_path").eval()
material = UsdShade.Material.Define(stage, material_path)
shader = UsdShade.Shader.Define(stage, material_path + "/cycles_principled_bsdf")
shader.CreateIdAttr("{SHADER_ID}")
base_color_input = shader.CreateInput("base_color", Sdf.ValueTypeNames.Color3f)
base_color_input.Set(
    Gf.Vec3f(*node.parmTuple("base_color").eval())
)
shader.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(node.parm("metallic").eval())
shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(node.parm("roughness").eval())
shader.CreateInput("ior", Sdf.ValueTypeNames.Float).Set(node.parm("ior").eval())
shader.CreateInput("alpha", Sdf.ValueTypeNames.Float).Set(node.parm("alpha").eval())
shader.CreateInput("transmission_weight", Sdf.ValueTypeNames.Float).Set(
    node.parm("transmission_weight").eval()
)
shader.CreateInput("emission_color", Sdf.ValueTypeNames.Color3f).Set(
    Gf.Vec3f(*node.parmTuple("emission_color").eval())
)
shader.CreateInput("emission_strength", Sdf.ValueTypeNames.Float).Set(
    node.parm("emission_strength").eval()
)
shader.CreateOutput("BSDF", Sdf.ValueTypeNames.Token)

base_texture_file = node.parm("base_texture_file").eval().strip()
if node.parm("use_base_texture").eval() and base_texture_file:
    image = UsdShade.Shader.Define(stage, material_path + "/cycles_image_texture")
    image.CreateIdAttr("cycles_image_texture")
    image.CreateInput("filename", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(base_texture_file))
    image.CreateInput("colorspace", Sdf.ValueTypeNames.String).Set(
        node.parm("base_texture_colorspace").eval()
    )
    image.CreateOutput("Color", Sdf.ValueTypeNames.Color3f)
    image.CreateOutput("Alpha", Sdf.ValueTypeNames.Float)
    base_color_input.ConnectToSource(image.ConnectableAPI(), "Color")

normal_source = None
normal_texture_file = node.parm("normal_texture_file").eval().strip()
if node.parm("use_normal_map").eval() and normal_texture_file:
    normal_image = UsdShade.Shader.Define(stage, material_path + "/cycles_normal_texture")
    normal_image.CreateIdAttr("cycles_image_texture")
    normal_image.CreateInput("filename", Sdf.ValueTypeNames.Asset).Set(
        Sdf.AssetPath(normal_texture_file)
    )
    normal_image.CreateInput("colorspace", Sdf.ValueTypeNames.String).Set("Raw")
    normal_image.CreateOutput("Color", Sdf.ValueTypeNames.Color3f)
    normal_map = UsdShade.Shader.Define(stage, material_path + "/cycles_normal_map")
    normal_map.CreateIdAttr("cycles_normal_map")
    normal_map.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(
        node.parm("normal_strength").eval()
    )
    normal_map.CreateInput("color", Sdf.ValueTypeNames.Color3f).ConnectToSource(
        normal_image.ConnectableAPI(), "Color"
    )
    normal_map.CreateOutput("Normal", Sdf.ValueTypeNames.Normal3f)
    normal_source = (normal_map, "Normal")

if node.parm("use_bump").eval():
    bump = UsdShade.Shader.Define(stage, material_path + "/cycles_bump")
    bump.CreateIdAttr("cycles_bump")
    bump.CreateInput("height", Sdf.ValueTypeNames.Float).Set(node.parm("bump_height").eval())
    bump.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(node.parm("bump_strength").eval())
    bump.CreateInput("distance", Sdf.ValueTypeNames.Float).Set(node.parm("bump_distance").eval())
    if normal_source:
        bump.CreateInput("normal", Sdf.ValueTypeNames.Normal3f).ConnectToSource(
            normal_source[0].ConnectableAPI(), normal_source[1]
        )
    bump.CreateOutput("Normal", Sdf.ValueTypeNames.Normal3f)
    normal_source = (bump, "Normal")

if normal_source:
    shader.CreateInput("normal", Sdf.ValueTypeNames.Normal3f).ConnectToSource(
        normal_source[0].ConnectableAPI(), normal_source[1]
    )

surface_source = (shader, "BSDF")
if node.parm("use_emission_shader").eval():
    emission = UsdShade.Shader.Define(stage, material_path + "/cycles_emission")
    emission.CreateIdAttr("cycles_emission")
    emission.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set(
        Gf.Vec3f(*node.parmTuple("emission_shader_color").eval())
    )
    emission.CreateInput("strength", Sdf.ValueTypeNames.Float).Set(
        node.parm("emission_shader_strength").eval()
    )
    emission.CreateOutput("Emission", Sdf.ValueTypeNames.Token)
    mix = UsdShade.Shader.Define(stage, material_path + "/cycles_mix_closure")
    mix.CreateIdAttr("cycles_mix_closure")
    mix.CreateInput("fac", Sdf.ValueTypeNames.Float).Set(node.parm("emission_mix").eval())
    mix.CreateInput("Closure1", Sdf.ValueTypeNames.Token).ConnectToSource(
        shader.ConnectableAPI(), "BSDF"
    )
    mix.CreateInput("Closure2", Sdf.ValueTypeNames.Token).ConnectToSource(
        emission.ConnectableAPI(), "Emission"
    )
    mix.CreateOutput("Closure", Sdf.ValueTypeNames.Token)
    surface_source = (mix, "Closure")

material.CreateSurfaceOutput().ConnectToSource(
    surface_source[0].ConnectableAPI(), surface_source[1]
)

if node.parm("use_displacement").eval():
    displacement = UsdShade.Shader.Define(stage, material_path + "/cycles_displacement")
    displacement.CreateIdAttr("cycles_displacement")
    displacement.CreateInput("Height", Sdf.ValueTypeNames.Float).Set(
        node.parm("displacement_height").eval()
    )
    displacement.CreateInput("Midlevel", Sdf.ValueTypeNames.Float).Set(
        node.parm("displacement_midlevel").eval()
    )
    displacement.CreateInput("Scale", Sdf.ValueTypeNames.Float).Set(
        node.parm("displacement_scale").eval()
    )
    displacement.CreateOutput("Displacement", Sdf.ValueTypeNames.Vector3f)
    material.CreateDisplacementOutput().ConnectToSource(
        displacement.ConnectableAPI(), "Displacement"
    )

if node.parm("use_volume").eval():
    volume = UsdShade.Shader.Define(stage, material_path + "/cycles_principled_volume")
    volume.CreateIdAttr("cycles_principled_volume")
    volume.CreateInput("density_attribute", Sdf.ValueTypeNames.String).Set(
        node.parm("density_attribute").eval()
    )
    volume.CreateInput("color_attribute", Sdf.ValueTypeNames.String).Set(
        node.parm("color_attribute").eval()
    )
    volume.CreateInput("temperature_attribute", Sdf.ValueTypeNames.String).Set(
        node.parm("temperature_attribute").eval()
    )
    volume.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set(
        Gf.Vec3f(*node.parmTuple("volume_color").eval())
    )
    volume.CreateInput("density", Sdf.ValueTypeNames.Float).Set(node.parm("volume_density").eval())
    volume.CreateInput("anisotropy", Sdf.ValueTypeNames.Float).Set(
        node.parm("volume_anisotropy").eval()
    )
    volume.CreateInput("emission_color", Sdf.ValueTypeNames.Color3f).Set(
        Gf.Vec3f(*node.parmTuple("volume_emission_color").eval())
    )
    volume.CreateInput("emission_strength", Sdf.ValueTypeNames.Float).Set(
        node.parm("volume_emission_strength").eval()
    )
    volume.CreateInput("temperature", Sdf.ValueTypeNames.Float).Set(
        node.parm("volume_temperature").eval()
    )
    volume.CreateOutput("Volume", Sdf.ValueTypeNames.Token)
    material.CreateVolumeOutput().ConnectToSource(volume.ConnectableAPI(), "Volume")

binding_path = node.parm("binding_prim_path").eval().strip()
bound_prim = stage.GetPrimAtPath(binding_path) if binding_path else None
if bound_prim:
    UsdShade.MaterialBindingAPI(bound_prim).Bind(material)
'''


def _parameter_group(hou: Any) -> Any:
    group = hou.ParmTemplateGroup()
    group.append(
        hou.FolderParmTemplate(
            "cycles_material",
            "Material",
            (
                hou.StringParmTemplate(
                    "material_path",
                    "Material Path",
                    1,
                    default_value=(DEFAULT_MATERIAL_PATH,),
                ),
                hou.StringParmTemplate(
                    "binding_prim_path",
                    "Bind To Primitive",
                    1,
                    default_value=(DEFAULT_BINDING_PATH,),
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_surface",
            "Principled Surface",
            (
                hou.FloatParmTemplate(
                    "base_color",
                    "Base Color",
                    3,
                    default_value=(0.8, 0.8, 0.8),
                ),
                hou.FloatParmTemplate(
                    "metallic",
                    "Metallic",
                    1,
                    default_value=(0.0,),
                    min=0.0,
                    max=1.0,
                    min_is_strict=True,
                    max_is_strict=True,
                ),
                hou.FloatParmTemplate(
                    "roughness",
                    "Roughness",
                    1,
                    default_value=(0.5,),
                    min=0.0,
                    max=1.0,
                    min_is_strict=True,
                    max_is_strict=True,
                ),
                hou.FloatParmTemplate(
                    "ior",
                    "IOR",
                    1,
                    default_value=(1.5,),
                    min=1.0,
                    min_is_strict=True,
                ),
                hou.FloatParmTemplate(
                    "alpha",
                    "Alpha",
                    1,
                    default_value=(1.0,),
                    min=0.0,
                    max=1.0,
                    min_is_strict=True,
                    max_is_strict=True,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_transmission",
            "Transmission",
            (
                hou.FloatParmTemplate(
                    "transmission_weight",
                    "Weight",
                    1,
                    default_value=(0.0,),
                    min=0.0,
                    max=1.0,
                    min_is_strict=True,
                    max_is_strict=True,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_principled_emission",
            "Principled Emission",
            (
                hou.FloatParmTemplate(
                    "emission_color",
                    "Color",
                    3,
                    default_value=(1.0, 1.0, 1.0),
                ),
                hou.FloatParmTemplate(
                    "emission_strength",
                    "Strength",
                    1,
                    default_value=(0.0,),
                    min=0.0,
                    min_is_strict=True,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_texture",
            "Image Texture",
            (
                hou.ToggleParmTemplate(
                    "use_base_texture",
                    "Use Base Color Texture",
                    default_value=False,
                ),
                hou.StringParmTemplate(
                    "base_texture_file",
                    "Image File",
                    1,
                    string_type=hou.stringParmType.FileReference,
                ),
                hou.StringParmTemplate(
                    "base_texture_colorspace",
                    "Color Space",
                    1,
                    default_value=("sRGB",),
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_normal_bump",
            "Normal / Bump",
            (
                hou.ToggleParmTemplate("use_normal_map", "Use Normal Map", default_value=False),
                hou.StringParmTemplate(
                    "normal_texture_file",
                    "Normal Image",
                    1,
                    string_type=hou.stringParmType.FileReference,
                ),
                hou.FloatParmTemplate(
                    "normal_strength",
                    "Normal Strength",
                    1,
                    default_value=(1.0,),
                    min=0.0,
                    min_is_strict=True,
                ),
                hou.ToggleParmTemplate("use_bump", "Use Bump", default_value=False),
                hou.FloatParmTemplate(
                    "bump_height",
                    "Bump Height",
                    1,
                    default_value=(0.5,),
                ),
                hou.FloatParmTemplate(
                    "bump_strength",
                    "Bump Strength",
                    1,
                    default_value=(1.0,),
                    min=0.0,
                    min_is_strict=True,
                ),
                hou.FloatParmTemplate(
                    "bump_distance",
                    "Bump Distance",
                    1,
                    default_value=(0.1,),
                    min=0.0,
                    min_is_strict=True,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_emission_shader",
            "Emission / Mix Shader",
            (
                hou.ToggleParmTemplate(
                    "use_emission_shader",
                    "Use Emission Shader",
                    default_value=False,
                ),
                hou.FloatParmTemplate(
                    "emission_shader_color",
                    "Emission Color",
                    3,
                    default_value=(1.0, 1.0, 1.0),
                ),
                hou.FloatParmTemplate(
                    "emission_shader_strength",
                    "Emission Strength",
                    1,
                    default_value=(1.0,),
                    min=0.0,
                    min_is_strict=True,
                ),
                hou.FloatParmTemplate(
                    "emission_mix",
                    "Mix",
                    1,
                    default_value=(0.5,),
                    min=0.0,
                    max=1.0,
                    min_is_strict=True,
                    max_is_strict=True,
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_displacement",
            "Displacement",
            (
                hou.ToggleParmTemplate(
                    "use_displacement",
                    "Use True Displacement",
                    default_value=False,
                ),
                hou.FloatParmTemplate(
                    "displacement_height",
                    "Height",
                    1,
                    default_value=(0.5,),
                ),
                hou.FloatParmTemplate(
                    "displacement_midlevel",
                    "Midlevel",
                    1,
                    default_value=(0.5,),
                ),
                hou.FloatParmTemplate(
                    "displacement_scale",
                    "Scale",
                    1,
                    default_value=(0.1,),
                ),
            ),
        )
    )
    group.append(
        hou.FolderParmTemplate(
            "cycles_volume",
            "Principled Volume",
            (
                hou.ToggleParmTemplate("use_volume", "Use Volume", default_value=False),
                hou.StringParmTemplate(
                    "density_attribute",
                    "Density Attribute",
                    1,
                    default_value=("density",),
                ),
                hou.StringParmTemplate(
                    "color_attribute",
                    "Color Attribute",
                    1,
                    default_value=("color",),
                ),
                hou.StringParmTemplate(
                    "temperature_attribute",
                    "Temperature Attribute",
                    1,
                    default_value=("temperature",),
                ),
                hou.FloatParmTemplate(
                    "volume_color",
                    "Color",
                    3,
                    default_value=(0.5, 0.5, 0.5),
                ),
                hou.FloatParmTemplate(
                    "volume_density",
                    "Density",
                    1,
                    default_value=(1.0,),
                    min=0.0,
                    min_is_strict=True,
                ),
                hou.FloatParmTemplate(
                    "volume_anisotropy",
                    "Anisotropy",
                    1,
                    default_value=(0.0,),
                    min=-1.0,
                    max=1.0,
                ),
                hou.FloatParmTemplate(
                    "volume_emission_color",
                    "Emission Color",
                    3,
                    default_value=(1.0, 1.0, 1.0),
                ),
                hou.FloatParmTemplate(
                    "volume_emission_strength",
                    "Emission Strength",
                    1,
                    default_value=(0.0,),
                    min=0.0,
                    min_is_strict=True,
                ),
                hou.FloatParmTemplate(
                    "volume_temperature",
                    "Temperature",
                    1,
                    default_value=(1000.0,),
                    min=0.0,
                    min_is_strict=True,
                ),
            ),
        )
    )
    return group


def build_cycles_material_builder_hda(
    output_path: str | Path,
    *,
    hou_module: Any | None = None,
) -> dict[str, str]:
    """Build the versioned portable USD Cycles material HDA."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    stage = solaris_authoring.ensure_stage(hou)
    source = stage.node("cycles_material_builder_source")
    if source is not None:
        source.destroy()
    source = stage.createNode("pythonscript", "cycles_material_builder_source")
    source.parm("python").set(_authoring_script())
    parm_group = _parameter_group(hou)
    source.setParmTemplateGroup(parm_group)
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
    if definition is not None:
        definition.setParmTemplateGroup(parm_group)
        definition.setIcon(HDA_ICON)
    return {
        "hda_path": str(output),
        "node_path": hda_node.path(),
        "type_name": hda_node.type().name(),
        "definition_path": definition.libraryFilePath() if definition is not None else "",
    }


def create_cycles_material_builder_node(
    *,
    hda_path: str | Path | None = None,
    hou_module: Any | None = None,
    node_name: str = HDA_NODE_NAME,
    show_message: bool = True,
) -> Any:
    """Install and create/reuse the portable USD Cycles material wrapper."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    resolved = Path(hda_path) if hda_path is not None else package_hda_path()
    if not resolved.is_file():
        raise RuntimeError(f"{HDA_LABEL} HDA is missing: {resolved}")
    hou.hda.installFile(str(resolved), change_oplibraries_file=False, force_use_assets=True)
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
        hou.ui.displayMessage(f"{HDA_LABEL}: {node.path()}")
    return node
