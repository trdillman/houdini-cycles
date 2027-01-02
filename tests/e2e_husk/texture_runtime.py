#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render the packaged texture pipeline against native Ptex and HDK image references.

This gate executes real husk renders. Missing backends, shading fallback, absent
images, partial coverage and tool failures all fail; there is no generate-only mode.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

from gate2_causal_ablations import make_env


CASES = (
    "ptex_seams_hdr_alpha", "ptex_footprint", "ptex_triangle_ids",
    "ptex_ngon_ids_holes", "rat_disk", "rat_udim", "rat_uvtile",
    "exr_udim", "exr_uvtile", "ptex_reload", "rat_reload",
    "missing_texture_control",
)


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def identities(root: Path, kernels: bool = False) -> dict[str, str]:
    def selected(path: Path) -> bool:
        if kernels:
            name = path.name.lower()
            # The release stager compresses CUDA/OptiX/HIP kernels. Metal
            # compiles its shipped source and include tree on the target host.
            return (any(name.endswith(suffix) for suffix in
                        (".cubin", ".cubin.zst", ".ptx", ".ptx.zst", ".oso",
                         ".metallib", ".hipfb", ".hipfb.zst", ".fatbin", ".fatbin.zst")) or
                    ("kernel" in {part.lower() for part in path.parts} and
                     path.suffix.lower() in {".metal", ".h"}))
        return path.name.lower() in {"hdcycles.dll", "hdcycles.so", "hdcycles.dylib",
                                     "libhdcycles.so", "libhdcycles.dylib"}
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*"))
            if p.is_file() and selected(p)}


def mesh(kind: str, uv_mode: str, reference: bool = False) -> str:
    if kind == "triangle":
        counts = "[3,3]"
        indices = "[0,1,2,3,4,5]"
        points = "[(-1.8,-.8,0),(-.2,-.8,0),(-1, .8,0),(.2,-.8,0),(1.8,-.8,0),(1,.8,0)]"
        extra = "color3f[] primvars:referenceColor = [(2,.1,.2),(.1,1.5,.3)] (interpolation=\"uniform\")"
        scheme = "none"
    elif kind == "ngon":
        # Hole face 0 must retain its source-file offset. The following quad is
        # Ptex face 1 and the pentagon has five source subfaces 2 through 6.
        counts = "[4,4,5]"
        indices = "[0,1,2,3,4,5,6,7,8,9,10,11,12]"
        points = "[(10,0,0),(11,0,0),(11,1,0),(10,1,0),(-1.8,-.8,0),(-.2,-.8,0),(-.2,.8,0),(-1.8,.8,0),(.2,-.5,0),(.8,-.9,0),(1.8,-.3,0),(1.5,.8,0),(.4,.8,0)]"
        extra = ('int[] holeIndices = [0]\n'
                 'color3f[] primvars:referenceColor = [(3,0,3),(.1,2,.3),(2,.2,.1)] (interpolation="uniform")')
        scheme = "catmullClark"
    else:
        counts = "[4,4]"
        indices = "[0,1,4,3,1,2,5,4]"
        points = "[(-2,-1,0),(0,-1,0),(2,-1,0),(-2,1,0),(0,1,0),(2,1,0)]"
        uv = ("[(0,0),(1,0),(1,1),(0,1),(1,0),(2,0),(2,1),(1,1)]"
              if uv_mode == "tiles" else
              "[(0,0),(.5,0),(.5,1),(0,1),(.5,0),(1,0),(1,1),(.5,1)]")
        extra = f'texCoord2f[] primvars:st = {uv} (interpolation="faceVarying")'
        scheme = "none"
    return f'''def Mesh "Mesh" (prepend apiSchemas = ["MaterialBindingAPI"]) {{
        int[] faceVertexCounts = {counts}
        int[] faceVertexIndices = {indices}
        point3f[] points = {points}
        uniform token subdivisionScheme = "{scheme}"
        int primvars:ri:attributes:displacementbound:sphere = 0 (interpolation="constant")
        {extra}
        rel material:binding = </World/Material>
    }}'''


