#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Compare polygon ray:hituv and hit positions to native Karma CPU images.

Run --renderer karma first to capture an independent reference, then run
--renderer cycles --reference-dir <karma output> on the candidate package.
Generate-only authoring is never reported as renderer qualification.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import time
from pathlib import Path

from gate2_causal_ablations import HUSK_EXE, make_env, oiio_diff_metrics, oiio_stats, render
from hituv_runtime import make_scene as make_quad_scene
from native_gate_artifacts import renderer_binary_hashes


def cases() -> dict[str, list[tuple[float, float, float]]]:
    def regular(count: int) -> list[tuple[float, float, float]]:
        return [(1.25 * math.cos(-3 * math.pi / 4 + i * 2 * math.pi / count),
                 1.25 * math.sin(-3 * math.pi / 4 + i * 2 * math.pi / count), 0)
                for i in range(count)]
    heptagon = [(-1, -1, 0), (1, -1, 0), (1.3, -.2, 0), (.9, .8, 0),
                (.1, 1.2, 0), (-1, 1, 0), (-1.3, 0, 0)]
    concave_quad = [(-1, -1, 0), (1, -1, 0), (-.3, 0, 0), (-1, 1, 0)]
    return {
        "pentagon": regular(5),
        "hexagon": regular(6),
        "heptagon_cyclic": heptagon[2:] + heptagon[:2],
        "octagon_affine": [(1.05 * x + .2 * y, .85 * y, 0) for x, y, _ in regular(8)],
        "nonagon": regular(9),
        "concave4": concave_quad,
        "concave4_cyclic": concave_quad[1:] + concave_quad[:1],
        "concave5": [(-1, -1, 0), (1, -1, 0), (-.3, 0, 0), (1, 1, 0), (-1, 1, 0)],
        "concave7": [(-1, -1, 0), (1, -1, 0), (.3, -.25, 0), (1, 1, 0),
                     (.1, .6, 0), (-1, 1, 0), (-.7, 0, 0)],
        "nonplanar_quad": [(-1, -1, 0), (1, -1, -.7), (.2, .7, .6), (-1, 1, .3)],
    }


def reference_triangles(count: int) -> list[tuple[tuple[int, int, int], tuple]]:
    # Established by actual H21 Karma ray:hitP/ray:hituv probes, including
    # cyclic and affine polygons. This is an oracle, not the Cycles algorithm.
    result = []

    def quad(a: int, b: int, c: int, d: int) -> None:
        result.extend([((a, b, d), ((0, 0), (1, 0), (0, 1))),
                       ((c, d, b), ((1, 1), (0, 1), (1, 0)))])

    quad(0, 1, 2, count - 1)
    low, high = 2, count - 1
    while high - low + 1 >= 4:
        quad(low, low + 1, high - 1, high)
        low, high = low + 1, high - 1
    if high - low + 1 == 3:
        result.append(((low, low + 1, high), ((0, 0), (1, 0), (0, 1))))
    return result


def case_triangles(name: str, count: int) -> list[tuple[tuple[int, int, int], tuple]]:
    # Independently established by actual H21 Karma CPU images and the SDK's
    # Divide/GU convex(maxpts=4, flipedges=false) operation. Concave faces do
    # not use the convex fixed strip. The renderer adapter owns decomposition.
    patches = {
        "concave4": [(0, 1, 2), (2, 3, 0)],
        "concave4_cyclic": [(0, 1, 3), (1, 2, 3)],
        "concave5": [(2, 3, 4), (0, 2, 4), (0, 1, 2)],
        "concave7": [(4, 5, 6), (0, 1, 2, 6), (2, 3, 4, 6)],
    }.get(name)
    if patches is None:
        return reference_triangles(count)
    result = []
    for patch in patches:
        if len(patch) == 3:
            result.append((patch, ((0, 0), (1, 0), (0, 1))))
        else:
            a, b, c, d = patch
            result.extend([((a, b, d), ((0, 0), (1, 0), (0, 1))),
                           ((c, d, b), ((1, 1), (0, 1), (1, 0)))])
    return result


