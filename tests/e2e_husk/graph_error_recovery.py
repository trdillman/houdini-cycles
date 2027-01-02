#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify actual same-Session USD/Hydra graph edits on the staged CPU renderer."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/harness"))
sys.path.insert(0, str(ROOT / "tools/package"))
from gate2_causal_ablations import make_env
from houdini_runtime import houdini_executable
from native_gate_artifacts import renderer_binary_hashes
from package_provenance import verify_staged_package
from runtime_command import run_logged_command

PHASES = ("valid_initial", "material_a_invalid", "material_a_recovered", "materials_ab_invalid",
          "material_a_fixed_b_blocked", "materials_recovered", "material_a_and_filter_invalid",
          "material_a_fixed_filter_blocked", "all_recovered", "color_edit_causal", "color_restored")
BLOCKED = {"material_a_invalid": "/Looks/NativeA", "materials_ab_invalid": "/Looks/Native",
           "material_a_fixed_b_blocked": "/Looks/NativeB", "material_a_and_filter_invalid": "/scene/",
           "material_a_fixed_filter_blocked": "/World/Light0"}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(path: Path) -> None:
    """Author real Solaris connected filter VOPs and two visible native materials."""
    from light_filters_runtime import make_filter_scene
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade
    checks = make_filter_scene(path, "connected_one", path.parent)
    if not checks or not all(checks.values()):
        raise RuntimeError("Real Solaris filter fixture did not cook")
    stage = Usd.Stage.Open(str(path))
    original = UsdGeom.Xformable(stage.GetPrimAtPath("/World/Target"))
    original.ClearXformOpOrder()
    original.AddTranslateOp().Set(Gf.Vec3d(-1.1, 1, 0))
    sphere = UsdGeom.Sphere.Define(stage, "/World/TargetB")
    sphere.AddTranslateOp().Set(Gf.Vec3d(1.1, 1, 0))
    for letter, target, color in (("A", "/World/Target", (.8, .15, .05)),
                                   ("B", "/World/TargetB", (.05, .15, .8))):
        material = UsdShade.Material.Define(stage, f"/Looks/Native{letter}")
        shader = UsdShade.Shader.Define(stage, f"/Looks/Native{letter}/Surface")
        shader.CreateIdAttr("cycles_principled_bsdf")
        shader.CreateInput("base_color", Sdf.ValueTypeNames.Color3f).Set(color)
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.4)
        material.CreateSurfaceOutput("cycles").ConnectToSource(
            shader.CreateOutput("BSDF", Sdf.ValueTypeNames.Token))
        UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath(target)).Bind(material)
    settings = stage.GetPrimAtPath("/Render/Settings")
    settings.GetAttribute("cycles:samples").Set(16)
    settings.CreateAttribute("cycles:device", Sdf.ValueTypeNames.String).Set("CPU")
    stage.GetRootLayer().Save()


def read_image(path: Path) -> tuple[dict, tuple[float, ...]]:
    with path.open("rb") as stream:
        if (stream.readline(), stream.readline(), stream.readline()) != (b"PF\n", b"96 72\n", b"-1.0\n"):
            raise ValueError("Expected native 96x72 little-endian RGB float PFM")
        data = stream.read()
    if len(data) != 96 * 72 * 3 * 4:
        raise ValueError("Incomplete or oversized native image")
    pixels = struct.unpack("<" + "f" * (96 * 72 * 3), data)
    finite = all(math.isfinite(value) for value in pixels)
    return {"sha256": sha(path), "width": 96, "height": 72, "channels": 3,
            "all_components_finite": finite, "mean": sum(pixels) / len(pixels)}, pixels


