# SPDX-License-Identifier: Apache-2.0
"""Reopen classic HDA/HDK artifacts and recompute artist-socket pixel witnesses."""
from __future__ import annotations

import json
import ast
import math
from pathlib import Path
import re

from native_image_evidence import clean_process, normalized_path, read_exr, sha

ROOT = Path(__file__).resolve().parents[2]
CASES = (
    "rgb_identity", "rgb_middle", "vector_identity", "vector_middle",
    "ramp_color_base", "ramp_color_middle", "ramp_alpha_full", "ramp_alpha_quarter",
    "udim_one", "udim_two", "mask_zero", "mask_hex_full", "mask_decimal_full",
    "transform_identity", "transform_translate", "transform_rotate", "transform_disabled",
)
CHECKS = {"rgb_middle_only", "vector_middle_only", "ramp_color_middle_only", "ramp_alpha",
          "udim_multiparm", "full_uint32_extraction_and_trace", "matrix_translation",
          "matrix_rotation", "matrix_disabled", "spatial_coordinate_control"}


def receipt_errors(data: dict, renderer_sha256: str) -> list[str]:
    try:
        errors = []
        if (data.get("schema") != "cycles_houdini.classic_artist_sockets.v1" or data.get("status") != "pass" or
                data.get("profile") != "classic CPU/SVM" or data.get("gpu_execution") is not False or
                data.get("renderer_sha256") != renderer_sha256):
            errors.append("classic artist-socket receipt profile/module identity differs")
        if len(data["renders"]) != 17 or {r["case"] for r in data["renders"]} != set(CASES):
            errors.append("classic socket receipt requires all seventeen actual ROP renders")
        if set(data["checks"]) != CHECKS or any(value is not True for value in data["checks"].values()):
            errors.append("classic socket receipt requires every causal socket check")
        for field in ("renderer_sha256", "producer_sha256", "fixture_sha256", "catalog_sha256", "hython_sha256"):
            if not re.fullmatch(r"[a-f0-9]{64}", data.get(field, "")):
                errors.append("missing classic source/module/tool hash: " + field)
        for render in data["renders"]:
            if render["passed"] is not True or not clean_process(render["job"]):
                errors.append("classic socket render failed/crashed/required cleanup: " + render["case"])
            if render["job"]["log_file"] != render["case"] + "/render.log":
                errors.append("classic socket log does not identify its retained case")
            command = render["job"]["command"]
            if (normalized_path(command[0]).rsplit("/", 1)[-1].lower() not in ("hython", "hython.exe") or
                    normalized_path(command[1]).rsplit("/", 1)[-1] != "artist_socket_fixture.py" or
                    command[command.index("--case") + 1] != render["case"] or
                    normalized_path(command[command.index("--renderer-library") + 1]) !=
                    normalized_path(data["renderer_library"])):
                errors.append("classic socket command did not invoke the public Houdini/ROP fixture")
        return errors
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        return ["malformed classic socket receipt: " + str(error)]


def mean(image, channel, x0=8, x1=56):
    return sum(image.pixel(x, y)[channel] for y in range(8, 56) for x in range(x0, x1)) / (48 * (x1 - x0))


