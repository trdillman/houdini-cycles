"""HDA helpers for package-delivered Cycles Solaris setup assets."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from cycles_houdini import artist_tools, solaris_authoring
from cycles_houdini.render_controls_panel import (
    CameraControlsValues,
    LIGHT_TYPE_TOKENS,
    LightControlsValues,
    MaterialControlsValues,
    RenderControlsValues,
)


HDA_TYPE_NAME = "cycles::lookdev_stage::1.0"
HDA_LABEL = "Legacy Solaris Cycles Lookdev Stage"
HDA_FILE_NAME = "cycles_lookdev_stage.hda"
HDA_PREVIEW_PRIM_PATH = "/World/cycles_preview_cube"
NATIVE_SOP_GALLERY_HDA_TYPE_NAME = "cycles::native_sop_gallery::1.0"
NATIVE_SOP_GALLERY_HDA_LABEL = "Legacy Solaris Cycles Native SOP Gallery"
NATIVE_SOP_GALLERY_HDA_FILE_NAME = "cycles_native_sop_gallery.hda"
GLASS_MATERIAL_HDA_TYPE_NAME = "cycles::glass_material::1.0"
GLASS_MATERIAL_HDA_LABEL = "Legacy Solaris Cycles Glass Material"
GLASS_MATERIAL_HDA_FILE_NAME = "cycles_glass_material.hda"
GLASS_MATERIAL_SHADER_ID = "cycles_glass_bsdf"
GLASS_MATERIAL_DEFAULT_PATH = "/World/Looks/CyclesGlass"
GLASS_MATERIAL_DEFAULT_BINDING = "/World/CurvedNativeGlassWitness"
NATIVE_SOP_GALLERY_CAMERA_PRIM = "/cyclesDemo/cameras/gallery_camera"
NATIVE_SOP_GALLERY_LIGHT_PRIM = "/cyclesDemo/lights/gallery_key"
NATIVE_SOP_GALLERY_LIGHT_COLOR = (1.0, 0.92, 0.82)
NATIVE_SOP_GALLERY_SPHERE_EMISSION = (0.18, 0.12, 0.0)
HDA_PARAMETER_NAMES = (
    "output_path",
    "width",
    "height",
    "sample_count",
    "camera_prim_path",
    "camera_projection",
    "camera_tx",
    "camera_ty",
    "camera_tz",
    "camera_rx",
    "camera_ry",
    "camera_rz",
    "focal_length",
    "horizontal_aperture",
    "focus_distance",
    "f_stop",
    "camera_exposure",
    "clipping_near",
    "clipping_far",
    "light_type",
    "light_prim_path",
    "light_intensity",
    "light_exposure",
    "light_angle",
    "light_radius",
    "dome_texture_file",
    "light_color_r",
    "light_color_g",
    "light_color_b",
    "material_path",
    "material_target",
    "material_color_r",
    "material_color_g",
    "material_color_b",
    "material_emissive_r",
    "material_emissive_g",
    "material_emissive_b",
    "material_roughness",
    "material_metallic",
    "material_opacity",
)
NATIVE_SOP_GALLERY_HDA_PARAMETER_NAMES = (
    "gallery_output_path",
    "gallery_width",
    "gallery_height",
    "gallery_sample_count",
    "gallery_camera_prim_path",
    "gallery_camera_tx",
    "gallery_camera_ty",
    "gallery_camera_tz",
    "gallery_camera_rx",
    "gallery_camera_ry",
    "gallery_camera_rz",
    "gallery_camera_focal_length",
    "gallery_light_prim_path",
    "gallery_light_intensity",
    "gallery_light_exposure",
    "gallery_light_angle",
    "gallery_light_color_r",
    "gallery_light_color_g",
    "gallery_light_color_b",
    "gallery_sphere_emissive_r",
    "gallery_sphere_emissive_g",
    "gallery_sphere_emissive_b",
)


def _parm(node: Any, name: str) -> Any | None:
    return node.parm(name) if node is not None else None


def _set_parm_if_exists(node: Any, name: str, value: Any) -> bool:
    parm = _parm(node, name)
    if parm is None:
        return False
    if hasattr(parm, "deleteAllKeyframes"):
        parm.deleteAllKeyframes()
    parm.set(value)
    return True


def _set_parm_expression_if_exists(node: Any, name: str, expression: str) -> bool:
    parm = _parm(node, name)
    if parm is None or not hasattr(parm, "setExpression"):
        return False
    try:
        if hasattr(parm, "deleteAllKeyframes"):
            parm.deleteAllKeyframes()
        parm.setExpression(expression)
    except Exception:
        return False
    return True


def _set_parm_tuple_if_exists(node: Any, name: str, value: tuple[Any, ...]) -> bool:
    parm_tuple = node.parmTuple(name) if node is not None and hasattr(node, "parmTuple") else None
    if parm_tuple is None:
        return False
    if hasattr(parm_tuple, "deleteAllKeyframes"):
        parm_tuple.deleteAllKeyframes()
    try:
        parm_tuple.set(value)
    except Exception:
        return False
    return True


def _set_parm_tuple_expression_if_exists(node: Any, name: str, expression: tuple[str, str]) -> bool:
    parm_tuple = node.parmTuple(name) if node is not None and hasattr(node, "parmTuple") else None
    if parm_tuple is None or not hasattr(parm_tuple, "setExpression"):
        return False
    if hasattr(parm_tuple, "deleteAllKeyframes"):
        parm_tuple.deleteAllKeyframes()
    try:
        parm_tuple.setExpression(expression)
    except Exception:
        return False
    return True


def _set_resolution_if_exists(node: Any, width: int, height: int) -> None:
    _set_parm_tuple_if_exists(node, "resolution", (int(width), int(height)))
    for name, value in (("resolution1", int(width)), ("resolution2", int(height))):
        try:
            _set_parm_if_exists(node, name, value)
        except Exception:
            pass


def _set_resolution_expression_if_exists(node: Any, width_expr: str, height_expr: str) -> None:
    _set_parm_tuple_expression_if_exists(node, "resolution", (width_expr, height_expr))
    _set_parm_expression_if_exists(node, "resolution1", width_expr)
    _set_parm_expression_if_exists(node, "resolution2", height_expr)


def _set_input_if_exists(node: Any, input_index: int, input_node: Any) -> bool:
    if node is None or input_node is None or not hasattr(node, "setInput"):
        return False
    node.setInput(input_index, input_node)
    return True


def _find_or_create(parent: Any, type_name: str, node_name: str) -> Any:
    existing = parent.node(node_name) if hasattr(parent, "node") else None
    if existing is not None:
        return existing
    return parent.createNode(type_name, node_name)


def _normalized_light_type(value: str) -> str:
    return value if value in LIGHT_TYPE_TOKENS else "distant"


def _find_or_create_light(parent: Any, light: LightControlsValues) -> tuple[Any, str]:
    light_type = _normalized_light_type(light.light_type)
    if light_type == "sphere":
        return _find_or_create(parent, "light", "cycles_sphere_light"), light_type
    if light_type == "dome":
        return _find_or_create(parent, "domelight", "cycles_dome_light"), light_type
    return _find_or_create(parent, "distantlight", "cycles_key_light"), "distant"


def _render_var_node_name(aov_name: str) -> str:
    return artist_tools.DEFAULT_RENDER_VAR_NODE_NAME if aov_name == "color" else f"cycles_render_var_{aov_name}"


def _render_var_prim_path(aov_name: str) -> str:
    return artist_tools.DEFAULT_RENDER_VAR_PRIM_PATH if aov_name == "color" else f"/Render/Products/Vars/{aov_name}"


def _normalized_render_var_names(aov_names: tuple[str, ...] | None) -> list[str]:
    requested = list(aov_names or ("beauty",))
    normalized: list[str] = []
    for raw_name in requested:
        name = str(raw_name).strip().lower()
        if name == "beauty":
            name = "color"
        if name not in artist_tools.RENDER_VAR_SPECS or name in normalized:
            continue
        normalized.append(name)
    return normalized or ["color"]


def _configure_render_var(node: Any, aov_name: str) -> str:
    prim_path = _render_var_prim_path(aov_name)
    spec = artist_tools.RENDER_VAR_SPECS[aov_name]
    _set_parm_if_exists(node, "primpath", prim_path)
    _set_parm_if_exists(node, "dataType", spec["data_type"])
    _set_parm_if_exists(node, "sourceName", spec["source_name"])
    _set_parm_if_exists(node, "sourceType", "raw")
    _set_parm_if_exists(node, "xn__driverparametersaovformat_control_tubkd", "set")
    _set_parm_if_exists(node, "xn__driverparametersaovformat_shbkd", spec["data_type"])
    _set_parm_if_exists(node, "xn__driverparametersaovkarmafilter_control_y2bkdf", "set")
    _set_parm_if_exists(node, "xn__driverparametersaovkarmafilter_xpbkdf", "")
    _set_parm_if_exists(node, "xn__driverparametersaovname_jebkd", spec["aov_name"])
    return prim_path


def install_lookdev_hda_controls(node: Any, hou_module: Any) -> None:
    """Install artist-facing controls on the Cycles Lookdev Stage HDA source node."""
    render = RenderControlsValues(sample_count=64)
    camera = CameraControlsValues()
    light = LightControlsValues()
    material = MaterialControlsValues(target_prim_pattern=HDA_PREVIEW_PRIM_PATH)

    folder = hou_module.FolderParmTemplate(
        "cycles_controls",
        "Cycles Controls",
        (
            hou_module.StringParmTemplate("output_path", "Output EXR", 1, (render.output_path,)),
            hou_module.IntParmTemplate("width", "Width", 1, (int(render.width),)),
            hou_module.IntParmTemplate("height", "Height", 1, (int(render.height),)),
            hou_module.IntParmTemplate("sample_count", "Samples", 1, (int(render.sample_count or 64),)),
            hou_module.StringParmTemplate("camera_prim_path", "Camera Prim", 1, (camera.prim_path,)),
            hou_module.MenuParmTemplate(
                "camera_projection",
                "Camera Projection",
                ("perspective", "orthographic"),
                ("Perspective", "Orthographic"),
                default_value=0 if camera.projection == "perspective" else 1,
            ),
            hou_module.FloatParmTemplate("camera_tx", "Camera X", 1, (float(camera.translate[0]),)),
            hou_module.FloatParmTemplate("camera_ty", "Camera Y", 1, (float(camera.translate[1]),)),
            hou_module.FloatParmTemplate("camera_tz", "Camera Z", 1, (float(camera.translate[2]),)),
            hou_module.FloatParmTemplate("camera_rx", "Camera RX", 1, (float(camera.rotate[0]),)),
            hou_module.FloatParmTemplate("camera_ry", "Camera RY", 1, (float(camera.rotate[1]),)),
            hou_module.FloatParmTemplate("camera_rz", "Camera RZ", 1, (float(camera.rotate[2]),)),
            hou_module.FloatParmTemplate("focal_length", "Focal Length", 1, (float(camera.focal_length),)),
            hou_module.FloatParmTemplate(
                "horizontal_aperture",
                "Horizontal Aperture",
                1,
                (float(camera.horizontal_aperture),),
            ),
            hou_module.FloatParmTemplate("focus_distance", "Focus Distance", 1, (float(camera.focus_distance),)),
            hou_module.FloatParmTemplate("f_stop", "F-stop", 1, (float(camera.f_stop),)),
            hou_module.FloatParmTemplate("camera_exposure", "Camera Exposure", 1, (float(camera.exposure),)),
            hou_module.FloatParmTemplate("clipping_near", "Clip Near", 1, (float(camera.clipping_near),)),
            hou_module.FloatParmTemplate("clipping_far", "Clip Far", 1, (float(camera.clipping_far),)),
            hou_module.MenuParmTemplate(
                "light_type",
                "Light Type",
                ("distant", "sphere", "dome"),
                ("Distant", "Sphere", "Dome"),
                default_value=("distant", "sphere", "dome").index(_normalized_light_type(light.light_type)),
            ),
            hou_module.StringParmTemplate("light_prim_path", "Light Prim", 1, (light.prim_path,)),
            hou_module.FloatParmTemplate("light_intensity", "Light Intensity", 1, (float(light.intensity),)),
            hou_module.FloatParmTemplate("light_exposure", "Light Exposure", 1, (float(light.exposure),)),
            hou_module.FloatParmTemplate("light_angle", "Light Angle", 1, (float(light.angle),)),
            hou_module.FloatParmTemplate("light_radius", "Light Radius", 1, (float(light.radius),)),
            hou_module.StringParmTemplate("dome_texture_file", "Dome Texture File", 1, (light.texture_file,)),
            hou_module.FloatParmTemplate("light_color_r", "Light Color R", 1, (float(light.color[0]),)),
            hou_module.FloatParmTemplate("light_color_g", "Light Color G", 1, (float(light.color[1]),)),
            hou_module.FloatParmTemplate("light_color_b", "Light Color B", 1, (float(light.color[2]),)),
            hou_module.StringParmTemplate("material_path", "Material Path", 1, (material.material_path,)),
            hou_module.StringParmTemplate("material_target", "Material Target", 1, (material.target_prim_pattern,)),
            hou_module.FloatParmTemplate(
                "material_color_r",
                "Material Color R",
                1,
                (float(material.diffuse_color[0]),),
            ),
            hou_module.FloatParmTemplate(
                "material_color_g",
                "Material Color G",
                1,
                (float(material.diffuse_color[1]),),
            ),
            hou_module.FloatParmTemplate(
                "material_color_b",
                "Material Color B",
                1,
                (float(material.diffuse_color[2]),),
            ),
            hou_module.FloatParmTemplate(
                "material_emissive_r",
                "Emission R",
                1,
                (float(material.emissive_color[0]),),
            ),
            hou_module.FloatParmTemplate(
                "material_emissive_g",
                "Emission G",
                1,
                (float(material.emissive_color[1]),),
            ),
            hou_module.FloatParmTemplate(
                "material_emissive_b",
                "Emission B",
                1,
                (float(material.emissive_color[2]),),
            ),
            hou_module.FloatParmTemplate("material_roughness", "Roughness", 1, (float(material.roughness),)),
            hou_module.FloatParmTemplate("material_metallic", "Metallic", 1, (float(material.metallic),)),
            hou_module.FloatParmTemplate("material_opacity", "Opacity", 1, (float(material.opacity),)),
        ),
    )
    group = node.parmTemplateGroup()
    for parm_name in HDA_PARAMETER_NAMES:
        existing = group.find(parm_name)
        if existing is not None:
            group.remove(existing)
    group.append(folder)
    node.setParmTemplateGroup(group)


def install_native_sop_gallery_hda_controls(node: Any, hou_module: Any) -> None:
    """Install top-level controls on the native Houdini SOP gallery HDA."""
    folder = hou_module.FolderParmTemplate(
        "cycles_native_sop_gallery_controls",
        "Cycles Native SOP Gallery",
        (
            hou_module.StringParmTemplate(
                "gallery_output_path",
                "Output EXR",
                1,
                (artist_tools.DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,),
            ),
            hou_module.IntParmTemplate("gallery_width", "Width", 1, (int(artist_tools.DEFAULT_RESOLUTION[0]),)),
            hou_module.IntParmTemplate("gallery_height", "Height", 1, (int(artist_tools.DEFAULT_RESOLUTION[1]),)),
            hou_module.IntParmTemplate("gallery_sample_count", "Samples", 1, (64,)),
            hou_module.StringParmTemplate(
                "gallery_camera_prim_path",
                "Camera Prim",
                1,
                (NATIVE_SOP_GALLERY_CAMERA_PRIM,),
            ),
            hou_module.FloatParmTemplate("gallery_camera_tx", "Camera X", 1, (0.0,)),
            hou_module.FloatParmTemplate("gallery_camera_ty", "Camera Y", 1, (1.55,)),
            hou_module.FloatParmTemplate("gallery_camera_tz", "Camera Z", 1, (10.75,)),
            hou_module.FloatParmTemplate("gallery_camera_rx", "Camera RX", 1, (-6.0,)),
            hou_module.FloatParmTemplate("gallery_camera_ry", "Camera RY", 1, (0.0,)),
            hou_module.FloatParmTemplate("gallery_camera_rz", "Camera RZ", 1, (0.0,)),
            hou_module.FloatParmTemplate("gallery_camera_focal_length", "Focal Length", 1, (30.0,)),
            hou_module.StringParmTemplate(
                "gallery_light_prim_path",
                "Distant Light Prim",
                1,
                (NATIVE_SOP_GALLERY_LIGHT_PRIM,),
            ),
            hou_module.FloatParmTemplate("gallery_light_intensity", "Light Intensity", 1, (0.8,)),
            hou_module.FloatParmTemplate("gallery_light_exposure", "Light Exposure", 1, (0.0,)),
            hou_module.FloatParmTemplate("gallery_light_angle", "Light Angle", 1, (0.53,)),
            hou_module.FloatParmTemplate("gallery_light_color_r", "Light Color R", 1, (NATIVE_SOP_GALLERY_LIGHT_COLOR[0],)),
            hou_module.FloatParmTemplate("gallery_light_color_g", "Light Color G", 1, (NATIVE_SOP_GALLERY_LIGHT_COLOR[1],)),
            hou_module.FloatParmTemplate("gallery_light_color_b", "Light Color B", 1, (NATIVE_SOP_GALLERY_LIGHT_COLOR[2],)),
            hou_module.FloatParmTemplate("gallery_sphere_emissive_r", "Sphere Emission R", 1, (NATIVE_SOP_GALLERY_SPHERE_EMISSION[0],)),
            hou_module.FloatParmTemplate("gallery_sphere_emissive_g", "Sphere Emission G", 1, (NATIVE_SOP_GALLERY_SPHERE_EMISSION[1],)),
            hou_module.FloatParmTemplate("gallery_sphere_emissive_b", "Sphere Emission B", 1, (NATIVE_SOP_GALLERY_SPHERE_EMISSION[2],)),
        ),
    )
    group = node.parmTemplateGroup()
    for parm_name in NATIVE_SOP_GALLERY_HDA_PARAMETER_NAMES:
        existing = group.find(parm_name)
        if existing is not None:
            group.remove(existing)
    group.append(folder)
    node.setParmTemplateGroup(group)


def apply_native_sop_gallery_hda_control_bindings(node: Any) -> None:
    """Bind internal gallery nodes to the HDA's top-level artist controls."""
    render_node = node.node(artist_tools.DEFAULT_NODE_NAME) if hasattr(node, "node") else None
    settings_node = node.node(artist_tools.DEFAULT_RENDER_SETTINGS_NODE_NAME) if hasattr(node, "node") else None
    camera_node = node.node("cycles_gallery_camera") if hasattr(node, "node") else None
    light_node = node.node("cycles_gallery_key_light") if hasattr(node, "node") else None
    matlib_node = node.node("cycles_gallery_material_library") if hasattr(node, "node") else None
    sphere_shader = matlib_node.node("GallerySpherePreviewSurface") if matlib_node is not None else None

    _set_parm_expression_if_exists(render_node, "outputimage", 'chs("../gallery_output_path")')
    _set_parm_expression_if_exists(render_node, "res_user1", 'ch("../gallery_width")')
    _set_parm_expression_if_exists(render_node, "res_user2", 'ch("../gallery_height")')
    _set_parm_expression_if_exists(settings_node, "sample_count", 'ch("../gallery_sample_count")')

    _set_parm_expression_if_exists(camera_node, "primpath", 'chs("../gallery_camera_prim_path")')
    for parm_name, control_name in (
        ("tx", "gallery_camera_tx"),
        ("ty", "gallery_camera_ty"),
        ("tz", "gallery_camera_tz"),
        ("rx", "gallery_camera_rx"),
        ("ry", "gallery_camera_ry"),
        ("rz", "gallery_camera_rz"),
    ):
        _set_parm_expression_if_exists(camera_node, parm_name, f'ch("../{control_name}")')
    _set_parm_if_exists(camera_node, "focalLength_control", "set")
    _set_parm_expression_if_exists(camera_node, "focalLength", 'ch("../gallery_camera_focal_length")')

    _set_parm_expression_if_exists(light_node, "primpath", 'chs("../gallery_light_prim_path")')
    _set_parm_if_exists(light_node, "xn__inputsintensity_control_jeb", "set")
    _set_parm_if_exists(light_node, "xn__inputsexposure_control_wcb", "set")
    _set_parm_if_exists(light_node, "xn__inputsangle_control_06a", "set")
    _set_parm_if_exists(light_node, "xn__inputscolor_control_06a", "set")
    _set_parm_expression_if_exists(light_node, "xn__inputsintensity_i0a", 'ch("../gallery_light_intensity")')
    _set_parm_expression_if_exists(light_node, "xn__inputsexposure_vya", 'ch("../gallery_light_exposure")')
    _set_parm_expression_if_exists(light_node, "xn__inputsangle_zta", 'ch("../gallery_light_angle")')
    _set_parm_expression_if_exists(light_node, "xn__inputscolor_ztar", 'ch("../gallery_light_color_r")')
    _set_parm_expression_if_exists(light_node, "xn__inputscolor_ztag", 'ch("../gallery_light_color_g")')
    _set_parm_expression_if_exists(light_node, "xn__inputscolor_ztab", 'ch("../gallery_light_color_b")')

    _set_parm_expression_if_exists(sphere_shader, "emissiveColorr", 'ch("../../gallery_sphere_emissive_r")')
    _set_parm_expression_if_exists(sphere_shader, "emissiveColorg", 'ch("../../gallery_sphere_emissive_g")')
    _set_parm_expression_if_exists(sphere_shader, "emissiveColorb", 'ch("../../gallery_sphere_emissive_b")')


