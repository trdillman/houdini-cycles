#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Author full-size gallery assets with Houdini hython; never invokes a renderer."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import time

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender, UsdShade, UsdVol, Vt

SEED = 20261231
RESOLUTION = (3840, 2160)
SETTINGS = "/Render/Settings"
SCENES = {
    "01_forest": {"instances": 2_000_000, "samples": 256,
                  "requirements": ["shared USD PointInstancer prototypes", "mesh instancing"]},
    "02_hair": {"strands": 1_050_000, "points_per_strand": 8, "samples": 256,
                "requirements": ["BasisCurves round hair", "kma_hair shader translation"]},
    "03_fire_smoke": {"grid_resolution": [256, 384, 256], "samples": 256,
                      "requirements": ["OpenVDB density/temperature/flame", "volume emission"]},
    "04_openpbr": {"material_models": ["ND_standard_surface_surfaceshader", "ND_open_pbr_surface_surfaceshader"],
                   "material_variants": 49, "samples": 256,
                   "requirements": ["MaterialX standard_surface", "OpenPBR haze, retroreflectivity and emission"]},
    "05_glass_caustics": {"glass_objects": 144, "samples": 1024,
                          "requirements": ["refractive caustics", "reflective caustics", "MaterialX transmission"]},
    "06_concert_hall": {"instances": 240_000, "area_lights": 48, "samples": 512,
                        "requirements": ["shared prototypes", "area lights", "indirect illumination"]},
    "07_live_cop": {"instances": 60_000, "cop_resolution": [4096, 4096], "samples": 256,
                    "requirements": ["native Houdini Copernicus graph", "live op: texture resolver", "in-process Houdini render"]},
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def attr(prim, name, value, kind):
    prim.CreateAttribute(name, kind, custom=True).Set(value)


def transform(geom, position=(0, 0, 0), scale=(1, 1, 1), rotate=(0, 0, 0)):
    xform = UsdGeom.Xformable(geom)
    xform.AddTranslateOp().Set(Gf.Vec3d(*position))
    if rotate != (0, 0, 0):
        xform.AddRotateXYZOp().Set(Gf.Vec3f(*rotate))
    xform.AddScaleOp().Set(Gf.Vec3f(*scale))


def material(stage, name, model="ND_standard_surface_surfaceshader", **values):
    mat = UsdShade.Material.Define(stage, "/World/Looks/" + name)
    shader = UsdShade.Shader.Define(stage, str(mat.GetPath()) + "/Surface")
    shader.CreateIdAttr(model)
    shader.CreateOutput("out", Sdf.ValueTypeNames.Token)
    for key, value in values.items():
        kind = Sdf.ValueTypeNames.Color3f if isinstance(value, tuple) else Sdf.ValueTypeNames.Float
        shader.CreateInput(key, kind).Set(value)
    mat.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "out")
    return mat


def bind(geom, mat):
    UsdShade.MaterialBindingAPI.Apply(geom.GetPrim()).Bind(mat)


def cube(stage, name, position, scale, mat, rotate=(0, 0, 0)):
    geom = UsdGeom.Cube.Define(stage, "/World/" + name)
    geom.CreateSizeAttr(2)
    transform(geom, position, scale, rotate)
    bind(geom, mat)
    return geom


def sphere(stage, name, position, radius, mat):
    geom = UsdGeom.Sphere.Define(stage, "/World/" + name)
    geom.CreateRadiusAttr(radius)
    transform(geom, position)
    bind(geom, mat)
    return geom


def camera(stage, eye, target, focal=42):
    cam = UsdGeom.Camera.Define(stage, "/World/Camera")
    cam.CreateFocalLengthAttr(focal)
    cam.CreateHorizontalApertureAttr(36)
    cam.CreateVerticalApertureAttr(36 * 2160 / 3840)
    cam.CreateClippingRangeAttr(Gf.Vec2f(0.01, 10000))
    view = Gf.Matrix4d().SetLookAt(Gf.Vec3d(*eye), Gf.Vec3d(*target), Gf.Vec3d(0, 1, 0))
    UsdGeom.Xformable(cam).AddTransformOp().Set(view.GetInverse())


