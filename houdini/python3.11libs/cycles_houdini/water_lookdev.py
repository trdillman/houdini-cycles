# SPDX-FileCopyrightText: 2026 Devanshu Tak
# SPDX-License-Identifier: Apache-2.0
# Adapted from devanshutak25/hcycles, commit a477e9a251aa412001c5206e31d7e592af8c750f,
# houdini/src/cycleswater2hda.py. Changes: namespaced package HDA builder integration;
# original native shader graph, procedural controls, and preset semantics retained.
# Source: https://github.com/devanshutak25/hcycles/blob/a477e9a251aa412001c5206e31d7e592af8c750f/houdini/src/cycleswater2hda.py

MODULE = r'''import math

import hou
import PyOpenColorIO as OCIO

# Lengths in scene units, for a scene in meters. Colors in linear Rec.709, see preset_values().
PRESETS = {
    "sea": {"body": "deep", "color": (0.17, 0.7, 0.86), "colordistance": 5.0,
            "murkiness": 0.02, "roughness": 0.05, "rippleheight": 0.02, "ripplesize": 0.5,
            "foam": 1.0, "foamsize": 0.3},
    "pool": {"body": "volume", "color": (0.55, 0.89, 0.97), "colordistance": 2.0,
             "murkiness": 0.0, "roughness": 0.0, "rippleheight": 0.02, "ripplesize": 0.6,
             "foam": 0.0, "foamsize": 0.15},
    "river": {"body": "volume", "color": (0.45, 0.48, 0.3), "colordistance": 1.0,
              "murkiness": 0.3, "roughness": 0.02, "rippleheight": 0.02, "ripplesize": 0.3,
              "foam": 1.0, "foamsize": 0.15},
}


def preset_values(preset):
    """Values of a preset, its color in the scene linear space of the OCIO config like every
    color parameter."""
    values = dict(PRESETS[preset])
    try:
        processor = OCIO.Config.GetProcessorFromBuiltinColorSpace(
            "lin_rec709_scene", OCIO.GetCurrentConfig(), "scene_linear")
        color = processor.getDefaultCPUProcessor().applyRGB(list(values["color"]))
        values["color"] = tuple(round(c, 6) for c in color)
    except OCIO.Exception:
        pass  # A config that does not say how its spaces relate to others.
    return values


def on_created(node):
    """The default color is the one for Houdini's default config."""
    color = preset_values("sea")["color"]
    if _edited(node.parmTuple("color"), color):
        node.parmTuple("color").set(color)


def _value(parm_tuple):
    if parm_tuple.parmTemplate().type() == hou.parmTemplateType.Menu:
        return parm_tuple[0].evalAsString()
    value = parm_tuple.eval()
    return value if len(value) > 1 else value[0]


def _edited(parm_tuple, preset_value):
    """True when the parameter is animated, has an expression or differs from the preset."""
    if any(p.keyframes() for p in parm_tuple):
        return True
    value = _value(parm_tuple)
    if isinstance(value, str):
        return value != preset_value
    if not isinstance(value, tuple):
        value, preset_value = (value,), (preset_value,)
    return any(abs(a - b) > 1e-5 for a, b in zip(value, preset_value))


def apply_preset(node, keep_edits=True):
    """Set the values of the Preset menu. keep_edits leaves the values that were changed since the
    last preset."""
    preset = node.parm("preset").evalAsString()
    old = preset_values(node.evalParm("appliedpreset"))
    with hou.undos.group("Apply Water Preset"):
        for name, value in preset_values(preset).items():
            parm_tuple = node.parmTuple(name)
            if keep_edits and _edited(parm_tuple, old[name]):
                continue
            for parm in parm_tuple:
                parm.deleteAllKeyframes()
            parm_tuple.set(value if isinstance(value, tuple) else (value,))
        node.parm("appliedpreset").set(preset)


def absorption(color, distance):
    """Absorption per scene unit that leaves this color of white light after the distance."""
    return tuple(-math.log(min(max(c, 1e-4), 1.0)) / max(distance, 1e-4) for c in color)


def deep_color(absorb, scatter):
    """Diffuse color of endless water with isotropic scattering, per channel. Light enters and
    leaves the water steeply (cosine 0.66 to 1, mean 0.86): Hapke's reflectance for that angle.
    The surface reflects 0.472 of the diffuse light in the water back (IOR 1.333), where van de
    Hulst's albedo of a half space applies."""
    result = []
    for a in absorb:
        s = math.sqrt(a / (a + scatter)) if scatter > 0.0 else 1.0
        steep = (1.0 - s * s) / (8.0 * 0.86) * (2.72 / (1.0 + 1.72 * s)) ** 2
        diffuse = (1.0 - s) * (1.0 - 0.139 * s) / (1.0 + 1.17 * s)
        result.append(min((1.0 - 0.472) * steep / (1.0 - 0.472 * diffuse), 1.0))
    return tuple(result)
'''