def scene(asset: Path | None, kind: str = "quad", uv_mode: str = "flat",
          reference: bool = False, alpha: bool = False) -> str:
    if reference:
        shader = '''def Shader "Image" {
            uniform token info:id = "UsdPrimvarReader_float3"
            token inputs:varname = "referenceColor"
            color3f outputs:result
        }'''
        color = "Image.outputs:result"
    else:
        shader = f'''def Shader "Image" {{
            uniform token info:id = "UsdUVTexture"
            asset inputs:file = @{asset.as_posix()}@
            token inputs:sourceColorSpace = "raw"
            token inputs:wrapS = "clamp"
            token inputs:wrapT = "clamp"
            float2 inputs:st.connect = </World/Material/UV.outputs:result>
            color3f outputs:rgb
            float outputs:a
        }}
        def Shader "UV" {{
            uniform token info:id = "UsdPrimvarReader_float2"
            token inputs:varname = "st"
            float2 outputs:result
        }}'''
        color = "Image.outputs:rgb"
    opacity = 'float inputs:opacity.connect = </World/Material/Image.outputs:a>' if alpha else ''
    return f'''#usda 1.0
(
    defaultPrim = "World"
    renderSettingsPrimPath = "/Render/Settings"
)
def Xform "World" {{
    def Camera "Camera" {{
        token projection = "orthographic"
        float horizontalAperture = 40
        float verticalAperture = 20
        double shutter:open = 0
        double shutter:close = 0
        double3 xformOp:translate = (0,0,5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    {mesh(kind, uv_mode, reference)}
    def Material "Material" {{
        token outputs:surface.connect = </World/Material/Surface.outputs:surface>
        def Shader "Surface" {{
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor = (0,0,0)
            color3f inputs:emissiveColor.connect = </World/Material/{color}>
            {opacity}
            token outputs:surface
        }}
        {shader}
    }}
}}
def Scope "Render" {{
    def RenderSettings "Settings" {{
        rel camera = </World/Camera>
        custom int cycles:samples = 128
        custom bool cycles:use_denoising = false
        custom int cycles:integrator:transparent_max_bounce = 16
    }}
}}
'''


def tool(command: list[str], *, env: dict[str, str] | None = None,
         timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(command, env=env, capture_output=True, text=True,
                          errors="replace", timeout=timeout, check=False)


def diff(oiio: Path, first: Path, second: Path) -> dict:
    result = tool([str(oiio), "-v", str(first), str(second), "--diff"])
    text = result.stdout + "\n" + result.stderr
    values = {}
    for name in ("RMS", "Max", "Mean"):
        match = re.search(rf"{name} error\s*=\s*([-+\d.eE]+)", text)
        if match:
            values[name.lower()] = float(match.group(1))
    values["valid"] = bool(result.returncode in (0, 1, 2) and values and "rms" in values and
                           all(math.isfinite(v) for v in values.values()))
    values["tool_returncode"] = result.returncode
    return values


def stats(oiio: Path, image: Path) -> dict:
    result = tool([str(oiio), "--stats", str(image)])
    text = result.stdout + "\n" + result.stderr
    values = {"returncode": result.returncode}
    for name in ("Avg", "Min", "Max", "NanCount", "InfCount"):
        match = re.search(rf"Stats {name}:\s*(.*)", text)
        if match:
            values[name.lower()] = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", match.group(1))]
    values["finite"] = (result.returncode == 0 and bool(values.get("avg")) and
                        all(math.isfinite(v) for key in ("avg", "min", "max")
                            for v in values.get(key, [])) and
                        not any(values.get("nancount", [0])) and
                        not any(values.get("infcount", [0])))
    return values


def render(args: argparse.Namespace, directory: Path, env: dict[str, str],
           label: str, body: str, backend: str, shading: str) -> tuple[Path, dict]:
    usd, image, log = (directory / f"{label}.{suffix}" for suffix in ("usda", "exr", "log"))
    usd.write_text(body, encoding="utf-8")
    if image.exists():
        image.unlink()
    command = [str(args.husk), "-R", "HdCyclesPlugin", "-s", "/Render/Settings",
               "-r", "160", "80", "-o", str(image)]
    if backend != "CPU":
        command.append("--gpu")
    command.append(str(usd))
    result = tool(command, env=env, timeout=600)
    text = result.stdout + "\n" + result.stderr
    log.write_text(text, encoding="utf-8")
    active = re.findall(r"HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)", text)
    attested = bool(active and all(pair == (backend, shading) for pair in active))
    details = {"returncode": result.returncode, "attested": attested,
               "active_render": active, "log": str(log), "scene_sha256": sha(usd)}
    details["pass"] = result.returncode == 0 and image.is_file() and attested
    if image.is_file():
        details["image_sha256"] = sha(image)
        details["stats"] = stats(args.oiiotool, image)
        details["pass"] = details["pass"] and details["stats"]["finite"]
    return image, details


def generate(args: argparse.Namespace, fixtures: Path, revision: int) -> dict:
    env = os.environ.copy()
    env["PATH"] = str(args.husk.parent) + os.pathsep + env.get("PATH", "")
    result = tool([str(args.fixture_generator), str(fixtures), str(revision)], env=env)
    (fixtures.parent / f"generator_{revision}.log").write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"native fixture generator failed: {result.returncode}")
    return {p.name: sha(p) for p in sorted(fixtures.iterdir()) if p.is_file()}