def light(stage, name, position, color=(1, 1, 1), intensity=1500, radius=1):
    lamp = UsdLux.SphereLight.Define(stage, "/World/Lights/" + name)
    lamp.CreateIntensityAttr(intensity)
    lamp.CreateColorAttr(Gf.Vec3f(*color))
    lamp.CreateRadiusAttr(radius)
    transform(lamp, position)
    return lamp


def base(stage, key):
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(stage, 1)
    world = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(world.GetPrim())
    stage.SetMetadata("renderSettingsPrimPath", SETTINGS)
    settings = UsdRender.Settings.Define(stage, SETTINGS)
    settings.CreateCameraRel().SetTargets(["/World/Camera"])
    settings.CreateResolutionAttr(Gf.Vec2i(*RESOLUTION))
    attr(settings.GetPrim(), "cycles:samples", SCENES[key]["samples"], Sdf.ValueTypeNames.Int)
    attr(settings.GetPrim(), "cycles:seed", SEED, Sdf.ValueTypeNames.Int)
    attr(settings.GetPrim(), "cycles:use_adaptive_sampling", False, Sdf.ValueTypeNames.Bool)
    attr(settings.GetPrim(), "cycles:use_denoising", False, Sdf.ValueTypeNames.Bool)
    attr(settings.GetPrim(), "cycles:max_bounces", 12, Sdf.ValueTypeNames.Int)
    var = UsdRender.Var.Define(stage, "/Render/Beauty")
    var.CreateDataTypeAttr("color4f")
    var.CreateSourceTypeAttr("raw")
    var.CreateSourceNameAttr("C")
    product = UsdRender.Product.Define(stage, "/Render/Product")
    product.CreateProductTypeAttr("raster")
    product.CreateProductNameAttr(key + ".exr")
    product.CreateOrderedVarsRel().SetTargets([var.GetPath()])
    settings.CreateProductsRel().SetTargets([product.GetPath()])
    sky = UsdLux.DomeLight.Define(stage, "/World/Lights/Sky")
    sky.CreateIntensityAttr(0.18)
    floor = material(stage, "Floor", base_color=(0.12, 0.15, 0.19), specular_roughness=0.35)
    return settings, floor


def mesh(stage, path, points, faces, mat):
    geom = UsdGeom.Mesh.Define(stage, path)
    geom.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(np.asarray(points, dtype=np.float32)))
    geom.CreateFaceVertexCountsAttr(Vt.IntArray([len(face) for face in faces]))
    geom.CreateFaceVertexIndicesAttr(Vt.IntArray([int(index) for face in faces for index in face]))
    geom.CreateSubdivisionSchemeAttr("none")
    bind(geom, mat)
    return geom


def tree_prototype(stage):
    points, faces = [], []
    for y, radius in [(0, .22), (6, .12), (1.2, 2.2), (3.0, 1.7), (4.5, 1.2)]:
        start = len(points)
        for angle in np.arange(8) * (math.pi / 4):
            points.append((math.cos(angle) * radius, y, math.sin(angle) * radius))
        if y in (0, 6):
            continue
        apex = len(points)
        points.append((0, y + 3, 0))
        faces.extend([(start + i, start + (i + 1) % 8, apex) for i in range(8)])
    faces.extend([(i, (i + 1) % 8, 8 + (i + 1) % 8, 8 + i) for i in range(8)])
    mat = material(stage, "Conifer", base_color=(0.025, .14, .06), specular_roughness=.7)
    return mesh(stage, "/World/Assets/Conifer", points, faces, mat)


def instancer(stage, path, prototype, positions, scales=None, indices=None):
    geom = UsdGeom.PointInstancer.Define(stage, path)
    geom.CreatePrototypesRel().SetTargets([prototype.GetPath()])
    geom.CreateProtoIndicesAttr(Vt.IntArray.FromNumpy(np.zeros(len(positions), dtype=np.int32) if indices is None else indices))
    geom.CreatePositionsAttr(Vt.Vec3fArray.FromNumpy(np.asarray(positions, dtype=np.float32)))
    if scales is not None:
        geom.CreateScalesAttr(Vt.Vec3fArray.FromNumpy(np.asarray(scales, dtype=np.float32)))
    return geom