def _create_preview_mesh(parent: Any) -> Any:
    """Create an explicit mesh preview primitive supported by HdCycles."""
    preview = _find_or_create(parent, "sopcreate", "cycles_preview_cube")
    _set_parm_if_exists(preview, "primpath", HDA_PREVIEW_PRIM_PATH)
    _set_parm_if_exists(preview, "enable_pathprefix", 1)
    _set_parm_if_exists(preview, "pathprefix", HDA_PREVIEW_PRIM_PATH)

    sopnet = preview.node("sopnet") if hasattr(preview, "node") else None
    create = sopnet.node("create") if sopnet is not None and hasattr(sopnet, "node") else None
    if create is None:
        raise RuntimeError("SOP Create LOP is missing its embedded create subnet")

    box = _find_or_create(create, "box", "cycles_preview_box")
    _set_parm_tuple_if_exists(box, "size", (2.0, 2.0, 2.0))
    if hasattr(box, "setDisplayFlag"):
        box.setDisplayFlag(True)
    if hasattr(box, "setRenderFlag"):
        box.setRenderFlag(True)
    return preview


def create_lookdev_graph(
    parent: Any,
    *,
    render: RenderControlsValues | None = None,
    camera: CameraControlsValues | None = None,
    light: LightControlsValues | None = None,
    material: MaterialControlsValues | None = None,
    use_parent_controls: bool = False,
) -> dict[str, str]:
    """Populate a parent LOP network with the default Cycles lookdev graph."""
    render = render or RenderControlsValues(sample_count=64)
    camera = camera or CameraControlsValues()
    light = light or LightControlsValues()
    material = material or MaterialControlsValues()

    camera_node = _find_or_create(parent, "camera", "cycles_camera")
    light_node, light_type = _find_or_create_light(parent, light)
    product_node = _find_or_create(parent, "renderproduct", artist_tools.DEFAULT_RENDER_PRODUCT_NODE_NAME)
    settings_node = _find_or_create(parent, "rendersettings", artist_tools.DEFAULT_RENDER_SETTINGS_NODE_NAME)
    preview_node = _create_preview_mesh(parent)
    matlib_node = _find_or_create(parent, "materiallibrary", "cycles_material_library")
    shader_node = _find_or_create(matlib_node, "usdpreviewsurface", "CyclesPreviewSurface")
    assign_node = _find_or_create(parent, "assignmaterial", "cycles_assign_material")
    render_node = _find_or_create(parent, "usdrender_rop", artist_tools.DEFAULT_NODE_NAME)

    _set_parm_if_exists(render_node, "renderer", artist_tools.RENDERER_NAME)
    _set_parm_if_exists(render_node, "mkpath", 1)
    _set_parm_if_exists(render_node, "trange", 1)
    _set_parm_if_exists(render_node, "f1", int(render.start_frame))
    _set_parm_if_exists(render_node, "f2", int(render.end_frame))
    _set_parm_if_exists(render_node, "f3", int(render.frame_increment))
    _set_parm_if_exists(render_node, "rendersettings", artist_tools.DEFAULT_RENDER_SETTINGS_PRIM_PATH)
    _set_parm_if_exists(render_node, "loppath", parent.path())

    _set_parm_if_exists(settings_node, "primpath", artist_tools.DEFAULT_RENDER_SETTINGS_PRIM_PATH)
    render_vars: list[Any] = []
    render_var_prim_paths: list[str] = []
    for aov_name in _normalized_render_var_names(render.aov_names):
        render_var_node = _find_or_create(parent, "rendervar", _render_var_node_name(aov_name))
        render_vars.append(render_var_node)
        render_var_prim_paths.append(_configure_render_var(render_var_node, aov_name))
    _set_parm_if_exists(product_node, "primpath", artist_tools.DEFAULT_RENDER_PRODUCT_PRIM_PATH)
    _set_parm_if_exists(product_node, "orderedVars_control", "set")
    _set_parm_if_exists(product_node, "orderedVars", " ".join(render_var_prim_paths))
    _set_parm_if_exists(product_node, "xn__driverparametershuskOpenEXRcompression_control_zgckeh", "set")
    _set_parm_if_exists(product_node, "xn__driverparametershuskOpenEXRcompression_y2bkeh", "zips")
    _set_parm_if_exists(product_node, "productName", render.output_path)
    _set_parm_if_exists(product_node, "camera_control", "set")
    _set_parm_if_exists(product_node, "camera", camera.prim_path)
    _set_parm_if_exists(product_node, "resolution_control", "set")
    _set_resolution_if_exists(product_node, int(render.width), int(render.height))
    _set_parm_if_exists(settings_node, "products", artist_tools.DEFAULT_RENDER_PRODUCT_PRIM_PATH)
    _set_resolution_if_exists(settings_node, int(render.width), int(render.height))
    _set_parm_if_exists(render_node, "camera", camera.prim_path)
    _set_parm_if_exists(settings_node, "camera", camera.prim_path)
    _set_parm_if_exists(camera_node, "projection_control", "set")
    _set_parm_if_exists(camera_node, "focalLength_control", "set")
    _set_parm_if_exists(camera_node, "horizontalAperture_control", "set")
    _set_parm_if_exists(camera_node, "focusDistance_control", "set")
    _set_parm_if_exists(camera_node, "fStop_control", "set")
    _set_parm_if_exists(camera_node, "exposure_control", "set")
    _set_parm_if_exists(camera_node, "clippingRange_control", "set")

    _set_parm_if_exists(light_node, "xn__inputsintensity_control_jeb", "set")
    _set_parm_if_exists(light_node, "xn__inputsexposure_control_wcb", "set")
    if light_type == "sphere":
        _set_parm_if_exists(light_node, "lighttype", LIGHT_TYPE_TOKENS[light_type])
        _set_parm_if_exists(light_node, "xn__inputsradius_control_n8a", "set")
    if light_type in {"distant", "sphere"}:
        _set_parm_if_exists(light_node, "xn__inputsangle_control_06a", "set")
    if light_type == "dome":
        _set_parm_if_exists(light_node, "xn__inputstexturefile_control_shbh", "set")
    _set_parm_if_exists(light_node, "xn__inputscolor_control_06a", "set")

    if hasattr(shader_node, "setMaterialFlag"):
        shader_node.setMaterialFlag(True)
    _set_parm_if_exists(matlib_node, "materials", 1)
    _set_parm_if_exists(matlib_node, "matnode1", Path(shader_node.path()).name)
    _set_parm_if_exists(matlib_node, "assign1", 0)
    _set_parm_if_exists(assign_node, "nummaterials", 1)
    _set_parm_if_exists(assign_node, "matspecmethod1", "path")
    _set_parm_if_exists(assign_node, "bindstrength1", "strong")
    _set_parm_if_exists(assign_node, "bindmethod1", "direct")
    _set_input_if_exists(matlib_node, 0, preview_node)
    _set_input_if_exists(assign_node, 0, matlib_node)
    _set_input_if_exists(light_node, 0, assign_node)
    _set_input_if_exists(camera_node, 0, light_node)
    previous_node = camera_node
    for render_var_node in render_vars:
        _set_input_if_exists(render_var_node, 0, previous_node)
        previous_node = render_var_node
    if render_vars:
        _set_input_if_exists(product_node, 0, render_vars[-1])
    _set_input_if_exists(settings_node, 0, product_node)
    _set_input_if_exists(render_node, 0, settings_node)

    if use_parent_controls:
        _set_parm_if_exists(render_node, "loppath", "..")
        _set_parm_expression_if_exists(render_node, "outputimage", 'chs("../output_path")')
        _set_parm_expression_if_exists(render_node, "res_user1", 'ch("../width")')
        _set_parm_expression_if_exists(render_node, "res_user2", 'ch("../height")')
        _set_parm_expression_if_exists(product_node, "productName", 'chs("../output_path")')
        _set_parm_expression_if_exists(product_node, "camera", 'chs("../camera_prim_path")')
        _set_resolution_expression_if_exists(product_node, 'ch("../width")', 'ch("../height")')
        _set_resolution_expression_if_exists(settings_node, 'ch("../width")', 'ch("../height")')
        _set_parm_expression_if_exists(settings_node, "sample_count", 'ch("../sample_count")')
        _set_parm_expression_if_exists(render_node, "camera", 'chs("../camera_prim_path")')
        _set_parm_expression_if_exists(settings_node, "camera", 'chs("../camera_prim_path")')
        _set_parm_expression_if_exists(camera_node, "primpath", 'chs("../camera_prim_path")')
        _set_parm_expression_if_exists(camera_node, "projection", 'chs("../camera_projection")')
        for parm_name, control_name in (
            ("tx", "camera_tx"),
            ("ty", "camera_ty"),
            ("tz", "camera_tz"),
            ("rx", "camera_rx"),
            ("ry", "camera_ry"),
            ("rz", "camera_rz"),
        ):
            _set_parm_expression_if_exists(camera_node, parm_name, f'ch("../{control_name}")')
        _set_parm_expression_if_exists(camera_node, "focalLength", 'ch("../focal_length")')
        _set_parm_expression_if_exists(camera_node, "horizontalAperture", 'ch("../horizontal_aperture")')
        _set_parm_expression_if_exists(camera_node, "focusDistance", 'ch("../focus_distance")')
        _set_parm_expression_if_exists(camera_node, "fStop", 'ch("../f_stop")')
        _set_parm_expression_if_exists(camera_node, "exposure", 'ch("../camera_exposure")')
        _set_parm_expression_if_exists(camera_node, "clippingRange1", 'ch("../clipping_near")')
        _set_parm_expression_if_exists(camera_node, "clippingRange2", 'ch("../clipping_far")')
        _set_parm_expression_if_exists(light_node, "primpath", 'chs("../light_prim_path")')
        _set_parm_expression_if_exists(light_node, "xn__inputsintensity_i0a", 'ch("../light_intensity")')
        _set_parm_expression_if_exists(light_node, "xn__inputsexposure_vya", 'ch("../light_exposure")')
        if light_type == "sphere":
            _set_parm_expression_if_exists(light_node, "xn__inputsradius_mva", 'ch("../light_radius")')
        if light_type in {"distant", "sphere"}:
            _set_parm_expression_if_exists(light_node, "xn__inputsangle_zta", 'ch("../light_angle")')
        if light_type == "dome":
            _set_parm_expression_if_exists(light_node, "xn__inputstexturefile_r3ah", 'chs("../dome_texture_file")')
        _set_parm_expression_if_exists(light_node, "xn__inputscolor_ztar", 'ch("../light_color_r")')
        _set_parm_expression_if_exists(light_node, "xn__inputscolor_ztag", 'ch("../light_color_g")')
        _set_parm_expression_if_exists(light_node, "xn__inputscolor_ztab", 'ch("../light_color_b")')
        _set_parm_expression_if_exists(shader_node, "diffuseColorr", 'ch("../../material_color_r")')
        _set_parm_expression_if_exists(shader_node, "diffuseColorg", 'ch("../../material_color_g")')
        _set_parm_expression_if_exists(shader_node, "diffuseColorb", 'ch("../../material_color_b")')
        _set_parm_expression_if_exists(shader_node, "emissiveColorr", 'ch("../../material_emissive_r")')
        _set_parm_expression_if_exists(shader_node, "emissiveColorg", 'ch("../../material_emissive_g")')
        _set_parm_expression_if_exists(shader_node, "emissiveColorb", 'ch("../../material_emissive_b")')
        _set_parm_expression_if_exists(shader_node, "roughness", 'ch("../../material_roughness")')
        _set_parm_expression_if_exists(shader_node, "metallic", 'ch("../../material_metallic")')
        _set_parm_expression_if_exists(shader_node, "opacity", 'ch("../../material_opacity")')
        _set_parm_expression_if_exists(matlib_node, "matpath1", 'chs("../material_path")')
        _set_parm_expression_if_exists(assign_node, "primpattern1", 'chs("../material_target")')
        _set_parm_expression_if_exists(assign_node, "matspecpath1", 'chs("../material_path")')
    else:
        _set_parm_if_exists(render_node, "outputimage", render.output_path)
        _set_parm_if_exists(render_node, "res_user1", int(render.width))
        _set_parm_if_exists(render_node, "res_user2", int(render.height))
        _set_parm_if_exists(product_node, "productName", render.output_path)
        _set_parm_if_exists(product_node, "camera", camera.prim_path)
        _set_resolution_if_exists(product_node, int(render.width), int(render.height))
        _set_resolution_if_exists(settings_node, int(render.width), int(render.height))
        if render.sample_count is not None:
            _set_parm_if_exists(settings_node, "sample_count", int(render.sample_count))
        _set_parm_if_exists(render_node, "camera", camera.prim_path)
        _set_parm_if_exists(settings_node, "camera", camera.prim_path)
        _set_parm_if_exists(camera_node, "primpath", camera.prim_path)
        _set_parm_if_exists(camera_node, "projection", camera.projection)
        _set_parm_if_exists(camera_node, "tx", float(camera.translate[0]))
        _set_parm_if_exists(camera_node, "ty", float(camera.translate[1]))
        _set_parm_if_exists(camera_node, "tz", float(camera.translate[2]))
        _set_parm_if_exists(camera_node, "rx", float(camera.rotate[0]))
        _set_parm_if_exists(camera_node, "ry", float(camera.rotate[1]))
        _set_parm_if_exists(camera_node, "rz", float(camera.rotate[2]))
        _set_parm_if_exists(camera_node, "focalLength", float(camera.focal_length))
        _set_parm_if_exists(camera_node, "horizontalAperture", float(camera.horizontal_aperture))
        _set_parm_if_exists(camera_node, "focusDistance", float(camera.focus_distance))
        _set_parm_if_exists(camera_node, "fStop", float(camera.f_stop))
        _set_parm_if_exists(camera_node, "exposure", float(camera.exposure))
        _set_parm_if_exists(camera_node, "clippingRange1", float(camera.clipping_near))
        _set_parm_if_exists(camera_node, "clippingRange2", float(camera.clipping_far))
        _set_parm_if_exists(light_node, "primpath", light.prim_path)
        _set_parm_if_exists(light_node, "xn__inputsintensity_i0a", float(light.intensity))
        _set_parm_if_exists(light_node, "xn__inputsexposure_vya", float(light.exposure))
        if light_type == "sphere":
            _set_parm_if_exists(light_node, "xn__inputsradius_mva", float(light.radius))
        if light_type in {"distant", "sphere"}:
            _set_parm_if_exists(light_node, "xn__inputsangle_zta", float(light.angle))
        if light_type == "dome" and light.texture_file.strip():
            _set_parm_if_exists(light_node, "xn__inputstexturefile_r3ah", light.texture_file.strip())
        for suffix, value in zip(("r", "g", "b"), light.color):
            _set_parm_if_exists(light_node, f"xn__inputscolor_zta{suffix}", float(value))
        for suffix, value in zip(("r", "g", "b"), material.diffuse_color):
            _set_parm_if_exists(shader_node, f"diffuseColor{suffix}", float(value))
        for suffix, value in zip(("r", "g", "b"), material.emissive_color):
            _set_parm_if_exists(shader_node, f"emissiveColor{suffix}", float(value))
        _set_parm_if_exists(shader_node, "roughness", float(material.roughness))
        _set_parm_if_exists(shader_node, "metallic", float(material.metallic))
        _set_parm_if_exists(shader_node, "opacity", float(material.opacity))
        _set_parm_if_exists(matlib_node, "matpath1", material.material_path)
        _set_parm_if_exists(assign_node, "primpattern1", material.target_prim_pattern)
        _set_parm_if_exists(assign_node, "matspecpath1", material.material_path)

    if hasattr(parent, "layoutChildren"):
        parent.layoutChildren()

    return {
        "render": render_node.path(),
        "render_settings": settings_node.path(),
        "render_var": render_vars[0].path() if render_vars else "",
        "render_vars": [node.path() for node in render_vars],
        "render_var_prim_paths": render_var_prim_paths,
        "render_product": product_node.path(),
        "camera": camera_node.path(),
        "light": light_node.path(),
        "preview": preview_node.path(),
        "material_library": matlib_node.path(),
        "material_shader": shader_node.path(),
        "material_assign": assign_node.path(),
    }


