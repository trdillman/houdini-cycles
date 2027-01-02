#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Causal native lightgroup AOV proof for analytic lights and peeled splats.

Run with hython. --prepare-only authors USD and never qualifies a renderer.
GPU execution requires the workstation's separately granted render lease.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/package"))
sys.path.insert(0, str(ROOT / "tests/harness"))
from package_provenance import verify_staged_package
from runtime_command import run_logged_command
from gate_clean_install_zip import build_scrubbed_env
from instanced_lights_runtime import make_scene

VARS = {"color": ("color", 4), "front": ("lightgroup:front", 3),
        "front_alias": ("LIGHTGROUP:front", 3), "rear": ("lightgroup:rear", 3),
        "moved": ("lightgroup:moved", 3), "alpha": ("alpha", 1)}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def author_scene(path: Path, kind: str, moved: bool, device: str, invalid=False) -> dict:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender
    def attr(prim, name, value_type, value):
        prim.CreateAttribute(name, value_type, custom=True).Set(value)
    if kind == "lights":
        make_scene(path, "sphere", False, count=2)
        stage = Usd.Stage.Open(str(path))
        for index, label in enumerate(("front", "moved" if moved else "rear")):
            prim = stage.GetPrimAtPath(f"/World/Light{index}")
            attr(prim, "inputs:karma:light:lpetag", Sdf.ValueTypeNames.String, label)
            prim.GetAttribute("inputs:color").Set(Gf.Vec3f(1, .05, .05) if index == 0 else Gf.Vec3f(.05, .05, 1))
    else:
        stage = Usd.Stage.CreateNew(str(path))
        UsdGeom.Xform.Define(stage, "/World")
        camera = UsdGeom.Camera.Define(stage, "/World/Camera")
        camera.CreateFocalLengthAttr(35)
        camera.CreateHorizontalApertureAttr(24)
        camera.CreateShutterOpenAttr(0)
        camera.CreateShutterCloseAttr(0)
        camera.AddTranslateOp().Set(Gf.Vec3d(0, 0, 5))
        UsdLux.DomeLight.Define(stage, "/World/Black").CreateIntensityAttr(0)
        for name, depth, dc, label in (
            ("Front", .3, (1.77245, -1.77245, -1.77245), "front"),
            ("Rear", -.3, (-1.77245, -1.77245, 1.77245), "moved" if moved else "rear"),
        ):
            points = UsdGeom.Points.Define(stage, "/World/" + name)
            points.CreatePointsAttr([Gf.Vec3f(0, 0, depth)])
            prim = points.GetPrim()
            for property_name, value_type, value in (
                ("cycles:gaussian_splats", Sdf.ValueTypeNames.Bool, True),
                ("scales", Sdf.ValueTypeNames.Vector3fArray, [Gf.Vec3f(.8, .8, .15)]),
                ("orientations", Sdf.ValueTypeNames.QuatfArray, [Gf.Quatf(1)]),
                ("opacities", Sdf.ValueTypeNames.FloatArray, [.5]),
                ("radiance:sphericalHarmonicsDegree", Sdf.ValueTypeNames.Int, 0),
                ("radiance:sphericalHarmonicsCoefficients", Sdf.ValueTypeNames.Vector3fArray, [Gf.Vec3f(*dc)]),
            ):
                attribute = prim.CreateAttribute("primvars:" + property_name, value_type)
                attribute.Set(value)
                attribute.SetMetadata("interpolation", "vertex" if isinstance(value, list) else "constant")
            lg_attr = prim.CreateAttribute("primvars:cycles:object:lightgroup", Sdf.ValueTypeNames.Token)
            lg_attr.Set(label)
            lg_attr.SetMetadata("interpolation", "constant")
    settings = UsdRender.Settings.Define(stage, "/Render/Settings")
    settings.CreateCameraRel().SetTargets([Sdf.Path("/World/Camera")])
    settings.CreateResolutionAttr(Gf.Vec2i(96, 96))
    for name, value_type, value in (
        ("cycles:device_type", Sdf.ValueTypeNames.Token, device),
        ("cycles:samples", Sdf.ValueTypeNames.Int, 64),
        ("cycles:seed", Sdf.ValueTypeNames.Int, 42),
        ("cycles:use_denoising", Sdf.ValueTypeNames.Bool, False),
        ("cycles:use_adaptive_sampling", Sdf.ValueTypeNames.Bool, False),
        ("cycles:use_osl", Sdf.ValueTypeNames.Bool, False),
        ("cycles:integrator:use_gsplat_peeling", Sdf.ValueTypeNames.Bool, kind == "splats"),
    ):
        attr(settings.GetPrim(), name, value_type, value)
    variables = []
    for name, (source, channels) in VARS.items():
        var = UsdRender.Var.Define(stage, "/Render/Vars/" + name)
        var.CreateSourceTypeAttr("raw")
        var.CreateSourceNameAttr("lightgroup:" if invalid and name == "front" else source)
        var.CreateDataTypeAttr("float" if channels == 1 else f"color{channels}f")
        attr(var.GetPrim(), "driver:parameters:aov:name", Sdf.ValueTypeNames.String, name)
        attr(var.GetPrim(), "driver:parameters:aov:husk:name", Sdf.ValueTypeNames.String, "C" if name == "color" else name)
        attr(var.GetPrim(), "driver:parameters:aov:cycles:denoise", Sdf.ValueTypeNames.Bool, False)
        variables.append(var.GetPath())
    product = UsdRender.Product.Define(stage, "/Render/Product")
    product.CreateProductTypeAttr("raster")
    product.CreateProductNameAttr(str(path.with_suffix(".exr")))
    product.CreateOrderedVarsRel().SetTargets(variables)
    settings.CreateProductsRel().SetTargets([product.GetPath()])
    stage.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
    stage.GetRootLayer().Save()
    return {"scene_sha256": sha256(path), "kind": kind, "rear_group": "moved" if moved else "rear",
            "samples": 64, "device": device, "empty_group": invalid,
            "group_attribute": "cycles:object:lightgroup" if kind == "splats" else "inputs:karma:light:lpetag"}