def forest(stage, root):
    _, floor = base(stage, "01_forest")
    rng = np.random.default_rng(SEED)
    proto = tree_prototype(stage)
    count = SCENES["01_forest"]["instances"] // 2
    for index in range(2):
        positions = rng.uniform(-512, 512, (count, 3)).astype(np.float32)
        positions[:, 1] = 8 * np.sin(positions[:, 0] / 65) * np.cos(positions[:, 2] / 90)
        scale = rng.uniform(.45, 1.35, (count, 1)).astype(np.float32)
        instancer(stage, f"/World/Forest{index}", proto, positions, np.repeat(scale, 3, axis=1))
    n = 513
    x, z = np.meshgrid(np.linspace(-520, 520, n), np.linspace(-520, 520, n))
    points = np.stack((x, 8 * np.sin(x / 65) * np.cos(z / 90) - .1, z), axis=-1).reshape(-1, 3)
    a = np.arange((n - 1) * (n - 1)).reshape(n - 1, n - 1)
    a = (a // (n - 1)) * n + a % (n - 1)
    faces = np.stack((a, a + n, a + n + 1, a + 1), axis=-1).reshape(-1, 4)
    mesh(stage, "/World/Terrain", points, faces, floor)
    camera(stage, (360, 185, 420), (0, 8, 0), 45)
    sun = UsdLux.DistantLight.Define(stage, "/World/Lights/Sun")
    sun.CreateIntensityAttr(3)
    sun.CreateAngleAttr(1.0)
    transform(sun, rotate=(-35, -45, 0))


def hair(stage, root):
    _, floor = base(stage, "02_hair")
    rng = np.random.default_rng(SEED)
    mat = material(stage, "Hair", "kma_hair", color=(.18, .045, .015), tint=(.85, .52, .24),
                   roughness=.26, radial_roughness=.35, ior=1.55)
    skin = material(stage, "Scalp", base_color=(.10, .035, .018), specular_roughness=.45)
    sphere(stage, "Scalp", (0, 1.6, 0), 1, skin)
    for chunk in range(7):
        count, vertices = 150_000, SCENES["02_hair"]["points_per_strand"]
        theta = rng.uniform(0, 2 * np.pi, count)
        phi = np.arccos(rng.uniform(-.12, 1, count))
        roots = np.stack((np.sin(phi) * np.cos(theta), np.cos(phi), np.sin(phi) * np.sin(theta)), axis=-1).astype(np.float32)
        t = np.linspace(0, 1, vertices, dtype=np.float32)[None, :, None]
        points = roots[:, None, :] * (1 + .18 * t)
        points[:, :, 0] += .38 * t[0, :, 0] ** 2
        points[:, :, 1] += 1.6 - rng.uniform(.65, 1.25, count)[:, None] * t[0, :, 0] ** 2
        points[:, :, 2] += .10 * np.sin(10 * t[0, :, 0] + theta[:, None]) * t[0, :, 0]
        curves = UsdGeom.BasisCurves.Define(stage, f"/World/Hair/Chunk{chunk}")
        curves.CreateTypeAttr("linear")
        curves.CreateCurveVertexCountsAttr(Vt.IntArray.FromNumpy(np.full(count, vertices, dtype=np.int32)))
        curves.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(points.reshape(-1, 3).astype(np.float32)))
        curves.CreateWidthsAttr(Vt.FloatArray([.0012]))
        curves.SetWidthsInterpolation("constant")
        bind(curves, mat)
    cube(stage, "Plinth", (0, -.1, 0), (1.5, .1, 1.5), floor)
    camera(stage, (3.6, 2.5, 5.2), (0, 1.5, 0), 58)
    light(stage, "WarmKey", (-3, 5, 3), (1, .72, .44), 1800, 1.6)
    light(stage, "CoolRim", (2, 3, -2), (.35, .58, 1), 3000, 1)