def pixel_checks(images: dict) -> dict[str, bool]:
    for image in images.values():
        if (image.width, image.height, image.channels) != (64, 64, ("R", "G", "B", "A")):
            raise ValueError("actual classic image dimensions/channels differ")

    def constant(case, expected):
        return all(max(abs(images[case].pixel(x, y)[c] - expected[c]) for c in range(3)) < .008
                   for x, y in ((16, 16), (48, 16), (16, 48), (48, 48), (32, 32)))

    def middle(first, second):
        return (constant(first, (.2, .4, .6)) and constant(second, (.2, .8, .6)) and
                abs(mean(images[first], 0) - mean(images[second], 0)) < .003 and
                abs(mean(images[first], 2) - mean(images[second], 2)) < .003 and
                mean(images[second], 1) - mean(images[first], 1) > .3)

    def relation(case, expected):
        return max(abs(images[case].pixel(x, y)[c] - expected(images["transform_identity"].pixel(x, y))[c])
                   for y in range(10, 54) for x in range(10, 54) for c in range(3)) < .004

    checks = {
        "rgb_middle_only": middle("rgb_identity", "rgb_middle"),
        "vector_middle_only": middle("vector_identity", "vector_middle"),
        "ramp_color_middle_only": middle("ramp_color_base", "ramp_color_middle"),
        "ramp_alpha": constant("ramp_alpha_full", (.2, .4, .6)) and
                      constant("ramp_alpha_quarter", (.05, .1, .15)),
        "udim_multiparm": all(abs(mean(images[case], c, 8, 24) - value) < .008
                              for case in ("udim_one", "udim_two") for c, value in enumerate((.8, .1, .05))) and
                          all(abs(mean(images["udim_two"], c, 40, 56) - value) < .008
                              for c, value in enumerate((.05, .8, .1))) and
                          abs(mean(images["udim_one"], 1, 40, 56) - mean(images["udim_two"], 1, 40, 56)) > .2,
        "full_uint32_extraction_and_trace": constant("mask_zero", (1., 1., 1.)) and
                                           constant("mask_hex_full", (0., 0., 0.)) and
                                           constant("mask_decimal_full", (0., 0., 0.)),
        # ob_tfm describes the coordinate object's object-to-world placement.
        # TextureCoordinateNode's SVM and OSL compilers both invert it, then
        # sample world-space P in that object's coordinates. With C=.2*P+.5,
        # inverse translation subtracts .2*T and inverse Rz90 maps (R,G)->(G,1-R).
        "matrix_translation": relation("transform_translate", lambda p: (p[0] - .1, p[1] + .05, p[2] - .15)),
        "matrix_rotation": relation("transform_rotate", lambda p: (p[1], 1. - p[0], p[2])),
        "matrix_disabled": relation("transform_disabled", lambda p: p),
        "spatial_coordinate_control": images["transform_identity"].stats()["StdDev"][0] > .05 and
                                      images["transform_identity"].stats()["StdDev"][1] > .05,
    }
    return checks