def read_aovs(path: Path) -> dict:
    import numpy as np
    import OpenImageIO as oiio
    inp = oiio.ImageInput.open(str(path))
    if not inp:
        raise RuntimeError("Cannot read native output: " + str(path))
    result = {}
    try:
        index = 0
        while inp.seek_subimage(index, 0):
            spec = inp.spec()
            if (spec.width, spec.height) != (96, 96):
                raise RuntimeError("Native film dimensions changed")
            image = np.asarray(inp.read_image(oiio.FLOAT), dtype=np.float32).reshape(spec.height, spec.width, spec.nchannels)
            names, part = list(spec.channelnames), spec.get_string_attribute("name", "")
            for name, (_, channels) in VARS.items():
                found = None
                for alias in (("C", "color") if name == "color" else (name,)):
                    labels = [alias + "." + component for component in "RGBA"[:channels]]
                    if all(label in names for label in labels):
                        found = [names.index(label) for label in labels]
                    elif channels == 1 and alias in names:
                        found = [names.index(alias)]
                    elif part == alias and channels == 1 and spec.nchannels == 1:
                        found = [0]
                    elif (part == alias or (name == "color" and part == "")) and all(c in names for c in "RGBA"[:channels]):
                        found = [names.index(c) for c in "RGBA"[:channels]]
                    if found is not None:
                        break
                if found is not None:
                    if name in result:
                        raise RuntimeError("Duplicate authored AOV identity: " + name)
                    result[name] = image[..., found]
            index += 1
    finally:
        inp.close()
    if set(result) != set(VARS) or any(not np.isfinite(image).all() for image in result.values()):
        raise RuntimeError("Missing or nonfinite exact lightgroup AOVs")
    return result


