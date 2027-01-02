# SPDX-License-Identifier: Apache-2.0
"""Reopen retained raw films and native rejection logs for checkpoint qualification."""
from __future__ import annotations
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import struct
import zlib
from native_image_evidence import read_exr, rms

ROOT = Path(__file__).resolve().parents[2]
REJECTION = ("HDCYCLES_RENDER_ERROR status=1 message=Checkpoint restore failed: "
             "Checkpoint belongs to a different scene, build, or film layout")


def film_reader():
    source = ROOT / "tests/harness/checkpoint_film_evidence.py"
    spec = importlib.util.spec_from_file_location("qualification_checkpoint_film", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.film_evidence


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def artifact_errors(data, directory):
    try:
        return _artifact_errors(data, directory)
    except (KeyError, ValueError, OSError, TypeError, IndexError, struct.error, zlib.error) as error:
        return ["retained checkpoint evidence is missing or malformed: " + str(error)]


def _artifact_errors(data, directory):
    errors, films, images = [], {}, {}
    parse = film_reader()
    runs = {run["name"]: run for run in data["runs"]}
    for kind in ("uniform", "adaptive"):
        for operation in ("partial", "resumed", "reference", "wrong_scene"):
            name = kind + "_" + operation
            run = runs[name]
            log = directory / (name + ".log")
            text = log.read_text(encoding="utf-8", errors="replace")
            film = directory / run["checkpoint_file"]
            expected_file = kind + ("_partial.film" if operation == "partial" else "_reference.film" if operation == "reference" else ".film")
            if run["checkpoint_file"] != expected_file or film.parent.resolve() != directory.resolve() or digest(log) != run["log_sha256"]:
                errors.append("checkpoint retained path or native log hash differs: " + name)
            if operation == "wrong_scene":
                if (run["returncode"] != 1 or run["timed_out"] or run["cleanup"]["errors"] or REJECTION not in text or
                        "HDCYCLES_CHECKPOINT resumed samples=" in text or
                        digest(film) != run["checkpoint_sha256_before"] or digest(film) != run["checkpoint_sha256_after"]):
                    errors.append("checkpoint negative is not an ordinary native identity rejection with unchanged film: " + name)
                continue
            observed = parse(film)
            films[name] = observed
            if observed != run["film"] or digest(film) != run["checkpoint_sha256_after"]:
                errors.append("checkpoint actual raw-film sampling or pixel bytes differ: " + name)
            image = directory / (name + ".exr")
            stats = directory / (name + "_image_stats.log")
            if digest(image) != run["image_sha256"] or digest(stats) != run["image_stats_log_sha256"]:
                errors.append("checkpoint retained rendered image or statistics hash differs: " + name)
            pixels = read_exr(image)
            images[name] = pixels
            average = pixels.stats()["Avg"]
            reported = run["image_stats"]
            if ((pixels.width, pixels.height, len(pixels.channels)) != (128, 96, 4) or max(average[:3]) <= .005 or
                    len(reported["mean"]) != 4 or reported.get("finite_counts") != [128 * 96] * 4 or reported.get("all_components_finite") is not True or
                    any(abs(a - b) > max(1e-6, abs(a) * 1e-5) for a, b in zip(average, run["image_stats"]["mean"]))):
                errors.append("checkpoint actual image pixels are black, nonfinite, wrong-sized, or differ from native statistics: " + name)
            command = run["image_stats_process"]
            argv = command.get("command", [])
            if (command["returncode"] != 0 or command["timed_out"] or command["cleanup"]["errors"] or
                    not argv or "--stats" not in argv or str(argv[-1]).replace("\\", "/").rsplit("/", 1)[-1] != name + ".exr"):
                errors.append("checkpoint native image statistics did not complete cleanly: " + name)
            statistics_text = stats.read_text(errors="replace")
            size = re.search(r"(\d+)\s*x\s*(\d+),?\s*(\d+)\s+channel", statistics_text)
            finite = re.search(r"Stats Finite\s*Count:\s*([^\r\n]+)", statistics_text)
            counts = [int(value) for value in re.findall(r"\d+", finite[1].split("(")[0])] if finite else []
            if not size or tuple(map(int, size.groups())) != (128, 96, 4) or counts != [128 * 96] * 4:
                errors.append("checkpoint actual native finite-pixel statistics differ: " + name)
            samples = [int(value) for value in re.findall(r"HDCYCLES_CHECKPOINT saved samples=(\d+)", text)]
            if not samples or samples[-1] != observed["rendered_samples"]:
                errors.append("checkpoint actual saved film samples differ from native log: " + name)
            if operation == "resumed" and "HDCYCLES_CHECKPOINT resumed samples=" not in text:
                errors.append("checkpoint resumed render did not restore actual accumulation: " + name)
        section = data[kind]
        partial, resumed, reference = (films[kind + "_" + operation] for operation in ("partial", "resumed", "reference"))
        compatible = ("width", "height", "pass_stride", "sample_offset", "pixel_count")
        if (section.get("sampling_advanced") is not True or section.get("partial_film_distinct") is not True or not partial["rendered_samples"] < reference["rendered_samples"] or
                section["partial_samples"] != partial["rendered_samples"] or partial["raw_pixels_sha256"] == reference["raw_pixels_sha256"] or
                resumed != reference or any(partial[key] != reference[key] for key in compatible)):
            errors.append("checkpoint did not advance actual partial accumulation to the same completed film: " + kind)
        paths = {operation: directory / runs[kind + "_" + operation]["checkpoint_file"] for operation in ("partial", "resumed", "reference")}
        if (digest(paths["partial"]) != section["partial_film_sha256"] or
                digest(paths["resumed"]) != section["resumed_film_sha256"] or digest(paths["reference"]) != section["reference_film_sha256"]):
            errors.append("checkpoint section hashes differ from retained films: " + kind)
        difference = section["difference"]
        log = directory / (kind + "_difference.log")
        text = log.read_text(errors="replace")
        match = re.search(r"RMS error\s*=\s*([-+\d.eE]+)", text)
        process = difference["process"]
        argv = process.get("command", [])
        if (digest(log) != difference["log_sha256"] or not match or float(match[1]) != difference["rms_error"] or
                process["returncode"] not in (0, 1) or process["timed_out"] or process["cleanup"]["errors"] or
                len(argv) != 5 or argv[1] != "-v" or argv[-1] != "--diff" or
                [str(value).replace("\\", "/").rsplit("/", 1)[-1] for value in argv[2:4]] != [kind + "_resumed.exr", kind + "_reference.exr"]):
            errors.append("checkpoint native image comparison differs: " + kind)
        actual_rms = rms(images[kind + "_resumed"], images[kind + "_reference"])
        if actual_rms > 1e-5 or abs(actual_rms - difference["rms_error"]) > 1e-6:
            errors.append("checkpoint actual retained resumed pixels differ from uninterrupted pixels: " + kind)
    return errors
