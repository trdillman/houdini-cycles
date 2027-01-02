# SPDX-License-Identifier: Apache-2.0
"""Strict transferred-artifact consumer for the actual MaterialX pattern gate."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from native_image_evidence import clean_process, read_exr, render_log_errors, rms, sha

ROOT = Path(__file__).resolve().parents[2]
CASES = ("noise_perlin3", "noise_perlin2", "noise_fractal1", "noise_fractal5", "noise_cell",
         "noise_worley0", "noise_worley1", "flake_coverage0", "flake_coverage1",
         "flake_size0.11", "flake_size0.23", "hex_materialx0", "hex_materialx7", "hex_karma0",
         "hex_karma7", "noise_materialx")
PAIRS = (("noise_perlin3", "noise_materialx", None, .003),
         ("noise_perlin3", "noise_perlin2", .0025, None),
         ("noise_fractal1", "noise_fractal5", .0025, None),
         ("noise_worley0", "noise_worley1", .0025, None),
         ("flake_size0.11", "flake_size0.23", .03, None),
         ("hex_materialx0", "hex_materialx7", .02, None),
         ("hex_karma0", "hex_karma7", .02, None))
KARMA_KIND = "independent native Karma MaterialX noise witness"
CROSS_KIND = "actual SVM/OSL image agreement"


def expected_checks() -> set[tuple]:
    checks = {(backend, "pair", a, b) for backend in ("SVM", "OSL") for a, b, _, _ in PAIRS}
    checks |= {(backend, "condition", case) for backend in ("SVM", "OSL")
               for case in ("flake_coverage0", "flake_coverage1", "noise_cell")}
    checks |= {(backend, KARMA_KIND, case) for backend in ("SVM", "OSL")
               for case in ("noise_perlin3", "noise_materialx")}
    return checks | {(CROSS_KIND, case) for case in CASES}


def check_key(check: dict) -> tuple:
    if check.get("kind") == CROSS_KIND:
        return CROSS_KIND, check["id"]
    if check.get("kind") == KARMA_KIND:
        return check["backend"], KARMA_KIND, check["id"]
    if "actual" in check:
        return check["backend"], "pair", check["actual"], check["reference"]
    return check["backend"], "condition", check["case"]


def receipt_errors(data: dict, renderer_sha256: str) -> list[str]:
    try:
        errors = []
        if (data.get("schema") != "cycles_houdini.mx_pattern_images.v1" or data.get("status") != "pass" or
                data.get("gpu_execution") is not False or data.get("skipped_backends") != [] or
                data.get("renderer_sha256") != renderer_sha256 or not data.get("renderer_library")):
            errors.append("pattern receipt identity/backend scope differs")
        identities = [(r["backend"], r["id"]) for r in data["renders"]]
        if len(identities) != 32 or set(identities) != {(b, c) for b in ("SVM", "OSL") for c in CASES}:
            errors.append("pattern receipt must contain exactly all32 backend/case renders")
        keys = [check_key(c) for c in data["checks"]]
        if len(keys) != 40 or set(keys) != expected_checks():
            errors.append("pattern receipt must contain exactly all40 causal/reference checks")
        if any(r.get("passed") is not True for r in data["renders"]) or any(c.get("passed") is not True for c in data["checks"]):
            errors.append("pattern producer reported a failed render/check")
        for key in ("producer_sha256", "fixture_generator_sha256", "catalog_sha256", "husk_sha256", "renderer_sha256"):
            if not re.fullmatch(r"[a-f0-9]{64}", data.get(key, "")):
                errors.append("missing pattern source/catalog/tool hash: " + key)
        names = [j["name"] for j in data["jobs"]]
        log_names = [j["log_file"] for j in data["jobs"]]
        if len(log_names) != len(set(log_names)):
            errors.append("pattern jobs reuse retained logs")
        if names.count("generate") != 1 or names.count("native_karma_noise") != 1:
            errors.append("actual pattern authoring/native-reference jobs differ")
        for backend, case in identities:
            if names.count(backend + "_" + case) != 1:
                errors.append("actual pattern render job is absent or duplicated")
        for job in data["jobs"]:
            if not clean_process(job, difference="--diff" in job["command"]):
                errors.append("pattern job failed, crashed or required cleanup: " + job["name"])
            if Path(job["log_file"]).name != job["log_file"] or not re.fullmatch(r"[a-f0-9]{64}", job["log_sha256"]):
                errors.append("invalid retained pattern job log")
        if data["native_karma_reference"]["returncode"] != 0:
            errors.append("native Karma pattern reference failed")
        return errors
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return ["malformed native pattern receipt: " + str(error)]


def _artifact_errors(data: dict, directory: Path) -> list[str]:
    errors = []
    for relative, field, source in (
        ("producer.py", "producer_sha256", ROOT / "tests/e2e_husk/gate_mx_patterns.py"),
        ("fixture_generator.py", "fixture_generator_sha256", ROOT / "tests/e2e_husk/mx_pattern_fixtures.py")):
        if (sha(directory / relative) != data[field] or
                (directory / relative).read_bytes().replace(b"\r\n", b"\n") != source.read_bytes().replace(b"\r\n", b"\n")):
            errors.append("pattern producer/source bytes differ: " + relative)
    if sha(directory / "catalog.json") != data["catalog_sha256"]:
        errors.append("actual retained native catalog differs")
    catalog = {n["runtime_type"]: n for n in json.loads((directory / "catalog.json").read_bytes())["nodes"]}
    for name in ("mx_noise", "mx_flake", "mx_hextile"):
        if name not in catalog or not catalog[name]["inputs"] or not catalog[name]["outputs"]:
            errors.append("actual catalog lacks real pattern sockets: " + name)
    manifest = json.loads((directory / "fixtures/mx_pattern_manifest.json").read_bytes())
    if len(manifest["cases"]) != 16 or {c["id"] for c in manifest["cases"]} != set(CASES):
        errors.append("retained pattern manifest case denominator differs")
    jobs = {}
    for job in data["jobs"]:
        text = (directory / job["log_file"]).read_text(encoding="utf-8", errors="replace")
        if sha(directory / job["log_file"]) != job["log_sha256"]:
            errors.append("retained actual pattern log hash differs: " + job["name"])
        jobs.setdefault(job["name"], []).append((job, text))
    images = {}
    sources = {}
    for render in data["renders"]:
        backend, case = render["backend"], render["id"]
        scene = directory / "fixtures" / (case + ".usda")
        text = scene.read_text(encoding="utf-8")
        sources[case] = text
        kind = "mx_noise" if case.startswith("noise_") else "mx_flake" if case.startswith("flake_") else "mx_hextile"
        if case == "noise_materialx":
            if 'info:id = "ND_noise3d_color3"' not in text or 'inputs:space = "world"' not in text:
                errors.append("independent MaterialX source graph differs")
        elif f'info:id = "cycles:{kind}"' not in text:
            errors.append("actual native pattern source graph differs: " + case)
        expected = {}
        if "fractal" in case:
            expected = {"noise_type": '"fractal"', "octaves": case[-1]}
        elif "perlin" in case:
            expected = {"noise_type": '"perlin"', "dimensions": '"' + case[-1] + 'D"'}
        elif "worley" in case:
            expected = {"noise_type": '"worley"', "jitter": case[-1]}
        elif case == "noise_cell":
            expected = {"noise_type": '"cell"'}
        elif "coverage" in case:
            expected = {"coverage": case[-1]}
        elif "size" in case:
            expected = {"size": case.removeprefix("flake_size"), "coverage": "1"}
        elif case.startswith("hex_"):
            expected = {"mode": '"' + case[4:-1] + '"', "seed": case[-1]}
        for key, value in expected.items():
            if not re.search(r"inputs:" + key + r"\s*=\s*" + re.escape(value) + r"(?:\s|$)", text):
                errors.append("actual pattern causal input differs: " + case + ":" + key)
        if sha(scene) != render["fixture_sha256"]:
            errors.append("retained actual pattern source hash differs: " + case)
        job, log = jobs[backend + "_" + case][0]
        if render["log_file"] != job["log_file"] or render["log_sha256"] != job["log_sha256"]:
            errors.append("pattern render log link differs: " + case)
        errors += [backend + ":" + case + ": " + error for error in render_log_errors(log, data["renderer_library"], backend)]
        if case != "noise_materialx" and not re.search(
                r"HDCYCLES_NATIVE_NODE_DIAGNOSTICS[^\r\n]*cyclesType=" + kind + " backend=" + backend + r"\b", log):
            errors.append("actual native pattern/backend ingestion missing: " + case)
        command = job["command"]
        if ("-R" not in command or command[command.index("-R") + 1] != "HdCyclesPlugin" or "--gpu" in command or
                Path(command[-1]).name != case + ".usda" or "-o" not in command or
                Path(command[command.index("-o") + 1]).name != case + ".exr"):
            errors.append("actual pattern renderer command differs: " + case)
        path = directory / backend / (case + ".exr")
        if sha(path) != render["image_sha256"]:
            errors.append("retained pattern EXR hash differs: " + case)
        image = read_exr(path)
        if (image.width, image.height) != (64, 64):
            errors.append("actual pattern image dimensions differ")
        measured = image.stats()
        for label in ("Avg", "StdDev"):
            if len(render["stats"][label]) != 4 or any(not math.isfinite(b) or isinstance(b, bool) or
                    abs(a - b) > 2e-6 for a, b in zip(measured[label], render["stats"][label])):
                errors.append("pattern claimed statistics differ from actual EXR pixels: " + case)
        images[backend, case] = image
    native_scene = directory / "fixtures/noise_materialx_karma.usda"
    if native_scene.read_text().partition('\ndef "Render"')[0] != sources["noise_materialx"].partition('\ndef "Render"')[0]:
        errors.append("native Karma reference uses different material/geometry graph")
    native = data["native_karma_reference"]
    if sha(native_scene) != native["scene_sha256"] or sha(directory / "native_karma_noise.exr") != native["image_sha256"]:
        errors.append("retained native Karma noise source/image differs")
    native_image = read_exr(directory / "native_karma_noise.exr")
    if (native_image.width, native_image.height) != (64, 64) or max(native_image.stats()["StdDev"][:3]) < .05:
        errors.append("actual native Karma reference lacks required spatial distribution")
    for label in ("Avg", "StdDev"):
        if len(native["stats"][label]) != 4 or any(not math.isfinite(b) or isinstance(b, bool) or
                abs(a - b) > 2e-6 for a, b in zip(native_image.stats()[label], native["stats"][label])):
            errors.append("claimed native Karma statistics differ from actual pixels")
    native_job = jobs["native_karma_noise"][0][0]
    if native_job["command"][native_job["command"].index("-R") + 1] != "BRAY_HdKarma":
        errors.append("independent native Karma command differs")
    checks = {check_key(check): check for check in data["checks"]}

    def comparison(key, value, lower, upper):
        if (lower is not None and value <= lower) or (upper is not None and value >= upper):
            errors.append("actual pattern image comparison failed: " + repr(key))
        if (not math.isfinite(checks[key]["rms"]) or isinstance(checks[key]["rms"], bool) or
                abs(checks[key]["rms"] - value) > max(1e-7, value * 1e-5)):
            errors.append("claimed pattern RMS differs from actual pixels: " + repr(key))

    for backend in ("SVM", "OSL"):
        for a, b, lower, upper in PAIRS:
            comparison((backend, "pair", a, b), rms(images[backend, a], images[backend, b]), lower, upper)
        for case in ("noise_perlin3", "noise_materialx"):
            comparison((backend, KARMA_KIND, case), rms(images[backend, case], native_image), None, .003)
        for case in ("flake_coverage0", "flake_coverage1", "noise_cell"):
            stats = images[backend, case].stats()
            mean, stddev = sum(stats["Avg"][:3]) / 3, max(stats["StdDev"][:3])
            ok = mean < .0001 if case == "flake_coverage0" else mean > .99 if case == "flake_coverage1" else stddev > .05
            check = checks[backend, "condition", case]
            if (not ok or not all(math.isfinite(check[key]) and not isinstance(check[key], bool)
                                  for key in ("mean", "stddev")) or
                    abs(check["mean"] - mean) > 2e-6 or abs(check["stddev"] - stddev) > 2e-6):
                errors.append("actual pattern coverage/distribution condition differs: " + case)
    for case in CASES:
        comparison((CROSS_KIND, case), rms(images["SVM", case], images["OSL", case]), None,
                   .025 if case.startswith("hex_") else .003)
    return errors


def artifact_errors(data: dict, directory: Path) -> list[str]:
    try:
        preliminary = receipt_errors(data, data.get("renderer_sha256", ""))
        return preliminary or _artifact_errors(data, Path(directory))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        return ["malformed retained native pattern evidence: " + str(error)]