def vdb_asset(root):
    """Analytic plume fields: a render workload, explicitly not a pyro simulation."""
    import hou
    nx, ny, nz = SCENES["03_fire_smoke"]["grid_resolution"]
    x = np.linspace(-2.5, 2.5, nx, dtype=np.float32)[None, None, :]
    y = np.linspace(0, 7.5, ny, dtype=np.float32)[None, :, None]
    z = np.linspace(-2.5, 2.5, nz, dtype=np.float32)[:, None, None]
    radius = .3 + .20 * y
    radial = ((x - .35 * np.sin(y * 1.9)) ** 2 + (z - .25 * np.cos(y * 1.4)) ** 2) / radius ** 2
    turbulence = np.clip(.65 + .20 * np.sin(x * 12 + y * 7) * np.cos(z * 9 - y * 5), 0, 1)
    envelope = np.exp(-radial * 1.9) * np.clip(1 - y / 7.5, 0, 1)
    density = np.where(envelope > .015, envelope * turbulence * 3, 0).astype(np.float32)
    flame = (envelope * np.exp(-y * .65) * turbulence).astype(np.float32)
    temperature = np.where(flame > .015, 900 + flame * 1800, 0).astype(np.float32)
    geo = hou.Geometry()
    geo.addAttrib(hou.attribType.Prim, "name", "")
    for name, values in (("density", density), ("temperature", temperature), ("flame", flame)):
        volume = geo.createVolume(nx, ny, nz, hou.BoundingBox(-2.5, 0, -2.5, 2.5, 7.5, 2.5))
        volume.setAttribValue("name", name)
        volume.setAllVoxelsFromString(np.ascontiguousarray(values))
    dense = root / "plume.bgeo.sc"
    geo.saveToFile(str(dense))
    network = hou.node("/obj").createNode("geo", "gallery_vdb_generation")
    try:
        source = network.createNode("file")
        source.parm("file").set(str(dense))
        convert = network.createNode("convertvdb")
        convert.setInput(0, source)
        convert.parm("conversion").set("vdb")
        convert.parm("vdbclass").set("fog")
        convert.cook(force=True)
        if convert.errors():
            raise RuntimeError(convert.errors())
        result = root / "fire_smoke.vdb"
        convert.geometry().saveToFile(str(result))
        counts = {prim.stringAttribValue("name"): prim.intrinsicValue("activevoxelcount")
                  for prim in convert.geometry().prims()}
        return result, counts
    finally:
        network.destroy()
        dense.unlink(missing_ok=True)


def fire_smoke(stage, root):
    _, floor = base(stage, "03_fire_smoke")
    path, counts = vdb_asset(root)
    volume = UsdVol.Volume.Define(stage, "/World/FireSmoke")
    for name in ("density", "temperature", "flame"):
        field = UsdVol.OpenVDBAsset.Define(stage, str(volume.GetPath()) + "/" + name)
        field.CreateFilePathAttr(Sdf.AssetPath(path.name))
        field.CreateFieldNameAttr(name)
        volume.CreateFieldRelationship(name, field.GetPath())
    mat = UsdShade.Material.Define(stage, "/World/Looks/Smoke")
    shader = UsdShade.Shader.Define(stage, str(mat.GetPath()) + "/Volume")
    shader.CreateIdAttr("ND_standard_volume_surfaceshader")
    shader.CreateOutput("out", Sdf.ValueTypeNames.Token)
    shader.CreateInput("density", Sdf.ValueTypeNames.Float).Set(1.5)
    shader.CreateInput("density_attribute", Sdf.ValueTypeNames.String).Set("density")
    shader.CreateInput("color", Sdf.ValueTypeNames.Color3f).Set((.15, .18, .22))
    shader.CreateInput("blackbody_intensity", Sdf.ValueTypeNames.Float).Set(1)
    shader.CreateInput("temperature", Sdf.ValueTypeNames.Float).Set(1)
    shader.CreateInput("temperature_attribute", Sdf.ValueTypeNames.String).Set("temperature")
    mat.CreateVolumeOutput().ConnectToSource(shader.ConnectableAPI(), "out")
    bind(volume, mat)
    cube(stage, "Ground", (0, -.1, 0), (30, .1, 30), floor)
    camera(stage, (10, 5.5, 14), (0, 3, 0), 52)
    light(stage, "Rim", (-3, 7, -3), (.35, .55, 1), 3500, 2)
    return {"active_voxels": counts, "field_producer": "analytic plume; not simulated pyro"}


