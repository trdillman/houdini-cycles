#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Author one generated-HDA material and render it through the public classic ROP."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

CASES = (
    "rgb_identity", "rgb_middle", "vector_identity", "vector_middle",
    "ramp_color_base", "ramp_color_middle", "ramp_alpha_full", "ramp_alpha_quarter",
    "udim_one", "udim_two", "mask_zero", "mask_hex_full", "mask_decimal_full",
    "transform_identity", "transform_translate", "transform_rotate", "transform_disabled",
)
IDENTITY = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
TRANSLATE = IDENTITY[:12] + (.5, -.25, .75, 1.)
ROTATE = (0., 1., 0., 0., -1., 0., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    import hou

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, choices=CASES)
    parser.add_argument("--package-dir", required=True, type=Path)
    parser.add_argument("--renderer-library", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    out = args.out_dir.resolve(); out.mkdir(parents=True, exist_ok=True)
    record = dict(case=args.case, status="fail", profile="classic CPU/SVM", nodes=[], definitions=[])
    for filename in ("image.exr", "scene.hip", "fixture_receipt.json", "material.py"):
        (out / filename).unlink(missing_ok=True)
    try:
        runtime = (args.package_dir / "cycles/runtime_stage").resolve()
        if Path(hou.getenv("CYCLES_HOUDINI_ROOT") or "").resolve() != runtime:
            raise RuntimeError("Houdini did not load the selected package runtime")
        from cycles_houdini import shader_nodes

        catalog = json.loads(args.catalog.read_bytes())
        if shader_nodes.CATALOG_SHA256 != catalog["catalog_sha256"]:
            raise RuntimeError("Actual package Python/catalog identities differ")
        record.update(catalog_sha256=sha(args.catalog), runtime=str(runtime),
                      houdini_version=hou.applicationVersionString())
        hou.hipFile.clear(suppress_save_prompt=True)
        obj = hou.node("/obj")
        subject = obj.createNode("geo", "socket_subject", run_init_scripts=False)
        sop = subject.createNode("python", "authored_mesh")
        # The second polygon is behind the camera-facing subject. The raycast
        # follows -Z, so its ordinary global query hits a genuine other polygon.
        sop_code = '''import hou
geo = hou.pwd().geometry()
uv = geo.addAttrib(hou.attribType.Vertex, "uv", (0., 0., 0.))
for z in (0., -1.):
    poly = geo.createPolygon()
    for x, y, u, v in ((-1.,-1.,0.,0.),(1.,-1.,2.,0.),(1.,1.,2.,1.),(-1.,1.,0.,1.)):
        point = geo.createPoint(); point.setPosition((x,y,z))
        vertex = poly.addVertex(point); vertex.setAttribValue(uv,(u,v,0.))
'''
        sop.parm("python").set(sop_code)
        sop.setDisplayFlag(True); sop.setRenderFlag(True)
        if len(sop.geometry().prims()) != 2:
            raise RuntimeError("The actual SOP did not cook two authored polygons")
        camera = obj.createNode("cam", "front")
        camera.parm("tz").set(5.); camera.parm("projection").set("ortho")
        camera.parm("orthowidth").set(2.)
        key = obj.createNode("hlight", "required_key")
        key.parm("tz").set(3.); key.parm("light_intensity").set(.000001)
        material = hou.node("/mat").createNode("cycles::material_builder::1.0", "socket_material")
        output = material.node("cycles_material_output")
        if output is None:
            raise RuntimeError("Generated material builder lacks its native output")
        authored = []

        def node(kind, name, values=None):
            result = material.createNode("cycles::" + kind + "::1.0", name)
            for parameter, value in (values or {}).items():
                target = result.parmTuple(parameter) if isinstance(value, tuple) else result.parm(parameter)
                if target is None:
                    raise RuntimeError(f"Generated HDA is missing {kind}.{parameter}")
                target.set(value)
            authored.append(result)
            return result

        def connect(source, socket, target, input_name):
            target.setNamedInput(input_name, source, socket)

        def ramp(target, name, values):
            parameter = target.parm(name)
            if parameter is None:
                raise RuntimeError("Generated HDA is missing actual ramp: " + name)
            parameter.set(hou.Ramp((hou.rampBasis.Linear,) * 2, (0., 1.), values))

        emission = node("emission", "emission", {"color": (1., 1., 1.), "strength": 1.})
        output.setNamedInput("Closure1", emission, "emission")
        case = args.case
        if case.startswith(("rgb_", "vector_")):
            kind = "rgb_curves" if case.startswith("rgb_") else "vector_curves"
            curves = node(kind, "Pattern", {"fac": 1., "min_x": 0., "max_x": 1.,
                                           "value": (.2, .4, .6)})
            values = ((0., 0., 0.), (1., 1., 1.))
            if case.endswith("middle"):
                values = ((0., .8, 0.), (1., .8, 1.))
            ramp(curves, "curves", values)
            connect(curves, "value", emission, "color")
        elif case.startswith("ramp_"):
            curves = node("rgb_ramp", "Pattern", {"fac": .4, "interpolate": 1})
            color = (.2, .8 if case == "ramp_color_middle" else .4, .6)
            alpha = .25 if case == "ramp_alpha_quarter" else 1.
            ramp(curves, "ramp", (color, color))
            ramp(curves, "ramp_alpha", (alpha, alpha))
            connect(curves, "color", emission, "color")
            connect(curves, "alpha", emission, "strength")
        elif case.startswith("udim_"):
            import numpy as np
            import OpenImageIO as oiio

            for tile, color in ((1001, (.8, .1, .05, 1.)), (1002, (.05, .8, .1, 1.))):
                image = oiio.ImageBuf(oiio.ImageSpec(8, 8, 4, oiio.HALF))
                image.set_pixels(oiio.ROI(0, 8, 0, 8, 0, 1, 0, 4),
                                 np.broadcast_to(np.array(color, dtype=np.float32), (8, 8, 4)).copy())
                if not image.write(str(out / f"tile.{tile}.exr")):
                    raise RuntimeError(image.geterror())
            record["textures"] = {f"tile.{tile}.exr": sha(out / f"tile.{tile}.exr") for tile in (1001, 1002)}
            texture = node("image_texture", "Pattern", {
                "filename": str(out / "tile.<UDIM>.exr"), "interpolation": "closest",
                "colorspace": "data", "missing": (.05, .05, .05)})
            tiles = (1001,) if case == "udim_one" else (1001, 1002)
            texture.parm("tiles").set(len(tiles))
            for index, value in enumerate(tiles, 1):
                texture.parm("tiles_item" + str(index)).set(value)
            coords = node("texture_coordinate", "Coordinates")
            connect(coords, "UV", texture, "vector")
            connect(texture, "color", emission, "color")
        elif case.startswith("mask_"):
            value = {"mask_zero": "0", "mask_hex_full": "0xFFFFFFFF",
                     "mask_decimal_full": "4294967295"}[case]
            cast = node("raycast", "Pattern", {"direction": (0., 0., -1.), "length": 2.,
                                              "only_local": 0, "trace_set_mask": value})
            # Cycles resolves an unlinked LINK_NORMAL socket to the surface normal.
            # A real connection supplies the intended world-space tracing direction.
            direction = node("combine_xyz", "Direction", {"x": 0., "y": 0., "z": -1.})
            connect(direction, "vector", cast, "direction")
            coords = node("geometry", "Coordinates")
            connect(coords, "position", cast, "position")
            connect(cast, "is_hit", emission, "strength")
        else:
            matrix = TRANSLATE if case in ("transform_translate", "transform_disabled") else (
                ROTATE if case == "transform_rotate" else IDENTITY)
            coords = node("texture_coordinate", "Pattern", {
                "use_transform": 0 if case == "transform_disabled" else 1, "ob_tfm": matrix})
            scaled = node("vector_math", "Scale", {"math_type": "scale", "scale": .2})
            shifted = node("vector_math", "Shift", {"math_type": "add", "vector2": (.5, .5, .5)})
            connect(coords, "object", scaled, "vector1")
            connect(scaled, "vector", shifted, "vector1")
            connect(shifted, "vector", emission, "color")

        definitions = {}
        for item in authored:
            definition = item.type().definition()
            library = Path(definition.libraryFilePath()).resolve() if definition else None
            if library is None or not library.is_relative_to(runtime):
                raise RuntimeError("A shader HDA came from outside the selected package")
            spec = next(spec for spec in shader_nodes.NODE_SPECS if spec["type"] == item.type().name())
            dialog = definition.sections()["DialogScript"].contents()
            if dialog.replace("\r\n", "\n") != shader_nodes._dialog_script(spec).replace("\r\n", "\n"):
                raise RuntimeError("The loaded shader HDA differs from the actual package catalog/generator")
            definitions[str(library)] = sha(library)
            parameters = {}
            for parameter_spec in spec["parms"]:
                name = parameter_spec["name"]
                if parameter_spec["parm_type"] == "multiparm_int":
                    count = item.parm(name).evalAsInt()
                    parameters[name] = (count,)
                    for index in range(1, count + 1):
                        child = name + "_item" + str(index)
                        parameters[child] = (item.parm(child).evalAsInt(),)
                elif parameter_spec["parm_type"].startswith("ramp_"):
                    value = item.parm(name).evalAsRamp()
                    parameters[name] = dict(keys=value.keys(), values=value.values(),
                                            basis=[str(b) for b in value.basis()])
                else:
                    parameters[name] = item.parmTuple(name).eval()
            record["nodes"].append(dict(name=item.name(), type=item.type().name(), parameters=parameters,
                connections=[dict(input=item.inputNames()[c.inputIndex()], source=c.inputNode().name(),
                                  output=c.inputNode().outputNames()[c.outputIndex()])
                             for c in item.inputConnections()]))
        record["definitions"] = [dict(path=p, sha256=h) for p, h in sorted(definitions.items())]
        rop = hou.node("/out").createNode("cycles::rop::2.0", "artist_socket_witness")
        actual_dso = Path(rop.type().sourcePath()).resolve()
        if actual_dso != args.renderer_library.resolve():
            raise RuntimeError("The actual HDK ROP operator came from a different native module")
        record["operator_source_path"] = str(actual_dso)
        record["renderer_sha256"] = sha(actual_dso)
        rop.setParms(dict(source_obj=subject.path(), camera=camera.path(), light=key.path(),
                          material=material.path(), samples=4, use_denoise=0, use_adaptive_sampling=0,
                          transparent_background=0, aovs="combined", exr_compression="zip",
                          seed=17, device_type=6, output=str(out / "image.exr")))
        rop.parmTuple("resolution").set((64, 64))
        devices = rop.parm("device_id").menuItems()
        if not devices:
            raise RuntimeError("The public classic ROP did not enumerate a CPU device")
        rop.parm("device_id").set(devices[0])
        scene = out / "scene.hip"
        hou.hipFile.save(str(scene))
        record["scene_sha256"] = sha(scene)
        (out / "material.py").write_text(material.asCode(recurse=True), encoding="utf-8")
        record["material_source_sha256"] = sha(out / "material.py")
        rop.render(frame_range=(1, 1))
        record["rop_errors"] = list(rop.errors())
        record["active_device_type"] = rop.parm("active_device_type").evalAsString()
        record["active_device_id"] = rop.parm("active_device_id").evalAsString()
        if record["rop_errors"] or record["active_device_type"] != "CPU":
            raise RuntimeError("The public classic ROP did not complete on the selected CPU")
        if not (out / "image.exr").is_file() or sha(actual_dso) != record["renderer_sha256"]:
            raise RuntimeError("Missing actual renderer image or native module changed during render")
        record.update(status="pass", image_sha256=sha(out / "image.exr"))
    except Exception as error:
        record["error"] = str(error)
    (out / "fixture_receipt.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print("CLASSIC_ARTIST_SOCKET " + args.case + " " + record["status"], flush=True)
    return 0 if record["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