def validate_trace(trace: dict, log: str, out: Path, plugin: Path) -> tuple[dict, dict]:
    phases = trace.get("phases", [])
    checks = {"runner_completed": trace.get("passed") is True,
              "one_delegate": trace.get("delegate_creations") == 1,
              "phase_sequence": [p.get("name") for p in phases] == list(PHASES),
              "candidate_plugin_loaded": Path(trace.get("plugin_path", "")).resolve() == plugin.resolve()}
    generations = [p.get("session_generation") for p in phases]
    checks["one_actual_native_session"] = (len(generations) == len(PHASES) and
        all(type(value) is int and value > 0 for value in generations) and len(set(generations)) == 1)
    images, pixels = {}, {}
    for phase in phases:
        name = phase.get("name", "")
        checks[name + ":cpu"] = phase.get("device") == "CPU"
        begin, end = "HDCYCLES_RECOVERY_PHASE_BEGIN " + name, "HDCYCLES_RECOVERY_PHASE_END " + name
        checks[name + ":bounded_phase"] = log.count(begin + "\n") == 1 and log.count(end + "\n") == 1
        if name in BLOCKED:
            checks[name + ":blocked"] = (phase.get("blocked") is True and phase.get("husk_error_status") == 1
                and phase.get("blocked_observations", 0) >= 5 and BLOCKED[name] in phase.get("annotation", "")
                and "image" not in phase)
        elif name in PHASES:
            checks[name + ":recovered"] = phase.get("blocked") is False and phase.get("husk_error_status") == 0
            path = out / (name + ".pfm")
            try:
                images[name], pixels[name] = read_image(path)
                checks[name + ":finite_nonblack"] = (images[name]["all_components_finite"] and images[name]["mean"] > .005
                                                       and phase.get("image") == path.name)
            except (OSError, ValueError) as error:
                checks[name + ":finite_nonblack"] = False
                images[name] = {"error": str(error)}
    # Verify actual translation of BOTH invalid prims, rather than only the first
    # failure. The subsequent remaining-owner annotation proves fixing one alone
    # does not unblock the renderer.
    for name, owners in (("materials_ab_invalid", ("/Looks/NativeA", "/Looks/NativeB")),
                         ("material_a_and_filter_invalid", ("/Looks/NativeA", "/World/Light0"))):
        segment = log.split("HDCYCLES_RECOVERY_PHASE_BEGIN " + name + "\n")[-1].split(
            "HDCYCLES_RECOVERY_PHASE_END " + name + "\n")[0]
        checks[name + ":both_rejections"] = ("HDCYCLES_MATERIAL_REJECTED" in segment and
                                              all(owner in segment for owner in owners))
    reference = pixels.get("valid_initial")
    if reference:
        for name in ("material_a_recovered", "materials_recovered", "all_recovered", "color_restored", "color_edit_causal"):
            current = pixels.get(name)
            if current:
                rms = math.sqrt(sum((a-b)**2 for a, b in zip(reference, current)) / len(reference))
                images[name]["baseline_rms"] = rms
                checks[name + ":causal_image"] = rms > .005 if name == "color_edit_causal" else rms < .00001
            else:
                checks[name + ":causal_image"] = False
    else:
        checks["baseline_available"] = False
    return checks, images


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-only", type=Path)
    parser.add_argument("--package-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--runner", type=Path)
    parser.add_argument("--source-sha")
    args = parser.parse_args()
    if args.prepare_only:
        prepare(args.prepare_only)
        return 0
    if not all((args.package_dir, args.output_dir, args.runner, args.source_sha)):
        parser.error("runtime requires --package-dir, --output-dir, --runner and --source-sha")
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"schema_version": 1, "gate": "graph_error_recovery", "device": "CPU",
               "source_sha": args.source_sha, "fixture_sha256": sha(Path(__file__)), "passed": False,
               "runner_sha256": sha(args.runner), "binary_sha256": renderer_binary_hashes(args.package_dir)}
    try:
        manifest, paths, raw = verify_staged_package(ROOT, args.package_dir.resolve())
        if manifest["build"]["source"]["git_head"] != args.source_sha:
            raise ValueError("--source-sha differs from the actual candidate source identity")
        receipt["package_manifest_sha256"] = hashlib.sha256(raw).hexdigest()
        env = make_env(args.package_dir.resolve(), out / "prefs", device="CPU")
        env["CYCLES_USE_OSL"] = "0"
        env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
        # Native executables do not process Houdini package JSON. Register the
        # candidate's public plugin files plus Houdini's usd_plugins (for
        # usdKarma schemas such as KarmaGelLightFilter) and put its runtime
        # DLLs first.
        runtime = args.package_dir.resolve() / "cycles/runtime_stage"
        plugins = sorted(runtime.rglob("plugInfo.json"))
        matching = [p for p in plugins if any(v.get("Name") == "hdCycles" for v in json.loads(p.read_text()).get("Plugins", []))]
        if len(matching) != 1:
            raise ValueError("Expected exactly one staged hdCycles plugin registration")
        plugin = args.package_dir.resolve() / next(iter(receipt["binary_sha256"]))
        hfsbin = Path(houdini_executable("hython")).parent
        usd_plugins = hfsbin.parent / "houdini/dso/usd_plugins"
        plugin_paths = [str(p.parent) for p in plugins]
        if usd_plugins.is_dir():
            plugin_paths.append(str(usd_plugins))
        env["PXR_PLUGINPATH_NAME"] = os.pathsep.join(plugin_paths)
        env["CYCLES_HOUDINI_ROOT"] = str(runtime)
        env["CYCLES_KERNEL_PATH"] = str(runtime / "source")
        env["CYCLES_OSL_PATH"] = str(runtime / "osl")
        env["HFS"] = str(hfsbin.parent)
        env["PXR_MTLX_STDLIB_SEARCH_PATHS"] = str(hfsbin.parent / "houdini/materialx")
        env["PATH"] = os.pathsep.join((str(runtime / "bin"), str(hfsbin), env.get("PATH", "")))
        scene = out / "recovery.usda"
        author = run_logged_command([houdini_executable("hython"), str(Path(__file__).resolve()),
            "--prepare-only", str(scene)], out / "author.log", env=env, timeout=120)
        receipt["author_process"] = author.receipt()
        if author.returncode != 0 or author.timed_out or author.cleanup.get("errors"):
            raise RuntimeError("CPU fixture authoring failed; see author.log")
        receipt["scene_sha256"] = sha(scene)
        log = out / "runtime.log"
        for previous in [out / "hydra_trace.json", *(out / (name + ".pfm") for name in PHASES)]:
            previous.unlink(missing_ok=True)
        process = run_logged_command([str(args.runner.resolve()), str(matching[0]), str(scene), str(out)],
                                     log, env=env, timeout=600)
        receipt["process"] = process.receipt()
        receipt["log_sha256"] = sha(log)
        trace = json.loads((out / "hydra_trace.json").read_text()) if (out / "hydra_trace.json").is_file() else {}
        receipt["trace"] = trace
        receipt["checks"], receipt["images"] = validate_trace(trace, log.read_text(errors="replace"), out, plugin)
        receipt["checks"]["ordinary_success"] = process.returncode == 0 and not process.timed_out and not process.cleanup.get("errors")
        receipt["passed"] = bool(receipt["checks"]) and all(receipt["checks"].values())
    except Exception as error:
        receipt["error"] = str(error)
    (out / "graph_error_recovery_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2), flush=True)
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