def openpbr(stage, root):
    _, floor = base(stage, "04_openpbr")
    for row in range(7):
        for col in range(7):
            is_open = (row + col) % 2 == 0
            values = ({"base_color": (.12 + .08 * row, .04 + .09 * col, .25),
                       "base_metalness": row / 6, "specular_roughness": .04 + col / 7,
                       "specular_haze": row / 9, "retroreflectivity": col / 8}
                      if is_open else {"base_color": (.1 + row * .08, .18, .05 + col * .09),
                                       "metalness": row / 6, "specular_roughness": .04 + col / 7})
            model = "ND_open_pbr_surface_surfaceshader" if is_open else "ND_standard_surface_surfaceshader"
            if is_open and row == 6:
                values.update(emission_weight=.5, emission_color=(1.0, .14, .025))
            mat = material(stage, f"Swatch{row}_{col}", model, **values)
            sphere(stage, f"Swatch{row}_{col}", ((col - 3) * 1.1, .55, (row - 3) * 1.1), .46, mat)
    cube(stage, "StudioFloor", (0, -.05, 0), (9, .05, 9), floor)
    camera(stage, (7, 9, 10), (0, .3, 0), 50)
    light(stage, "KeySoftbox", (-3, 8, 3), (1, .87, .72), 3500, 3)
    light(stage, "RimSoftbox", (4, 4, -5), (.65, .78, 1), 3000, 2)


def glass(stage, root):
    settings, floor = base(stage, "05_glass_caustics")
    for key in ("caustics_reflective", "caustics_refractive"):
        attr(settings.GetPrim(), "cycles:" + key, True, Sdf.ValueTypeNames.Bool)
    for key in ("max_bounces", "transmission_bounces"):
        attr(settings.GetPrim(), "cycles:" + key, 24, Sdf.ValueTypeNames.Int)
    for index in range(144):
        row, col = divmod(index, 12)
        mat = material(stage, f"Glass{index}", base_color=(.75 + row / 50, .85, .98),
                       transmission=1, specular_roughness=.015 + col / 400, specular_IOR=1.45 + row / 50)
        sphere(stage, f"Glass{index}", ((col - 5.5) * 1.1, .65, (row - 5.5) * 1.1), .5, mat)
    cube(stage, "CausticReceiver", (0, -.05, 0), (12, .05, 12), floor)
    camera(stage, (12, 11, 17), (0, .3, 0), 48)
    light(stage, "FocusedSource", (-2, 8, 1), (1, .86, .65), 6500, .12)
    light(stage, "Edge", (6, 5, -4), (.5, .65, 1), 1200, 2)


