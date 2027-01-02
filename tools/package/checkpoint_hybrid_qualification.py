# SPDX-License-Identifier: Apache-2.0
"""Replay actual hybrid checkpoint physical-device, film and image evidence."""
from __future__ import annotations
import ast
import hashlib
import math
from pathlib import Path
import re

from checkpoint_qualification import REJECTION, film_reader
from native_image_evidence import read_exr, rms

ROOT = Path(__file__).resolve().parents[2]


def clean(run, negative=False):
    return (type(run.get("returncode")) is int and run["returncode"] == (1 if negative else 0) and
            run.get("timed_out") is False and run.get("cleanup", {}).get("errors") == [])


def mask_members(case, backend):
    pattern = (backend + r":(\d+)\+CPU") if case["name"] == "hybrid" else (backend + r":(\d+)\+" + backend + r":(\d+)")
    match = re.fullmatch(pattern, case["mask"])
    if not match or (case["name"] == "two_gpu" and match[1] == match[2]):
        raise ValueError("hybrid checkpoint mask does not select the exact distinct requested members")
    return [(backend, int(match[1])), ("CPU", None)] if case["name"] == "hybrid" else [(backend, int(match[1])), (backend, int(match[2]))]


def receipt_errors(data, backend):
    try:
        errors = []
        if (data.get("gate") != "checkpoint_hybrid" or data.get("status") != "pass" or data.get("backend") != backend or
                data.get("errors") != [] or type(data.get("two_gpu_requested")) is not bool or not data.get("build") or
                not re.fullmatch(r"[a-f0-9]{64}", data.get("package_manifest_sha256", ""))):
            errors.append("hybrid checkpoint did not pass actual requested backend")
        expected = {"hybrid", "two_gpu"} if data["two_gpu_requested"] else {"hybrid"}
        if len(data["cases"]) != len(expected) or {case["name"] for case in data["cases"]} != expected:
            errors.append("hybrid checkpoint case denominator differs")
        for case in data["cases"]:
            wanted = mask_members(case, backend)
            runs = {run["name"]: run for run in case["runs"]}
            if (case.get("status") != "pass" or len(case["runs"]) != 4 or set(runs) != {"partial", "resumed", "reference", "wrong_scene"} or
                    case.get("total_samples") != 1024 or type(case.get("partial_samples")) is not int or not 0 < case["partial_samples"] < 1024 or case.get("sampling_advanced") is not True):
                errors.append("hybrid checkpoint lacks actual partial/resume/reference/negative witnesses")
            previous = None
            for name, run in runs.items():
                if not clean(run, name == "wrong_scene") or not re.fullmatch(r"[a-f0-9]{64}", run.get("log_sha256", "")):
                    errors.append("hybrid native checkpoint process failed or has no retained log")
                if name == "wrong_scene":
                    if (run.get("checkpoint_unchanged") is not True or not re.fullmatch(r"[a-f0-9]{64}", run.get("checkpoint_sha256_before", "")) or
                            run["checkpoint_sha256_before"] != run.get("checkpoint_sha256_after")):
                        errors.append("hybrid rejected scene did not preserve accumulated film")
                    continue
                devices = run["active_devices"]
                physical = sorted((device["type"], device["id"], device["num"]) for device in devices)
                if (len(physical) != 2 or sorted(item[0] for item in physical) != sorted(kind for kind, _ in wanted) or
                        len({(kind, identifier) for kind, identifier, _ in physical}) != 2 or not all(identifier.strip() for _, identifier, _ in physical) or
                        any(type(number) is not int or number < 0 for _, _, number in physical) or (previous is not None and physical != previous)):
                    errors.append("hybrid checkpoint changed or omitted actual physical component devices")
                previous = physical
            difference = case["image_difference"]
            witness = case["image_witness"]
            if (difference.get("rms_reported") is not True or not math.isfinite(difference["rms_error"]) or not 0 <= difference["rms_error"] <= 1e-5 or
                    difference["command"]["returncode"] not in (0, 1, 2) or difference["command"]["timed_out"] or difference["command"]["cleanup"]["errors"] or
                    not clean(witness["command"]) or len(witness["max"]) < 3 or not all(math.isfinite(value) for value in witness["max"]) or
                    max(witness["max"][:3]) <= .01 or not witness["nan_count"] or not witness["inf_count"] or any(witness["nan_count"]) or any(witness["inf_count"])):
                errors.append("hybrid checkpoint has no finite nonblack matching completed image")
        invalid = data["unavailable_device"]
        if (not clean(invalid, True) or invalid.get("rejection_verified") is not True or
                invalid.get("film_created") is not False or invalid.get("image_created") is not False or
                not re.fullmatch(r"[a-f0-9]{64}", invalid.get("log_sha256", ""))):
            errors.append("unavailable physical GPU did not fail closed")
        return errors
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return ["hybrid checkpoint receipt is malformed: " + str(error)]


