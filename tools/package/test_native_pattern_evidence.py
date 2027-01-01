# SPDX-License-Identifier: Apache-2.0
"""Synthetic validator fixtures are unit tests, never native render receipts."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import zlib
import uuid

import pytest

import mx_pattern_qualification as pattern
import subdivision_hituv_qualification as subd
from native_image_evidence import MAX_EXR_BYTES, Image, read_exr, rms, sha

PLUGIN = "C:/unit-fixture/cycles_hydra.dll"
BINARY = "a" * 64


@pytest.fixture
def tmp_path():
    # Confine every synthetic artifact and recursive cleanup to the selected task temp root.
    base = Path(os.environ.get("TEMP", tempfile.gettempdir())).resolve()
    path = base / ("native-evidence-unit-" + uuid.uuid4().hex)
    path.mkdir()
    try:
        yield path
    finally:
        if path.resolve().parent != base:
            raise ValueError("unit artifact cleanup escaped its temporary directory")
        shutil.rmtree(path)


def write_exr(path, width, height, pixel, compression=0, layer=None, pixel_type=1):
    def attribute(name, kind, value):
        return name.encode() + b"\0" + kind.encode() + b"\0" + struct.pack("<I", len(value)) + value
    channels = b"".join(((layer + ".") if layer else "").encode() + c.encode() + b"\0" +
                        struct.pack("<iB3xii", pixel_type, 0, 1, 1) for c in "ABGR") + b"\0"
    box = struct.pack("<iiii", 0, 0, width - 1, height - 1)
    header = struct.pack("<II", 20000630, 2) + attribute("channels", "chlist", channels)
    header += attribute("compression", "compression", bytes([compression]))
    header += attribute("dataWindow", "box2i", box) + attribute("displayWindow", "box2i", box)
    header += attribute("lineOrder", "lineOrder", b"\0")
    header += attribute("pixelAspectRatio", "float", struct.pack("<f", 1))
    header += attribute("screenWindowCenter", "v2f", struct.pack("<ff", 0, 0))
    header += attribute("screenWindowWidth", "float", struct.pack("<f", 1)) + b"\0"
    step = 16 if compression == 3 else 1
    chunks = []
    for y in range(0, height, step):
        data = b"".join(struct.pack("<e" if pixel_type == 1 else "<f", pixel(x, row)["RGBA".index(c)])
                        for row in range(y, min(height, y + step)) for c in "ABGR" for x in range(width))
        if compression:
            shuffled = data[::2] + data[1::2]
            encoded = bytes([shuffled[0]]) + bytes((b - a + 128) & 255 for a, b in zip(shuffled, shuffled[1:]))
            packed = zlib.compress(encoded)
            if len(packed) < len(data):
                data = packed
        chunks.append(struct.pack("<iI", y, len(data)) + data)
    offset = len(header) + len(chunks) * 8
    offsets = []
    for chunk in chunks:
        offsets.append(offset); offset += len(chunk)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + struct.pack("<" + "Q" * len(offsets), *offsets) + b"".join(chunks))


def source_copy(root, relative, target):
    shutil.copyfile(root / relative, target)
    return sha(target)


def render_log(backend):
    return f"HDCYCLES_GPU_DIAGNOSTICS plugin_library path={PLUGIN}\nHDCYCLES_ACTIVE_RENDER backend=CPU shading={backend}\n"


def job(directory, jobs, name, command, text):
    filename = f"{len(jobs):04d}_{name}.log"
    (directory / filename).write_text(text)
    value = dict(name=name, command=command, returncode=0, timed_out=False, launch_error=False,
                 cleanup=None, log_file=filename, log_sha256=sha(directory / filename))
    jobs.append(value)
    return value


def pattern_packet(directory):
    directory.mkdir(exist_ok=True)
    fixtures = directory / "fixtures"; fixtures.mkdir()
    data = dict(schema="cycles_houdini.mx_pattern_images.v1", status="pass", gpu_execution=False,
                skipped_backends=[], renderer_sha256=BINARY, renderer_library=PLUGIN, husk_sha256="b" * 64,
                producer_sha256=source_copy(pattern.ROOT, "tests/e2e_husk/gate_mx_patterns.py", directory / "producer.py"),
                fixture_generator_sha256=source_copy(pattern.ROOT, "tests/e2e_husk/mx_pattern_fixtures.py", directory / "fixture_generator.py"),
                jobs=[], renders=[], checks=[])
    (directory / "catalog.json").write_text(json.dumps(dict(nodes=[dict(runtime_type=n, inputs=[dict(name="position")],
        outputs=[dict(name="value")]) for n in ("mx_noise", "mx_flake", "mx_hextile")])))
    data["catalog_sha256"] = sha(directory / "catalog.json")
    (fixtures / "mx_pattern_manifest.json").write_text(json.dumps(dict(cases=[dict(id=c) for c in pattern.CASES])))
    job(directory, data["jobs"], "generate", ["hython", "mx_pattern_fixtures.py"], "16 source fixtures\n")
    native_text = '#usda 1.0\ndef "World" {\n token info:id = "ND_noise3d_color3"\n string inputs:space = "world"\n}\n'
    for case in pattern.CASES:
        kind = "mx_noise" if case.startswith("noise") else "mx_flake" if case.startswith("flake") else "mx_hextile"
        text = f'#usda 1.0\ndef "World" {{\n token info:id = "cycles:{kind}"\n'
        properties = {}
        if "fractal" in case: properties = {"noise_type": '"fractal"', "octaves": case[-1]}
        elif "perlin" in case: properties = {"noise_type": '"perlin"', "dimensions": '"' + case[-1] + 'D"'}
        elif "worley" in case: properties = {"noise_type": '"worley"', "jitter": case[-1]}
        elif case == "noise_cell": properties = {"noise_type": '"cell"'}
        elif "coverage" in case: properties = {"coverage": case[-1]}
        elif "size" in case: properties = {"size": case.removeprefix("flake_size"), "coverage": "1"}
        elif case.startswith("hex"): properties = {"mode": '"' + case[4:-1] + '"', "seed": case[-1]}
        text += "".join(f" string inputs:{k} = {v}\n" for k, v in properties.items()) + "}\n"
        (fixtures / (case + ".usda")).write_text((native_text if case == "noise_materialx" else text) + '\ndef "Render" {}\n')
    (fixtures / "noise_materialx_karma.usda").write_text(native_text + '\ndef "Render" {}\n')

    def pixel(case, x, y):
        value = .2 + .6 * x / 63
        if case in ("noise_perlin2", "noise_worley1", "hex_materialx7", "hex_karma7"): value = 1 - value
        if case == "noise_fractal1": value = .4
        if case == "noise_fractal5": value = .6
        if case == "flake_coverage0": value = 0
        if case == "flake_coverage1": value = 1
        if case == "flake_size0.23": value = .2 + .6 * y / 63
        return value, value, value, 1

    images = {}
    for backend in ("SVM", "OSL"):
        for case in pattern.CASES:
            path = directory / backend / (case + ".exr")
            write_exr(path, 64, 64, lambda x, y, case=case: pixel(case, x, y), 2)
            images[backend, case] = read_exr(path)
            kind = "mx_noise" if case.startswith("noise") else "mx_flake" if case.startswith("flake") else "mx_hextile"
            process = job(directory, data["jobs"], backend + "_" + case,
                          ["husk", "-R", "HdCyclesPlugin", "-o", case + ".exr", case + ".usda"],
                          render_log(backend) + f"HDCYCLES_NATIVE_NODE_DIAGNOSTICS cyclesType={kind} backend={backend}\n")
            data["renders"].append(dict(id=case, backend=backend, passed=True,
                fixture_sha256=sha(fixtures / (case + ".usda")), image_sha256=sha(path),
                log_file=process["log_file"], log_sha256=process["log_sha256"], stats=images[backend, case].stats()))
    native = directory / "native_karma_noise.exr"
    shutil.copyfile(directory / "SVM/noise_perlin3.exr", native)
    native_image = read_exr(native)
    job(directory, data["jobs"], "native_karma_noise", ["husk", "-R", "BRAY_HdKarma"], "native Karma CPU\n")
    data["native_karma_reference"] = dict(returncode=0, scene_sha256=sha(fixtures / "noise_materialx_karma.usda"),
                                          image_sha256=sha(native), stats=native_image.stats())
    for backend in ("SVM", "OSL"):
        for a, b, low, high in pattern.PAIRS:
            data["checks"].append(dict(backend=backend, actual=a, reference=b,
                rms=rms(images[backend, a], images[backend, b]), minimum_rms=low, maximum_rms=high, passed=True))
        for case in ("noise_perlin3", "noise_materialx"):
            data["checks"].append(dict(backend=backend, id=case, kind=pattern.KARMA_KIND,
                rms=rms(images[backend, case], native_image), passed=True))
        for case in ("flake_coverage0", "flake_coverage1", "noise_cell"):
            stats = images[backend, case].stats()
            data["checks"].append(dict(backend=backend, case=case,
                mean=sum(stats["Avg"][:3]) / 3, stddev=max(stats["StdDev"][:3]), passed=True))
    for case in pattern.CASES:
        data["checks"].append(dict(kind=pattern.CROSS_KIND, id=case, rms=0, passed=True))
    return data


@pytest.mark.parametrize("compression", [0, 2, 3])
def test_exr_actual_pixels_and_zip_layout(tmp_path, compression):
    path = tmp_path / "pixels.exr"
    write_exr(path, 16, 20, lambda x, y: (x / 16, y / 32, .5, 1), compression)
    image = read_exr(path)
    assert image.pixel(9, 18) == [9 / 16, 18 / 32, .5, 1]
    assert image.stats()["Avg"][0] == 7.5 / 16


def test_exr_rejects_unreadable_and_nonfinite_pixels(tmp_path):
    path = tmp_path / "bad.exr"; path.write_bytes(b"same unreadable bytes")
    with pytest.raises(ValueError): read_exr(path)
    write_exr(path, 16, 16, lambda x, y: (.5, .5, .5, 1), 2)
    value = bytearray(path.read_bytes()); value[-1] ^= 1; path.write_bytes(value)
    with pytest.raises(ValueError): read_exr(path)
    write_exr(path, 2, 2, lambda x, y: (float("nan"), 0, 0, 1), 2)
    with pytest.raises(ValueError): read_exr(path)


def test_exr_bounds_stream_read_before_allocating_transferred_file(tmp_path, monkeypatch):
    path = tmp_path / "pixels.exr"
    write_exr(path, 2, 2, lambda x, y: (.5, .5, .5, 1), 2)
    actual_bytes = path.read_bytes()
    reads = []

    class BoundCheckedStream(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            if not 0 <= size <= MAX_EXR_BYTES + 1:
                raise AssertionError("unbounded transferred-artifact stream read")
            return super().read(size)

    monkeypatch.setattr(Path, "open", lambda self, mode: BoundCheckedStream(actual_bytes))
    assert read_exr(path).pixel(0, 0) == [.5, .5, .5, 1]
    assert reads == [MAX_EXR_BYTES + 1]


def test_pattern_consumer_reopens_all_actual_images(tmp_path):
    data = pattern_packet(tmp_path)
    assert pattern.receipt_errors(data, BINARY) == []
    assert pattern.artifact_errors(data, tmp_path) == []
    for render in data["renders"]:
        path = tmp_path / render["backend"] / (render["id"] + ".exr")
        path.write_bytes(b"identical unreadable images")
        render["image_sha256"] = sha(path)
    assert pattern.artifact_errors(data, tmp_path)


def test_pattern_rejects_flat_images_even_with_rehashed_files_and_old_true_flags(tmp_path):
    data = pattern_packet(tmp_path)
    for render in data["renders"]:
        path = tmp_path / render["backend"] / (render["id"] + ".exr")
        write_exr(path, 64, 64, lambda x, y: (.5, .5, .5, 1), 2)
        render["image_sha256"] = sha(path)
        render["stats"] = read_exr(path).stats()
    native = tmp_path / "native_karma_noise.exr"
    write_exr(native, 64, 64, lambda x, y: (.5, .5, .5, 1), 2)
    data["native_karma_reference"].update(image_sha256=sha(native), stats=read_exr(native).stats())
    for check in data["checks"]:
        if "rms" in check: check["rms"] = 0
        if "mean" in check: check.update(mean=.5, stddev=0)
    assert pattern.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("mutation", ["duplicate", "cpu", "plugin", "source", "catalog", "crash", "rms", "nan_stats", "nan_condition"])
def test_pattern_rejects_adversarial_retained_evidence(tmp_path, mutation):
    data = pattern_packet(tmp_path)
    if mutation == "duplicate": data["renders"][-1] = copy.deepcopy(data["renders"][0])
    elif mutation in ("cpu", "plugin"):
        render = data["renders"][0]; process = next(j for j in data["jobs"] if j["log_file"] == render["log_file"])
        path = tmp_path / process["log_file"]
        path.write_text(path.read_text().replace("backend=CPU", "backend=OPTIX") if mutation == "cpu" else
                        path.read_text().replace(PLUGIN, "C:/unrelated/renderer.dll"))
        process["log_sha256"] = render["log_sha256"] = sha(path)
    elif mutation == "source":
        path = tmp_path / "producer.py"; path.write_text("print('passed')\n"); data["producer_sha256"] = sha(path)
    elif mutation == "catalog":
        path = tmp_path / "catalog.json"; path.write_text('{"nodes":[]}'); data["catalog_sha256"] = sha(path)
    elif mutation == "crash": data["jobs"][1]["returncode"] = -1073741819
    elif mutation == "rms": data["checks"][0]["rms"] = .1
    elif mutation == "nan_stats": data["renders"][0]["stats"]["Avg"][0] = float("nan")
    else: next(c for c in data["checks"] if "mean" in c)["mean"] = float("nan")
    assert pattern.receipt_errors(data, BINARY) or pattern.artifact_errors(data, tmp_path)


def subd_packet(directory):
    directory.mkdir(exist_ok=True)
    native_root = directory / "native_reference"; native_root.mkdir()
    data = dict(status="pass", gpu_execution=False, renderer_sha256=BINARY, renderer_library=PLUGIN,
                files={}, checks={n: True for n in subd.CHECKS}, runs=[], witnesses={},
                source_sha256=source_copy(subd.ROOT, "tests/e2e_husk/gate_subdivision_hituv.py", directory / "producer.py"),
                fixture_generator_sha256=source_copy(subd.ROOT, "tests/e2e_husk/subdivision_hituv_reference.py", directory / "fixture_generator.py"))
    native = dict(files={}, checks={n: True for n in subd.NATIVE_CHECKS}, runs=[],
                  source_sha256=data["fixture_generator_sha256"])
    half = lambda value: struct.unpack("<e", struct.pack("<e", value))[0]
    encoded = lambda x, y: (half(.15 + .7 * x / 95), half(.15 + .7 * y / 95))
    for shape in subd.SHAPES:
        for depth in (0, 1, 2):
            for query in subd.QUERIES:
                name = f"{shape}_d{depth}_{query}"
                def pixel(x, y, query=query, shape=shape, depth=depth):
                    p = encoded(x, y)
                    if query == "position": return p[0], p[1], .5, 1
                    if shape == "square": return (p[0] * (1 << depth)) % 1, (p[1] * (1 << depth)) % 1, 0, 1
                    if depth < 2: return .27 + .2 * x / 95, .2 + .2 * y / 95, 0, 1
                    return .7 - .2 * x / 95, .6 - .2 * y / 95, 0, 1
                write_exr(native_root / (name + ".exr"), 96, 96, pixel, 3)
                (native_root / (name + ".usda")).write_text("#unit native-source fixture\n")
                (native_root / (name + ".log")).write_text("unit native reference fixture\n")
                native["files"][name] = {field: sha(native_root / (name + suffix)) for suffix, field in
                    ((".usda", "scene_sha256"), (".exr", "image_sha256"), (".log", "log_sha256"))}
                native["runs"].append(dict(name=name, cmd=["husk", "-R", "BRAY_HdKarma"], returncode=0))
    (native_root / "native_domain_receipt.json").write_text(json.dumps(native))
    data["native_reference_sha256"] = sha(native_root / "native_domain_receipt.json")
    images = {}
    for name in subd.CASES:
        shape, query = name.split("_")
        def pixel(x, y, query=query):
            p = encoded(x, y)
            return (p[0], p[1], .5, 1) if query == "position" else ((p[0] * 3) % 1, (p[1] * 3) % 1, 0, 1)
        write_exr(directory / (name + ".exr"), 96, 96, pixel, 2)
        corners = {"square": 4, "triangle": 3, "pentagon": 5}[shape]
        query_name = "ray:hitP" if query == "position" else "ray:hituv"
        (directory / (name + ".usda")).write_text(f'info:id = "kma_rayimport_vec3"\ninputs:name = "{query_name}"\n'
            f'subdivisionScheme = "catmullClark"\nfaceVertexCounts = [{corners}]\n')
        (directory / (name + ".log")).write_text(render_log("SVM"))
        data["files"][name] = {field: sha(directory / (name + suffix)) for suffix, field in
            ((".usda", "scene_sha256"), (".exr", "image_sha256"), (".log", "log_sha256"))}
        for job_name in (name, name + "_pixels"):
            if job_name.endswith("_pixels"): (directory / (job_name + ".log")).write_text("unit pixel reader fixture\n")
            data["runs"].append(dict(name=job_name, command=["husk", "-R", "HdCyclesPlugin", name + ".usda"],
                returncode=0, timed_out=False, launch_error=False, cleanup=None,
                log_file=job_name + ".log", log_sha256=sha(directory / (job_name + ".log"))))
        images[name] = read_exr(directory / (name + ".exr"))
    for shape in subd.SHAPES:
        data["witnesses"][shape] = subd.witnesses(images[shape + "_uv"], images[shape + "_position"])
    return data


def test_subd_consumer_reopens_all_candidate_and_native_images(tmp_path):
    data = subd_packet(tmp_path)
    assert subd.receipt_errors(data, BINARY) == []
    assert subd.artifact_errors(data, tmp_path) == []
    name = "triangle_d2_uv"
    path = tmp_path / "native_reference" / (name + ".exr")
    path.write_bytes(b"updated hash does not make unreadable pixels native evidence")
    receipt = tmp_path / "native_reference/native_domain_receipt.json"
    value = json.loads(receipt.read_bytes()); value["files"][name]["image_sha256"] = sha(path)
    receipt.write_text(json.dumps(value)); data["native_reference_sha256"] = sha(receipt)
    assert subd.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("mutation", ["flat", "coarse", "query", "plugin", "duplicate", "native_depth", "nan_witness"])
def test_subd_rejects_adversarial_retained_evidence(tmp_path, mutation):
    data = subd_packet(tmp_path)
    if mutation in ("flat", "coarse"):
        for shape in subd.SHAPES:
            path = tmp_path / (shape + "_uv.exr")
            if mutation == "flat": write_exr(path, 96, 96, lambda x, y: (.5, .5, 0, 1), 2)
            else: shutil.copyfile(tmp_path / (shape + "_position.exr"), path)
            data["files"][shape + "_uv"]["image_sha256"] = sha(path)
            data["witnesses"][shape] = subd.witnesses(read_exr(path), read_exr(tmp_path / (shape + "_position.exr")))
    elif mutation == "query":
        path = tmp_path / "square_uv.usda"; path.write_text(path.read_text().replace("ray:hituv", "ray:hitP"))
        data["files"]["square_uv"]["scene_sha256"] = sha(path)
    elif mutation == "plugin":
        path = tmp_path / "square_uv.log"; path.write_text(path.read_text().replace(PLUGIN, "C:/wrong.dll"))
        value = sha(path); data["files"]["square_uv"]["log_sha256"] = value
        next(j for j in data["runs"] if j["name"] == "square_uv")["log_sha256"] = value
    elif mutation == "duplicate": data["runs"][-1] = copy.deepcopy(data["runs"][0])
    elif mutation == "nan_witness": data["witnesses"]["square"][0]["uv"][0] = float("nan")
    else:
        path = tmp_path / "native_reference/triangle_d2_uv.exr"
        shutil.copyfile(tmp_path / "native_reference/triangle_d1_uv.exr", path)
        receipt = tmp_path / "native_reference/native_domain_receipt.json"
        value = json.loads(receipt.read_bytes()); value["files"]["triangle_d2_uv"]["image_sha256"] = sha(path)
        receipt.write_text(json.dumps(value)); data["native_reference_sha256"] = sha(receipt)
    assert subd.receipt_errors(data, BINARY) or subd.artifact_errors(data, tmp_path)