def concert(stage, root):
    _, floor = base(stage, "06_concert_hall")
    velvet = material(stage, "Velvet", base_color=(.22, .008, .015), specular_roughness=.55)
    proto = UsdGeom.Xform.Define(stage, "/World/Assets/Seat")
    cube(stage, "Assets/Seat/Cushion", (0, .45, 0), (.4, .12, .4), velvet)
    cube(stage, "Assets/Seat/Back", (0, .85, -.34), (.4, .45, .08), velvet)
    timber = material(stage, "HallTimber", base_color=(.19, .085, .035), specular_roughness=.4)
    for block in range(4):
        count = 60_000
        index = np.arange(count)
        positions = np.stack(((index % 300) * 1.1 - 165 + (block % 2) * 340,
                              (index // 300) * .12,
                              (index // 300) * 1.25 + (block // 2) * 260), axis=-1).astype(np.float32)
        instancer(stage, f"/World/Seating/Block{block}", proto, positions)
    cube(stage, "HallFloor", (170, -1, 240), (360, 1, 280), floor)
    cube(stage, "HallCeiling", (170, 80, 240), (360, 1, 280), timber)
    cube(stage, "LeftWall", (-190, 40, 240), (1, 40, 280), timber)
    cube(stage, "RightWall", (530, 40, 240), (1, 40, 280), timber)
    cube(stage, "StageWall", (170, 40, -40), (360, 40, 1), timber)
    cube(stage, "RearWall", (170, 40, 520), (360, 40, 1), timber)
    for tier in range(200):
        height = .12 * tier
        for bank in range(2):
            cube(stage, f"Tiers/Bank{bank}Tier{tier}", (170, height / 2 - .1, tier * 1.25 + bank * 260),
                 (340, max(.1, height / 2), .625), floor)
    for index in range(48):
        row, col = divmod(index, 8)
        lamp = UsdLux.RectLight.Define(stage, f"/World/Lights/Panel{index}")
        lamp.CreateIntensityAttr(2400)
        lamp.CreateWidthAttr(8)
        lamp.CreateHeightAttr(4)
        transform(lamp, (col * 75 - 100, 65, row * 75), rotate=(-90, 0, 0))
    camera(stage, (170, 55, 500), (170, 18, 160), 26)


def live_cop(stage, root):
    import hou
    _, floor = base(stage, "07_live_cop")
    network = hou.node("/img").createNode("copnet", "gallery_live_cop")
    source = network.createNode("checkerboard", "source")
    source.parmTuple("even").set((.04, .35, .9, 1))
    source.parmTuple("odd").set((.95, .18, .025, 1))
    network.parm("setres").set(1)
    network.parmTuple("res").set((4096, 4096))
    texture_path = "op:" + source.path()
    mat = material(stage, "LiveCop", base_color=(1, 1, 1), specular_roughness=.22)
    shader = UsdShade.Shader(stage.GetPrimAtPath(str(mat.GetPath()) + "/Surface"))
    image = UsdShade.Shader.Define(stage, str(mat.GetPath()) + "/CopTexture")
    image.CreateIdAttr("ND_image_color3")
    image.CreateOutput("out", Sdf.ValueTypeNames.Color3f)
    image.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(texture_path))
    shader.GetInput("base_color").ConnectToSource(image.ConnectableAPI(), "out")
    panel = mesh(stage, "/World/Assets/Panel", [(-.45, 0, 0), (.45, 0, 0), (.45, .9, 0), (-.45, .9, 0)], [(0, 1, 2, 3)], mat)
    UsdGeom.PrimvarsAPI(panel).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, "vertex").Set(
        Vt.Vec2fArray([(0, 0), (1, 0), (1, 1), (0, 1)]))
    index = np.arange(60_000)
    positions = np.stack(((index % 300) * 1.1 - 165, (index // 300) * 1.1, np.zeros_like(index)), axis=-1).astype(np.float32)
    instancer(stage, "/World/LiveScreens", panel, positions)
    camera(stage, (40, 110, 280), (0, 105, 0), 42)
    light(stage, "Softbox", (0, 150, 90), (1, 1, 1), 25000, 50)
    # Persist the actual node graph so a native Houdini process can resolve op:.
    lop = hou.node("/stage").createNode("sublayer", "gallery_live_cop_scene")
    lop.parm("filepath1").set(str(root / "scene.usdc"))
    lop.setDisplayFlag(True)
    hip = root / "live_cop.hip"
    hou.hipFile.save(str(hip))
    return {"hip": hip.name, "texture": texture_path,
            "live_edit": {"node": source.path(), "parameter": "even", "from": [.04, .35, .9, 1], "to": [1, 0, 0, 1]},
            "render_mode": "husk_prerender_load_hip", "requires_native_preload_proof": True}


BUILDERS = {"01_forest": forest, "02_hair": hair, "03_fire_smoke": fire_smoke,
            "04_openpbr": openpbr, "05_glass_caustics": glass,
            "06_concert_hall": concert, "07_live_cop": live_cop}


def build(key: str, output: Path):
    started = time.perf_counter()
    root = output.resolve() / key
    root.mkdir(parents=True, exist_ok=True)
    scene = root / "scene.usdc"
    if scene.exists():
        raise FileExistsError(f"Refusing to overwrite an existing scene: {scene}")
    stage = Usd.Stage.CreateNew(str(scene))
    extra = BUILDERS[key](stage, root) or {}
    stage.GetRootLayer().Save()
    del stage
    receipt = {"schema": 1, "scene": key, "seed": SEED, "resolution": list(RESOLUTION),
               "generator_sha256": sha256(Path(__file__)), "usd_version": list(Usd.GetVersion()),
               "numpy_version": np.__version__,
               "contract": SCENES[key], "settings": SETTINGS, "scene_file": str(scene),
               "assets": [{"path": path.name, "sha256": sha256(path), "bytes": path.stat().st_size}
                          for path in sorted(root.iterdir()) if path.is_file()],
               "generation_elapsed_s": time.perf_counter() - started, "generation": extra,
               "qualification": "authored; native render and owner visual review required"}
    (root / "scene.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"scene": key, "receipt": str(root / "scene.json"), "elapsed_s": receipt["generation_elapsed_s"]}), flush=True)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scene", choices=["all", *SCENES], default="all")
    args = parser.parse_args()
    for key in SCENES if args.scene == "all" else [args.scene]:
        build(key, args.output)


if __name__ == "__main__":
    main()
