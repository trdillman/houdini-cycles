# SPDX-License-Identifier: Apache-2.0
"""Recompute actual transferred Cycles/Karma subdivision witnesses from EXR bytes."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re

from native_image_evidence import clean_process, read_exr, render_log_errors, sha

ROOT = Path(__file__).resolve().parents[2]
SHAPES = ("square", "triangle", "pentagon")
QUERIES = ("uv", "position")
CASES = {s + "_" + q for s in SHAPES for q in QUERIES}
NATIVE_CASES = {f"{s}_d{d}_{q}" for s in SHAPES for d in (0, 1, 2) for q in QUERIES}
POINTS = ((30, 60), (35, 55), (40, 50), (48, 48), (48, 40), (55, 55), (60, 60), (40, 65))
CHECKS = {s + suffix for s in SHAPES for suffix in
          ("_bounded_actual_local_domain", "_spatially_varying_primitive_domain")} | {
    "square_rejects_coarse_chart", "triangle_rejects_coarse_chart", "six_actual_candidate_renders"}
NATIVE_CHECKS = {f"square_depth{d}_native_local_domain" for d in (0, 1, 2)} | {
    "square_depth1_rejects_global_chart", "square_depth2_rejects_global_chart",
    "triangle_rejects_coarse_barycentrics", "triangle_depth_changes_actual_pixels",
    "pentagon_depth_changes_actual_pixels", "all_18_native_render_jobs_succeeded"}


def receipt_errors(data: dict, renderer_sha256: str) -> list[str]:
    try:
        errors = []
        if (data.get("status") != "pass" or data.get("gpu_execution") is not False or
                data.get("renderer_sha256") != renderer_sha256 or not data.get("renderer_library")):
            errors.append("subdivision receipt renderer/backend identity differs")
        if set(data["files"]) != CASES or set(data["checks"]) != CHECKS:
            errors.append("subdivision receipt requires exactly six actual candidate cases/checks")
        if any(value is not True for value in data["checks"].values()):
            errors.append("subdivision producer reported a failed semantic check")
        jobs = data["runs"]
        names = [j["name"] for j in jobs]
        if len(names) != 12 or set(names) != CASES | {n + "_pixels" for n in CASES}:
            errors.append("subdivision receipt actual job denominator differs")
        if len({j["log_file"] for j in jobs}) != len(jobs) or not all(clean_process(j) for j in jobs):
            errors.append("subdivision job failed, crashed, reused logs or required cleanup")
        for key in ("source_sha256", "fixture_generator_sha256", "native_reference_sha256", "renderer_sha256"):
            if not re.fullmatch(r"[a-f0-9]{64}", data.get(key, "")):
                errors.append("missing subdivision source/reference hash: " + key)
        return errors
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return ["malformed native subdivision receipt: " + str(error)]


def witnesses(uv, position) -> list[dict]:
    if (uv.width, uv.height, position.width, position.height) != (96, 96, 96, 96):
        raise ValueError("subdivision actual image dimensions differ")
    values = []
    for point in POINTS:
        color, encoded = uv.pixel(*point), position.pixel(*point)
        if min(color[3], encoded[3]) >= .999:
            values.append(dict(pixel=list(point), uv=color[:2], encoded_position=encoded[:2]))
    if len(values) < 5:
        raise ValueError("too few actual fully-covered subdivision witnesses")
    return values


def coarse_error(sample, triangle=False):
    if triangle:
        x, y = (2 * v - 1 for v in sample["encoded_position"])
        coarse = [(x + 1 - (y + 1) / 2) / 2, (y + 1) / 2]
    else:
        coarse = sample["encoded_position"]
    return max(abs(a - b) for a, b in zip(sample["uv"], coarse))


def _artifact_errors(data: dict, directory: Path) -> list[str]:
    errors = []
    for relative, field, source in (
        ("producer.py", "source_sha256", ROOT / "tests/e2e_husk/gate_subdivision_hituv.py"),
        ("fixture_generator.py", "fixture_generator_sha256", ROOT / "tests/e2e_husk/subdivision_hituv_reference.py")):
        if (sha(directory / relative) != data[field] or
                (directory / relative).read_bytes().replace(b"\r\n", b"\n") != source.read_bytes().replace(b"\r\n", b"\n")):
            errors.append("subdivision source bytes differ: " + relative)
    native_root = directory / "native_reference"
    if sha(native_root / "native_domain_receipt.json") != data["native_reference_sha256"]:
        errors.append("retained independent native reference receipt differs")
    native = json.loads((native_root / "native_domain_receipt.json").read_bytes())
    if set(native["files"]) != NATIVE_CASES or set(native["checks"]) != NATIVE_CHECKS:
        errors.append("independent reference requires all eighteen native cases and nine checks")
    reference_source = (directory / "fixture_generator.py").read_bytes().replace(b"\r\n", b"\n")
    if native["source_sha256"] not in {hashlib.sha256(reference_source).hexdigest(),
                                       hashlib.sha256(reference_source.replace(b"\n", b"\r\n")).hexdigest()}:
        errors.append("actual native reference authoring source differs")
    native_jobs = {job["name"]: job for job in native["runs"]}
    if len(native["runs"]) != 18 or set(native_jobs) != NATIVE_CASES:
        errors.append("native Karma reference job denominator differs")
    reference_images = {}
    for name in NATIVE_CASES:
        record, job = native["files"][name], native_jobs[name]
        command = job["cmd"]
        if (type(job.get("returncode")) is not int or job["returncode"] != 0 or "-R" not in command or
                command[command.index("-R") + 1] != "BRAY_HdKarma"):
            errors.append("independent reference did not execute native Karma: " + name)
        for suffix, field in ((".usda", "scene_sha256"), (".exr", "image_sha256"), (".log", "log_sha256")):
            if sha(native_root / (name + suffix)) != record[field]:
                errors.append("actual native reference bytes differ: " + name + suffix)
        reference_images[name] = read_exr(native_root / (name + ".exr"))
    measured = {}
    for shape in SHAPES:
        for depth in (0, 1, 2):
            measured[shape, depth] = witnesses(reference_images[f"{shape}_d{depth}_uv"],
                                                reference_images[f"{shape}_d{depth}_position"])
    for depth in (0, 1, 2):
        local = max(abs(a - ((b * (1 << depth)) % 1)) for w in measured["square", depth]
                    for a, b in zip(w["uv"], w["encoded_position"]))
        if local >= .002:
            errors.append("native Karma square local domain expectation failed: " + str(depth))
        if depth and max(coarse_error(w) for w in measured["square", depth]) <= .1:
            errors.append("native Karma square no longer rejects coarse chart")
    if max(coarse_error(w, True) for w in measured["triangle", 0]) <= .1:
        errors.append("native Karma triangle no longer rejects coarse barycentrics")
    for shape in ("triangle", "pentagon"):
        first = {tuple(w["pixel"]): w["uv"] for w in measured[shape, 1]}
        differences = [abs(a - b) for w in measured[shape, 2] if tuple(w["pixel"]) in first
                       for a, b in zip(w["uv"], first[tuple(w["pixel"])])]
        if not differences or max(differences) <= .1:
            errors.append("actual native Karma dicing causality failed: " + shape)
    jobs = {j["name"]: j for j in data["runs"]}
    images = {}
    for name in CASES:
        for suffix, field in ((".usda", "scene_sha256"), (".exr", "image_sha256"), (".log", "log_sha256")):
            if sha(directory / (name + suffix)) != data["files"][name][field]:
                errors.append("actual candidate subdivision bytes differ: " + name + suffix)
        for job_name in (name, name + "_pixels"):
            job = jobs[job_name]
            if job["log_file"] != job_name + ".log" or sha(directory / job["log_file"]) != job["log_sha256"]:
                errors.append("actual candidate subdivision job log differs: " + job_name)
        log = (directory / (name + ".log")).read_text(encoding="utf-8", errors="replace")
        errors += [name + ": " + value for value in render_log_errors(log, data["renderer_library"], "SVM")]
        command = jobs[name]["command"]
        if ("-R" not in command or command[command.index("-R") + 1] != "HdCyclesPlugin" or
                "--gpu" in command or Path(command[-1]).name != name + ".usda"):
            errors.append("actual candidate subdivision command differs: " + name)
        scene = (directory / (name + ".usda")).read_text()
        corners = {"square": 4, "triangle": 3, "pentagon": 5}[name.split("_")[0]]
        query = "ray:hitP" if name.endswith("_position") else "ray:hituv"
        if ('info:id = "kma_rayimport_vec3"' not in scene or f'inputs:name = "{query}"' not in scene or
                'subdivisionScheme = "catmullClark"' not in scene or
                not re.search(r"faceVertexCounts\s*=\s*\[" + str(corners) + r"\]", scene)):
            errors.append("actual candidate subdivision source/query differs: " + name)
        images[name] = read_exr(directory / (name + ".exr"))
    for shape in SHAPES:
        actual = witnesses(images[shape + "_uv"], images[shape + "_position"])
        if any(not -.002 <= v <= 1.002 for w in actual for v in w["uv"]):
            errors.append("actual candidate primitive UV is outside its local domain: " + shape)
        if max(max(w["uv"][axis] for w in actual) - min(w["uv"][axis] for w in actual)
               for axis in (0, 1)) <= .02:
            errors.append("actual candidate primitive domain is spatially constant: " + shape)
        if shape != "pentagon" and max(coarse_error(w, shape == "triangle") for w in actual) <= .1:
            errors.append("actual candidate still substitutes coarse coordinates: " + shape)
        claimed = data["witnesses"][shape]
        # OIIO's dump rounds float values. Require finite, correctly sized numeric witnesses
        # and only its displayed precision, never equality of two different adaptive grids.
        if (len(claimed) != len(actual) or any(a["pixel"] != b["pixel"] or
                any(len(b[key]) != 2 for key in ("uv", "encoded_position")) or
                any(not math.isfinite(y) or isinstance(y, bool) or abs(x - y) > 1e-5
                    for key in ("uv", "encoded_position") for x, y in zip(a[key], b[key]))
                for a, b in zip(actual, claimed))):
            errors.append("claimed candidate witnesses differ from actual EXR pixels: " + shape)
    return errors


def artifact_errors(data: dict, directory: Path) -> list[str]:
    try:
        preliminary = receipt_errors(data, data.get("renderer_sha256", ""))
        return preliminary or _artifact_errors(data, Path(directory))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        return ["malformed retained native subdivision evidence: " + str(error)]
