# SPDX-License-Identifier: Apache-2.0
"""Independent receipt and retained-image checks for public graph failures."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import struct

MATERIAL_CASES = {"valid", "wrong_type", "unknown_input", "unknown_output", "unknown_node", "invalid_color_space",
                  "filter_missing_node", "filter_missing_output", "filter_cycle"}
PHASES = ("valid_initial", "material_a_invalid", "material_a_recovered", "materials_ab_invalid",
          "material_a_fixed_b_blocked", "materials_recovered", "material_a_and_filter_invalid",
          "material_a_fixed_filter_blocked", "all_recovered", "color_edit_causal", "color_restored")
BLOCKED = {"material_a_invalid": "/Looks/NativeA", "materials_ab_invalid": "/Looks/Native",
           "material_a_fixed_b_blocked": "/Looks/NativeB", "material_a_and_filter_invalid": "/scene/",
           "material_a_fixed_filter_blocked": "/World/Light0"}


def clean_process(data: dict, *, failure: bool = False) -> bool:
    code = data.get("returncode")
    return (type(code) is int and (1 <= code <= 127 if failure else code == 0)
            and data.get("timed_out") is False and data.get("cleanup", {}).get("errors") == [])


def required_recovery_checks() -> set[str]:
    checks = {"runner_completed", "one_delegate", "phase_sequence", "candidate_plugin_loaded",
              "one_actual_native_session", "ordinary_success"}
    for name in PHASES:
        checks |= {name + ":cpu", name + ":bounded_phase", name + (":blocked" if name in BLOCKED else ":recovered")}
        if name not in BLOCKED:
            checks.add(name + ":finite_nonblack")
            if name != "valid_initial":
                checks.add(name + ":causal_image")
    return checks | {"materials_ab_invalid:both_rejections", "material_a_and_filter_invalid:both_rejections"}


def material_errors_valid(data: dict, primary: str) -> bool:
    results, checks = data.get("results", {}), data.get("checks", {})
    valid = (data.get("passed") is True and data.get("generated_only") is False and data.get("device") == "CPU"
             and set(results) == set(checks) == MATERIAL_CASES and all(value is True for value in checks.values())
             and primary in {value.lower() for value in data.get("binary_sha256", {}).values()})
    for name in MATERIAL_CASES:
        result = results.get(name, {})
        valid = valid and clean_process(result.get("process", {}), failure=name != "valid")
        valid = valid and result.get("returncode") == result.get("process", {}).get("returncode")
        valid = valid and result.get("backend_verified") is True and set(result.get("actual_device_types", [])) == {"CPU"} and bool(result.get("log_sha256"))
        valid = valid and result.get("rejection_visible") is (name != "valid")
        if name == "valid":
            stats = result.get("stats", {})
            valid = valid and result.get("image_exists") is True and bool(result.get("image_sha256"))
            valid = valid and stats.get("raw_rc") == 0 and len(stats.get("mean", [])) >= 3
            valid = valid and stats.get("finite") == 64 * 48 * len(stats.get("mean", []))
            valid = valid and all(math.isfinite(value) for value in stats.get("mean", [])) and max(stats.get("mean", [0])[:3]) > .005
    return valid


def recovery_valid(data: dict, primary: str) -> bool:
    trace, checks = data.get("trace", {}), data.get("checks", {})
    phases, images = trace.get("phases", []), data.get("images", {})
    valid = (data.get("schema_version") == 1 and data.get("gate") == "graph_error_recovery" and data.get("passed") is True
             and data.get("device") == "CPU" and trace.get("passed") is True and trace.get("delegate_creations") == 1
             and [phase.get("name") for phase in phases] == list(PHASES) and set(checks) == required_recovery_checks()
             and all(value is True for value in checks.values()) and set(images) == set(PHASES) - BLOCKED.keys()
             and clean_process(data.get("author_process", {})) and clean_process(data.get("process", {}))
             and bool(data.get("runner_sha256")) and bool(data.get("scene_sha256")) and bool(data.get("log_sha256"))
             and primary in {value.lower() for value in data.get("binary_sha256", {}).values()})
    generations = [phase.get("session_generation") for phase in phases]
    valid = valid and all(type(value) is int and 0 < value < 2**64 for value in generations) and len(set(generations)) == 1
    for phase in phases:
        name = phase["name"]
        valid = valid and phase.get("device") == "CPU"
        if name in BLOCKED:
            valid = valid and phase.get("blocked") is True and phase.get("husk_error_status") == 1
            valid = valid and phase.get("blocked_observations", 0) >= 5 and BLOCKED[name] in phase.get("annotation", "") and "image" not in phase
        else:
            image = images.get(name, {})
            valid = valid and phase.get("blocked") is False and phase.get("husk_error_status") == 0 and phase.get("image") == name + ".pfm"
            valid = valid and (image.get("width"), image.get("height"), image.get("channels")) == (96, 72, 3)
            valid = valid and image.get("all_components_finite") is True and math.isfinite(image.get("mean", math.nan)) and image.get("mean", 0) > .005 and bool(image.get("sha256"))
            if name != "valid_initial":
                rms = image.get("baseline_rms", math.nan)
                valid = valid and math.isfinite(rms) and (rms > .005 if name == "color_edit_causal" else 0 <= rms < 1e-5)
    return valid


def artifact_errors(name: str, data: dict, directory: Path) -> list[str]:
    """Re-read the retained native bytes; receipt booleans alone are insufficient."""
    errors = []
    sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    if name == "native_material_errors":
        for case in MATERIAL_CASES:
            log = directory / (case + ".log")
            result = data["results"][case]
            text = log.read_text(encoding="utf-8", errors="replace")
            devices = re.findall(r"HDCYCLES_GPU_DIAGNOSTICS active_session_device type=(\w+)\b", text)
            if sha(log) != result["log_sha256"] or not devices or set(devices) != {"CPU"} or ("HDCYCLES_MATERIAL_REJECTED" in text) != (case != "valid"):
                errors.append("native material diagnostic/CPU log differs: " + case)
            if case == "valid" and sha(directory / "valid.exr") != result["image_sha256"]:
                errors.append("native material control image differs")
        return errors
    log = directory / "runtime.log"
    text = log.read_text(encoding="utf-8", errors="replace")
    if sha(log) != data["log_sha256"] or sha(directory / "recovery.usda") != data["scene_sha256"]:
        errors.append("graph recovery native scene/log differs")
    if json.loads((directory / "hydra_trace.json").read_bytes()) != data["trace"]:
        errors.append("retained public Hydra trace differs from qualification")
    previous = -1
    for phase in PHASES:
        begin, end = "HDCYCLES_RECOVERY_PHASE_BEGIN " + phase + "\n", "HDCYCLES_RECOVERY_PHASE_END " + phase + "\n"
        first, last = text.find(begin), text.find(end)
        if text.count(begin) != 1 or text.count(end) != 1 or not previous < first < last:
            errors.append("graph recovery phase boundaries differ: " + phase)
        previous = last
        segment = text[first:last]
        owners = {"materials_ab_invalid": ("/Looks/NativeA", "/Looks/NativeB"),
                  "material_a_and_filter_invalid": ("/Looks/NativeA", "/World/Light0")}.get(phase, ())
        if owners and not all(any("HDCYCLES_MATERIAL_REJECTED" in line and owner in line for line in segment.splitlines()) for owner in owners):
            errors.append("paired native errors are absent: " + phase)
    pixels = {}
    for phase, image in data["images"].items():
        path = directory / (phase + ".pfm")
        with path.open("rb") as stream:
            if (stream.readline(), stream.readline(), stream.readline()) != (b"PF\n", b"96 72\n", b"-1.0\n"):
                raise ValueError("invalid graph recovery native image header")
            raw = stream.read()
        if len(raw) != 96 * 72 * 3 * 4 or sha(path) != image["sha256"]:
            raise ValueError("graph recovery native image bytes differ")
        values = struct.unpack("<" + "f" * (96 * 72 * 3), raw)
        if not all(math.isfinite(value) for value in values) or abs(sum(values) / len(values) - image["mean"]) > 1e-9:
            errors.append("graph recovery native finite pixels differ: " + phase)
        pixels[phase] = values
    baseline = pixels["valid_initial"]
    for phase, values in pixels.items():
        if phase != "valid_initial":
            rms = math.sqrt(sum((a - b)**2 for a, b in zip(baseline, values)) / len(baseline))
            if abs(rms - data["images"][phase]["baseline_rms"]) > 1e-12:
                errors.append("graph recovery native image comparison differs: " + phase)
    return errors