def active_parser():
    path = ROOT / "tests/e2e_husk/checkpoint_hybrid_runtime.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "active_members")
    namespace = {"re": re}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["active_members"]


def artifact_errors(data, directory):
    try:
        return _artifact_errors(data, directory)
    except (KeyError, ValueError, OSError, TypeError, IndexError, RuntimeError, StopIteration) as error:
        return ["hybrid retained checkpoint evidence is missing or invalid: " + str(error)]


def _artifact_errors(data, directory):
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    errors, parse, devices = [], film_reader(), active_parser()
    for case in data["cases"]:
        root = directory / case["name"]
        expected = mask_members(case, data["backend"])
        scene = (root / "scene.usda").read_text()
        if 'cycles:device_type = "' + case["mask"] + '"' not in scene or "cycles:samples = 1024" not in scene:
            errors.append("hybrid scene does not author the requested mask and workload")
        films, images = {}, {}
        runs = {run["name"]: run for run in case["runs"]}
        for name, run in runs.items():
            log = root / (name + ".log")
            text = log.read_text(errors="replace")
            if digest(log) != run["log_sha256"]:
                errors.append("hybrid retained native dispatch log differs")
            if name == "wrong_scene":
                if (REJECTION not in text or "HDCYCLES_CHECKPOINT resumed samples=" in text or
                        digest(root / "partial.film") != run["checkpoint_sha256_before"] or digest(root / "partial.film") != run["checkpoint_sha256_after"]):
                    errors.append("hybrid incompatible scene did not reject normally with unchanged accumulation")
                continue
            if devices(text, expected, case["mask"]) != run["active_devices"]:
                errors.append("hybrid actual dispatched leaves differ from the renderer-resolved requested mask")
            if run["checkpoint_file"] != name + "_retained.film":
                errors.append("hybrid raw-film witness path differs")
            film = root / (name + "_retained.film")
            films[name] = parse(film)
            if digest(film) != run["checkpoint_sha256"] or films[name] != run["film"]:
                errors.append("hybrid retained actual sample count or raw pixel accumulation differs")
            image = root / (name + ".exr")
            if digest(image) != run["image_sha256"]:
                errors.append("hybrid actual rendered image hash differs")
            images[name] = read_exr(image)
            if (images[name].width, images[name].height) != (128, 96):
                errors.append("hybrid actual image differs from the authored128x96 workload")
        partial, resumed, reference = (films[name] for name in ("partial", "resumed", "reference"))
        shape = ("width", "height", "pass_stride", "sample_offset", "pixel_count")
        samples = re.findall(r"HDCYCLES_CHECKPOINT saved samples=(\d+)", (root / "partial.log").read_text())
        if (not samples or partial["rendered_samples"] != int(samples[-1]) or partial["rendered_samples"] != case["partial_samples"] or
                not partial["rendered_samples"] < reference["rendered_samples"] == resumed["rendered_samples"] == 1024 or
                partial["raw_pixels_sha256"] == reference["raw_pixels_sha256"] or any(partial[key] != reference[key] or resumed[key] != reference[key] for key in shape) or
                "HDCYCLES_CHECKPOINT resumed samples=" not in (root / "resumed.log").read_text()):
            errors.append("hybrid checkpoint did not advance actual preserved partial samples and raw pixels")
        if digest(root / "partial.film") != case["resumed_film_sha256"] or digest(root / "reference.film") != case["reference_film_sha256"]:
            errors.append("hybrid final film hashes differ")
        actual = rms(images["resumed"], images["reference"])
        if actual > 1e-5 or abs(actual - case["image_difference"]["rms_error"]) > 1e-6 or max(images["reference"].values[0::4] + images["reference"].values[1::4] + images["reference"].values[2::4]) <= .01:
            errors.append("hybrid actual resumed pixels differ from finite nonblack uninterrupted output")
    invalid = directory / "unavailable.log"
    text = invalid.read_text(errors="replace")
    if (digest(invalid) != data["unavailable_device"]["log_sha256"] or "out of range" not in text.lower() or
            "HDCYCLES_ACTIVE_RENDER backend=" in text or (directory / "unavailable.film").exists() or (directory / "unavailable.exr").exists()):
        errors.append("unavailable physical GPU retained evidence did not reject before rendering")
    return errors