def make_scene(path: Path, points: list, query: str, fan_control: bool = False) -> None:
    from pxr import Sdf, Usd, UsdGeom, UsdShade
    make_quad_scene(path, "corrected")
    stage = Usd.Stage.Open(str(path))
    mesh = UsdGeom.Mesh(stage.GetPrimAtPath("/World/Quad"))
    mesh.GetPointsAttr().Set(points)
    if fan_control:
        mesh.GetFaceVertexCountsAttr().Set([3] * (len(points) - 2))
        mesh.GetFaceVertexIndicesAttr().Set(
            [index for i in range(1, len(points) - 1) for index in (0, i, i + 1)])
    else:
        mesh.GetFaceVertexCountsAttr().Set([len(points)])
        mesh.GetFaceVertexIndicesAttr().Set(list(range(len(points))))
    if query == "position":
        source = UsdShade.Shader(stage.GetPrimAtPath("/Looks/UV/Query"))
        source.GetInput("name").Set("ray:hitP")
        add = UsdShade.Shader.Define(stage, "/Looks/UV/Add")
        add.CreateIdAttr("ND_add_vector3")
        add.CreateInput("in1", Sdf.ValueTypeNames.Vector3f).ConnectToSource(source.GetOutput("out"))
        add.CreateInput("in2", Sdf.ValueTypeNames.Vector3f).Set((1, 1, 1))
        scale = UsdShade.Shader.Define(stage, "/Looks/UV/Scale")
        scale.CreateIdAttr("ND_multiply_vector3")
        scale.CreateInput("in1", Sdf.ValueTypeNames.Vector3f).ConnectToSource(
            add.CreateOutput("out", Sdf.ValueTypeNames.Vector3f))
        scale.CreateInput("in2", Sdf.ValueTypeNames.Vector3f).Set((.5, .5, .5))
        UsdShade.Shader(stage.GetPrimAtPath("/Looks/UV/Surface")).GetInput(
            "emission_color").ConnectToSource(scale.CreateOutput("out", Sdf.ValueTypeNames.Vector3f))
    stage.GetRootLayer().Save()