def _source_errors(record: dict, case: str) -> list[str]:
    errors = []
    nodes = {node["name"]: node for node in record["nodes"]}
    pattern = nodes["Pattern"]
    parameters = pattern["parameters"]

    def value(name):
        values = parameters[name]
        return values[0] if len(values) == 1 else values

    def close(actual, expected):
        if isinstance(expected, list):
            return (isinstance(actual, list) and len(actual) == len(expected) and
                    all(close(a, b) for a, b in zip(actual, expected)))
        return type(actual) in (int, float) and math.isfinite(actual) and abs(actual - expected) <= 1e-6

    if case.startswith(("rgb_", "vector_")):
        if pattern["type"] != "cycles::" + ("rgb_curves" if case.startswith("rgb_") else "vector_curves") + "::1.0":
            errors.append("actual generated curve HDA type differs")
        expected = [[0., .8, 0.], [1., .8, 1.]] if case.endswith("middle") else [[0., 0., 0.], [1., 1., 1.]]
        if (not close(parameters["curves"]["values"], expected) or parameters["curves"]["keys"] != [0., 1.] or
                parameters["curves"]["basis"] != ["rampBasis.Linear"] * 2 or
                value("fac") != 1 or value("min_x") != 0 or value("max_x") != 1 or
                not close(value("value"), [.2, .4, .6])):
            errors.append("actual per-channel curve authoring differs")
    elif case.startswith("ramp_"):
        color = [.2, .8 if case == "ramp_color_middle" else .4, .6]
        alpha = .25 if case == "ramp_alpha_quarter" else 1.
        if (pattern["type"] != "cycles::rgb_ramp::1.0" or not close(parameters["ramp"]["values"], [color, color]) or
                not close(parameters["ramp_alpha"]["values"], [alpha, alpha]) or
                not close(value("fac"), .4) or value("interpolate") != 1 or
                any(parameters[name]["keys"] != [0., 1.] or parameters[name]["basis"] != ["rampBasis.Linear"] * 2
                    for name in ("ramp", "ramp_alpha"))):
            errors.append("actual color/alpha ramp authoring differs")
    elif case.startswith("udim_"):
        count = 1 if case == "udim_one" else 2
        if (pattern["type"] != "cycles::image_texture::1.0" or value("tiles") != count or
                value("filename").replace("\\", "/").rsplit("/", 1)[-1] != "tile.<UDIM>.exr" or
                value("colorspace") != "data" or value("interpolation") != "closest" or
                [value("tiles_item" + str(i)) for i in range(1, count + 1)] != list(range(1001, 1001 + count))):
            errors.append("actual generated UDIM integer multiparm differs")
    elif case.startswith("mask_"):
        expected = {"mask_zero": "0", "mask_hex_full": "0xFFFFFFFF", "mask_decimal_full": "4294967295"}[case]
        if pattern["type"] != "cycles::raycast::1.0" or value("trace_set_mask") != expected:
            errors.append("actual UINT artist string parameter differs")
        direction = nodes.get("Direction", {})
        if (direction.get("type") != "cycles::combine_xyz::1.0" or
                direction.get("parameters") != {"x": [0.], "y": [0.], "z": [-1.]}):
            errors.append("actual raycast direction must come from the connected world-space vector")
    else:
        identity = [1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.]
        translated = identity[:12] + [.5, -.25, .75, 1.]
        rotated = [0., 1., 0., 0., -1., 0., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.]
        expected = translated if case in ("transform_translate", "transform_disabled") else (
            rotated if case == "transform_rotate" else identity)
        if (pattern["type"] != "cycles::texture_coordinate::1.0" or value("ob_tfm") != expected or
                value("use_transform") != (0 if case == "transform_disabled" else 1)):
            errors.append("actual row-major coordinate matrix authoring differs")
    for node in nodes.values():
        if any(connection["source"] == node["name"] for connection in node["connections"]):
            errors.append("actual material connection source incorrectly refers to itself")
    edges = {(node["name"], c["input"], c["source"], c["output"])
             for node in nodes.values() for c in node["connections"]}
    if case.startswith(("rgb_", "vector_")):
        required = {("emission", "color", "Pattern", "value")}
    elif case.startswith("ramp_"):
        required = {("emission", "color", "Pattern", "color"), ("emission", "strength", "Pattern", "alpha")}
    elif case.startswith("udim_"):
        required = {("emission", "color", "Pattern", "color"), ("Pattern", "vector", "Coordinates", "UV")}
    elif case.startswith("mask_"):
        required = {("emission", "strength", "Pattern", "is_hit"), ("Pattern", "position", "Coordinates", "position"),
                    ("Pattern", "direction", "Direction", "vector")}
    else:
        required = {("emission", "color", "Shift", "vector"), ("Shift", "vector1", "Scale", "vector"),
                    ("Scale", "vector1", "Pattern", "object")}
    if edges != required:
        errors.append("actual generated HDA graph does not connect the artist socket to the rendered closure")
    return errors


