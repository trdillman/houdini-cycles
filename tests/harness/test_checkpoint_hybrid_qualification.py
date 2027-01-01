# SPDX-License-Identifier: Apache-2.0
"""Synthetic physical-device and raw accumulation replay, never GPU execution."""
from copy import deepcopy
import hashlib
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
import checkpoint_hybrid_qualification as hybrid
from test_checkpoint_qualification import synthetic_film
from test_materialx_adapter_qualification import synthetic_exr


def packet(directory, backend="OPTIX", two_gpu=False):
    directory.mkdir(parents=True, exist_ok=True)
    def write(path, value):
        path.write_bytes(value)
        return hashlib.sha256(value).hexdigest()
    clean = {"returncode": 0, "timed_out": False, "cleanup": {"errors": []}}
    result = {"gate": "checkpoint_hybrid", "status": "pass", "backend": backend,
        "two_gpu_requested": two_gpu, "errors": [], "cases": [], "build": {"synthetic": True}, "package_manifest_sha256": "f" * 64}
    for name in (["hybrid", "two_gpu"] if two_gpu else ["hybrid"]):
        root = directory / name
        root.mkdir()
        mask = backend + ":0+" + (backend + ":1" if name == "two_gpu" else "CPU")
        physical = [{"type": backend, "id": "native_gpu_A", "num": 7}, {"type": backend, "id": "native_gpu_B", "num": 9}] if name == "two_gpu" else [
            {"type": "CPU", "id": "native_cpu", "num": 0}, {"type": backend, "id": "native_gpu_A", "num": 7}]
        physical.sort(key=lambda device: (device["type"], device["id"], device["num"]))
        text = "HDCYCLES_GPU_DIAGNOSTICS device_request settingOrEnv=" + mask + "\n"
        for device in physical:
            text += "HDCYCLES_GPU_DIAGNOSTICS requested_available_device type={type} id={id} description=native num={num} selected=true\n".format(**device)
        text += "HDCYCLES_ACTIVE_RENDER backend=MULTI shading=SVM\n"
        text += "".join("HDCYCLES_ACTIVE_RENDER_DEVICE type={type} id={id} num={num}\n".format(**device) for device in physical)
        text += "HDCYCLES_ACTIVE_RENDER_DEVICES_END\n"
        (root / "scene.usda").write_text('string cycles:device_type = "' + mask + '"\nint cycles:samples = 1024\n')
        case = {"name": name, "mask": mask, "status": "pass", "total_samples": 1024,
            "partial_samples": 32, "sampling_advanced": True, "runs": []}
        result["cases"].append(case)
        for operation in ("partial", "resumed", "reference"):
            samples = 32 if operation == "partial" else 1024
            log = text + ("HDCYCLES_CHECKPOINT resumed samples=32\n" if operation == "resumed" else "") + "HDCYCLES_CHECKPOINT saved samples=" + str(samples)
            record = dict(deepcopy(clean), name=operation, active_devices=deepcopy(physical),
                log_sha256=write(root / (operation + ".log"), log.encode()), checkpoint_file=operation + "_retained.film")
            raw = synthetic_film(samples, .03125 if operation == "partial" else .125)
            record["checkpoint_sha256"] = write(root / record["checkpoint_file"], raw)
            record["film"] = hybrid.film_reader()(root / record["checkpoint_file"])
            record["image_sha256"] = write(root / (operation + ".exr"), synthetic_exr([.125] * 4, 128, 96))
            case["runs"].append(record)
            if operation == "resumed":
                case["resumed_film_sha256"] = write(root / "partial.film", raw)
            if operation == "reference":
                case["reference_film_sha256"] = write(root / "reference.film", raw)
        case["runs"].append(dict(deepcopy(clean), name="wrong_scene", returncode=1, checkpoint_unchanged=True,
            checkpoint_sha256_before=case["resumed_film_sha256"], checkpoint_sha256_after=case["resumed_film_sha256"],
            log_sha256=write(root / "wrong_scene.log", hybrid.REJECTION.encode())))
        case["image_difference"] = {"rms_reported": True, "rms_error": 0., "command": deepcopy(clean)}
        case["image_witness"] = {"max": [.125] * 4, "nan_count": [0] * 4, "inf_count": [0] * 4, "command": deepcopy(clean)}
    result["unavailable_device"] = dict(deepcopy(clean), returncode=1, rejection_verified=True, film_created=False, image_created=False,
        log_sha256=write(directory / "unavailable.log", b"physical GPU index out of range"))
    return result


@pytest.mark.parametrize("backend,two_gpu", [("CUDA", False), ("OPTIX", False), ("OPTIX", True)])
def test_filtered_catalog_indices_bind_to_actual_resolved_physical_devices(tmp_path, backend, two_gpu):
    data = packet(tmp_path, backend, two_gpu)
    assert not hybrid.receipt_errors(data, backend)
    assert not hybrid.artifact_errors(data, tmp_path)


@pytest.mark.parametrize("mutation", ["fallback", "resolved_id", "same_pixels", "rejection", "image"])
def test_hybrid_rejects_fallback_wrong_components_completed_partial_and_invalid_evidence(tmp_path, mutation):
    data = packet(tmp_path)
    case = data["cases"][0]
    record = case["runs"][0]
    if mutation in {"fallback", "resolved_id"}:
        path = tmp_path / "hybrid/partial.log"
        path.write_text(path.read_text().replace("backend=MULTI", "backend=CPU") if mutation == "fallback" else
                        path.read_text().replace("requested_available_device type=OPTIX id=native_gpu_A", "requested_available_device type=OPTIX id=other_gpu"))
        record["log_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif mutation == "same_pixels":
        path = tmp_path / "hybrid/partial_retained.film"
        path.write_bytes(synthetic_film(32, .125))
        record.update(checkpoint_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), film=hybrid.film_reader()(path))
    elif mutation == "rejection":
        path = tmp_path / "hybrid/wrong_scene.log"
        path.write_text("ordinary error with no native identity mismatch")
        case["runs"][-1]["log_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    else:
        path = tmp_path / "hybrid/resumed.exr"
        path.write_bytes(b"unreadable rehashed output")
        case["runs"][1]["image_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert hybrid.artifact_errors(data, tmp_path)