def expected_uv(position: tuple, triangle: list, uvs: tuple) -> tuple[float, float]:
    a, b, c = triangle
    x, y = position
    ex, ey, fx, fy = b[0] - a[0], b[1] - a[1], c[0] - a[0], c[1] - a[1]
    denominator = ex * fy - ey * fx
    u = ((x - a[0]) * fy - (y - a[1]) * fx) / denominator
    v = (ex * (y - a[1]) - ey * (x - a[0])) / denominator
    return tuple(sum(weight * uv[axis] for weight, uv in zip((1 - u - v, u, v), uvs))
                 for axis in (0, 1))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--renderer", choices=("karma", "cycles"), default="cycles")
    parser.add_argument("--reference-dir", type=Path)
    parser.add_argument("--generate-only", action="store_true")
    args = parser.parse_args()
    out, package = args.output_dir.resolve(), args.package_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    env = make_env(package, out / "prefs")
    env["CYCLES_DEVICE"] = "CPU"
    images, stats, errors, checks, metrics, witnesses, scene_hashes, resolutions = {}, {}, {}, {}, {}, {}, {}, {}
    jobs = [(name, points, query, False) for name, points in cases().items()
            for query in ("uv", "position")]
    jobs.append(("pentagon_fan_control", cases()["pentagon"], "uv", True))
    for name, points, query, fan_control in jobs:
        key = name + "_" + query
        resolution = 384 if name == "concave7" else 96
        resolutions[key] = resolution
        scene, image, log = (out / (key + suffix) for suffix in (".usda", ".exr", ".log"))
        make_scene(scene, points, query, fan_control)
        scene_hashes[key] = sha256(scene)
        if args.generate_only:
            continue
        start = time.perf_counter()
        if args.renderer == "karma":
            result = subprocess.run([HUSK_EXE, "-R", "BRAY_HdKarma", "-j", "2", "-r", str(resolution), str(resolution),
                                     "-s", "/Render/Settings", "-o", str(image), str(scene)],
                                    env=env, capture_output=True, text=True, timeout=150, check=False)
            log.write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
            ok, error = result.returncode == 0 and image.is_file(), "Native Karma render failed"
        else:
            ok, _, error = render(scene, image, env, res=(resolution, resolution), use_gpu=False, log_path=log)
        diagnostics = log.read_text(encoding="utf-8", errors="replace")
        if not ok or any(text in diagnostics for text in (
                "HDCYCLES_MATERIAL_REJECTED", "HDCYCLES_SHADER_FALLBACK", "could not be translated",
                "MaterialX libraries not found", "No value ")):
            errors[key] = error or "Renderer rejected ray import graph"
        else:
            images[key], stats[key] = image, oiio_stats(image)
        print(f"{key}: {'rendered' if key in images else 'FAILED'} "
              f"({(time.perf_counter() - start):.1f}s)", flush=True)
    if not args.generate_only and not errors:
        checks["finite_nonblack"] = all(value["raw_rc"] == 0 and value["mean"] and
                                        value["finite"] == resolutions[key] ** 2 * len(value["mean"]) and
                                        max(value["mean"][:3]) > .005 for key, value in stats.items())
        metrics["fan_control"] = oiio_diff_metrics(images["pentagon_uv"], images["pentagon_fan_control_uv"])
        checks["fan_control_changes_actual_pixels"] = (metrics["fan_control"]["rms_reported"] and
                                                        metrics["fan_control"]["rms_error"] > .015)
        reference = None
        if args.renderer == "cycles":
            if not args.reference_dir:
                errors["reference"] = "Cycles qualification requires --reference-dir from native Karma"
            else:
                reference = json.loads((args.reference_dir / "ngon_hituv_karma_receipt.json").read_text())
                checks["native_reference_passed"] = reference["passed"] and reference["renderer"] == "karma"
                checks["same_fixture_source"] = reference["fixture_sha256"] == sha256(Path(__file__))
                checks["same_usd_scenes"] = all(reference["scene_sha256"].get(key) == value
                                                 for key, value in scene_hashes.items())
                checks["same_husk"] = reference["husk_sha256"] == sha256(Path(HUSK_EXE))
                checks["same_resolutions"] = reference["resolutions"] == resolutions
                checks["reference_image_hashes"] = all(
                    reference.get("image_sha256", {}).get(key) == sha256(args.reference_dir / (key + ".exr"))
                    for key in images)
        for name, points in cases().items():
            if args.renderer == "cycles" and reference is None:
                continue
            values = []
            resolution = resolutions[name + "_uv"]
            for indices, uvs in case_triangles(name, len(points)):
                centroid = [sum(points[i][axis] for i in indices) / 3 for axis in (0, 1)]
                px = round((centroid[0] + 1.5) * resolution / 3 - .5)
                py = round((1.5 - centroid[1]) * resolution / 3 - .5)
                actual = oiio_stats(images[name + "_uv"], f"1x1+{px}+{py}")["mean"][:2]
                encoded = oiio_stats(images[name + "_position"], f"1x1+{px}+{py}")["mean"][:3]
                position = tuple(2 * value - 1 for value in encoded)
                if args.renderer == "karma":
                    triangle = [points[i] for i in indices]
                    expected = expected_uv(position[:2], triangle, uvs)
                    u, v = expected_uv(position[:2], triangle, ((0, 0), (1, 0), (0, 1)))
                    expected_z = (1 - u - v) * triangle[0][2] + u * triangle[1][2] + v * triangle[2][2]
                    position_error = abs(position[2] - expected_z)
                else:
                    expected = oiio_stats(args.reference_dir / (name + "_uv.exr"),
                                          f"1x1+{px}+{py}")["mean"][:2]
                    reference_position = oiio_stats(args.reference_dir / (name + "_position.exr"),
                                                     f"1x1+{px}+{py}")["mean"][:3]
                    position_error = max(abs(a - (2 * b - 1)) for a, b in zip(position, reference_position))
                values.append(dict(triangle=indices, pixel=[px, py], actual=actual, expected=expected,
                                   position=position, position_error=position_error,
                                   error=max(abs(a - b) for a, b in zip(actual, expected))))
            witnesses[name] = values
            checks[name + ":native_coordinates"] = max(value["error"] for value in values) < .025
            checks[name + ":native_surface_position"] = max(value["position_error"] for value in values) < .025
            if name.startswith("concave4"):
                # This point is inside the former retained 1-3 quad but outside
                # the authored concave boundary. Checking alpha catches excess
                # geometry independently of the two interior UV witnesses.
                pixel = resolution // 2
                notch = oiio_stats(images[name + "_uv"], f"1x1+{pixel}+{pixel}")["mean"]
                witnesses[name + ":notch"] = dict(pixel=[pixel, pixel], rgba=notch)
                checks[name + ":notch_has_no_surface"] = len(notch) == 4 and notch[3] < .001
            if args.renderer == "cycles":
                metrics[name] = oiio_diff_metrics(images[name + "_uv"], args.reference_dir / (name + "_uv.exr"))
    receipt = dict(source_sha=args.source_sha, renderer=args.renderer, device="CPU",
                   binary_sha256=renderer_binary_hashes(package),
                   fixture_sha256=sha256(Path(__file__)), husk_sha256=sha256(Path(HUSK_EXE)),
                   image_sha256={key: sha256(path) for key, path in images.items()},
                   scene_sha256=scene_hashes, resolutions=resolutions, checks=checks, metrics=metrics, witnesses=witnesses,
                   errors=errors, stats=stats, generated_only=args.generate_only,
                   limits="Measured convex5-9, concave4/cyclic/5/7 and nonplanarquad fixtures; other degeneracies, holes and subdivision unqualified",
                   passed=not args.generate_only and not errors and bool(checks) and all(checks.values()))
    (out / ("ngon_hituv_" + args.renderer + "_receipt.json")).write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if args.generate_only or receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