AUTHOR_SCRIPT = r'''import math

import hou
from pxr import Sdf, Usd, UsdGeom, UsdShade

top = hou.pwd().parent()
# Values of animated parameters are time samples: a ROP merges the frames of a sequence.
animated = any(p.isTimeDependent() for p in top.parms())
when = Usd.TimeCode(hou.frame()) if animated else Usd.TimeCode.Default()
module = top.hdaModule()
path = top.evalParm("materialpath")
material = UsdShade.Material.Define(hou.pwd().editableStage(), path)
T = Sdf.ValueTypeNames


def used(name):
    # An animated amount can be 0 at this frame only.
    return top.evalParm(name) > 0.0 or top.parm(name).isTimeDependent()


def shader(name, node_id, inputs):
    s = UsdShade.Shader.Define(material.GetPrim().GetStage(), path + "/" + name)
    s.CreateIdAttr(node_id)
    for input_name, value_type, value in inputs:
        if isinstance(value, UsdShade.Output):
            s.CreateInput(input_name, value_type).ConnectToSource(value)
        else:
            s.CreateInput(input_name, value_type).Set(
                value, Usd.TimeCode.Default() if isinstance(value, str) else when)
    return s


absorption = module.absorption(top.evalParmTuple("color"), top.evalParm("colordistance"))
murkiness = top.evalParm("murkiness")
deep = top.parm("body").evalAsString() == "deep"

water = [
    ("base_color", T.Color3f, module.deep_color(absorption, murkiness) if deep else (1, 1, 1)),
    ("transmission_weight", T.Float, 0.0 if deep else 1.0),
    ("roughness", T.Float, top.evalParm("roughness")),
    ("ior", T.Float, 1.333),
]


def position():
    return shader("position", "cycles_geometry", []).CreateOutput("position", T.Point3f)


if used("rippleheight"):
    noise = shader("ripples", "cycles_noise_texture", [
        ("vector", T.Point3f, position()),
        ("dimensions", T.String, "4D"),
        ("w", T.Float, top.evalParm("ripplephase")),
        ("scale", T.Float, 1.0 / max(top.evalParm("ripplesize"), 1e-4)),
    ])
    bump = shader("ripple_bump", "cycles_bump", [
        ("height", T.Float, noise.CreateOutput("fac", T.Float)),
        ("strength", T.Float, 1.0),
        ("distance", T.Float, top.evalParm("rippleheight")),
    ])
    water.append(("normal", T.Normal3f, bump.CreateOutput("normal", T.Normal3f)))
surface = shader("water", "cycles_principled_bsdf", water).CreateOutput("BSDF", T.Token)

primvar = top.evalParm("foamprimvar").strip()
if primvar and used("foam"):
    attribute = shader("foam_primvar", "cycles_attribute", [("attribute", T.String, primvar)])
    low, high = top.evalParmTuple("foamrange")
    # Foam covers the part of the pattern below the coverage. The pattern has values spread evenly
    # over 0 to 1, so the covered area is the coverage, near and far. SOFT is the width of the
    # edges; the coverage goes to 1 + SOFT for full foam at the end of the range.
    SOFT = 0.1
    coverage = shader("foam_coverage", "cycles_map_range", [
        ("value", T.Float, attribute.CreateOutput("fac", T.Float)),
        ("from_min", T.Float, low),
        ("from_max", T.Float, high),
        ("to_min", T.Float, 0.0),
        ("to_max", T.Float, top.evalParm("foam") * (1.0 + SOFT)),
        ("clamp", T.Bool, True),
    ]).CreateOutput("result", T.Float)

    # Seen from above, so waves that go up and down do not change the pattern. It sticks to the
    # water with a rest primvar (alpha 1 where the geometry has it).
    rest = shader("foam_rest", "cycles_attribute", [
        ("attribute", T.String, "rest"),
        ("missing_alpha", T.Float, 0.0),
    ])
    place = shader("foam_place", "cycles_mix_vector", [
        ("fac", T.Float, rest.CreateOutput("alpha", T.Float)),
        ("a", T.Vector3f, position()),
        ("b", T.Vector3f, rest.CreateOutput("vector", T.Point3f)),
    ])
    y_up = UsdGeom.GetStageUpAxis(material.GetPrim().GetStage()) == UsdGeom.Tokens.y
    size = 1.0 / max(top.evalParm("foamsize"), 1e-4)
    flat = shader("foam_from_above", "cycles_mapping", [
        ("mapping_type", T.String, "point"),
        ("vector", T.Point3f, place.CreateOutput("result", T.Vector3f)),
        ("rotation", T.Point3f, (math.pi / 2.0 if y_up else 0.0, 0.0, 0.0)),
        ("scale", T.Point3f, (size, size, size)),
    ]).CreateOutput("vector", T.Point3f)
    noise = shader("foam_noise", "cycles_noise_texture", [
        ("vector", T.Point3f, flat),
        ("dimensions", T.String, "2D"),
        ("scale", T.Float, 1.3),
    ])
    warped = shader("foam_warp", "cycles_vector_math", [
        ("math_type", T.String, "multiply_add"),
        ("vector1", T.Vector3f, noise.CreateOutput("color", T.Color3f)),
        ("vector2", T.Vector3f, (0.4, 0.4, 0.4)),
        ("vector3", T.Vector3f, flat),
    ]).CreateOutput("vector", T.Vector3f)
    cells = [shader(name, "cycles_voronoi_texture", [
        ("vector", T.Point3f, warped),
        ("dimensions", T.String, "2D"),
        ("feature", T.String, "distance_to_edge"),
        ("scale", T.Float, scale),
    ]).CreateOutput("distance", T.Float) for name, scale in (("foam_cells", 1.0),
                                                             ("foam_bubbles", 3.7))]

    def calculate(name, math_type, *values):
        return shader(name, "cycles_math", [("math_type", T.String, math_type)] + [
            ("value%d" % (i + 1), T.Float, value) for i, value in enumerate(values)
        ]).CreateOutput("value", T.Float)

    walls = calculate("foam_walls", "minimum", *cells)
    # The noise opens gaps in the lace.
    uneven = calculate("foam_uneven", "multiply_add", noise.CreateOutput("fac", T.Float), 0.4,
                       walls)
    # Fitted to the distribution of the values, measured over 120 x 120 cells: the covered area is
    # within 0.02 of the coverage.
    spread = shader("foam_spread", "cycles_map_range", [
        ("range_type", T.String, "smoothstep"),
        ("value", T.Float, uneven),
        ("from_min", T.Float, 0.186),
        ("from_max", T.Float, 0.476),
    ]).CreateOutput("result", T.Float)
    pattern = calculate("foam_pattern", "power", spread, 0.54)
    mask = shader("foam_mask", "cycles_map_range", [
        ("value", T.Float, calculate("foam_threshold", "subtract", coverage, pattern)),
        ("from_min", T.Float, 0.0),
        ("from_max", T.Float, SOFT),
        ("clamp", T.Bool, True),
    ])
    foam = shader("foam", "cycles_diffuse_bsdf", [("color", T.Color3f, (0.9, 0.9, 0.9))])
    surface = shader("water_and_foam", "cycles_mix_closure", [
        ("fac", T.Float, mask.CreateOutput("result", T.Float)),
        ("closure1", T.Token, surface),
        ("closure2", T.Token, foam.CreateOutput("BSDF", T.Token)),
    ]).CreateOutput("closure", T.Token)
material.CreateOutput("cycles:surface", T.Token).ConnectToSource(surface)

if not deep:
    volume = shader("water_volume", "cycles_volume_coefficients", [
        ("absorption_coeffs", T.Vector3f, absorption),
        ("scatter_coeffs", T.Vector3f, (murkiness,) * 3),
    ])
    material.CreateOutput("cycles:volume", T.Token).ConnectToSource(
        volume.CreateOutput("volume", T.Token))
'''

