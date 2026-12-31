#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Real authoring-to-husk causal checks for native lookdev environments.

Run with Houdini's hython, a freshly staged package, and an explicitly supplied
source identity. CPU is the default; OPTIX requires the shared GPU reservation.
This does not replace Solaris GUI edit/reopen acceptance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini/python3.11libs"))
# hython may have preloaded an older installed package during startup. This
# harness intentionally exercises the source helper under test.
import cycles_houdini
cycles_houdini.__path__.insert(0, str(ROOT / "houdini/python3.11libs/cycles_houdini"))
from cycles_houdini.lookdev_lops import apply_cycles_sun_sky, apply_cycles_world
from gate2_causal_ablations import make_env, oiio_diff_metrics, oiio_stats, render, OIIO_EXE


def stage(path: Path, *, z_up: bool = False, cards: bool = False):
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade
    result = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageMetersPerUnit(result, 1.0)
    UsdGeom.SetStageUpAxis(result, "Z" if z_up else "Y")
    root = UsdGeom.Xform.Define(result, "/World")
    result.SetDefaultPrim(root.GetPrim())
    camera = UsdGeom.Camera.Define(result, "/World/Camera")
    camera.CreateFocalLengthAttr(18.0)
    camera.CreateHorizontalApertureAttr(24.0)
    camera.CreateVerticalApertureAttr(18.0)
    # Looking above the horizon makes the native Z-up sky's upper hemisphere
    # visible for both stage conventions.
    if z_up:
        camera.AddRotateXOp().Set(90.0)
    elif not cards:
        camera.AddRotateXOp().Set(20.0)
    if cards:
        camera.AddTranslateOp().Set(Gf.Vec3d(0, 2, 0))
        material = UsdShade.Material.Define(result, "/World/Emitter")
        shader = UsdShade.Shader.Define(result, "/World/Emitter/S")
        shader.CreateIdAttr("UsdPreviewSurface")
        shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(0))
        shader.CreateInput("emissiveColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(1))
        shader.CreateOutput("surface", Sdf.ValueTypeNames.Token)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
        for name, y in (("Low", 0.5), ("High", 3.5)):
            mesh = UsdGeom.Mesh.Define(result, f"/World/{name}")
            mesh.CreatePointsAttr([(-1.0, y - .45, -8), (1.0, y - .45, -8),
                                   (1.0, y + .45, -8), (-1.0, y + .45, -8)])
            mesh.CreateFaceVertexCountsAttr([4])
            mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
            mesh.CreateSubdivisionSchemeAttr("none")
            UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    settings = result.DefinePrim("/Render/Settings", "RenderSettings")
    settings.CreateRelationship("camera").SetTargets([camera.GetPath()])
    settings.CreateAttribute("cycles:samples", Sdf.ValueTypeNames.Int).Set(64)
    settings.CreateAttribute("cycles:use_denoising", Sdf.ValueTypeNames.Bool).Set(False)
    # husk uses this stage metadata in the public USD entry point.
    result.SetMetadata("renderSettingsPrimPath", "/Render/Settings")
    return result


def generate(out: Path) -> dict[str, Path]:
    scenes: dict[str, Path] = {}
    # A deliberately asymmetric latlong chart makes rotation and color sampling
    # observable without copyrighted or external image material.
    chart = out / "direction.exr"
    proc = subprocess.run([OIIO_EXE, "--pattern", "fill:top=1,0,0:bottom=0,0,1:left=0,1,0:right=1,1,0",
                           "64x32", "3", "-o", str(chart)], capture_output=True, text=True)
    if proc.returncode or not chart.exists():
        raise RuntimeError(f"Cannot create direction chart: {proc.stderr}")
    cases = {
        "world_color": (False, False, apply_cycles_world, dict(background_color=(.2, .4, .8))),
        "world_strength": (False, False, apply_cycles_world, dict(background_color=(.2, .4, .8), strength=2)),
        "world_texture": (False, False, apply_cycles_world, dict(background_color=(1, 1, 1), texture_path=str(chart))),
        "world_rotated": (False, False, apply_cycles_world, dict(background_color=(1, 1, 1), texture_path=str(chart), rotation=90)),
        "world_wrapped": (False, False, apply_cycles_world, dict(background_color=(1, 1, 1), texture_path=str(chart), rotation=360)),
        "sky_day": (False, False, apply_cycles_sun_sky, dict(elevation=60)),
        "sky_sunset": (False, False, apply_cycles_sun_sky, dict(elevation=3)),
        "sky_off": (False, False, apply_cycles_sun_sky, dict(elevation=60, intensity=0)),
        "sky_zup": (True, False, apply_cycles_sun_sky, dict(elevation=60)),
        "fog_off": (False, True, apply_cycles_sun_sky, dict(intensity=0, fog_enabled=False)),
        "fog_on": (False, True, apply_cycles_sun_sky, dict(intensity=0, fog_enabled=True, fog_density=.6, fog_height=0, fog_falloff=2)),
        "fog_uniform": (False, True, apply_cycles_sun_sky, dict(intensity=0, fog_enabled=True, fog_density=.6, fog_height=0, fog_falloff=0)),
        "world_volume": (False, True, apply_cycles_world, dict(strength=0, volume_density=.25)),
    }
    for name, (z_up, cards, apply, values) in cases.items():
        path = out / f"{name}.usda"
        usd = stage(path, z_up=z_up, cards=cards)
        apply(usd, prim_path="/World/Environment", **values)
        if name == "fog_off":
            # Exercise ON -> OFF on the same real stage, then save/reopen through husk.
            apply(usd, prim_path="/World/Environment", intensity=0, fog_enabled=True)
            apply(usd, prim_path="/World/Environment", intensity=0, fog_enabled=False)
        if name == "world_color":
            # Removing a texture must clear the standard and custom inputs.
            apply(usd, prim_path="/World/Environment", texture_path=str(chart))
            apply(usd, prim_path="/World/Environment", background_color=(.2, .4, .8), texture_path="")
        usd.GetRootLayer().Save()
        scenes[name] = path
    return scenes


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--device", choices=("CPU", "OPTIX"), default="CPU")
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    scenes = generate(out)
    if args.generate_only:
        print(json.dumps({"scenes": {name: str(path) for name, path in scenes.items()}}))
        return 0
    env = make_env(args.package_dir, out / "prefs")
    env["CYCLES_DEVICE"] = args.device
    images, stats, errors = {}, {}, {}
    for name, scene in scenes.items():
        image = out / f"{name}.exr"
        ok, elapsed, error = render(scene, image, env, res=(96, 72),
                                    use_gpu=args.device != "CPU", log_path=out / f"{name}.log")
        if not ok:
            errors[name] = error
        else:
            images[name] = image
            stats[name] = oiio_stats(image)
        print(f"{name}: {'rendered' if ok else 'FAILED'} ({elapsed} ms)", flush=True)
    checks, metrics = {}, {}
    if not errors:
        def delta(a, b):
            metric = oiio_diff_metrics(images[a], images[b])
            metrics[f"{a}:{b}"] = metric
            if not metric["rms_reported"]:
                raise RuntimeError("Image comparison did not report RMS")
            return metric["rms_error"]
        checks["world_strength_doubles"] = all(abs(b - 2*a) < .005 for a, b in
            zip(stats["world_color"]["mean"][:3], stats["world_strength"]["mean"][:3]))
        checks["world_color_is_authored"] = all(abs(a-b) < .005 for a, b in
            zip(stats["world_color"]["mean"][:3], (.2, .4, .8)))
        checks["rotation_changes_lookup"] = delta("world_texture", "world_rotated") > .05
        checks["full_turn_restores_lookup"] = delta("world_texture", "world_wrapped") < .001
        checks["sky_elevation_changes_radiance"] = delta("sky_day", "sky_sunset") > .02
        checks["sky_intensity_zero_removes_sky"] = max(stats["sky_off"]["mean"][:3]) < .001
        checks["zup_sky_visible"] = max(stats["sky_zup"]["mean"][:3]) > .01
        checks["height_fog_changes_image"] = delta("fog_off", "fog_on") > .005
        checks["falloff_changes_image"] = delta("fog_uniform", "fog_on") > .005
        checks["world_volume_changes_image"] = delta("fog_off", "world_volume") > .005
        # Equal emissive cards differ only in height. Heterogeneous fog must
        # attenuate the lower card more than the upper one; homogeneous fog is
        # the control, and restores symmetry within stochastic sampling error.
        for name in ("fog_off", "fog_on", "fog_uniform"):
            low = oiio_stats(images[name], cut="16x10+40+48")["mean"][:3]
            high = oiio_stats(images[name], cut="16x10+40+14")["mean"][:3]
            metrics[f"{name}:vertical"] = dict(low=low, high=high)
        v = metrics["fog_on:vertical"]
        checks["height_profile_attenuates_lower_more"] = sum(v["high"]) - sum(v["low"]) > .03
    binaries = {str(p.relative_to(args.package_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in args.package_dir.rglob("hdCycles.dll")}
    receipt = dict(source_sha=args.source_sha, device=args.device, package=str(args.package_dir.resolve()),
                   binary_sha256=binaries, scenes={k: str(v) for k, v in scenes.items()},
                   stats=stats, metrics=metrics, checks=checks, render_errors=errors,
                   passed=bool(checks) and all(checks.values()) and not errors)
    (out / "lookdev_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps({"checks": checks, "errors": errors, "passed": receipt["passed"]}, indent=2))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
