# SPDX-License-Identifier: Apache-2.0
"""Retained raw-film/image controls; these synthetic bytes never qualify a renderer."""
from copy import deepcopy
import hashlib
from pathlib import Path
import struct
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import checkpoint_qualification as checkpoint
from test_materialx_adapter_qualification import synthetic_exr


def synthetic_film(samples, value):
    count = 128 * 96 * 4
    return struct.pack("<8sIIIIQQfIIIQI", b"HCYCCP02", 2, 128, 96, 4, samples, 0, 0., int(samples >= 512), 1, 1, count, 0) + b"il" + struct.pack("<" + "f" * count, *([value] * count)) + b"checksum"


def populate(data, directory):
    directory.mkdir(parents=True, exist_ok=True)
    def write(name, value):
        path = directory / name
        path.write_bytes(value)
        return hashlib.sha256(value).hexdigest()
    parse = checkpoint.film_reader()
    for kind in ("uniform", "adaptive"):
        partial_name, final_name, reference_name = kind + "_partial.film", kind + ".film", kind + "_reference.film"
        partial_hash = write(partial_name, synthetic_film(32, .03125))
        final_hash = write(final_name, synthetic_film(512, .125))
        write(reference_name, synthetic_film(512, .125))
        for record in [run for run in data["runs"] if run["name"].startswith(kind + "_")]:
            name = record["name"]
            operation = name.removeprefix(kind + "_")
            record["checkpoint_file"] = partial_name if operation == "partial" else reference_name if operation == "reference" else final_name
            record["checkpoint_sha256_after"] = partial_hash if operation == "partial" else final_hash
            if operation == "wrong_scene":
                record["checkpoint_sha256_before"] = final_hash
                record["log_sha256"] = write(name + ".log", checkpoint.REJECTION.encode())
                continue
            samples = 32 if operation == "partial" else 512
            text = ("HDCYCLES_CHECKPOINT resumed samples=32\n" if operation == "resumed" else "") + "HDCYCLES_CHECKPOINT saved samples=" + str(samples)
            record["log_sha256"] = write(name + ".log", text.encode())
            record["film"] = parse(directory / record["checkpoint_file"])
            record["image_sha256"] = write(name + ".exr", synthetic_exr([.125] * 4, 128, 96))
            record["image_stats"] = {"mean": [.125] * 4, "width": 128, "height": 96, "channels": 4,
                "finite_counts": [128 * 96] * 4, "all_components_finite": True, "returncode": 0}
            record["image_stats_process"] = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []},
                "command": ["hoiiotool", "--stats", str(directory / (name + ".exr"))]}
            record["image_stats_log_sha256"] = write(name + "_image_stats.log", b"128 x 96, 4 channel\nStats FiniteCount: 12288 12288 12288 12288\n")
        process = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}, "command": ["hoiiotool", "-v",
            str(directory / (kind + "_resumed.exr")), str(directory / (kind + "_reference.exr")), "--diff"]}
        data[kind].update(partial_film_sha256=partial_hash, resumed_film_sha256=final_hash, reference_film_sha256=final_hash,
                          sampling_advanced=True, partial_film_distinct=True)
        data[kind]["difference"].update(process=process, log_sha256=write(kind + "_difference.log", b"RMS error = 0"))
    return data


def example(directory):
    data = {"runs": [{"name": kind + "_" + operation, "returncode": 1 if operation == "wrong_scene" else 0,
        "timed_out": False, "cleanup": {"errors": []}} for kind in ("uniform", "adaptive")
        for operation in ("partial", "resumed", "reference", "wrong_scene")]}
    data.update({kind: {"partial_samples": 32, "difference": {"rms_error": 0.}} for kind in ("uniform", "adaptive")})
    return populate(data, directory)


def test_actual_partial_pixels_samples_completed_film_and_images_are_reopened(tmp_path):
    data = example(tmp_path)
    assert not checkpoint.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("mutation", ["partial_pixels", "saved_samples", "rejection", "image"])
def test_metadata_and_pass_flags_cannot_replace_retained_checkpoint_proof(tmp_path, mutation):
    data = example(tmp_path)
    if mutation == "partial_pixels":
        path = tmp_path / "uniform_partial.film"
        raw = bytearray((tmp_path / "uniform_reference.film").read_bytes())
        struct.pack_into("<Q", raw, 24, 32)
        path.write_bytes(raw)
        record = data["runs"][0]
        record.update(film=checkpoint.film_reader()(path), checkpoint_sha256_after=checkpoint.digest(path))
        data["uniform"]["partial_film_sha256"] = checkpoint.digest(path)
    elif mutation == "saved_samples":
        path = tmp_path / "uniform_partial.log"
        path.write_text("HDCYCLES_CHECKPOINT saved samples=512")
        data["runs"][0]["log_sha256"] = checkpoint.digest(path)
    elif mutation == "rejection":
        path = tmp_path / "uniform_wrong_scene.log"
        path.write_text("Some other expected failure")
        next(run for run in data["runs"] if run["name"] == "uniform_wrong_scene")["log_sha256"] = checkpoint.digest(path)
    else:
        path = tmp_path / "uniform_resumed.exr"
        path.write_bytes(b"unreadable retained render")
        next(run for run in data["runs"] if run["name"] == "uniform_resumed")["image_sha256"] = checkpoint.digest(path)
    assert checkpoint.artifact_errors(data, tmp_path)