def run_backend(args: argparse.Namespace, root: Path, backend: str, shading: str,
                tmp: Path) -> dict:
    directory = root / f"{backend.lower()}_{shading.lower()}"
    directory.mkdir(parents=True, exist_ok=True)
    fixtures = directory / "fixtures"
    fixtures.mkdir(exist_ok=True)
    before = generate(args, fixtures, 0)
    env = make_env(args.package_dir, tmp, device=backend)
    env["CYCLES_USE_OSL"] = "1" if shading == "OSL" else "0"
    env["CYCLES_OPTIX_OSL"] = "1" if backend == "OPTIX" and shading == "OSL" else "0"
    env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
    env.pop("HDCYCLES_GPU_DIAGNOSTICS_FILE", None)
    rendered: dict[str, tuple[Path, dict]] = {}
    checks = []

    def image(label: str, file: str | None, *, kind: str = "quad", tiles: bool = False,
              reference: bool = False, alpha: bool = False) -> tuple[Path, dict]:
        result = render(args, directory, env, label,
                        scene(fixtures / file if file else None, kind,
                              "tiles" if tiles else "flat", reference, alpha), backend, shading)
        rendered[label] = result
        return result

    def compare(name: str, asset: str, reference_file: str | None,
                *, kind: str = "quad", tiles: bool = False, alpha: bool = False,
                tolerance: float = .02) -> None:
        actual, a = image(name, asset, kind=kind, tiles=tiles, alpha=alpha)
        expected, b = image(name + "_reference", reference_file, kind=kind,
                            reference=reference_file is None, alpha=alpha)
        metrics = diff(args.oiiotool, actual, expected) if a["pass"] and b["pass"] else {}
        passed = a["pass"] and b["pass"] and metrics.get("valid") and metrics.get("rms", 1) < tolerance
        if name == "ptex_seams_hdr_alpha":
            # An image that loses HDR or alpha cannot pass merely by matching a
            # second black or opaque render.
            maxima = a.get("stats", {}).get("max", [])
            averages = a.get("stats", {}).get("avg", [])
            passed = passed and len(maxima) >= 4 and max(maxima[:3]) > 1 and .05 < averages[3] < .95
        checks.append({"name": name, "status": "pass" if passed else "fail",
                       "actual": a, "reference": b, "difference": metrics,
                       "rms_limit": tolerance})

    compare("ptex_seams_hdr_alpha", "seams.ptx", "seams_reference.exr", alpha=True)
    compare("ptex_footprint", "footprint.ptx", "footprint_reference.exr", tolerance=.035)
    compare("ptex_triangle_ids", "triangles.ptx", None, kind="triangle", tolerance=.012)
    compare("ptex_ngon_ids_holes", "ngon.ptx", None, kind="ngon", tolerance=.012)
    for name, asset, tiles in (
        ("rat_disk", "raster.rat", False),
        ("rat_udim", "tiles.<UDIM>.rat", True),
        ("rat_uvtile", "uvtile.<UVTILE>.rat", True),
        ("exr_udim", "tiles.<UDIM>.exr", True),
        ("exr_uvtile", "uvtile.<UVTILE>.exr", True),
    ):
        compare(name, asset, "raster.exr", tiles=tiles, alpha=True)
    missing, missing_run = image("missing_texture_control", "does_not_exist.ptx", alpha=True)
    baseline, baseline_run = rendered["ptex_seams_hdr_alpha"]
    rejection = (diff(args.oiiotool, missing, baseline)
                 if missing_run["pass"] and baseline_run["pass"] else {})
    rejected = ((missing_run["returncode"] != 0 and missing_run["attested"]) or
                (missing_run["pass"] and rejection.get("valid") and rejection.get("rms", 0) > .05))
    checks.append({"name": "missing_texture_control", "status": "pass" if rejected else "fail",
                   "render": missing_run, "difference": rejection})
    after = generate(args, fixtures, 1)
    for name, source, reference_file, old in (
        ("ptex_reload", "seams.ptx", "seams_reference.exr", "ptex_seams_hdr_alpha"),
        ("rat_reload", "raster.rat", "raster.exr", "rat_disk"),
    ):
        compare(name, source, reference_file, alpha=True)
        current, details = rendered[name]
        old_image, old_details = rendered[old]
        change = diff(args.oiiotool, old_image, current) if details["pass"] and old_details["pass"] else {}
        checks[-1]["reload_difference"] = change
        checks[-1]["source_changed"] = before[source] != after[source]
        if not (change.get("valid") and change.get("rms", 0) > .05 and before[source] != after[source]):
            checks[-1]["status"] = "fail"
    complete = {c["name"] for c in checks} == set(CASES) and len(checks) == len(CASES)
    return {"backend": backend, "shading": shading,
            "attested": all(detail["attested"] for _, detail in rendered.values()),
            "fixture_sha256": {"before": before, "after": after}, "checks": checks,
            "status": "pass" if complete and all(c["status"] == "pass" for c in checks) else "fail"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--device", choices=("CUDA", "OPTIX", "HIP", "METAL"), required=True)
    parser.add_argument("--husk", type=Path, required=True)
    parser.add_argument("--oiiotool", type=Path, required=True)
    parser.add_argument("--fixture-generator", type=Path, required=True)
    args = parser.parse_args()
    for name in ("package_dir", "husk", "oiiotool", "fixture_generator"):
        value = getattr(args, name).resolve()
        setattr(args, name, value)
        if not value.exists():
            parser.error(f"{name} does not exist: {value}")
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": 1, "status": "fail", "device_requested": args.device,
               "coverage": list(CASES), "renderer_sha256": identities(args.package_dir),
               "kernel_sha256": identities(args.package_dir, True),
               "fixture_generator_sha256": sha(args.fixture_generator),
               "gate_sha256": sha(Path(__file__)), "runs": []}
    backends = [("CPU", "SVM"), ("CPU", "OSL"), (args.device, "SVM")]
    if args.device == "OPTIX":
        backends.append(("OPTIX", "OSL"))
    try:
        if not receipt["renderer_sha256"] or not receipt["kernel_sha256"]:
            raise RuntimeError("packaged renderer or kernel artifacts are absent")
        with tempfile.TemporaryDirectory(prefix="hc_texture_runtime_") as temporary:
            for backend, shading in backends:
                receipt["runs"].append(run_backend(args, out, backend, shading, Path(temporary)))
        receipt["status"] = ("pass" if len(receipt["runs"]) == len(backends) and
                             all(r["status"] == "pass" and r["attested"] for r in receipt["runs"]) else "fail")
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        receipt["error"] = str(error)
    # Bind the final bytes as well: swapping a candidate during execution fails.
    receipt["artifact_stable"] = (receipt["renderer_sha256"] == identities(args.package_dir) and
                                   receipt["kernel_sha256"] == identities(args.package_dir, True))
    if not receipt["artifact_stable"]:
        receipt["status"] = "fail"
    (out / "texture_runtime.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": receipt["status"], "receipt": str(out / "texture_runtime.json")}, indent=2))
    return 0 if receipt["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