def causal_checks(images: dict, kinds: list[str]) -> list[dict]:
    import numpy as np
    checks = []
    def check(name, passed, **metrics):
        checks.append({"name": name, "pass": bool(passed), **metrics})
    def same(name, actual, expected, tolerance=2e-6):
        error = float(np.max(np.abs(actual - expected)))
        check(name, error < tolerance, maximum_error=error, tolerance=tolerance)
    for kind in kinds:
        base, moved = images[kind + "_base"], images[kind + "_retagged"]
        for case, aovs in (("base", base), ("retagged", moved)):
            prefix = kind + ":" + case + ":"
            same(prefix + "group_sum_equals_beauty", aovs["front"] + aovs["rear"] + aovs["moved"], aovs["color"][..., :3], 5e-5)
            same(prefix + "alias_reads_exact_group", aovs["front_alias"], aovs["front"])
            same(prefix + "alpha_reads_beauty", aovs["alpha"], aovs["color"][..., 3:4])
        check(kind + ":both_groups_nonempty", max(float(np.max(base[k])) for k in ("front", "rear")) > .01 and
              all(float(np.max(base[k])) > .005 for k in ("front", "rear")))
        check(kind + ":groups_distinct", float(np.max(np.abs(base["front"] - base["rear"]))) > .01)
        front_mean, rear_mean = (np.mean(base[group], axis=(0, 1)) for group in ("front", "rear"))
        check(kind + ":front_red_rear_blue", front_mean[0] > front_mean[2] * 1.1 and
              rear_mean[2] > rear_mean[0] * 1.1)
        same(kind + ":unused_group_empty", base["moved"], np.zeros_like(base["moved"]))
        same(kind + ":retagged_old_group_empty", moved["rear"], np.zeros_like(moved["rear"]))
        same(kind + ":retag_moves_only_rear", moved["moved"], base["rear"])
        same(kind + ":retag_preserves_front", moved["front"], base["front"])
        same(kind + ":retag_preserves_beauty", moved["color"], base["color"])
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path)
    parser.add_argument("--husk", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--device", choices=("CPU", "CUDA", "OPTIX", "HIP", "HIPRT", "METAL", "ONEAPI"), default="CPU")
    parser.add_argument("--kind", choices=("all", "lights", "splats"), default="all")
    parser.add_argument("--timeout-seconds", type=int, default=180)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    kinds = ["lights", "splats"] if args.kind == "all" else [args.kind]
    if "splats" in kinds and args.device not in {"CPU", "CUDA", "OPTIX"}:
        parser.error("Peeled splat witness supports CPU, CUDA, and OptiX; use --kind lights for this device")
    if not args.prepare_only and (args.package_dir is None or args.husk is None):
        parser.error("Native execution requires --package-dir and --husk")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    receipt = {"schema": 1, "gate": "hydra_lightgroup_aovs", "status": "fail", "device_requested": args.device,
               "kinds": kinds, "runs": [], "checks": []}
    try:
        env, images = None, {}
        if not args.prepare_only:
            manifest, _, contents = verify_staged_package(ROOT, args.package_dir)
            receipt.update(build=manifest["build"], package_manifest_sha256=hashlib.sha256(contents).hexdigest())
            env = build_scrubbed_env(args.package_dir, out / "prefs", ROOT)
            env.update(CYCLES_DEVICE=args.device, CYCLES_USE_OSL="0", HDCYCLES_GPU_DIAGNOSTICS="1",
                       HDCYCLES_DENOISE_OUTPUT_DIAG="1", HDCYCLES_DENOISE_DIAGNOSTICS="1",
                       HDCYCLES_IPR_MAX_SAMPLES="64", HDCYCLES_IPR_DEFAULT_SAMPLES="64")
            env.pop("CYCLES_DEVICE_ID", None)
        for kind, moved in [(kind, moved) for kind in kinds for moved in (False, True)]:
            name = kind + ("_retagged" if moved else "_base")
            scene = out / (name + ".usda")
            record = {"name": name, **author_scene(scene, kind, moved, args.device)}
            receipt["runs"].append(record)
            if args.prepare_only:
                continue
            process = run_logged_command([str(args.husk), "-R", "HdCyclesPlugin", "-r", "96", "96", "-s", "/Render/Settings",
                "-o", str(scene.with_suffix(".exr")), str(scene)], out / (name + ".log"), env=env, timeout=args.timeout_seconds)
            record.update(process.receipt())
            if process.returncode != 0 or process.timed_out or process.cleanup["errors"]:
                raise RuntimeError("Native render failed: " + name)
            image = scene.with_suffix(".exr")
            record["image_sha256"] = sha256(image)
            images[name] = read_aovs(image)
            log = (out / (name + ".log")).read_text(errors="replace")
            roots = re.findall(r"plugin_before_path_init resource=.*? root=(.*?) user=", log)
            active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", log)
            receipt["checks"].append({"name": name + ":native_backend", "pass": bool(active and all(
                entry == (args.device, "SVM") for entry in active))})
            receipt["checks"].append({"name": name + ":staged_plugin", "pass": bool(roots) and all(Path(p).resolve().is_relative_to(args.package_dir.resolve()) for p in roots)})
            samples = [int(value) for value in re.findall(r"HDCYCLES_AOV_SOURCE [^\n]* samples=(\d+)", log)]
            receipt["checks"].append({"name": name + ":actual_samples", "pass": bool(samples) and max(samples) == 64})
            sources = dict(re.findall(r"HDCYCLES_AOV_SOURCE authored=(\S+) source=(\S+)", log))
            record["aov_sources"] = sources
            receipt["checks"].append({"name": name + ":native_group_alias_identity", "pass": bool(sources.get("front")) and
                sources.get("front_alias") == sources["front"] and len({sources.get(group) for group in ("front", "rear", "moved")}) == 3})
        if args.prepare_only:
            receipt["invalid_empty_group"] = author_scene(out / "empty_group.usda", kinds[0], False, args.device, invalid=True)
            receipt["status"] = "prepared_not_run"
        else:
            receipt["checks"].extend(causal_checks(images, kinds))
            scene = out / "empty_group.usda"
            author_scene(scene, kinds[0], False, args.device, invalid=True)
            process = run_logged_command([str(args.husk), "-R", "HdCyclesPlugin", "-r", "96", "96", "-s", "/Render/Settings",
                "-o", str(scene.with_suffix(".exr")), str(scene)], out / "empty_group.log", env=env, timeout=args.timeout_seconds)
            diagnostic = (out / "empty_group.log").read_text(errors="replace")
            receipt["invalid_empty_group"] = {**process.receipt(), "image_created": scene.with_suffix(".exr").exists()}
            receipt["checks"].append({"name": "empty_group_fails_visibly", "pass": 1 <= process.returncode <= 127 and not process.timed_out and
                not process.cleanup["errors"] and "nonempty lightgroup:<name>" in diagnostic})
            _, _, after = verify_staged_package(ROOT, args.package_dir)
            receipt["unchanged"] = after == contents
            receipt["status"] = "pass" if receipt["unchanged"] and all(c["pass"] for c in receipt["checks"]) else "fail"
    except Exception as error:
        receipt["error"] = str(error)
    (out / "lightgroup_aov_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"status": receipt["status"], "receipt": str(out / "lightgroup_aov_receipt.json")}))
    return 0 if receipt["status"] in {"pass", "prepared_not_run"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