def _connect_lookdev_hda_output(parent: Any, graph: dict[str, str]) -> Any:
    settings = parent.node(Path(graph["render_settings"]).name)
    if settings is None:
        raise RuntimeError("Cycles Lookdev HDA render settings node is missing")
    output = _find_or_create(parent, "output", "output0")
    output.setInput(0, settings)
    return output


def build_cycles_lookdev_hda(output_path: str | Path, *, hou_module: Any | None = None) -> dict[str, str]:
    """Build the package-local Cycles Lookdev Stage HDA file."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    stage = solaris_authoring.ensure_stage(hou)
    source = stage.node("cycles_lookdev_stage_source") if hasattr(stage, "node") else None
    if source is not None:
        source.destroy()
    source = stage.createNode("subnet", "cycles_lookdev_stage_source")
    install_lookdev_hda_controls(source, hou)
    graph = create_lookdev_graph(
        source,
        render=RenderControlsValues(
            sample_count=64,
            aov_names=("beauty", "depth", "normal", "position", "emission"),
        ),
        use_parent_controls=True,
    )
    _connect_lookdev_hda_output(source, graph)
    source_parm_group = source.parmTemplateGroup()
    hda_node = source.createDigitalAsset(
        name=HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=HDA_LABEL,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = hda_node.type().definition()
    if definition is not None:
        definition.setParmTemplateGroup(source_parm_group)
    return {
        "hda_path": str(output),
        "node_path": hda_node.path(),
        "type_name": hda_node.type().name(),
        "definition_path": definition.libraryFilePath() if definition is not None else "",
    }


def package_hda_path() -> Path:
    """Return the expected HDA path inside the package-local Houdini path."""
    return Path(__file__).resolve().parents[3] / "otls" / HDA_FILE_NAME


def package_native_sop_gallery_hda_path() -> Path:
    """Return the expected native SOP gallery HDA path inside the package hpath."""
    return Path(__file__).resolve().parents[3] / "otls" / NATIVE_SOP_GALLERY_HDA_FILE_NAME


def package_glass_material_hda_path() -> Path:
    """Return the approved native glass authoring HDA path inside the package hpath."""
    return Path(__file__).resolve().parents[3] / "otls" / GLASS_MATERIAL_HDA_FILE_NAME


def _glass_material_authoring_script() -> str:
    """Return the cook script embedded in the one approved native authoring HDA."""
    return f'''from pxr import Gf, Sdf, UsdShade
node = hou.pwd()
stage = node.editableStage()
material_path = node.parm("material_path").eval()
material = UsdShade.Material.Define(stage, material_path)
shader = UsdShade.Shader.Define(stage, material_path + "/cycles_glass_bsdf")
shader.CreateIdAttr("{GLASS_MATERIAL_SHADER_ID}")
shader.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set(
    Gf.Vec3f(*node.parmTuple("color").eval())
)
shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(
    node.parm("roughness").eval()
)
shader.CreateInput("ior", Sdf.ValueTypeNames.Float).Set(node.parm("ior").eval())
shader.CreateOutput("BSDF", Sdf.ValueTypeNames.Token)
material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "BSDF")
bound_prim = stage.GetPrimAtPath(node.parm("binding_prim_path").eval())
if bound_prim:
    UsdShade.MaterialBindingAPI(bound_prim).Bind(material)
'''


def build_cycles_glass_material_hda(
    output_path: str | Path, *, hou_module: Any | None = None
) -> dict[str, str]:
    """Build the one package-owned native glass authoring HDA approved by ADR-0019."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    stage = solaris_authoring.ensure_stage(hou)
    source = stage.node("cycles_glass_material_source") if hasattr(stage, "node") else None
    if source is not None:
        source.destroy()
    source = stage.createNode("pythonscript", "cycles_glass_material_source")
    source.parm("python").set(_glass_material_authoring_script())
    parm_group = source.parmTemplateGroup()
    parm_group.append(
        hou.StringParmTemplate(
            "material_path", "Material Path", 1, default_value=(GLASS_MATERIAL_DEFAULT_PATH,)
        )
    )
    parm_group.append(
        hou.StringParmTemplate(
            "binding_prim_path",
            "Bind To Primitive",
            1,
            default_value=(GLASS_MATERIAL_DEFAULT_BINDING,),
        )
    )
    parm_group.append(hou.FloatParmTemplate("color", "Color", 3, default_value=(0.95, 0.98, 1.0)))
    parm_group.append(hou.FloatParmTemplate("roughness", "Roughness", 1, default_value=(0.02,)))
    parm_group.append(hou.FloatParmTemplate("ior", "IOR", 1, default_value=(1.5,)))
    source.setParmTemplateGroup(parm_group)
    hda_node = source.createDigitalAsset(
        name=GLASS_MATERIAL_HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=GLASS_MATERIAL_HDA_LABEL,
        min_num_inputs=0,
        max_num_inputs=1,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = hda_node.type().definition()
    if definition is not None:
        definition.setParmTemplateGroup(parm_group)
    return {
        "hda_path": str(output),
        "node_path": hda_node.path(),
        "type_name": hda_node.type().name(),
        "definition_path": definition.libraryFilePath() if definition is not None else "",
    }


def _install_package_hda_file(hou_module: Any, hda_path: Path) -> None:
    """Load a package HDA definition for this Houdini session without mutating OPlibraries."""
    hda = getattr(hou_module, "hda", None)
    if not hda_path.is_file() or hda is None or not hasattr(hda, "installFile"):
        return
    try:
        if hasattr(hda, "reloadFile"):
            hda.reloadFile(str(hda_path))
    except Exception:
        pass
    hda.installFile(str(hda_path), change_oplibraries_file=False, force_use_assets=True)


def build_cycles_native_sop_gallery_hda(output_path: str | Path, *, hou_module: Any | None = None) -> dict[str, str]:
    """Build the package-local Cycles Native SOP Gallery HDA file."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    stage = solaris_authoring.ensure_stage(hou)
    source = stage.node("cycles_native_sop_gallery_source") if hasattr(stage, "node") else None
    if source is not None:
        source.destroy()
    source = stage.createNode("subnet", "cycles_native_sop_gallery_source")
    install_native_sop_gallery_hda_controls(source, hou)
    artist_tools.create_native_sop_gallery_demo(
        hou_module=hou,
        lop_parent=source,
        output_path=artist_tools.DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
        resolution=artist_tools.DEFAULT_RESOLUTION,
        frame_range=(1, 1),
        samples=64,
        render_now=False,
    )
    apply_native_sop_gallery_hda_control_bindings(source)
    source_parm_group = source.parmTemplateGroup()
    hda_node = source.createDigitalAsset(
        name=NATIVE_SOP_GALLERY_HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=NATIVE_SOP_GALLERY_HDA_LABEL,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = hda_node.type().definition()
    if definition is not None:
        definition.setParmTemplateGroup(source_parm_group)
    return {
        "hda_path": str(output),
        "node_path": hda_node.path(),
        "type_name": hda_node.type().name(),
        "definition_path": definition.libraryFilePath() if definition is not None else "",
    }


def create_cycles_lookdev_hda_node(
    *,
    hda_path: str | Path | None = None,
    hou_module: Any | None = None,
    node_name: str = "cycles_lookdev_stage",
    show_message: bool = True,
) -> Any:
    """Install and instantiate the package-delivered Cycles Lookdev Stage HDA."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    resolved_hda_path = Path(hda_path) if hda_path is not None else package_hda_path()
    _install_package_hda_file(hou, resolved_hda_path)

    stage = solaris_authoring.ensure_stage(hou)
    node = stage.node(node_name) if hasattr(stage, "node") else None
    if node is None:
        node = stage.createNode(HDA_TYPE_NAME, node_name)
    if hasattr(node, "moveToGoodPosition"):
        node.moveToGoodPosition()

    if show_message and hasattr(hou, "ui"):
        hou.ui.displayMessage(f"Cycles Lookdev Stage HDA: {node.path()}")
    return node


def create_cycles_glass_material_hda_node(
    *,
    hda_path: str | Path | None = None,
    hou_module: Any | None = None,
    node_name: str = "cycles_glass_material",
    show_message: bool = True,
) -> Any:
    """Install and instantiate the approved native Cycles glass material HDA."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    resolved_hda_path = Path(hda_path) if hda_path is not None else package_glass_material_hda_path()
    _install_package_hda_file(hou, resolved_hda_path)
    stage = solaris_authoring.ensure_stage(hou)
    node = stage.node(node_name) if hasattr(stage, "node") else None
    if node is None:
        node = stage.createNode(GLASS_MATERIAL_HDA_TYPE_NAME, node_name)
    if hasattr(node, "moveToGoodPosition"):
        node.moveToGoodPosition()
    if show_message and hasattr(hou, "ui"):
        hou.ui.displayMessage(f"Cycles Glass Material: {node.path()}")
    return node


def create_cycles_native_sop_gallery_hda_node(
    *,
    hda_path: str | Path | None = None,
    hou_module: Any | None = None,
    node_name: str = "cycles_native_sop_gallery",
    output_path: str = artist_tools.DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
    resolution: tuple[int, int] = artist_tools.DEFAULT_RESOLUTION,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    render_now: bool = False,
    show_message: bool = True,
) -> dict[str, Any]:
    """Install, instantiate, and populate the package-delivered native SOP gallery HDA."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    resolved_hda_path = Path(hda_path) if hda_path is not None else package_native_sop_gallery_hda_path()
    hda = getattr(hou, "hda", None)
    _install_package_hda_file(hou, resolved_hda_path)

    stage = solaris_authoring.ensure_stage(hou)
    node = stage.node(node_name) if hasattr(stage, "node") else None
    if node is None:
        node = stage.createNode(NATIVE_SOP_GALLERY_HDA_TYPE_NAME, node_name)
    if hasattr(node, "allowEditingOfContents"):
        node.allowEditingOfContents()

    gallery = artist_tools.create_native_sop_gallery_demo(
        hou_module=hou,
        lop_parent=node,
        output_path=output_path,
        resolution=resolution,
        frame_range=frame_range,
        samples=samples,
        render_now=False,
    )
    apply_native_sop_gallery_hda_control_bindings(node)
    if render_now:
        render_node = hou.node(gallery.render_result.node_path)
        execute = _parm(render_node, "execute") or _parm(render_node, "render") or _parm(render_node, "rendernow")
        if execute is None:
            gallery.render_result.missing_controls.append("render_now")
        else:
            execute.pressButton()
            gallery.render_result.set_controls.append("render_now")
    if hasattr(node, "moveToGoodPosition"):
        node.moveToGoodPosition()
    if hasattr(node, "layoutChildren"):
        node.layoutChildren()

    missing_controls = gallery.missing_controls + gallery.render_result.missing_controls
    if show_message and hasattr(hou, "ui"):
        missing = ", ".join(missing_controls) if missing_controls else "none"
        hou.ui.displayMessage(
            "\n".join(
                [
                    f"Cycles Native SOP Gallery HDA: {node.path()}",
                    f"SOP sources: {', '.join(source.source_node_path for source in gallery.sources)}",
                    f"Render ROP: {gallery.render_result.node_path}",
                    f"Missing optional controls: {missing}",
                ]
            )
        )
    return {
        "hda_node": node,
        "hda_node_path": node.path(),
        "hda_type_name": NATIVE_SOP_GALLERY_HDA_TYPE_NAME,
        "hda_path": str(resolved_hda_path),
        "gallery_result": gallery,
        "missing_controls": missing_controls,
    }