def _artifact_errors(data: dict, directory: Path) -> list[str]:
    errors = []
    for filename, field, source in (
        ("producer.py", "producer_sha256", ROOT / "tests/classic/gate_artist_sockets.py"),
        ("fixture.py", "fixture_sha256", ROOT / "tests/classic/artist_socket_fixture.py")):
        if (sha(directory / filename) != data[field] or
                (directory / filename).read_bytes().replace(b"\r\n", b"\n") != source.read_bytes().replace(b"\r\n", b"\n")):
            errors.append("actual classic gate/source bytes differ: " + filename)
    if sha(directory / "catalog.json") != data["catalog_sha256"]:
        errors.append("actual retained classic catalog differs")
    catalog = json.loads((directory / "catalog.json").read_bytes())
    nodes = {n.get("runtime_type", n.get("id")): n for n in catalog["nodes"]}
    for name, parameter, expected in (("rgb_curves", "curves", "color_array"),
                                      ("vector_curves", "curves", "vector_array"),
                                      ("rgb_ramp", "ramp", "color_array"),
                                      ("rgb_ramp", "ramp_alpha", "float_array"),
                                      ("image_texture", "tiles", "int_array"),
                                      ("raycast", "trace_set_mask", "uint"),
                                      ("texture_coordinate", "ob_tfm", "transform")):
        types = {socket["name"]: socket["type"] for socket in nodes[name]["inputs"]}
        actual = types[parameter]
        if actual.startswith("array_"):
            actual = actual.removeprefix("array_") + "_array"
        if actual != expected:
            errors.append("retained actual native catalog artist socket type differs: " + name + ":" + parameter)
    images = {}
    for render in data["renders"]:
        case = render["case"]; root = directory / case
        log = (root / "render.log").read_text(encoding="utf-8", errors="replace")
        if sha(root / "render.log") != render["job"]["log_sha256"]:
            errors.append("actual classic job log differs: " + case)
        if (f"CLASSIC_ARTIST_SOCKET {case} pass" not in log or
                re.search(r"HDCYCLES_RENDER_ERROR|Traceback \(most recent|Fatal error|Access violation", log, re.I)):
            errors.append("actual classic process did not complete the public ROP: " + case)
        record = json.loads((root / "fixture_receipt.json").read_bytes())
        if sha(root / "fixture_receipt.json") != render["fixture_receipt_sha256"]:
            errors.append("actual classic fixture receipt differs: " + case)
        if (record["case"] != case or record["status"] != "pass" or record["profile"] != "classic CPU/SVM" or
                record["active_device_type"] != "CPU" or not record["active_device_id"] or record["rop_errors"] or
                record["renderer_sha256"] != data["renderer_sha256"] or
                normalized_path(record["operator_source_path"]) != normalized_path(data["renderer_library"])):
            errors.append("actual public HDK operator/device/module identity differs: " + case)
        for filename, field in (("scene.hip", "scene_sha256"), ("material.py", "material_source_sha256"),
                                ("image.exr", "image_sha256")):
            if sha(root / filename) != record[field]:
                errors.append("actual retained classic scene/material/image differs: " + case)
        source = ast.parse((root / "material.py").read_text(encoding="utf-8"))
        constants = {n.value for n in ast.walk(source) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        if not {node["type"] for node in record["nodes"]}.issubset(constants):
            errors.append("retained actual material source lacks its authored generated HDA operators: " + case)
        errors += [case + ": " + error for error in _source_errors(record, case)]
        if case.startswith("mask_"):
            decimal, hexadecimal = (0, "00000000") if case == "mask_zero" else (4294967295, "FFFFFFFF")
            expected = (f"HDCYCLES_CLASSIC_SOCKET operator=cycles::raycast::1.0 node=Pattern "
                        f"parameter=trace_set_mask type=uint value={decimal} hex={hexadecimal}")
            if expected not in log:
                errors.append("real validated OP_Node UINT extraction marker is absent: " + case)
        if case.startswith("udim_"):
            if set(record["textures"]) != {"tile.1001.exr", "tile.1002.exr"}:
                errors.append("actual classic UDIM input image denominator differs")
            for name, expected_color in (("tile.1001.exr", (.8, .1, .05, 1.)),
                                         ("tile.1002.exr", (.05, .8, .1, 1.))):
                texture = read_exr(root / name)
                if (sha(root / name) != record["textures"][name] or (texture.width, texture.height) != (8, 8) or
                        any(abs(value - expected_color[c]) >= .001
                            for y in range(8) for x in range(8) for c, value in enumerate(texture.pixel(x, y)))):
                    errors.append("actual retained UDIM input texels differ: " + name)
        if not record["definitions"]:
            errors.append("actual generated shader HDA identity is absent: " + case)
        for definition in record["definitions"]:
            retained = directory / "definitions" / definition["sha256"]
            if (not normalized_path(definition["path"]).startswith(normalized_path(record["runtime"]) + "/") or
                    not re.fullmatch("[a-f0-9]{64}", definition["sha256"]) or sha(retained) != definition["sha256"]):
                errors.append("actual retained generated HDA bytes differ: " + case)
        images[case] = read_exr(root / "image.exr", layer="Combined")
    measured = pixel_checks(images)
    errors += ["actual classic pixel causality failed: " + name for name, passed in measured.items() if not passed]
    return errors


def artifact_errors(data: dict, directory: Path) -> list[str]:
    try:
        return receipt_errors(data, data.get("renderer_sha256", "")) or _artifact_errors(data, Path(directory))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, SyntaxError) as error:
        return ["malformed retained classic artist-socket evidence: " + str(error)]