def parameter_group(hou, assign, module):
    group = hou.ParmTemplateGroup()
    default = module["PRESETS"]["sea"]

    def float_parm(name, label, value, high, help, low=0.0, strict_high=False, **kwargs):
        return hou.FloatParmTemplate(name, label, 1, default_value=(value,), min=low, max=high,
                                     min_is_strict=True, max_is_strict=strict_high, help=help,
                                     **kwargs)

    group.append(hou.StringParmTemplate(
        "materialpath", "Material Path", 1, default_value=("/materials/$OS",),
        help="Water material to create."))
    pattern = assign.parm("primpattern1").parmTemplate()
    pattern.setName("primpattern")
    pattern.setLabel("Assign To")
    pattern.setDefaultValue(("",))
    pattern.setDefaultExpression(("",))
    pattern.setConditional(hou.parmCondType.DisableWhen, "")
    pattern.setHelp("Primitives that get the material. Empty: only create the material.")
    group.append(pattern)
    group.append(hou.SeparatorParmTemplate("sep1"))

    apply_script = "kwargs['node'].hm().apply_preset(kwargs['node']%s)"
    group.append(hou.MenuParmTemplate(
        "preset", "Preset", ("sea", "pool", "river"), ("Sea", "Pool", "River"),
        default_value=0, store_default_value_as_string=True, join_with_next=True,
        script_callback=apply_script % "", script_callback_language=hou.scriptLanguage.Python,
        help="Sets the values below. Values that you changed keep your change; Reset to Preset "
             "sets them too. The lengths are for a scene in meters."))
    group.append(hou.ButtonParmTemplate(
        "resetpreset", "Reset to Preset", script_callback=apply_script % ", keep_edits=False",
        script_callback_language=hou.scriptLanguage.Python,
        help="Set all values of the preset, also the ones you changed."))
    group.append(hou.StringParmTemplate(
        "appliedpreset", "Applied Preset", 1, default_value=("sea",), is_hidden=True,
        help="Preset the values were last set from."))

    water = hou.FolderParmTemplate("water_folder", "Water", folder_type=hou.folderType.Simple)
    water.addParmTemplate(hou.MenuParmTemplate(
        "body", "Body", ("volume", "deep"), ("Volume (Closed or With a Bottom)",
                                             "Deep (Open Surface)"),
        default_value=("volume", "deep").index(default["body"]),
        store_default_value_as_string=True,
        help="Volume: clear water that gets its color by depth. The mesh must be closed, or open "
             "with a bottom and sides behind it. Deep: an opaque surface with the color of endless "
             "water, for an ocean grid with nothing below. Things under it are not visible."))
    water.addParmTemplate(hou.FloatParmTemplate(
        "color", "Water Color", 3, default_value=default["color"], min=0, max=1,
        look=hou.parmLook.ColorSquare, naming_scheme=hou.parmNamingScheme.RGBA,
        help="Color of white light after Color Distance in the water."))
    water.addParmTemplate(float_parm(
        "colordistance", "Color Distance", default["colordistance"], 20,
        "Distance in the water, in scene units, after which white light has the Water Color. "
        "Shorter is darker and more saturated.", low=0.001))
    water.addParmTemplate(float_parm(
        "murkiness", "Murkiness", default["murkiness"], 2,
        "Light scattered per scene unit by particles in the water. 0 is clear. With a Volume body, "
        "murky water needs volume bounces in the render settings."))
    water.addParmTemplate(float_parm(
        "roughness", "Roughness", default["roughness"], 1,
        "Roughness of the surface: waves too small to see.", strict_high=True))
    group.append(water)

    ripples = hou.FolderParmTemplate("ripples_folder", "Ripples",
                                     folder_type=hou.folderType.Simple)
    ripples.addParmTemplate(float_parm(
        "rippleheight", "Height", default["rippleheight"], 0.1,
        "Height of small waves, in scene units. They are bump mapping: the outline of the surface "
        "stays the same. 0 turns them off."))
    ripples.addParmTemplate(float_parm(
        "ripplesize", "Size", default["ripplesize"], 5,
        "Size of the ripples in scene units.", low=0.001))
    ripples.addParmTemplate(hou.FloatParmTemplate(
        "ripplephase", "Phase", 1, default_value=(0.0,), min=0, max=10,
        help="Changes the shape of the ripples smoothly. To animate them use an expression, for "
             "example $T."))
    group.append(ripples)

    foam = hou.FolderParmTemplate("foam_folder", "Foam", folder_type=hou.folderType.Simple)
    foam.addParmTemplate(float_parm(
        "foam", "Amount", default["foam"], 1, "Part of the surface that foam covers where the "
        "primvar reaches the end of the range. 0 turns foam off.", strict_high=True))
    foam.addParmTemplate(float_parm(
        "foamsize", "Pattern Size", default["foamsize"], 5,
        "Size of the foam cells in scene units; the bubbles in them are about a quarter of it.",
        low=0.001))
    foam.addParmTemplate(hou.StringParmTemplate(
        "foamprimvar", "Primvar", 1, default_value=("cusp",),
        help="Float primvar for the coverage: foam lace at low values, foam with holes at higher "
             "ones, solid foam at the end of the range. Without it on the geometry there is none. "
             "cusp: Cusp Attribute of the Ocean Evaluate SOP, or the Ocean procedural, which also "
             "writes foam when it has foam particles."))
    foam.addParmTemplate(hou.FloatParmTemplate(
        "foamrange", "Range", 2, default_value=(0.3, 0.7), min=0, max=1,
        naming_scheme=hou.parmNamingScheme.MinMax,
        help="Primvar values where foam starts and where it is full. The default fits the Ocean "
             "Evaluate SOP. The Ocean procedural has applied its own range already: use 0 to 1."))
    group.append(foam)
    return group
