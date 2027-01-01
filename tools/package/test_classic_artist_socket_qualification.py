# SPDX-License-Identifier: Apache-2.0
"""Synthetic consumer tests; these artifacts are never renderer qualification."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil

import pytest

import classic_artist_socket_qualification as gate
from native_image_evidence import read_exr, sha
from test_native_pattern_evidence import write_exr as write_scanline_exr

PLUGIN = "C:/synthetic-classic-unit/cycles_houdini_rop.dll"
LIBRARY_SHA = "a" * 64


def write_exr(path, width, height, pixel, compression=0):
    write_scanline_exr(path, width, height, pixel, compression, layer="Combined")


@pytest.mark.parametrize("compression", [0, 2, 3])
@pytest.mark.parametrize("pixel_type", [1, 2])
def test_classic_combined_layer_pixels_are_independently_decoded(tmp_path, compression, pixel_type):
    path = tmp_path / "classic.exr"
    write_scanline_exr(path, 16, 20, lambda x, y: (x / 16, y / 32, .5, 1), compression,
                       layer="Combined", pixel_type=pixel_type)
    assert read_exr(path, layer="Combined").pixel(9, 18) == [9 / 16, 18 / 32, .5, 1]
    with pytest.raises(ValueError): read_exr(path)
    with pytest.raises(ValueError): read_exr(path, layer="Other")


def authored_record(case):
    def node(name, kind, parameters=None, connections=()):
        return dict(name=name, type="cycles::" + kind + "::1.0", parameters=parameters or {},
                    connections=[dict(input=i, source=s, output=o) for i, s, o in connections])

    def ramp(values):
        return dict(keys=[0., 1.], values=values, basis=["rampBasis.Linear"] * 2)

    inputs = [("color", "Pattern", "value")]
    others = []
    if case.startswith(("rgb_", "vector_")):
        values = [[0., .8, 0.], [1., .8, 1.]] if case.endswith("middle") else [[0., 0., 0.], [1., 1., 1.]]
        kind = "rgb_curves" if case.startswith("rgb_") else "vector_curves"
        pattern = node("Pattern", kind, dict(curves=ramp(values), fac=[1.], value=[.2, .4, .6], min_x=[0.], max_x=[1.]))
    elif case.startswith("ramp_"):
        color = [.2, .8 if case == "ramp_color_middle" else .4, .6]
        alpha = .25 if case == "ramp_alpha_quarter" else 1.
        pattern = node("Pattern", "rgb_ramp", dict(ramp=ramp([color, color]), ramp_alpha=ramp([alpha, alpha]),
                                                  fac=[.4], interpolate=[1]))
        inputs = [("color", "Pattern", "color"), ("strength", "Pattern", "alpha")]
    elif case.startswith("udim_"):
        count = 1 if case == "udim_one" else 2
        parameters = dict(tiles=[count], tiles_item1=[1001], filename=["C:/unit/tile.<UDIM>.exr"],
                          colorspace=["data"], interpolation=["closest"])
        if count == 2: parameters["tiles_item2"] = [1002]
        pattern = node("Pattern", "image_texture", parameters, [("vector", "Coordinates", "UV")])
        others = [node("Coordinates", "texture_coordinate")]
        inputs = [("color", "Pattern", "color")]
    elif case.startswith("mask_"):
        mask = {"mask_zero": "0", "mask_hex_full": "0xFFFFFFFF", "mask_decimal_full": "4294967295"}[case]
        pattern = node("Pattern", "raycast", dict(trace_set_mask=[mask]),
                       [("position", "Coordinates", "position"), ("direction", "Direction", "vector")])
        others = [node("Coordinates", "geometry"), node("Direction", "combine_xyz", dict(x=[0.], y=[0.], z=[-1.]))]
        inputs = [("strength", "Pattern", "is_hit")]
    else:
        matrix = [1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.]
        if case in ("transform_translate", "transform_disabled"): matrix[12:15] = [.5, -.25, .75]
        elif case == "transform_rotate": matrix = [0., 1., 0., 0., -1., 0., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.]
        pattern = node("Pattern", "texture_coordinate", dict(ob_tfm=matrix, use_transform=[0 if case.endswith("disabled") else 1]))
        others = [node("Scale", "vector_math", connections=[("vector1", "Pattern", "object")]),
                  node("Shift", "vector_math", connections=[("vector1", "Scale", "vector")])]
        inputs = [("color", "Shift", "vector")]
    return [pattern, *others, node("emission", "emission", connections=inputs)]


def pixels(case, x, y):
    if case.startswith("transform_"):
        p = (.5 + .4 * (x / 63 - .5), .5 + .4 * (y / 63 - .5), .5)
        if case == "transform_translate": p = (p[0] - .1, p[1] + .05, p[2] - .15)
        elif case == "transform_rotate": p = (p[1], 1. - p[0], p[2])
    elif case.startswith("mask_"):
        p = (1.,) * 3 if case == "mask_zero" else (0.,) * 3
    elif case.startswith("udim_"):
        p = (.8, .1, .05) if x < 32 else ((.05, .8, .1) if case == "udim_two" else (.05,) * 3)
    elif case == "ramp_alpha_quarter": p = (.05, .1, .15)
    else: p = (.2, .8 if case.endswith("middle") else .4, .6)
    return *p, 1.


def packet(directory):
    data = dict(schema="cycles_houdini.classic_artist_sockets.v1", status="pass", gpu_execution=False,
                profile="classic CPU/SVM", renderer_library=PLUGIN, renderer_sha256=LIBRARY_SHA,
                hython_sha256="b" * 64, renders=[], checks={name: True for name in gate.CHECKS})
    for relative, filename, field in (("tests/classic/gate_artist_sockets.py", "producer.py", "producer_sha256"),
                                    ("tests/classic/artist_socket_fixture.py", "fixture.py", "fixture_sha256")):
        shutil.copyfile(gate.ROOT / relative, directory / filename); data[field] = sha(directory / filename)
    sockets = {"rgb_curves": {"curves": "array_color"}, "vector_curves": {"curves": "array_vector"},
               "rgb_ramp": {"ramp": "array_color", "ramp_alpha": "array_float"},
               "image_texture": {"tiles": "array_int"}, "raycast": {"trace_set_mask": "uint"},
               "texture_coordinate": {"ob_tfm": "transform"}}
    (directory / "catalog.json").write_text(json.dumps(dict(nodes=[dict(id=n, inputs=[dict(name=s, type=t)
        for s, t in items.items()]) for n, items in sockets.items()])))
    data["catalog_sha256"] = sha(directory / "catalog.json")
    definitions = directory / "definitions"; definitions.mkdir()
    hda = directory / "unit.hda"; hda.write_bytes(b"explicitly synthetic HDA unit fixture")
    hda_sha = sha(hda); shutil.copyfile(hda, definitions / hda_sha)
    for case in gate.CASES:
        root = directory / case; root.mkdir()
        write_exr(root / "image.exr", 64, 64, lambda x, y: pixels(case, x, y), 2)
        (root / "scene.hip").write_bytes(b"explicitly synthetic HIP unit fixture")
        nodes = authored_record(case)
        (root / "material.py").write_text("\n".join(f"node.createNode({n['type']!r})" for n in nodes))
        log = f"CLASSIC_ARTIST_SOCKET {case} pass\n"
        if case.startswith("mask_"):
            value, hexadecimal = (0, "00000000") if case == "mask_zero" else (4294967295, "FFFFFFFF")
            log += (f"HDCYCLES_CLASSIC_SOCKET operator=cycles::raycast::1.0 node=Pattern "
                    f"parameter=trace_set_mask type=uint value={value} hex={hexadecimal}\n")
        (root / "render.log").write_text(log)
        record = dict(case=case, status="pass", profile="classic CPU/SVM", active_device_type="CPU",
                      active_device_id="CPU", rop_errors=[], nodes=nodes, renderer_sha256=LIBRARY_SHA,
                      runtime="C:/unit",
                      operator_source_path=PLUGIN, definitions=[dict(path="C:/unit/node.hda", sha256=hda_sha)],
                      scene_sha256=sha(root / "scene.hip"), material_source_sha256=sha(root / "material.py"),
                      image_sha256=sha(root / "image.exr"))
        if case.startswith("udim_"):
            for tile, color in ((1001, (.8, .1, .05, 1.)), (1002, (.05, .8, .1, 1.))):
                write_scanline_exr(root / f"tile.{tile}.exr", 8, 8, lambda x, y, color=color: color, 2)
            record["textures"] = {f"tile.{tile}.exr": sha(root / f"tile.{tile}.exr") for tile in (1001, 1002)}
        (root / "fixture_receipt.json").write_text(json.dumps(record))
        data["renders"].append(dict(case=case, passed=True, fixture_receipt_sha256=sha(root / "fixture_receipt.json"),
            job=dict(returncode=0, timed_out=False, launch_error=False, cleanup=None,
                     command=["hython", "artist_socket_fixture.py", "--case", case, "--renderer-library", PLUGIN],
                     log_file=case + "/render.log", log_sha256=sha(root / "render.log"))))
    return data


def rewrite_record(data, root, case, mutate):
    path = root / case / "fixture_receipt.json"
    record = json.loads(path.read_text()); mutate(record); path.write_text(json.dumps(record))
    next(r for r in data["renders"] if r["case"] == case)["fixture_receipt_sha256"] = sha(path)


def test_classic_consumer_recomputes_all_seventeen_images(tmp_path):
    data = packet(tmp_path)
    assert gate.receipt_errors(data, LIBRARY_SHA) == []
    assert gate.artifact_errors(data, tmp_path) == []


@pytest.mark.parametrize("case", ["transform_translate", "transform_rotate"])
def test_matrix_sampling_rejects_forward_object_to_world_transform(tmp_path, case):
    data = packet(tmp_path)
    path = tmp_path / case / "image.exr"

    def forward(x, y):
        r, g, b, alpha = pixels("transform_identity", x, y)
        if case == "transform_translate":
            return r + .1, g - .05, b + .15, alpha
        return 1. - g, r, b, alpha

    write_exr(path, 64, 64, forward, 2)
    rewrite_record(data, tmp_path, case, lambda record: record.update(image_sha256=sha(path)))
    images = {name: read_exr(tmp_path / name / "image.exr", layer="Combined") for name in gate.CASES}
    key = "matrix_translation" if case == "transform_translate" else "matrix_rotation"
    assert gate.pixel_checks(images)[key] is False
    assert gate.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("mutation", ["flat", "middle", "alpha", "udim", "matrix", "mask_bits", "source", "device", "module", "catalog", "hda", "crash",
                                      "source_script", "source_syntax", "input_texture", "graph", "direction", "short_command", "duplicate", "nonfinite"])
def test_classic_consumer_rejects_adversarial_retained_artifacts(tmp_path, mutation):
    data = packet(tmp_path)
    if mutation in ("flat", "middle", "alpha", "udim", "matrix"):
        cases = gate.CASES if mutation == "flat" else ({"middle": ("rgb_middle",), "alpha": ("ramp_alpha_quarter",),
                                                       "udim": ("udim_two",), "matrix": ("transform_translate",)}[mutation])
        for case in cases:
            path = tmp_path / case / "image.exr"
            if mutation == "flat": write_exr(path, 64, 64, lambda x, y: (.5, .5, .5, 1), 2)
            else:
                base = {"middle": "rgb_identity", "alpha": "ramp_alpha_full", "udim": "udim_one",
                        "matrix": "transform_identity"}[mutation]
                shutil.copyfile(tmp_path / base / "image.exr", path)
            rewrite_record(data, tmp_path, case, lambda r: r.update(image_sha256=sha(path)))
    elif mutation == "mask_bits":
        path = tmp_path / "mask_hex_full/render.log"
        path.write_text(path.read_text().replace("4294967295 hex=FFFFFFFF", "2147483647 hex=7FFFFFFF"))
        next(r for r in data["renders"] if r["case"] == "mask_hex_full")["job"]["log_sha256"] = sha(path)
    elif mutation == "source":
        rewrite_record(data, tmp_path, "vector_middle", lambda r: r["nodes"][0]["parameters"]["curves"].update(
            values=[[.8, .8, .8], [.8, .8, .8]]))
    elif mutation == "device":
        rewrite_record(data, tmp_path, "rgb_identity", lambda r: r.update(active_device_type="OPTIX"))
    elif mutation == "module":
        rewrite_record(data, tmp_path, "rgb_identity", lambda r: r.update(operator_source_path="C:/wrong/classic.dll"))
    elif mutation == "catalog":
        path = tmp_path / "catalog.json"; path.write_text(path.read_text().replace('"uint"', '"int"'))
        data["catalog_sha256"] = sha(path)
    elif mutation == "hda":
        next((tmp_path / "definitions").iterdir()).write_bytes(b"different retained bytes")
    elif mutation == "crash": data["renders"][0]["job"]["returncode"] = -1073741819
    elif mutation in ("source_script", "source_syntax"):
        path = tmp_path / "rgb_identity/material.py"
        path.write_text("node.createNode('cycles::value::1.0')" if mutation == "source_script" else "not valid Python source !!!")
        rewrite_record(data, tmp_path, "rgb_identity", lambda r: r.update(material_source_sha256=sha(path)))
    elif mutation == "input_texture":
        path = tmp_path / "udim_two/tile.1002.exr"
        write_scanline_exr(path, 8, 8, lambda x, y: (.5, .5, .5, 1), 2)
        rewrite_record(data, tmp_path, "udim_two", lambda r: r["textures"].update({path.name: sha(path)}))
    elif mutation == "graph":
        rewrite_record(data, tmp_path, "rgb_middle", lambda r: r["nodes"][-1]["connections"][0].update(output="incorrect_socket"))
    elif mutation == "direction":
        # An unconnected normal socket is resolved from shading geometry by Cycles;
        # matching the requested parameter alone cannot establish the trace direction.
        rewrite_record(data, tmp_path, "mask_zero", lambda r: r["nodes"][0]["connections"].pop())
    elif mutation == "short_command": data["renders"][0]["job"]["command"] = []
    elif mutation == "duplicate": data["renders"][-1] = copy.deepcopy(data["renders"][0])
    else:
        rewrite_record(data, tmp_path, "rgb_middle", lambda r: r["nodes"][0]["parameters"].update(value=[float("nan"), .4, .6]))
    assert gate.receipt_errors(data, LIBRARY_SHA) or gate.artifact_errors(data, tmp_path)
