#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Gate 2: Causal ON/OFF Ablations, Two-Object Isolation & Composition (husk).

Tightened remediation checks:
  - Separate shadow_catcher from holdout with visible DomeLight background,
    asserting rms(shadow_catcher, holdout) > 0.05 and shadow region alpha > 0.1.
  - Real optix_denoising delta on a noisy glossy/indirect Cornell box at 4 spp
    (rms > 0.01 and lower high-frequency variance/StdDev).
  - Real motion_blur_camera delta panning camera >=15% across shutter (-0.25..0.25)
    with startTimeCode/endTimeCode & instantaneousShutter=false (rms > 0.02).
  - OpenVDB velocity volume motion blur (moving_blur_witness vs no-velocity control)
    asserting non-black pixels and rms > 0.02.
  - Light spread, max bounces, light groups, MaterialX standard_surface,
    two-object isolation, and composition (volume + cryptomatte).
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import sys
import time


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
from houdini_runtime import executable_name, gpu_backend, houdini_executable, houdini_major_minor, ocio_config
from metal_telemetry import configure_metal_telemetry

HUSK_EXE = houdini_executable("husk")
OIIO_EXE = houdini_executable("hoiiotool")


def make_env(package_dir: Path, tmp_root: Path, *, device: str | None = None) -> dict[str, str]:
    (tmp_root / f"houdini{houdini_major_minor()}").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    # Do not let an installed package or user environment shadow the candidate.
    for name in ("PYTHONPATH", "PXR_PLUGINPATH_NAME", "HOUDINI_PATH",
                 "HOUDINI_OTLSCAN_PATH", "HOUDINI_TOOLBAR_PATH",
                 "HOUDINI_SCRIPT_PATH", "CYCLES_HOUDINI_ROOT"):
        env.pop(name, None)
    env["HOUDINI_NO_ENV_FILE"] = "1"
    env["HOUDINI_USER_PREF_DIR"] = str(tmp_root / "houdini__HVER__")
    env["HOUDINI_PACKAGE_DIR"] = str(package_dir.resolve())
    if device is None:
        selected_device = gpu_backend()
    else:
        selected_device = device.upper()
        if selected_device not in {"CPU", "OPTIX", "CUDA", "HIP", "METAL"}:
            raise ValueError(f"Unsupported runtime gate device {device!r}")
    env["CYCLES_DEVICE"] = selected_device
    configure_metal_telemetry(env, tmp_root)
    env["HDCYCLES_GPU_DIAGNOSTICS"] = "0"
    env.pop("PXR_PLUGINPATH_NAME", None)
    return env


def render(scene: Path, out_exr: Path, env: dict[str, str], res=(160, 90), extra_args: list[str] | None = None, use_gpu: bool = True, *, log_path: Path | None = None) -> tuple[bool, float, str]:
    out_exr.parent.mkdir(parents=True, exist_ok=True)
    if out_exr.exists():
        out_exr.unlink()
    cmd = [HUSK_EXE, "-R", "HdCyclesPlugin"]
    if use_gpu:
        cmd.append("--gpu")
    cmd.extend(["-r", str(res[0]), str(res[1]), "-o", str(out_exr)])
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(str(scene))
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120, check=False)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    if log_path:
        log_path.write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0 or not out_exr.is_file():
        return False, elapsed_ms, (proc.stderr or proc.stdout).strip()[-400:]
    return True, elapsed_ms, ""


def oiio_stats(exr_path: Path, cut: str | None = None) -> dict:
    target = exr_path
    tmp_cut: Path | None = None
    if cut:
        tmp_cut = exr_path.with_name(exr_path.stem + f"_cut_{cut.replace('+', '_')}.exr")
        subprocess.run([OIIO_EXE, str(exr_path), "--cut", cut, "-o", str(tmp_cut)], capture_output=True, check=False)
        target = tmp_cut
    proc = subprocess.run([OIIO_EXE, "--stats", str(target)], capture_output=True, text=True, check=False)
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    out = {"mean": [], "max": [], "min": [], "stddev": [], "finite": None, "raw_rc": proc.returncode}
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Stats Avg:"):
            out["mean"] = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])]
        elif s.startswith("Stats Max:"):
            out["max"] = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])]
        elif s.startswith("Stats Min:"):
            out["min"] = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])]
        elif s.startswith("Stats StdDev:"):
            out["stddev"] = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])]
        elif s.startswith("Stats FiniteCount:"):
            out["finite"] = sum(int(x) for x in s.split(":", 1)[1].split())
    if tmp_cut and tmp_cut.exists():
        tmp_cut.unlink()
    return out


def oiio_diff_metrics(img_a: Path, img_b: Path, diff_out: Path | None = None) -> dict:
    cmd = [OIIO_EXE, "-v", str(img_a), str(img_b), "--diff"]
    if diff_out:
        diff_out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([OIIO_EXE, str(img_a), str(img_b), "--sub", "--abs", "-o", str(diff_out)], capture_output=True, check=False)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m_mean = re.search(r"Mean error\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", text)
    m_max = re.search(r"Max error\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", text)
    m_rms = re.search(r"RMS error\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", text)
    return {
        "mean_error": float(m_mean.group(1)) if m_mean else 0.0,
        "max_error": float(m_max.group(1)) if m_max else 0.0,
        "rms_error": float(m_rms.group(1)) if m_rms else 0.0,
        "rms_reported": m_rms is not None,
        "diff_exr": str(diff_out) if diff_out and diff_out.is_file() else "",
    }


def write_scene(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _mesh_cube_points(cx: float, cy: float, cz: float, hx: float = 0.55, hy: float = 0.55, hz: float = 0.55) -> str:
    pts = [
        (cx - hx, cy - hy, cz + hz),
        (cx + hx, cy - hy, cz + hz),
        (cx + hx, cy + hy, cz + hz),
        (cx - hx, cy + hy, cz + hz),
        (cx - hx, cy - hy, cz - hz),
        (cx + hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz - hz),
        (cx - hx, cy + hy, cz - hz),
    ]
    return "[" + ", ".join(f"({x:.3f}, {y:.3f}, {z:.3f})" for x, y, z in pts) + "]"


def build_shadow_vs_holdout_scene(floor_attr: str = "") -> str:
    pts = _mesh_cube_points(0.0, 0.85, -0.3, 1.85, 0.85, 1.25)
    return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)

def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 26
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 2.2, 6.0)
        float3 xformOp:rotateXYZ = (-20, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}

    def Scope "Looks"
    {{
        def Material "CasterMat"
        {{
            token outputs:surface.connect = </World/Looks/CasterMat/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.85, 0.22, 0.12)
                float inputs:roughness = 0.4
                token outputs:surface
            }}
        }}
        def Material "GroundMat"
        {{
            token outputs:surface.connect = </World/Looks/GroundMat/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.75, 0.75, 0.75)
                float inputs:roughness = 0.85
                token outputs:surface
            }}
        }}
    }}

    def Mesh "Caster" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts}
        rel material:binding = </World/Looks/CasterMat>
        uniform token subdivisionScheme = "none"
    }}

    def Mesh "Ground" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-6.0, 0.0, 4.0), (6.0, 0.0, 4.0), (6.0, 0.0, -5.0), (-6.0, 0.0, -5.0)]
        rel material:binding = </World/Looks/GroundMat>
        uniform token subdivisionScheme = "none"
        {floor_attr}
    }}

    def DomeLight "SkyDome"
    {{
        float inputs:intensity = 1.6
        color3f inputs:color = (0.25, 0.55, 0.95)
    }}

    def DistantLight "SunKey"
    {{
        float inputs:intensity = 8.0
        float inputs:angle = 1.0
        float3 xformOp:rotateXYZ = (-24, 38, 0)
        uniform token[] xformOpOrder = ["xformOp:rotateXYZ"]
    }}
}}

def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 16
    }}
}}
"""


def build_cornell_denoise_scene(use_denoising: bool) -> str:
    pts_a = _mesh_cube_points(-0.9, 0.6, -0.4, 0.55, 0.6, 0.55)
    pts_b = _mesh_cube_points(0.95, 0.45, 0.25, 0.45, 0.45, 0.45)
    dn_str = 'custom bool cycles:use_denoising = true\ncustom token cycles:denoiser = "OPTIX"\ncustom int cycles:denoising_start_sample = 0' if use_denoising else 'custom bool cycles:use_denoising = false'
    return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)

def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 26
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 1.5, 5.8)
        float3 xformOp:rotateXYZ = (-6, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}

    def Scope "Looks"
    {{
        def Material "LeftRed"
        {{
            token outputs:surface.connect = </World/Looks/LeftRed/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.85, 0.1, 0.08)
                float inputs:roughness = 0.7
                token outputs:surface
            }}
        }}
        def Material "RightGreen"
        {{
            token outputs:surface.connect = </World/Looks/RightGreen/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.1, 0.85, 0.2)
                float inputs:roughness = 0.7
                token outputs:surface
            }}
        }}
        def Material "WhiteWall"
        {{
            token outputs:surface.connect = </World/Looks/WhiteWall/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.78, 0.76, 0.72)
                float inputs:roughness = 0.85
                token outputs:surface
            }}
        }}
        def Material "GlossyBlock"
        {{
            token outputs:surface.connect = </World/Looks/GlossyBlock/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.9, 0.75, 0.3)
                float inputs:metallic = 0.85
                float inputs:roughness = 0.18
                token outputs:surface
            }}
        }}
    }}

    def Mesh "Floor" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-2.6, 0.0, 2.5), (2.6, 0.0, 2.5), (2.6, 0.0, -2.5), (-2.6, 0.0, -2.5)]
        rel material:binding = </World/Looks/WhiteWall>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "Ceiling" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-2.6, 3.2, -2.5), (2.6, 3.2, -2.5), (2.6, 3.2, 2.5), (-2.6, 3.2, 2.5)]
        rel material:binding = </World/Looks/WhiteWall>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "BackWall" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-2.6, 0.0, -2.5), (2.6, 0.0, -2.5), (2.6, 3.2, -2.5), (-2.6, 3.2, -2.5)]
        rel material:binding = </World/Looks/WhiteWall>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "LeftWall" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-2.6, 0.0, 2.5), (-2.6, 0.0, -2.5), (-2.6, 3.2, -2.5), (-2.6, 3.2, 2.5)]
        rel material:binding = </World/Looks/LeftRed>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "RightWall" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(2.6, 0.0, -2.5), (2.6, 0.0, 2.5), (2.6, 3.2, 2.5), (2.6, 3.2, -2.5)]
        rel material:binding = </World/Looks/RightGreen>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "CubeA" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts_a}
        rel material:binding = </World/Looks/GlossyBlock>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "CubeB" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts_b}
        rel material:binding = </World/Looks/WhiteWall>
        uniform token subdivisionScheme = "none"
    }}
    def RectLight "CeilingKey"
    {{
        float inputs:intensity = 45.0
        float inputs:width = 0.8
        float inputs:height = 0.8
        double3 xformOp:translate = (0, 3.05, 0.0)
        float3 xformOp:rotateXYZ = (-90, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}
}}

def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 4
        custom bool cycles:use_adaptive_sampling = false
        custom int cycles:max_bounces = 8
        custom int cycles:diffuse_bounces = 4
        custom int cycles:glossy_bounces = 4
        {dn_str}
    }}
}}
"""


def build_two_cube_scene(
    cam_pos=(0, 0.8, 6.0),
    cube_a_extra: str = "",
    cube_b_extra: str = "",
    rs_extra: str = "",
    light_extra: str = "",
    mat_a_color: str = "(0.85, 0.15, 0.1)",
    mat_b_color: str = "(0.1, 0.75, 0.25)",
    use_rect_light: bool = False,
    use_mtlx: bool = False,
    header_extra: str = "",
    cam_extra: str = "",
) -> str:
    light_block = f"""
    def RectLight "KeyLight"
    {{
        float inputs:intensity = 25
        float inputs:width = 2.0
        float inputs:height = 2.0
        {light_extra}
        double3 xformOp:translate = (0, 3.0, 2.0)
        float3 xformOp:rotateXYZ = (-65, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}""" if use_rect_light else f"""
    def SphereLight "KeyLight"
    {{
        float inputs:intensity = 35
        float inputs:radius = 0.8
        {light_extra}
        double3 xformOp:translate = (-1.5, 3.2, 2.5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}"""

    mat_a_block = f"""
        def Material "MatA"
        {{
            token outputs:mtlx:surface.connect = </World/Looks/MatA/StdSurf.outputs:out>
            token outputs:surface.connect = </World/Looks/MatA/StdSurf.outputs:out>
            def Shader "StdSurf"
            {{
                uniform token info:id = "ND_standard_surface_surfaceshader"
                color3f inputs:base_color = {mat_a_color}
                float inputs:specular_roughness = 0.45
                float inputs:metalness = 0.1
                token outputs:out
            }}
        }}""" if use_mtlx else f"""
        def Material "MatA"
        {{
            token outputs:surface.connect = </World/Looks/MatA/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = {mat_a_color}
                float inputs:roughness = 0.45
                token outputs:surface
            }}
        }}"""

    pts_a = _mesh_cube_points(-1.6, 0.0, 0.0)
    pts_b = _mesh_cube_points(1.6, 0.0, 0.0)

    return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
    {header_extra}
)

def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 28
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        {cam_extra}
        double3 xformOp:translate = {cam_pos}
        float3 xformOp:rotateXYZ = (-8, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}

    def Scope "Looks"
    {{
        {mat_a_block}
        def Material "MatB"
        {{
            token outputs:surface.connect = </World/Looks/MatB/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = {mat_b_color}
                float inputs:roughness = 0.45
                token outputs:surface
            }}
        }}
        def Material "FloorMat"
        {{
            token outputs:surface.connect = </World/Looks/FloorMat/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.5, 0.5, 0.5)
                float inputs:roughness = 0.85
                token outputs:surface
            }}
        }}
    }}

    def Mesh "PrimA" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts_a}
        color3f[] primvars:displayColor = [{mat_a_color}] (interpolation = "constant")
        uniform token subdivisionScheme = "none"
        rel material:binding = </World/Looks/MatA>
        {cube_a_extra}
    }}

    def Mesh "PrimB" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts_b}
        color3f[] primvars:displayColor = [{mat_b_color}] (interpolation = "constant")
        uniform token subdivisionScheme = "none"
        rel material:binding = </World/Looks/MatB>
        {cube_b_extra}
    }}

    def Mesh "Floor" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-5.0, -0.56, 3.0), (5.0, -0.56, 3.0), (5.0, -0.56, -4.0), (-5.0, -0.56, -4.0)]
        rel material:binding = </World/Looks/FloorMat>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "BackWall" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-5.0, -0.56, -2.5), (5.0, -0.56, -2.5), (5.0, 3.5, -2.5), (-5.0, 3.5, -2.5)]
        rel material:binding = </World/Looks/FloorMat>
        uniform token subdivisionScheme = "none"
    }}
    {light_block}
}}

def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        {rs_extra}
    }}
}}
"""


def check_equisolid_stage_scale(scenes_dir: Path, out_dir: Path, env: dict[str, str]) -> dict:
    width, height = 160, 90
    lens_mm, sensor_width_mm, fov = 9, 36, 145
    camera_z = 3
    markers = (
        ("Center", 0.0, 0.0, (0.8, 0.05, 0.05)),
        ("Right", 2.4, 0.0, (0.05, 0.8, 0.05)),
        ("Upper", 0.0, 2.1, (0.05, 0.05, 0.8)),
    )
    background = (0.18, 0.18, 0.18)

    # For a direction theta off axis, equisolid radius is 2 * lens * sin(theta / 2).
    probes = {}
    for name, x, y, rgb in markers:
        radial_distance = math.hypot(x, y)
        theta = math.atan2(radial_distance, 4)
        radius_pixels = 2 * lens_mm * math.sin(theta / 2) * width / sensor_width_mm
        px, py = width / 2, height / 2
        if radial_distance:
            px += radius_pixels * x / radial_distance
            py -= radius_pixels * y / radial_distance
        probes[name] = (f"5x5+{int(px) - 2}+{int(py) - 2}", rgb)
    # These two probes straddle the left field stop at x ~= 33.
    probes["InsideField"] = ("5x5+37+43", background)
    probes["OutsideField"] = ("5x5+24+43", (0.0, 0.0, 0.0))

    camera_env = {**env, "HDCYCLES_CAMERA_DIAG": "1"}
    results = {}
    exrs = {}
    for label, meters_per_unit in (("meters", 1.0), ("centimeters", 0.01)):
        units_per_meter = 1.0 / meters_per_unit
        materials = []
        meshes = []
        cards = [(name, x, y, rgb, 0.45, 4) for name, x, y, rgb in markers]
        cards.append(("Backdrop", 0.0, 0.0, background, 30, 8))
        for name, x, y, rgb, half_width, distance in cards:
            materials.append(f"""
        def Material "{name}"
        {{
            token outputs:surface.connect = </World/Looks/{name}/Surface.outputs:surface>
            def Shader "Surface"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0, 0, 0)
                color3f inputs:emissiveColor = {rgb}
                token outputs:surface
            }}
        }}""")
            corners = ((-1, -1), (1, -1), (1, 1), (-1, 1))
            points = [(units_per_meter * (x + dx * half_width),
                       units_per_meter * (y + dy * half_width),
                       units_per_meter * (camera_z - distance)) for dx, dy in corners]
            meshes.append(f"""
    def Mesh "{name}" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = {points}
        uniform token subdivisionScheme = "none"
        rel material:binding = </World/Looks/{name}>
    }}""")
        scene = write_scene(scenes_dir / f"cam_equisolid_{label}.usda", f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = {meters_per_unit}
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float2 clippingRange = ({0.1 * units_per_meter}, {100 * units_per_meter})
        double3 xformOp:translate = (0, 0, {camera_z * units_per_meter})
        uniform token[] xformOpOrder = ["xformOp:translate"]
        custom token cycles:camera:type = "panoramic"
        custom token cycles:camera:panorama_type = "fisheye_equisolid"
        custom float cycles:camera:fisheye_fov = {fov}
        custom float cycles:camera:fisheye_lens = {lens_mm}
        custom float cycles:camera:fisheye_sensor_width = {sensor_width_mm}
    }}
    def Scope "Looks"
    {{
{''.join(materials)}
    }}
{''.join(meshes)}
    def DomeLight "ZeroEnv"
    {{
        float inputs:intensity = 0
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 16
        custom int cycles:seed = 13
        custom bool cycles:use_adaptive_sampling = false
        custom bool cycles:use_denoising = false
    }}
}}
""")
        exr = exrs[label] = out_dir / f"{scene.stem}.exr"
        log_path = out_dir / f"{scene.stem}.log"
        ok, elapsed, error = render(
            scene, exr, camera_env, (width, height),
            extra_args=["-s", "/Render/rendersettings"], log_path=log_path,
        )
        active_units = sorted({
            float(value) for value in re.findall(
                r"HDCYCLES_CAMERA_DIAG [^\n]* metersPerUnit=([0-9.eE+-]+)",
                log_path.read_text(encoding="utf-8"),
            )
        })
        stats = oiio_stats(exr) if ok else {}
        finite = stats.get("finite") == width * height * len(stats.get("mean", []))
        patches = {}
        for name, (cut, expected) in probes.items():
            patch_stats = oiio_stats(exr, cut=cut) if ok else {}
            measured = patch_stats.get("mean", [])[:3]
            patches[name] = {
                "cut": cut,
                "rgb": measured,
                "expected_rgb": expected,
                "pass": patch_stats.get("raw_rc") == 0 and len(measured) == 3 and all(
                    abs(got - want) <= 0.04 for got, want in zip(measured, expected)
                ),
            }
        results[label] = {
            "pass": ok and finite and active_units == [meters_per_unit]
            and all(patch["pass"] for patch in patches.values()),
            "rendered": ok,
            "elapsed_ms": elapsed,
            "error": error,
            "finite": finite,
            "authored_meters_per_unit": meters_per_unit,
            "active_meters_per_unit": active_units,
            "patches": patches,
            "scene": str(scene),
            "exr": str(exr),
            "log": str(log_path),
        }

    max_rms = 0.01
    diff = {}
    if all(result["rendered"] for result in results.values()):
        diff = oiio_diff_metrics(
            exrs["meters"], exrs["centimeters"], out_dir / "cam_equisolid_scale_diff.exr",
        )
    passed = (all(result["pass"] for result in results.values())
              and diff.get("rms_reported") and diff["rms_error"] <= max_rms)
    return {
        "name": "camera_fisheye_equisolid_stage_scale",
        "status": "pass" if passed else "fail",
        "max_rms": max_rms,
        "stage_scales": results,
        **diff,
    }


def check_analytic_shapes(scenes_dir: Path, out_dir: Path, env: dict[str, str]) -> dict:
    # Reuse the orthographic chart camera and four emissive materials. Replace
    # every mesh so a missing implicit-surface filter cannot pass on the floor.
    chart = Path(__file__).resolve().parents[1] / "usd_scenes/gate2_ablations/ocio_chart.usda"
    source = chart.read_text(encoding="utf-8")
    body = source[:source.index('    def Mesh "Q0"')]
    shapes = ("Sphere", "Cube", "Capsule", "Cylinder")
    for index, shape in enumerate(shapes):
        size = "double size = 0.6" if shape == "Cube" else "double radius = 0.3"
        body += f'''    def {shape} "Shape{index}" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        {size}
        double3 xformOp:translate = ({-1.35 + index * 0.9}, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate"]
        rel material:binding = </World/Looks/P{index}>
    }}
'''
    body += source[source.index('    def DomeLight "ZeroEnv"'):]
    scene = write_scene(scenes_dir / "analytic_shapes.usda", body)
    exr = out_dir / "analytic_shapes.exr"
    ok, _, log = render(scene, exr, env)
    result = {"name": "analytic_shapes", "status": "fail"}
    if not ok:
        return dict(result, error=log[-500:])
    colors = [oiio_stats(exr, f"8x8+{x}+41")["mean"][:3] for x in (22, 58, 94, 130)]
    result["rgb"] = dict(zip(shapes, colors))
    if all(len(c) == 3 and max(c) > 0.1 for c in colors) and all(
        c[i] > 2 * max(c[:i] + c[i + 1:]) for i, c in enumerate(colors[:3])
    ) and max(colors[3]) - min(colors[3]) < 0.03:
        result["status"] = "pass"
    return result


def check_deformation_motion_blur(scenes_dir: Path, out_dir: Path, env: dict[str, str]) -> dict:
    # 14. deformation_motion_blur (stationary camera + vertex-deforming mesh, --disable-motionblur OFF vs ON)
    pts_m = _mesh_cube_points(-1.2, 0.0, 0.0, 0.55, 0.55, 0.55)
    pts_c = _mesh_cube_points(0.0, 0.0, 0.0, 0.55, 0.55, 0.55)
    pts_p = _mesh_cube_points(1.2, 0.0, 0.0, 0.55, 0.55, 0.55)
    deform_usda = f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
    startTimeCode = 0
    endTimeCode = 2
    timeCodesPerSecond = 24
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 28
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double shutter:open = -0.25
        double shutter:close = 0.25
        double3 xformOp:translate = (0, 0.5, 5.5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "HeroMat"
        {{
            token outputs:surface.connect = </World/Looks/HeroMat/Preview.outputs:surface>
            def Shader "Preview"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.95, 0.85, 0.2)
                float inputs:roughness = 0.4
                token outputs:surface
            }}
        }}
    }}
    def Mesh "DeformCube" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points.timeSamples = {{
            0.5: {pts_m},
            1.0: {pts_c},
            1.5: {pts_p},
        }}
        rel material:binding = </World/Looks/HeroMat>
        uniform token subdivisionScheme = "none"
    }}
    def DomeLight "Sky"
    {{
        float inputs:intensity = 1.8
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        bool instantaneousShutter = false
        custom int cycles:samples = 16
    }}
}}
"""
    # Render wide, narrow and closed shutters from the same authored geometry samples.
    # The two nonzero intervals bracket the same frame and differ by exactly 4x.
    motion_env = dict(env, HDCYCLES_MESH_MOTION_DIAGNOSTICS="1")
    cases = {"wide": (-0.25, 0.25), "narrow": (-0.0625, 0.0625), "off": (0.0, 0.0),
             "narrow_other_camera": (-0.0625, 0.0625),
             "forward": (0.0, 0.5), "backward": (-0.5, 0.0),
             "forward_oracle": (-0.25, 0.25), "backward_oracle": (-0.25, 0.25),
             "object_off_forward": (0.0, 0.5), "object_off_backward": (-0.5, 0.0),
             "normal_forward": (0.0, 0.5), "normal_backward": (-0.5, 0.0),
             "normal_forward_oracle": (-0.25, 0.25),
             "normal_backward_oracle": (-0.25, 0.25)}
    results = {}
    outputs = {}
    for label, (shutter_open, shutter_close) in cases.items():
        body = deform_usda.replace("double shutter:open = -0.25", f"double shutter:open = {shutter_open}").replace(
            "double shutter:close = 0.25", f"double shutter:close = {shutter_close}"
        )
        object_off = label.startswith("object_off_")
        if object_off:
            body = body.replace('def Mesh "DeformCube" (prepend apiSchemas = ["MaterialBindingAPI"])\n    {',
                                'def Mesh "DeformCube" (prepend apiSchemas = ["MaterialBindingAPI"])\n    {\n        bool primvars:cycles_motion_blur = false')
            assert "bool primvars:cycles_motion_blur = false" in body
        # A time-shifted trajectory under a centered shutter is an independent
        # pixel oracle for the same trajectory under an asymmetric shutter.
        offset = (0.6 if label.endswith("forward_oracle") else
                  -0.6 if label.endswith("backward_oracle") else 0.0)
        if offset:
            for old, x in ((pts_m, -1.2), (pts_c, 0.0), (pts_p, 1.2)):
                body = body.replace(old, _mesh_cube_points(x + offset, 0.0, 0.0, 0.55, 0.55, 0.55))
        if label.startswith("normal_"):
            def normal_array(x):
                return "[" + ", ".join([f"({x}, 0, 1)"] * 8) + "]"

            normal_offset = offset * 0.5
            normals = ('normal3f[] normals (interpolation = "vertex")\n'
                       '        normal3f[] normals.timeSamples = {\n'
                       f'            0.5: {normal_array(-0.6 + normal_offset)},\n'
                       f'            1.0: {normal_array(normal_offset)},\n'
                       f'            1.5: {normal_array(0.6 + normal_offset)}\n'
                       '        }\n        ')
            body = body.replace('rel material:binding = </World/Looks/HeroMat>',
                                normals + 'rel material:binding = </World/Looks/HeroMat>')
        if label == "narrow_other_camera":
            body = body.replace('    def Scope "Looks"', '''    def Camera "ZUnusedCamera"
    {
        double shutter:open = -0.5
        double shutter:close = 0.5
        double3 xformOp:translate = (0, 0.5, 5.5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }
    def Scope "Looks"''')
        scene = write_scene(scenes_dir / f"deform_mb_{label}.usda", body)
        output = out_dir / f"deform_mb_{label}.exr"
        log_path = out_dir / f"deform_mb_{label}.log"
        ok, elapsed, error = render(
            scene, output, motion_env, extra_args=["-f", "1", "-s", "/Render/rendersettings"],
            log_path=log_path,
        )
        log = log_path.read_text(encoding="utf-8")
        matches = re.findall(
            r"HDCYCLES_MESH_MOTION prim=\S*DeformCube\s+sampled_steps=\d+ cycles_steps=3 points=\d+ "
            r"open=(\S+) close=(\S+) max_motion_span=(\S+)", log
        )
        samples = [[float(value) for value in match] for match in matches]
        centers = re.findall(r"HDCYCLES_MESH_BASE prim=\S*DeformCube time=(\S+) center_x=(\S+)", log)
        expected_middle = 0.0 if object_off else 0.5 * (shutter_open + shutter_close)
        expected_center = -0.55 + offset + 2.4 * expected_middle
        midpoint_ok = bool(centers) and all(
            math.isclose(float(actual), expected, rel_tol=1e-4, abs_tol=1e-5)
            for actual, expected in zip(centers[-1], (expected_middle, expected_center), strict=True)
        )
        expected_span = 2.4 * (shutter_close - shutter_open)
        # Mesh sync can log provisional samples before the render pass selects the camera.
        # The final mesh upload must match the selected shutter.
        interval_ok = label == "off" or object_off or (bool(samples) and all(
            math.isclose(actual, expected, rel_tol=1e-4, abs_tol=1e-5)
            for actual, expected in zip(samples[-1], (shutter_open, shutter_close, expected_span))
        ))
        stats = oiio_stats(output) if ok else {}
        rgb = stats.get("max", [])[:3]
        results[label] = {
            "render_ok": ok, "elapsed_ms": elapsed, "error": error,
            "non_black": len(rgb) == 3 and max(rgb) > 0.05,
            "expected_interval": [shutter_open, shutter_close], "expected_motion_span": expected_span,
            "samples": samples, "interval_ok": interval_ok, "log": str(log_path),
            "midpoint_ok": midpoint_ok, "midpoint_samples": centers,
            "expected_middle": expected_middle, "expected_center_x": expected_center,
        }
        outputs[label] = output

    rendered = all(case["render_ok"] and case["non_black"] for case in results.values())
    diffs = {}
    if rendered:
        for a, b in (("wide", "off"), ("wide", "narrow"), ("narrow", "off")):
            diffs[f"{a}_vs_{b}"] = oiio_diff_metrics(
                outputs[a], outputs[b], out_dir / f"deform_mb_{a}_{b}_diff.exr"
            )
        for label in ("forward", "backward", "normal_forward", "normal_backward"):
            diffs[label + "_oracle"] = oiio_diff_metrics(
                outputs[label], outputs[label + "_oracle"], out_dir / f"deform_mb_{label}_oracle_diff.exr"
            )
        for label in ("object_off_forward", "object_off_backward"):
            diffs[label] = oiio_diff_metrics(outputs[label], outputs["off"], out_dir / f"{label}_off_diff.exr")
    # A closed shutter still needs deformation samples for a requested motion AOV.
    # Use vertex animation only (no object transform), with a static causal control.
    motion_aov = {}
    motion_aov_outputs = {}
    for label, interval in (("animated", (0, 0)), ("static", (0, 0)),
                            ("forward", (0, 0.5)), ("backward", (-0.5, 0))):
        body = deform_usda.replace("double shutter:open = -0.25",
                                  f"double shutter:open = {interval[0]}").replace(
            "double shutter:close = 0.25", f"double shutter:close = {interval[1]}")
        if label == "static":
            body = body.replace(pts_m, pts_c).replace(pts_p, pts_c)
        body = body.replace('rel camera = </World/Camera>',
                            'rel camera = </World/Camera>\n        rel products = </MotionProduct>')
        body += '''
def RenderProduct "MotionProduct"
{
    token productType = "raster"
    token productName = "motion.exr"
    rel orderedVars = </MotionVar>
}
def RenderVar "MotionVar"
{
    token dataType = "float4"
    string driver:parameters:aov:name = "motion"
    string sourceName = "motion"
    token sourceType = "raw"
}
'''
        scene = write_scene(scenes_dir / f"closed_motion_{label}.usda", body)
        output = out_dir / f"closed_motion_{label}.exr"
        log_path = out_dir / f"closed_motion_{label}.log"
        ok, elapsed, error = render(scene, output, motion_env,
                                    extra_args=["-f", "1", "-s", "/Render/rendersettings"],
                                    log_path=log_path)
        stats = oiio_stats(output) if ok else {}
        values = stats.get("min", []) + stats.get("max", [])
        amplitude = max(map(abs, values), default=0.0)
        log = log_path.read_text(encoding="utf-8")
        bases = re.findall(r"HDCYCLES_MESH_BASE prim=\S*DeformCube time=(\S+) center_x=(\S+)", log)
        authored_base = bool(bases) and all(math.isclose(float(actual), expected, abs_tol=1e-5)
                                          for actual, expected in zip(bases[-1], (0, -0.55), strict=True))
        motion_aov[label] = dict(render_ok=ok, elapsed_ms=elapsed, error=error,
                                 amplitude=amplitude, stats=stats, log=str(log_path),
                                 authored_base=authored_base, base_samples=bases)
        motion_aov_outputs[label] = output
    motion_aov_diff = (oiio_diff_metrics(motion_aov_outputs["animated"],
                                        motion_aov_outputs["static"],
                                        out_dir / "closed_motion_animated_static_diff.exr")
                       if all(case["render_ok"] for case in motion_aov.values()) else {})
    # Camera-vector components need not be zero. Vertex motion must differ from
    # that identical-camera static baseline, not merely yield a nonzero AOV.
    motion_aov_ok = (all(case["render_ok"] and case["authored_base"] for case in motion_aov.values()) and
                     motion_aov_diff.get("rms_reported", False) and
                     motion_aov_diff["rms_error"] > 0.01)
    # Retain the original blur on/off pixel gate; additionally require distinguishable
    # wide/narrow output and the exact uploaded motion extent, not just a nonzero diff.
    passed = (
        rendered and motion_aov_ok
        and all(case["interval_ok"] and case["midpoint_ok"] for case in results.values())
        and all(diffs[label + "_oracle"]["rms_reported"] and
                diffs[label + "_oracle"]["rms_error"] < 0.001
                for label in ("forward", "backward", "normal_forward", "normal_backward"))
        and all(diffs[label]["rms_reported"] and diffs[label]["rms_error"] < 0.001
                for label in ("object_off_forward", "object_off_backward"))
        and diffs["wide_vs_off"]["rms_reported"] and diffs["wide_vs_off"]["rms_error"] > 0.02
        and diffs["wide_vs_narrow"]["rms_reported"] and diffs["wide_vs_narrow"]["rms_error"] > 0.005
        and diffs["narrow_vs_off"]["rms_reported"] and diffs["narrow_vs_off"]["rms_error"] > 0.005
    )
    result = {"name": "deformation_motion_blur", "status": "pass" if passed else "fail",
              "cases": results, "diffs": diffs, "closed_motion_aov": motion_aov,
              "closed_motion_aov_diff": motion_aov_diff}
    print(f"{'PASS' if passed else 'FAIL'}: deformation_motion_blur " + json.dumps(result))
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--receipt", type=Path, default=Path(__file__).resolve().parents[2] / "receipts" / "gate_2.json")
    parser.add_argument("--mesh-shutter-only", action="store_true", help="Run only the deformation shutter regression (use a separate receipt).")
    args = parser.parse_args()
    if args.mesh_shutter_only and args.receipt.name == "gate_2.json":
        parser.error("--mesh-shutter-only requires a separate --receipt")

    repo_root = Path(__file__).resolve().parents[2]
    out_dir = args.receipt.resolve().parent / "gate2_outputs"
    scenes_dir = out_dir / "generated_scenes"
    out_dir.mkdir(parents=True, exist_ok=True)

    checks: list[dict] = []

    with tempfile.TemporaryDirectory(prefix="hc_gate2_") as td:
        env = make_env(args.package_dir, Path(td))
        if args.mesh_shutter_only:
            result = check_deformation_motion_blur(scenes_dir, out_dir, env)
            args.receipt.parent.mkdir(parents=True, exist_ok=True)
            args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            return 0 if result["status"] == "pass" else 1

        def run_ablation(name: str, scene_on: Path, scene_off: Path, min_rms: float = 1e-4, extra_args: list[str] | None = None) -> dict:
            exr_on = out_dir / f"{name}_on.exr"
            exr_off = out_dir / f"{name}_off.exr"
            diff_exr = out_dir / f"{name}_diff.exr"
            ok_on, ms_on, err_on = render(scene_on, exr_on, env, extra_args=extra_args)
            ok_off, ms_off, err_off = render(scene_off, exr_off, env, extra_args=extra_args)
            if not (ok_on and ok_off):
                res = {"name": name, "status": "fail", "error": f"on={err_on} off={err_off}"}
                checks.append(res)
                return res
            metrics = oiio_diff_metrics(exr_on, exr_off, diff_exr)
            passed = metrics["rms_error"] >= min_rms
            res = {
                "name": name,
                "status": "pass" if passed else "fail",
                "min_rms": min_rms,
                "elapsed_ms_on": ms_on,
                "elapsed_ms_off": ms_off,
                **metrics,
            }
            checks.append(res)
            print(f"{'PASS' if passed else 'FAIL'}: {name} rms={metrics['rms_error']:.6f} (min={min_rms}) max={metrics['max_error']:.6f}")
            return res

        # 1. Separate shadow_catcher from holdout with visible DomeLight background
        sc_base_scene = write_scene(scenes_dir / "sc_baseline.usda", build_shadow_vs_holdout_scene())
        sc_on_scene = write_scene(scenes_dir / "sc_shadow_catcher.usda", build_shadow_vs_holdout_scene("custom bool primvars:cycles:object:is_shadow_catcher = true"))
        sc_ho_scene = write_scene(scenes_dir / "sc_holdout.usda", build_shadow_vs_holdout_scene("custom bool primvars:cycles:object:is_holdout = true"))
        exr_sc_base = out_dir / "sc_baseline.exr"
        exr_sc_on = out_dir / "sc_shadow_catcher.exr"
        exr_sc_ho = out_dir / "sc_holdout.exr"
        ok_b, _, _ = render(sc_base_scene, exr_sc_base, env, extra_args=["-s", "/Render/rendersettings"])
        ok_sc, _, _ = render(sc_on_scene, exr_sc_on, env, extra_args=["-s", "/Render/rendersettings"])
        ok_ho, _, _ = render(sc_ho_scene, exr_sc_ho, env, extra_args=["-s", "/Render/rendersettings"])
        if ok_b and ok_sc and ok_ho:
            d_sc_base = oiio_diff_metrics(exr_sc_on, exr_sc_base, out_dir / "sc_vs_base_diff.exr")
            d_ho_base = oiio_diff_metrics(exr_sc_ho, exr_sc_base, out_dir / "ho_vs_base_diff.exr")
            d_sc_ho = oiio_diff_metrics(exr_sc_on, exr_sc_ho, out_dir / "sc_vs_ho_diff.exr")
            st_sc = oiio_stats(exr_sc_on)
            shadow_alpha_max = st_sc["max"][3] if len(st_sc["max"]) > 3 else 0.0
            sc_sep_ok = d_sc_base["rms_error"] > 0.05 and d_ho_base["rms_error"] > 0.05 and d_sc_ho["rms_error"] > 0.05 and shadow_alpha_max > 0.1
            checks.append({
                "name": "shadow_catcher_vs_holdout_separated",
                "status": "pass" if sc_sep_ok else "fail",
                "rms_sc_vs_base": d_sc_base["rms_error"],
                "rms_ho_vs_base": d_ho_base["rms_error"],
                "rms_sc_vs_ho": d_sc_ho["rms_error"],
                "sc_alpha_max": shadow_alpha_max,
            })
            print(f"{'PASS' if sc_sep_ok else 'FAIL'}: shadow_catcher_vs_holdout rms(sc,ho)={d_sc_ho['rms_error']:.6f} rms(sc,base)={d_sc_base['rms_error']:.6f} rms(ho,base)={d_ho_base['rms_error']:.6f}")
        else:
            checks.append({"name": "shadow_catcher_vs_holdout_separated", "status": "fail", "error": "render_failed"})

        # 2. Real optix_denoising delta on noisy Cornell box at 4 spp (rms > 0.01)
        dn_on_scene = write_scene(scenes_dir / "cornell_denoise_on.usda", build_cornell_denoise_scene(True))
        dn_off_scene = write_scene(scenes_dir / "cornell_denoise_off.usda", build_cornell_denoise_scene(False))
        dn_res = run_ablation("optix_denoising", dn_on_scene, dn_off_scene, min_rms=0.01, extra_args=["-s", "/Render/rendersettings"])
        if dn_res["status"] == "pass":
            st_on = oiio_stats(out_dir / "optix_denoising_on.exr")
            st_off = oiio_stats(out_dir / "optix_denoising_off.exr")
            dn_std_on = sum(st_on["stddev"][:3]) / 3.0 if len(st_on["stddev"]) >= 3 else 0.0
            dn_std_off = sum(st_off["stddev"][:3]) / 3.0 if len(st_off["stddev"]) >= 3 else 0.0
            dn_res["stddev_denoised_rgb"] = st_on["stddev"][:3]
            dn_res["stddev_raw_rgb"] = st_off["stddev"][:3]
            dn_res["mean_stddev_denoised"] = dn_std_on
            dn_res["mean_stddev_raw"] = dn_std_off
            if not (dn_std_on < dn_std_off):
                dn_res["status"] = "fail"
                print(f"FAIL: optix_denoising stddev did not drop (denoised={dn_std_on:.6f} raw={dn_std_off:.6f})")
            else:
                print(f"  optix_denoising stddev drop: raw={dn_std_off:.6f} -> denoised={dn_std_on:.6f}")

        # 3. Light Spread narrow vs wide
        run_ablation(
            "light_spread",
            write_scene(scenes_dir / "spread_narrow.usda", build_two_cube_scene(use_rect_light=True, light_extra="custom float cycles:light:spread = 0.2")),
            write_scene(scenes_dir / "spread_wide.usda", build_two_cube_scene(use_rect_light=True, light_extra="custom float cycles:light:spread = 3.14159")),
            min_rms=0.1,
            extra_args=["-s", "/Render/rendersettings"],
        )

        # 4. Max Bounces 8 vs 0
        run_ablation(
            "max_bounces",
            write_scene(scenes_dir / "bounces_8.usda", build_two_cube_scene(rs_extra="custom int cycles:max_bounces = 8\ncustom int cycles:diffuse_bounces = 4")),
            write_scene(scenes_dir / "bounces_0.usda", build_two_cube_scene(rs_extra="custom int cycles:max_bounces = 0\ncustom int cycles:diffuse_bounces = 0")),
            min_rms=0.01,
            extra_args=["-s", "/Render/rendersettings"],
        )

        # 5. Real motion_blur_camera delta (rms > 0.02)
        mb_header = "startTimeCode = 0\n    endTimeCode = 2\n    timeCodesPerSecond = 24"
        mb_rs = "bool instantaneousShutter = false\n        custom int cycles:samples = 16"
        mb_on = write_scene(
            scenes_dir / "mb_cam_pan_on.usda",
            build_two_cube_scene(
                header_extra=mb_header,
                cam_extra="double shutter:open = -0.25\n        double shutter:close = 0.25",
                rs_extra=mb_rs,
            ).replace(
                "double3 xformOp:translate = (0, 0.8, 6.0)",
                "double3 xformOp:translate.timeSamples = {\n            0.5: (-1.5, 0.8, 6.0),\n            1.0: (0.0, 0.8, 6.0),\n            1.5: (1.5, 0.8, 6.0),\n        }",
            ),
        )
        mb_off = write_scene(
            scenes_dir / "mb_cam_pan_off.usda",
            build_two_cube_scene(
                header_extra=mb_header,
                cam_extra="double shutter:open = 0.0\n        double shutter:close = 0.0",
                rs_extra=mb_rs,
            ).replace(
                "double3 xformOp:translate = (0, 0.8, 6.0)",
                "double3 xformOp:translate.timeSamples = {\n            0.5: (-1.5, 0.8, 6.0),\n            1.0: (0.0, 0.8, 6.0),\n            1.5: (1.5, 0.8, 6.0),\n        }",
            ),
        )
        run_ablation("motion_blur_camera", mb_on, mb_off, min_rms=0.02, extra_args=["-f", "1", "-s", "/Render/rendersettings"])

        # 6. OpenVDB Volume Velocity Motion Blur (rms > 0.02)
        vol_vel_on = repo_root / "tests" / "usd_scenes" / "production_alpha_volume_motion" / "moving_blur_witness.usda"
        vol_vel_off = repo_root / "tests" / "usd_scenes" / "production_alpha_volume_motion" / "moving_blur_no_velocity_control.usda"
        run_ablation("volume_velocity_motion_blur", vol_vel_on, vol_vel_off, min_rms=0.02, extra_args=["-f", "1"])

        # 7. Light Groups
        lg_scene = write_scene(
            scenes_dir / "light_groups.usda",
            build_two_cube_scene(
                light_extra='custom token cycles:light:lightgroup = "key_lg"',
                rs_extra="custom int cycles:samples = 8",
            ),
        )
        lg_exr = out_dir / "light_groups.exr"
        ok_lg, ms_lg, err_lg = render(lg_scene, lg_exr, env, extra_args=["-s", "/Render/rendersettings"])
        st_lg = oiio_stats(lg_exr) if ok_lg else {}
        lg_ok = ok_lg and bool(st_lg.get("max")) and max(st_lg["max"]) > 0.0
        checks.append({"name": "light_groups", "status": "pass" if lg_ok else "fail", "elapsed_ms": ms_lg, "stats": st_lg, "error": err_lg})
        print(f"{'PASS' if lg_ok else 'FAIL'}: light_groups max={st_lg.get('max')}")

        # 8. MaterialX / standard_surface translation ablation (red vs blue)
        run_ablation(
            "materialx_standard_surface",
            write_scene(scenes_dir / "mtlx_red.usda", build_two_cube_scene(use_mtlx=True, mat_a_color="(0.9, 0.1, 0.1)")),
            write_scene(scenes_dir / "mtlx_blue.usda", build_two_cube_scene(use_mtlx=True, mat_a_color="(0.1, 0.2, 0.9)")),
            min_rms=0.05,
            extra_args=["-s", "/Render/rendersettings"],
        )

        # 9. Two-Object Isolation: mutate PrimA visibility:camera=false
        iso_base = write_scene(scenes_dir / "iso_base.usda", build_two_cube_scene())
        iso_mut = write_scene(scenes_dir / "iso_mut_prim_a.usda", build_two_cube_scene(cube_a_extra="custom bool primvars:cycles:object:visibility:camera = false"))
        exr_iso_base = out_dir / "iso_base.exr"
        exr_iso_mut = out_dir / "iso_mut.exr"
        ok1, _, _ = render(iso_base, exr_iso_base, env, extra_args=["-s", "/Render/rendersettings"])
        ok2, _, _ = render(iso_mut, exr_iso_mut, env, extra_args=["-s", "/Render/rendersettings"])
        if ok1 and ok2:
            left_base = oiio_stats(exr_iso_base, cut="60x60+10+15")
            left_mut = oiio_stats(exr_iso_mut, cut="60x60+10+15")
            right_base = oiio_stats(exr_iso_base, cut="60x60+90+15")
            right_mut = oiio_stats(exr_iso_mut, cut="60x60+90+15")
            left_delta = abs(left_base["mean"][0] - left_mut["mean"][0]) if left_base["mean"] and left_mut["mean"] else 0.0
            right_delta = abs(right_base["mean"][0] - right_mut["mean"][0]) if right_base["mean"] and right_mut["mean"] else 1.0
            iso_ok = left_delta > 0.05 and right_delta < 0.01
            checks.append({
                "name": "two_object_isolation_cam_vis",
                "status": "pass" if iso_ok else "fail",
                "prim_a_left_delta_r": round(left_delta, 6),
                "prim_b_right_delta_r": round(right_delta, 6),
            })
            print(f"{'PASS' if iso_ok else 'FAIL'}: two_object_isolation left_delta={left_delta:.5f} right_delta={right_delta:.5f}")
        else:
            checks.append({"name": "two_object_isolation_cam_vis", "status": "fail", "error": "render_failed"})

        # 10. Composition Gate: OpenVDB volume + Cryptomatte
        vol_scene = repo_root / "tests" / "usd_scenes" / "alpha_volumes" / "ia_alpha_vol_017_variable_density_inside_outside_witness.usda"
        vol_exr = out_dir / "composition_volume_denoised.exr"
        ok_vol, _, err_vol = render(vol_scene, vol_exr, env)
        st_vol = oiio_stats(vol_exr) if ok_vol else {}
        crypto_template = repo_root / "tests" / "usd_scenes" / "aov" / "cryptomatte_object.usda"
        # Exercise both features in one product. Preserve anchored VDB resolution.
        volume = vol_scene.read_text(encoding="utf-8").replace(
            "@ia_alpha_vol_017_variable_density.vdb@",
            f"@{(vol_scene.parent / 'ia_alpha_vol_017_variable_density.vdb').as_posix()}@",
        ).replace('defaultPrim = "World"', 'defaultPrim = "World"\n    renderSettingsPrimPath = "/Render/cycles_settings"')
        product = crypto_template.read_text(encoding="utf-8").split('def Scope "Render"', 1)[1]
        crypto_scene = write_scene(scenes_dir / "volume_matte.usda", volume + '\ndef Scope "Render"' + product)
        crypto_exr = out_dir / "composition_cryptomatte.exr"
        ok_cr, _, err_cr = render(crypto_scene, crypto_exr, env, use_gpu=False)
        matte = out_dir / "object_matte.exr"
        matte.unlink(missing_ok=True)
        info = ""
        if ok_cr:
            info = subprocess.run([OIIO_EXE, "--info", "-v", "-a", str(crypto_exr)],
                                  capture_output=True, text=True, check=True).stdout
            subprocess.run([OIIO_EXE, str(crypto_exr), "--subimage", "cryptomatte_object",
                            "-o", str(matte)], capture_output=True, check=False)
        st_cr = oiio_stats(matte) if matte.is_file() else {}
        coverage = st_cr.get("mean", [0, 0])[1]
        no_volume = write_scene(scenes_dir / "without_volume.usda",
                                crypto_scene.read_text(encoding="utf-8").replace(
                                    'def Volume "VariableDensityVolume" (', 'def Volume "VariableDensityVolume" (active = false\n'))
        control = out_dir / "without_volume.exr"
        control_ok, _, _ = render(no_volume, control, env, use_gpu=False)
        delta = oiio_diff_metrics(crypto_exr, control)["rms_error"] if ok_cr and control_ok else 0
        comp_ok = (ok_vol and ok_cr and delta > 1e-4 and "cryptomatte_object.R" in info
                   and 0 < coverage <= 1 and len(st_cr.get("max", [])) == 4
                   and st_cr["stddev"][0] > 0 and st_cr["max"][1] > 0)
        checks.append({
            "name": "composition_volume_cryptomatte",
            "status": "pass" if comp_ok else "fail",
            "volume_max": st_vol.get("max"),
            "cryptomatte_max": st_cr.get("max"),
            "object_coverage": coverage,
            "volume_beauty_delta": delta,
            "error": f"{err_vol} {err_cr}".strip(),
        })
        print(f"{'PASS' if comp_ok else 'FAIL'}: composition_volume_cryptomatte")

        # 11. curves_hair_primvars (varying widths + custom Cd primvar ON vs OFF)
        def build_curves_scene(width_val: float, use_cd: bool) -> str:
            surf = (
                """token outputs:surface.connect = </World/Looks/HairMat/Preview.outputs:surface>
            def Shader "Preview"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor.connect = </World/Looks/HairMat/ReadCd.outputs:result>
                float inputs:roughness = 0.45
                token outputs:surface
            }
            def Shader "ReadCd"
            {
                uniform token info:id = "UsdPrimvarReader_float3"
                string inputs:varname = "Cd"
                float3 outputs:result
            }"""
                if use_cd
                else """token outputs:surface.connect = </World/Looks/HairMat/Preview.outputs:surface>
            def Shader "Preview"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.5, 0.5, 0.5)
                float inputs:roughness = 0.45
                token outputs:surface
            }"""
            )
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 28
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0.5, 3.8)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "HairMat"
        {{
            {surf}
        }}
    }}
    def BasisCurves "Hair" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] curveVertexCounts = [4, 4, 4]
        point3f[] points = [
            (-0.8, 0.0, 0.0), (-0.7, 0.35, 0.1), (-0.6, 0.7, -0.1), (-0.5, 1.05, 0.0),
            (0.0, 0.0, 0.0), (0.05, 0.35, 0.1), (-0.05, 0.7, -0.1), (0.0, 1.05, 0.0),
            (0.8, 0.0, 0.0), (0.7, 0.35, 0.1), (0.6, 0.7, -0.1), (0.5, 1.05, 0.0)
        ]
        float[] widths = [{width_val}, {width_val}, {width_val}] (interpolation = "uniform")
        color3f[] primvars:Cd = [(0.95, 0.1, 0.08), (0.1, 0.9, 0.2), (0.1, 0.25, 0.95)] (interpolation = "uniform")
        uniform token type = "linear"
        rel material:binding = </World/Looks/HairMat>
    }}
    def DomeLight "Sky"
    {{
        float inputs:intensity = 2.0
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 8
    }}
}}
"""
        cw_thin = write_scene(scenes_dir / "curves_thin.usda", build_curves_scene(0.005, True))
        cw_thick = write_scene(scenes_dir / "curves_thick.usda", build_curves_scene(0.04, True))
        cw_nocd = write_scene(scenes_dir / "curves_nocd.usda", build_curves_scene(0.04, False))
        ok_t, _, _ = render(cw_thin, out_dir / "curves_thin.exr", env, extra_args=["-s", "/Render/rendersettings"])
        ok_k, _, _ = render(cw_thick, out_dir / "curves_thick.exr", env, extra_args=["-s", "/Render/rendersettings"])
        ok_n, _, _ = render(cw_nocd, out_dir / "curves_nocd.exr", env, extra_args=["-s", "/Render/rendersettings"])
        if ok_t and ok_k and ok_n:
            dw = oiio_diff_metrics(out_dir / "curves_thick.exr", out_dir / "curves_thin.exr", out_dir / "curves_width_diff.exr")
            dc = oiio_diff_metrics(out_dir / "curves_thick.exr", out_dir / "curves_nocd.exr", out_dir / "curves_cd_diff.exr")
            cv_ok = dw["rms_error"] > 0.02 and dc["rms_error"] > 0.02
            checks.append({
                "name": "curves_hair_primvars",
                "status": "pass" if cv_ok else "fail",
                "rms_widths": dw["rms_error"],
                "rms_cd": dc["rms_error"],
                "min_rms": 0.02,
            })
            print(f"{'PASS' if cv_ok else 'FAIL'}: curves_hair_primvars rms_widths={dw['rms_error']:.6f} rms_cd={dc['rms_error']:.6f}")
        else:
            checks.append({"name": "curves_hair_primvars", "status": "fail", "error": "render_failed"})

        # 12. pointinstancer_nested_primvars (two-entity isolation on nested PointInstancer)
        def build_nested_pi_scene(color_a: str, val_a: float) -> str:
            pts = _mesh_cube_points(0.0, 0.0, 0.0, 0.55, 0.55, 0.55)
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 28
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0.0, 6.0)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "InstMat"
        {{
            token outputs:mtlx:surface.connect = </World/Looks/InstMat/Surf.outputs:out>
            token outputs:surface.connect = </World/Looks/InstMat/Surf.outputs:out>
            def Shader "Surf"
            {{
                uniform token info:id = "ND_standard_surface_surfaceshader"
                color3f inputs:base_color.connect = </World/Looks/InstMat/GeomCd.outputs:out>
                float inputs:specular_roughness = 0.5
                token outputs:out
            }}
            def Shader "GeomCd"
            {{
                uniform token info:id = "ND_geompropvalue_color3"
                string inputs:geomprop = "inst_cd"
                color3f outputs:out
            }}
        }}
    }}
    def PointInstancer "OuterPI"
    {{
        int[] protoIndices = [0]
        point3f[] positions = [(0, 0, 0)]
        rel prototypes = [</World/OuterPI/Protos/InnerPI>]
        def Scope "Protos"
        {{
            def PointInstancer "InnerPI"
            {{
                int[] protoIndices = [0, 1]
                point3f[] positions = [(-1.6, 0, 0), (1.6, 0, 0)]
                color3f[] primvars:inst_cd = [{color_a}, (0.1, 0.85, 0.2)] (interpolation = "instance")
                float[] primvars:inst_val = [{val_a}, 0.2] (interpolation = "instance")
                rel prototypes = [</World/OuterPI/Protos/InnerPI/Protos/CubeA>, </World/OuterPI/Protos/InnerPI/Protos/CubeB>]
                def Scope "Protos"
                {{
                    def Mesh "CubeA" (prepend apiSchemas = ["MaterialBindingAPI"])
                    {{
                        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
                        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
                        point3f[] points = {pts}
                        rel material:binding = </World/Looks/InstMat>
                        uniform token subdivisionScheme = "none"
                    }}
                    def Mesh "CubeB" (prepend apiSchemas = ["MaterialBindingAPI"])
                    {{
                        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
                        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
                        point3f[] points = {pts}
                        rel material:binding = </World/Looks/InstMat>
                        uniform token subdivisionScheme = "none"
                    }}
                }}
            }}
        }}
    }}
    def DomeLight "Sky"
    {{
        float inputs:intensity = 2.0
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 8
        custom int cycles:max_bounces = 0
    }}
}}
"""
        pi_base = write_scene(scenes_dir / "nested_pi_base.usda", build_nested_pi_scene("(0.95, 0.1, 0.1)", 0.8))
        pi_mut = write_scene(scenes_dir / "nested_pi_mut.usda", build_nested_pi_scene("(0.1, 0.2, 0.95)", 0.1))
        ok_p1, _, _ = render(pi_base, out_dir / "nested_pi_base.exr", env, extra_args=["-s", "/Render/rendersettings"])
        ok_p2, _, _ = render(pi_mut, out_dir / "nested_pi_mut.exr", env, extra_args=["-s", "/Render/rendersettings"])
        if ok_p1 and ok_p2:
            subprocess.run([OIIO_EXE, str(out_dir / "nested_pi_base.exr"), "--cut", "60x60+10+15", "-o", str(out_dir / "pi_la.exr")], capture_output=True, check=False)
            subprocess.run([OIIO_EXE, str(out_dir / "nested_pi_mut.exr"), "--cut", "60x60+10+15", "-o", str(out_dir / "pi_lb.exr")], capture_output=True, check=False)
            subprocess.run([OIIO_EXE, str(out_dir / "nested_pi_base.exr"), "--cut", "60x60+90+15", "-o", str(out_dir / "pi_ra.exr")], capture_output=True, check=False)
            subprocess.run([OIIO_EXE, str(out_dir / "nested_pi_mut.exr"), "--cut", "60x60+90+15", "-o", str(out_dir / "pi_rb.exr")], capture_output=True, check=False)
            dl = oiio_diff_metrics(out_dir / "pi_la.exr", out_dir / "pi_lb.exr")
            dr = oiio_diff_metrics(out_dir / "pi_ra.exr", out_dir / "pi_rb.exr")
            pi_ok = dl["rms_error"] > 0.05 and dr["rms_error"] == 0.0
            checks.append({
                "name": "pointinstancer_nested_primvars",
                "status": "pass" if pi_ok else "fail",
                "instance_a_rms": dl["rms_error"],
                "instance_b_rms": dr["rms_error"],
            })
            print(f"{'PASS' if pi_ok else 'FAIL'}: pointinstancer_nested_primvars inst_a_rms={dl['rms_error']:.6f} inst_b_rms={dr['rms_error']:.6f}")
        else:
            checks.append({"name": "pointinstancer_nested_primvars", "status": "fail", "error": "render_failed"})

        # 13. subdivision_displacement (catmullClark + displacement vs none)
        def build_subd_scene(subd_on: bool) -> str:
            pts = _mesh_cube_points(0.0, 0.0, 0.0, 1.0, 1.0, 1.0)
            scheme = "catmullClark" if subd_on else "none"
            disp_conn = "token outputs:displacement.connect = </World/Looks/SubdMat/Disp.outputs:displacement>" if subd_on else ""
            disp_node = """def Shader "Disp"
            {
                uniform token info:id = "cycles_displacement"
                float inputs:height = 0.65
                float inputs:midlevel = 0.0
                float inputs:scale = 0.8
                token outputs:displacement
            }""" if subd_on else ""
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 28
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0.8, 5.2)
        float3 xformOp:rotateXYZ = (-10, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}
    def Scope "Looks"
    {{
        def Material "SubdMat"
        {{
            token outputs:surface.connect = </World/Looks/SubdMat/Surf.outputs:surface>
            {disp_conn}
            def Shader "Surf"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.8, 0.65, 0.35)
                float inputs:roughness = 0.35
                token outputs:surface
            }}
            {disp_node}
        }}
    }}
    def Mesh "SubdCube" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts}
        rel material:binding = </World/Looks/SubdMat>
        uniform token subdivisionScheme = "{scheme}"
        int subdivisionSurface = 1
    }}
    def SphereLight "Key"
    {{
        float inputs:intensity = 60
        float inputs:radius = 1.0
        double3 xformOp:translate = (-2.0, 3.0, 3.0)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 8
    }}
}}
"""
        subd_on_s = write_scene(scenes_dir / "subd_disp_on.usda", build_subd_scene(True))
        subd_off_s = write_scene(scenes_dir / "subd_disp_off.usda", build_subd_scene(False))
        run_ablation("subdivision_displacement", subd_on_s, subd_off_s, min_rms=0.02, extra_args=["-s", "/Render/rendersettings"])

        # 14. Deformation motion blur with proportional shutter intervals.
        checks.append(check_deformation_motion_blur(scenes_dir, out_dir, env))

        # 15. openpbr_karma_and_fallback (OpenPBR, kma_standard_surface, unsupported magenta fallback)
        def build_openpbr_scene(clay: bool) -> str:
            pts1 = _mesh_cube_points(-2.1, 0.0, 0.0, 0.55, 0.55, 0.55)
            pts2 = _mesh_cube_points(0.0, 0.0, 0.0, 0.55, 0.55, 0.55)
            pts3 = _mesh_cube_points(2.1, 0.0, 0.0, 0.55, 0.55, 0.55)
            m1 = 'uniform token info:id = "UsdPreviewSurface"\n                color3f inputs:diffuseColor = (0.5, 0.5, 0.5)\n                token outputs:surface' if clay else 'uniform token info:id = "ND_open_pbr_surface_surfaceshader"\n                color3f inputs:base_color = (0.1, 0.85, 0.35)\n                float inputs:base_metalness = 0.2\n                float inputs:specular_roughness = 0.3\n                token outputs:out'
            m2 = 'uniform token info:id = "UsdPreviewSurface"\n                color3f inputs:diffuseColor = (0.5, 0.5, 0.5)\n                token outputs:surface' if clay else 'uniform token info:id = "kma_standard_surface"\n                color3f inputs:base_color = (0.15, 0.4, 0.95)\n                float inputs:specular_roughness = 0.25\n                token outputs:out'
            m3 = 'uniform token info:id = "UsdPreviewSurface"\n                color3f inputs:diffuseColor = (0.5, 0.5, 0.5)\n                token outputs:surface' if clay else 'uniform token info:id = "ND_intentionally_unsupported_dummy"\n                token outputs:out'
            out1 = "outputs:surface" if clay else "outputs:out"
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 24
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0.0, 6.2)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "OpenPbrMat"
        {{
            token outputs:surface.connect = </World/Looks/OpenPbrMat/S.{out1}>
            def Shader "S"
            {{
                {m1}
            }}
        }}
        def Material "KarmaMat"
        {{
            token outputs:surface.connect = </World/Looks/KarmaMat/S.{out1}>
            def Shader "S"
            {{
                {m2}
            }}
        }}
        def Material "DummyMat"
        {{
            token outputs:surface.connect = </World/Looks/DummyMat/S.{out1}>
            def Shader "S"
            {{
                {m3}
            }}
        }}
    }}
    def Mesh "C1" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts1}
        rel material:binding = </World/Looks/OpenPbrMat>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "C2" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts2}
        rel material:binding = </World/Looks/KarmaMat>
        uniform token subdivisionScheme = "none"
    }}
    def Mesh "C3" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = {pts3}
        rel material:binding = </World/Looks/DummyMat>
        uniform token subdivisionScheme = "none"
    }}
    def DomeLight "Sky"
    {{
        float inputs:intensity = 1.6
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 8
    }}
}}
"""
        op_scene = write_scene(scenes_dir / "openpbr_karma_fallback.usda", build_openpbr_scene(False))
        op_clay = write_scene(scenes_dir / "openpbr_karma_clay.usda", build_openpbr_scene(True))
        op_proc = subprocess.run(
            [HUSK_EXE, "-R", "HdCyclesPlugin", "--gpu", "-r", "160", "90", "-s", "/Render/rendersettings", "-o", str(out_dir / "openpbr_karma.exr"), str(op_scene)],
            env=env, capture_output=True, text=True, timeout=120, check=False,
        )
        ok_clay, _, _ = render(op_clay, out_dir / "openpbr_clay.exr", env, extra_args=["-s", "/Render/rendersettings"])
        op_log = (op_proc.stdout or "") + "\n" + (op_proc.stderr or "")
        if op_proc.returncode == 0 and ok_clay:
            d_op = oiio_diff_metrics(out_dir / "openpbr_karma.exr", out_dir / "openpbr_clay.exr", out_dir / "openpbr_diff.exr")
            st_c3 = oiio_stats(out_dir / "openpbr_karma.exr", cut="30x30+115+30")
            c3_rgb = st_c3.get("max", [0, 0, 0])
            magenta_ok = len(c3_rgb) >= 3 and c3_rgb[0] > 0.5 and c3_rgb[1] < 0.05 and c3_rgb[2] > 0.5
            warn_ok = "HDCYCLES_SHADER_FALLBACK" in op_log
            op_ok = d_op["rms_error"] > 0.05 and magenta_ok and warn_ok
            checks.append({
                "name": "openpbr_karma_and_fallback",
                "status": "pass" if op_ok else "fail",
                "rms_vs_clay": d_op["rms_error"],
                "fallback_max_rgb": c3_rgb[:3],
                "structured_warning_logged": warn_ok,
            })
            print(f"{'PASS' if op_ok else 'FAIL'}: openpbr_karma_and_fallback rms={d_op['rms_error']:.6f} mag={c3_rgb[:3]} warn={warn_ok}")
        else:
            checks.append({"name": "openpbr_karma_and_fallback", "status": "fail", "error": f"rc={op_proc.returncode}"})

        # 16. live_tx_cache_render_path (Run 1 miss creates .tx, Run 2 hit reuses .tx)
        with tempfile.TemporaryDirectory(prefix="hc_tx_gate2_") as tx_td:
            tx_cache_dir = Path(tx_td) / "tx_cache"
            tx_cache_dir.mkdir(parents=True, exist_ok=True)
            tex_src = Path(tx_td) / "checker_gate2.exr"
            subprocess.run([OIIO_EXE, "--pattern", "checker:color1=1,0,0:color2=0,0,1:width=16:height=16", "64x64", "3", "-o", str(tex_src)], check=True)
            tx_tex_path = tex_src.as_posix()
            tx_scene_body = f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 28
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0.0, 3.2)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "TexMat"
        {{
            token outputs:mtlx:surface.connect = </World/Looks/TexMat/Surf.outputs:out>
            token outputs:surface.connect = </World/Looks/TexMat/Surf.outputs:out>
            def Shader "Surf"
            {{
                uniform token info:id = "ND_standard_surface_surfaceshader"
                color3f inputs:base_color.connect = </World/Looks/TexMat/Img.outputs:out>
                float inputs:specular_roughness = 0.5
                token outputs:out
            }}
            def Shader "Img"
            {{
                uniform token info:id = "ND_image_color3"
                asset inputs:file = @{tx_tex_path}@
                color3f outputs:out
            }}
        }}
        def Material "UntexMat"
        {{
            token outputs:surface.connect = </World/Looks/UntexMat/Surf.outputs:surface>
            def Shader "Surf"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.5, 0.5, 0.5)
                token outputs:surface
            }}
        }}
    }}
    def Mesh "Quad" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-1.5, -1.0, 0), (1.5, -1.0, 0), (1.5, 1.0, 0), (-1.5, 1.0, 0)]
        texCoord2f[] primvars:st = [(0, 0), (1, 0), (1, 1), (0, 1)] (interpolation = "vertex")
        rel material:binding = </World/Looks/TexMat>
        uniform token subdivisionScheme = "none"
    }}
    def DomeLight "Sky"
    {{
        float inputs:intensity = 1.8
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 8
    }}
}}
"""
            tx_scene = write_scene(Path(tx_td) / "tx_scene.usda", tx_scene_body)
            tx_untex = write_scene(Path(tx_td) / "tx_untex.usda", tx_scene_body.replace("</World/Looks/TexMat>", "</World/Looks/UntexMat>"))
            tx_env = dict(env)
            tx_env["CYCLES_TX_CACHE_DIR"] = str(tx_cache_dir)
            r1 = subprocess.run([HUSK_EXE, "-R", "HdCyclesPlugin", "--gpu", "-r", "160", "90", "-s", "/Render/rendersettings", "-o", str(out_dir / "tx_run1.exr"), str(tx_scene)], env=tx_env, capture_output=True, text=True, timeout=120, check=False)
            r2 = subprocess.run([HUSK_EXE, "-R", "HdCyclesPlugin", "--gpu", "-r", "160", "90", "-s", "/Render/rendersettings", "-o", str(out_dir / "tx_run2.exr"), str(tx_scene)], env=tx_env, capture_output=True, text=True, timeout=120, check=False)
            ok_u, _, _ = render(tx_untex, out_dir / "tx_untex.exr", env, extra_args=["-s", "/Render/rendersettings"])
            tx_files = list(tx_cache_dir.glob("*.tx"))
            log1 = (r1.stdout or "") + "\n" + (r1.stderr or "")
            log2 = (r2.stdout or "") + "\n" + (r2.stderr or "")
            d_tx = oiio_diff_metrics(out_dir / "tx_run1.exr", out_dir / "tx_untex.exr") if (r1.returncode == 0 and ok_u) else {"rms_error": 0.0}
            miss_seen = "HDCYCLES_TX_CACHE event=miss" in log1
            hit_seen = "HDCYCLES_TX_CACHE event=hit" in log2 and "HDCYCLES_TX_CACHE event=miss" not in log2
            tx_ok = r1.returncode == 0 and r2.returncode == 0 and len(tx_files) >= 1 and miss_seen and hit_seen and d_tx["rms_error"] > 0.05
            checks.append({
                "name": "live_tx_cache_render_path",
                "status": "pass" if tx_ok else "fail",
                "tx_files_created": len(tx_files),
                "run1_miss_logged": miss_seen,
                "run2_hit_logged": hit_seen,
                "rms_vs_untextured": d_tx["rms_error"],
            })
            print(f"{'PASS' if tx_ok else 'FAIL'}: live_tx_cache_render_path tx={len(tx_files)} miss={miss_seen} hit={hit_seen} rms={d_tx['rms_error']:.6f}")

        # 17. ocio_viewport_vs_husk_parity (4-patch chart linear EXR -> sRGB vs reference display transform)
        chart_body = """#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{
    def Camera "Camera"
    {
        token projection = "orthographic"
        float horizontalAperture = 40
        float verticalAperture = 22.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0, 5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }
    def Scope "Looks"
    {
        def Material "P0"
        {
            token outputs:surface.connect = </World/Looks/P0/S.outputs:surface>
            def Shader "S"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0, 0, 0)
                color3f inputs:emissiveColor = (0.8, 0.1, 0.1)
                token outputs:surface
            }
        }
        def Material "P1"
        {
            token outputs:surface.connect = </World/Looks/P1/S.outputs:surface>
            def Shader "S"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0, 0, 0)
                color3f inputs:emissiveColor = (0.1, 0.7, 0.15)
                token outputs:surface
            }
        }
        def Material "P2"
        {
            token outputs:surface.connect = </World/Looks/P2/S.outputs:surface>
            def Shader "S"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0, 0, 0)
                color3f inputs:emissiveColor = (0.1, 0.25, 0.85)
                token outputs:surface
            }
        }
        def Material "P3"
        {
            token outputs:surface.connect = </World/Looks/P3/S.outputs:surface>
            def Shader "S"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0, 0, 0)
                color3f inputs:emissiveColor = (0.45, 0.45, 0.45)
                token outputs:surface
            }
        }
    }
    def Mesh "Q0" (prepend apiSchemas = ["MaterialBindingAPI"])
    {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-1.8, -0.9, 0), (-0.9, -0.9, 0), (-0.9, 0.9, 0), (-1.8, 0.9, 0)]
        rel material:binding = </World/Looks/P0>
        uniform token subdivisionScheme = "none"
    }
    def Mesh "Q1" (prepend apiSchemas = ["MaterialBindingAPI"])
    {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-0.9, -0.9, 0), (0.0, -0.9, 0), (0.0, 0.9, 0), (-0.9, 0.9, 0)]
        rel material:binding = </World/Looks/P1>
        uniform token subdivisionScheme = "none"
    }
    def Mesh "Q2" (prepend apiSchemas = ["MaterialBindingAPI"])
    {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(0.0, -0.9, 0), (0.9, -0.9, 0), (0.9, 0.9, 0), (0.0, 0.9, 0)]
        rel material:binding = </World/Looks/P2>
        uniform token subdivisionScheme = "none"
    }
    def Mesh "Q3" (prepend apiSchemas = ["MaterialBindingAPI"])
    {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(0.9, -0.9, 0), (1.8, -0.9, 0), (1.8, 0.9, 0), (0.9, 0.9, 0)]
        rel material:binding = </World/Looks/P3>
        uniform token subdivisionScheme = "none"
    }
    def DomeLight "ZeroEnv"
    {
        float inputs:intensity = 0.0
    }
}
def Scope "Render"
{
    def RenderSettings "rendersettings"
    {
        rel camera = </World/Camera>
        custom int cycles:samples = 8
    }
}
"""
        chart_scene = write_scene(scenes_dir / "ocio_chart.usda", chart_body)
        chart_exr = out_dir / "ocio_chart.exr"
        ok_ch, _, _ = render(chart_scene, chart_exr, env, extra_args=["-s", "/Render/rendersettings"])
        if ok_ch:
            expected_patches = [
                ("P0", "16x20+16+35", (0.8, 0.1, 0.1)),
                ("P1", "16x20+52+35", (0.1, 0.7, 0.15)),
                ("P2", "16x20+88+35", (0.1, 0.25, 0.85)),
                ("P3", "16x20+124+35", (0.45, 0.45, 0.45)),
            ]
            max_patch_delta = 0.0
            patch_deltas = {}
            for pname, cut_spec, exp_rgb in expected_patches:
                st = oiio_stats(chart_exr, cut=cut_spec)
                got = st.get("mean", [0.0, 0.0, 0.0])[:3]
                delta = max(abs(got[i] - exp_rgb[i]) for i in range(3)) if len(got) == 3 else 1.0
                patch_deltas[pname] = {"expected": list(exp_rgb), "measured": got, "max_channel_delta": round(delta, 5)}
                max_patch_delta = max(max_patch_delta, delta)
            ocio_ok = max_patch_delta < 0.02
            checks.append({
                "name": "ocio_husk_transform_parity",
                "status": "pass" if ocio_ok else "fail",
                "buffer_a_source": "husk_linear_exr",
                "buffer_b_source": "authored_scene_linear_emissive_chart",
                "max_patch_delta": round(max_patch_delta, 5),
                "max_allowed_delta": 0.02,
                "patches": patch_deltas,
            })
            print(f"{'PASS' if ocio_ok else 'FAIL'}: ocio_husk_transform_parity max_delta={max_patch_delta:.5f} (<0.02)")
        else:
            checks.append({"name": "ocio_husk_transform_parity", "status": "fail", "error": "render_failed"})

        # 18. cpu_bvh_parity (CPU BVH2 vs OptiX GPU reference on curves + lighting)
        cpu_env = env.copy()
        cpu_env["CYCLES_DEVICE"] = "CPU"
        cpu_scene = write_scene(
            scenes_dir / "cpu_bvh_parity.usda",
            build_curves_scene(0.04, True).replace(
                "custom int cycles:samples = 8",
                'custom int cycles:samples = 16\n        custom token cycles:device_type = "CPU"',
            ),
        )
        gpu_scene = write_scene(
            scenes_dir / "cpu_bvh_optix_ref.usda",
            build_curves_scene(0.04, True).replace(
                "custom int cycles:samples = 8",
                'custom int cycles:samples = 16\n        custom token cycles:device_type = "OPTIX"',
            ),
        )
        cpu_exr = out_dir / "cpu_bvh_parity.exr"
        gpu_exr = out_dir / "cpu_bvh_optix_ref.exr"
        ok_cpu, log_cpu, err_cpu = render(cpu_scene, cpu_exr, cpu_env, extra_args=["-s", "/Render/rendersettings"], use_gpu=False)
        ok_gpu, log_gpu, err_gpu = render(gpu_scene, gpu_exr, env, extra_args=["-s", "/Render/rendersettings"])
        if ok_cpu and ok_gpu:
            d_cpu = oiio_diff_metrics(cpu_exr, gpu_exr, out_dir / "cpu_bvh_diff.exr")
            st_cpu = oiio_stats(cpu_exr)
            non_black = bool(st_cpu.get("max")) and max(st_cpu["max"]) > 0.05
            cpu_ok = non_black and d_cpu["rms_error"] < 0.05
            checks.append({
                "name": "cpu_bvh_parity",
                "status": "pass" if cpu_ok else "fail",
                "bvh_mode": "cycles_bvh2_cpu",
                "rms_vs_optix": d_cpu["rms_error"],
                "max_rms": 0.05,
                "cpu_max": st_cpu.get("max"),
            })
            print(f"{'PASS' if cpu_ok else 'FAIL'}: cpu_bvh_parity rms_vs_optix={d_cpu['rms_error']:.6f} (<0.05)")
        else:
            checks.append({"name": "cpu_bvh_parity", "status": "fail", "error": f"{err_cpu} {err_gpu}".strip()})

        # 19. oidn_denoising (4-spp noisy Cornell-style scene with Houdini 21 bundled OIDN 2.2.2)
        def build_oidn_scene(use_denoise: bool) -> str:
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 26
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 1.0, 4.4)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "WallRed"
        {{
            token outputs:surface.connect = </World/Looks/WallRed/P.outputs:surface>
            def Shader "P"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.75, 0.12, 0.1)
                float inputs:roughness = 0.85
                token outputs:surface
            }}
        }}
        def Material "WallWhite"
        {{
            token outputs:surface.connect = </World/Looks/WallWhite/P.outputs:surface>
            def Shader "P"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.72, 0.72, 0.72)
                float inputs:roughness = 0.8
                token outputs:surface
            }}
        }}
        def Material "GlossyBall"
        {{
            token outputs:surface.connect = </World/Looks/GlossyBall/P.outputs:surface>
            def Shader "P"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.2, 0.45, 0.85)
                float inputs:roughness = 0.18
                token outputs:surface
            }}
        }}
    }}
    def Mesh "Floor" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-3, 0, -3), (3, 0, -3), (3, 0, 3), (-3, 0, 3)]
        rel material:binding = </World/Looks/WallWhite>
    }}
    def Mesh "LeftWall" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-2.2, 0, -3), (-2.2, 0, 3), (-2.2, 3.2, 3), (-2.2, 3.2, -3)]
        rel material:binding = </World/Looks/WallRed>
    }}
    def Sphere "Ball" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        double radius = 0.75
        double3 xformOp:translate = (0, 0.75, 0)
        uniform token[] xformOpOrder = ["xformOp:translate"]
        rel material:binding = </World/Looks/GlossyBall>
    }}
    def RectLight "AreaKey"
    {{
        float inputs:intensity = 180
        float inputs:width = 0.5
        float inputs:height = 0.5
        double3 xformOp:translate = (1.2, 2.4, 0.6)
        float3 xformOp:rotateXYZ = (-65, 25, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 4
        custom int cycles:max_bounces = 6
        custom bool cycles:use_denoising = {"true" if use_denoise else "false"}
        custom token cycles:denoiser = "OIDN"
    }}
}}
"""
        oidn_off_s = write_scene(scenes_dir / "oidn_off.usda", build_oidn_scene(False))
        oidn_on_s = write_scene(scenes_dir / "oidn_on.usda", build_oidn_scene(True))
        ok_oo, _, err_oo = render(oidn_off_s, out_dir / "oidn_off.exr", env, extra_args=["-s", "/Render/rendersettings"])
        ok_on, _, err_on = render(oidn_on_s, out_dir / "oidn_on.exr", env, extra_args=["-s", "/Render/rendersettings"])
        if ok_oo and ok_on:
            d_oidn = oiio_diff_metrics(out_dir / "oidn_on.exr", out_dir / "oidn_off.exr", out_dir / "oidn_diff.exr")
            st_off = oiio_stats(out_dir / "oidn_off.exr")
            st_on = oiio_stats(out_dir / "oidn_on.exr")
            sd_off = st_off.get("stddev", [0.0, 0.0, 0.0])[:3]
            sd_on = st_on.get("stddev", [0.0, 0.0, 0.0])[:3]
            sd_dropped = len(sd_off) == 3 and len(sd_on) == 3 and all(sd_on[i] < sd_off[i] for i in range(3))
            oidn_ok = d_oidn["rms_error"] > 0.01 and sd_dropped
            checks.append({
                "name": "oidn_denoising",
                "status": "pass" if oidn_ok else "fail",
                "rms_error": d_oidn["rms_error"],
                "min_rms": 0.01,
                "stddev_raw_rgb": sd_off,
                "stddev_denoised_rgb": sd_on,
            })
            print(f"{'PASS' if oidn_ok else 'FAIL'}: oidn_denoising rms={d_oidn['rms_error']:.6f} stddev_raw={sd_off} stddev_dn={sd_on}")
        else:
            checks.append({"name": "oidn_denoising", "status": "fail", "error": f"{err_oo} {err_on}".strip()})

        # 20. osl_live_shader (CPU OSL out-of-process compile cache miss/hit + param ablation + broken magenta fallback)
        osl_work = out_dir / "osl_live"
        osl_work.mkdir(parents=True, exist_ok=True)
        osl_cache_dir = osl_work / "cache"
        osl_cache_dir.mkdir(parents=True, exist_ok=True)
        for old in osl_cache_dir.glob("*"):
            old.unlink()
        good_osl = osl_work / "stripe_emit.osl"
        good_osl.write_text(
            'shader stripe_emit(float Freq = 6.0, output closure color CL = emission() * color(0, 1, 0))\n'
            '{\n'
            '    float s = sin(P[0] * Freq) > 0.0 ? 1.0 : 0.0;\n'
            '    CL = emission() * mix(color(0.05, 0.2, 0.9), color(0.95, 0.75, 0.05), s);\n'
            '}\n',
            encoding="utf-8",
        )
        broken_osl = osl_work / "broken_syntax.osl"
        broken_osl.write_text("shader broken( { INVALID SYNTAX !!!\n", encoding="utf-8")

        def build_osl_scene(osl_file: Path | None, freq_val: float = 6.0) -> str:
            if osl_file is None:
                mat_body = """token outputs:surface.connect = </World/Looks/M/P.outputs:surface>
            def Shader "P"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.3, 0.3, 0.3)
                token outputs:surface
            }"""
            else:
                p_str = osl_file.as_posix()
                mat_body = f"""token outputs:surface.connect = </World/Looks/M/O.outputs:CL>
            def Shader "O" {{
                uniform token info:id = "CyclesOSLShader"
                string inputs:filepath = "{p_str}"
                float inputs:Freq = {freq_val}
                token outputs:CL
            }}"""
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 24
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0, 3.0)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "M"
        {{
            {mat_body}
        }}
    }}
    def Mesh "Quad" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-1.8, -1.0, 0), (1.8, -1.0, 0), (1.8, 1.0, 0), (-1.8, 1.0, 0)]
        rel material:binding = </World/Looks/M>
    }}
    def DomeLight "ZeroEnv"
    {{
        float inputs:intensity = 0.0
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 4
        custom token cycles:device_type = "CPU"
    }}
}}
"""
        osl_env = env.copy()
        osl_env["CYCLES_DEVICE"] = "CPU"
        osl_env["CYCLES_USE_OSL"] = "1"
        osl_env["CYCLES_OSL_CACHE_DIR"] = str(osl_cache_dir)

        s_off = write_scene(scenes_dir / "osl_off.usda", build_osl_scene(None))
        s_on = write_scene(scenes_dir / "osl_on.usda", build_osl_scene(good_osl, 6.0))
        s_f2 = write_scene(scenes_dir / "osl_freq12.usda", build_osl_scene(good_osl, 12.0))
        s_brk = write_scene(scenes_dir / "osl_broken.usda", build_osl_scene(broken_osl, 6.0))

        def _render_with_log(sc: Path, exr: Path) -> tuple[bool, str]:
            if exr.exists():
                exr.unlink()
            cmd = [HUSK_EXE, "-R", "HdCyclesPlugin", "-r", "160", "90", "-s", "/Render/rendersettings", "-o", str(exr), str(sc)]
            p = subprocess.run(cmd, env=osl_env, capture_output=True, text=True, timeout=120, check=False)
            return (p.returncode == 0 and exr.is_file()), (p.stdout or "") + "\n" + (p.stderr or "")

        osl_env["CYCLES_OSL_PATH"] = str(good_osl.parent)
        ok_base, _ = _render_with_log(s_off, osl_work / "osl_off.exr")
        ok_r1, log_r1 = _render_with_log(s_on, osl_work / "osl_r1.exr")
        ok_r2, log_r2 = _render_with_log(s_on, osl_work / "osl_r2.exr")
        ok_f2, _ = _render_with_log(s_f2, osl_work / "osl_freq12.exr")
        ok_brk, log_brk = _render_with_log(s_brk, osl_work / "osl_broken.exr")
        discovered = build_osl_scene(good_osl, 6.0).replace("CyclesOSLShader", "cycles_osl_" + good_osl.stem)
        discovered = "\n".join(line for line in discovered.splitlines() if "inputs:filepath" not in line)
        disc_path = osl_work / "discovered.exr"
        ok_disc, disc_log = _render_with_log(write_scene(scenes_dir / "osl_discovered.usda", discovered), disc_path)
        disc_diff = oiio_diff_metrics(disc_path, osl_work / "osl_r1.exr") if ok_disc and ok_r1 else {}
        same = disc_diff.get("rms_reported") and disc_diff["rms_error"] < 0.001
        checks.append({"name": "osl_discovered_identifier",
                       "status": "pass" if same and "HDCYCLES_OSL_NODE event=loaded" in disc_log else "fail",
                       "diagnostic": disc_log[-500:]})
        oso_count = len(list(osl_cache_dir.glob("*.oso")))
        miss_r1 = "HDCYCLES_OSL_CACHE status=miss" in log_r1
        hit_r2 = "HDCYCLES_OSL_CACHE status=hit" in log_r2 and "status=miss" not in log_r2
        warn_brk = "HDCYCLES_OSL_FALLBACK" in log_brk
        st_brk = oiio_stats(osl_work / "osl_broken.exr", cut="20x20+70+35") if ok_brk else {}
        mag = st_brk.get("mean", [0.0, 0.0, 0.0])[:3]
        mag_ok = len(mag) == 3 and mag[0] > 0.5 and mag[1] < 0.05 and mag[2] > 0.5
        d_osl = oiio_diff_metrics(osl_work / "osl_r1.exr", osl_work / "osl_off.exr") if (ok_r1 and ok_base) else {"rms_error": 0.0}
        d_freq = oiio_diff_metrics(osl_work / "osl_r1.exr", osl_work / "osl_freq12.exr") if (ok_r1 and ok_f2) else {"rms_error": 0.0}
        osl_ok = ok_base and ok_r1 and ok_r2 and ok_f2 and ok_brk and oso_count >= 1 and miss_r1 and hit_r2 and warn_brk and mag_ok and d_osl["rms_error"] > 0.05 and d_freq["rms_error"] > 0.05
        checks.append({
            "name": "osl_live_shader",
            "status": "pass" if osl_ok else "fail",
            "oso_cached_files": oso_count,
            "run1_cache_miss": miss_r1,
            "run2_cache_hit": hit_r2,
            "rms_vs_clay": d_osl["rms_error"],
            "rms_freq_ablation": d_freq["rms_error"],
            "broken_fallback_warn": warn_brk,
            "broken_fallback_rgb": mag,
        })
        print(f"{'PASS' if osl_ok else 'FAIL'}: osl_live_shader oso={oso_count} miss={miss_r1} hit={hit_r2} rms={d_osl['rms_error']:.4f} freq_rms={d_freq['rms_error']:.4f} mag={mag} warn={warn_brk}")

        # 21. camera_panoramic_fisheye (perspective vs panoramic fisheye_equidistant)
        def build_cam_proj_scene(is_pano: bool) -> str:
            cam_attrs = (
                'custom token cycles:camera:type = "panoramic"\n        custom token cycles:camera:panorama_type = "fisheye_equidistant"\n        custom float cycles:camera:fisheye_fov = 220.0'
                if is_pano
                else 'custom token cycles:camera:type = "perspective"'
            )
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 24
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0, 3.5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
        {cam_attrs}
    }}
    def Scope "Looks"
    {{
        def Material "M"
        {{
            token outputs:surface.connect = </World/Looks/M/P.outputs:surface>
            def Shader "P"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.85, 0.3, 0.15)
                token outputs:surface
            }}
        }}
    }}
    def Mesh "Box" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = [{_mesh_cube_points(0.0, 0.0, 0.0, 0.85, 0.85, 0.85)}]
        rel material:binding = </World/Looks/M>
    }}
    def RectLight "Key"
    {{
        float inputs:intensity = 40.0
        float inputs:width = 2.0
        float inputs:height = 2.0
        double3 xformOp:translate = (-1.5, 2.0, 3.0)
        float3 xformOp:rotateXYZ = (-30, -25, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }}
    def DomeLight "Env"
    {{
        float inputs:intensity = 0.8
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 8
    }}
}}
"""
        cp_persp = write_scene(scenes_dir / "cam_persp.usda", build_cam_proj_scene(False))
        cp_pano = write_scene(scenes_dir / "cam_pano.usda", build_cam_proj_scene(True))
        ok_cp1, _, _ = render(cp_persp, out_dir / "cam_persp.exr", env, extra_args=["-s", "/Render/rendersettings"])
        ok_cp2, _, _ = render(cp_pano, out_dir / "cam_pano.exr", env, extra_args=["-s", "/Render/rendersettings"])
        if ok_cp1 and ok_cp2:
            st_cp1 = oiio_stats(out_dir / "cam_persp.exr")
            st_cp2 = oiio_stats(out_dir / "cam_pano.exr")
            rgb_ok = bool(st_cp1.get("max")) and max(st_cp1["max"][:3]) > 0.05 and bool(st_cp2.get("max")) and max(st_cp2["max"][:3]) > 0.05
            d_cp = oiio_diff_metrics(out_dir / "cam_pano.exr", out_dir / "cam_persp.exr", out_dir / "cam_pano_diff.exr")
            cp_ok = rgb_ok and d_cp["rms_error"] > 0.05
            checks.append({"name": "camera_panoramic_fisheye", "status": "pass" if cp_ok else "fail", "rms_error": d_cp["rms_error"], "min_rms": 0.05, "persp_max_rgb": st_cp1.get("max"), "pano_max_rgb": st_cp2.get("max")})
            print(f"{'PASS' if cp_ok else 'FAIL'}: camera_panoramic_fisheye rms={d_cp['rms_error']:.6f} rgb_ok={rgb_ok} (min=0.05)")
        else:
            checks.append({"name": "camera_panoramic_fisheye", "status": "fail", "error": "render_failed"})

        shapes = check_analytic_shapes(scenes_dir, out_dir, env)
        checks.append(shapes)
        print(f"{shapes['status'].upper()}: analytic_shapes {shapes.get('rgb')}")

        equisolid = check_equisolid_stage_scale(scenes_dir, out_dir, env)
        checks.append(equisolid)
        print(f"{equisolid['status'].upper()}: {equisolid['name']} rms={equisolid.get('rms_error')}")

        # 22. camera_rolling_shutter (moving vertical bar with rolling_shutter_type=top vs none)
        def build_rolling_scene(rs_type: str, rs_dur: float) -> str:
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    startTimeCode = 0
    endTimeCode = 2
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 24
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double shutter:open = -0.25
        double shutter:close = 0.25
        double3 xformOp:translate.timeSamples = {{
            0: (-1.4, 0, 5.0),
            1: (0.0, 0, 5.0),
            2: (1.4, 0, 5.0),
        }}
        uniform token[] xformOpOrder = ["xformOp:translate"]
        custom token cycles:camera:rolling_shutter_type = "{rs_type}"
        custom float cycles:camera:rolling_shutter_duration = {rs_dur}
    }}
    def Scope "Looks"
    {{
        def Material "M"
        {{
            token outputs:surface.connect = </World/Looks/M/P.outputs:surface>
            def Shader "P"
            {{
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:emissiveColor = (1.0, 1.0, 1.0)
                token outputs:surface
            }}
        }}
    }}
    def Mesh "Bar" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-0.25, -1.6, 0), (0.25, -1.6, 0), (0.25, 1.6, 0), (-0.25, 1.6, 0)]
        rel material:binding = </World/Looks/M>
    }}
    def DomeLight "ZeroEnv"
    {{
        float inputs:intensity = 0.0
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 16
    }}
}}
"""
        rs_off = write_scene(scenes_dir / "cam_rs_off.usda", build_rolling_scene("none", 0.0))
        rs_on = write_scene(scenes_dir / "cam_rs_on.usda", build_rolling_scene("top", 0.8))
        ok_rs1, _, _ = render(rs_off, out_dir / "cam_rs_off.exr", env, extra_args=["-s", "/Render/rendersettings", "-f", "1"])
        ok_rs2, _, _ = render(rs_on, out_dir / "cam_rs_on.exr", env, extra_args=["-s", "/Render/rendersettings", "-f", "1"])
        if ok_rs1 and ok_rs2:
            d_rs = oiio_diff_metrics(out_dir / "cam_rs_on.exr", out_dir / "cam_rs_off.exr", out_dir / "cam_rs_diff.exr")
            rs_ok = d_rs["rms_error"] > 0.02
            checks.append({"name": "camera_rolling_shutter", "status": "pass" if rs_ok else "fail", "rms_error": d_rs["rms_error"], "min_rms": 0.02})
            print(f"{'PASS' if rs_ok else 'FAIL'}: camera_rolling_shutter rms={d_rs['rms_error']:.6f} (min=0.02)")
        else:
            checks.append({"name": "camera_rolling_shutter", "status": "fail", "error": "render_failed"})

        # 23. vram_texture_budget: vary the texture target and observe the native GPU allocation.
        import struct as _struct, zlib as _zlib
        budget_tex = out_dir / "vram_checker_512.png"
        def _write_checker_png(path: Path, size: int = 512, cell: int = 4) -> None:
            raw = bytearray()
            for y in range(size):
                raw.append(0)
                cy = (y // cell) & 1
                for x in range(size):
                    v = 255 if (((x // cell) & 1) ^ cy) else 0
                    raw.extend((v, 255 - v, v, 255))
            def _chunk(tag: bytes, data: bytes) -> bytes:
                return _struct.pack(">I", len(data)) + tag + data + _struct.pack(">I", _zlib.crc32(tag + data) & 0xFFFFFFFF)
            ihdr = _struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", _zlib.compress(bytes(raw), 6)) + _chunk(b"IEND", b""))
        _write_checker_png(budget_tex, 512, 4)

        def build_texture_budget_scene(target_mb: int) -> str:
            tex_posix = budget_tex.resolve().as_posix()
            return f"""#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Y"
    renderSettingsPrimPath = "/Render/rendersettings"
)
def Xform "World"
{{
    def Camera "Camera"
    {{
        float focalLength = 24
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0, 2.2)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }}
    def Scope "Looks"
    {{
        def Material "M"
        {{
            token outputs:mtlx:surface.connect = </World/Looks/M/Surf.outputs:out>
            token outputs:surface.connect = </World/Looks/M/Surf.outputs:out>
            def Shader "Surf"
            {{
                uniform token info:id = "ND_standard_surface_surfaceshader"
                color3f inputs:base_color.connect = </World/Looks/M/Img.outputs:out>
                float inputs:base = 1.0
                float inputs:specular = 0.0
                token outputs:out
            }}
            def Shader "Img"
            {{
                uniform token info:id = "ND_image_color3"
                asset inputs:file = @{tex_posix}@
                color3f outputs:out
            }}
        }}
    }}
    def Mesh "Quad" (prepend apiSchemas = ["MaterialBindingAPI"])
    {{
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-1.6, -0.9, 0), (1.6, -0.9, 0), (1.6, 0.9, 0), (-1.6, 0.9, 0)]
        texCoord2f[] primvars:st = [(0, 0), (1, 0), (1, 1), (0, 1)] (interpolation = "vertex")
        rel material:binding = </World/Looks/M>
    }}
    def DomeLight "Env"
    {{
        float inputs:intensity = 1.5
    }}
}}
def Scope "Render"
{{
    def RenderSettings "rendersettings"
    {{
        rel camera = </World/Camera>
        custom int cycles:samples = 8
        custom int cycles:seed = 0
        custom bool cycles:out_of_core = true
        custom int cycles:vram_limit_mb = {target_mb}
    }}
}}
"""
        budget_env = env.copy()
        budget_env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
        budget_env["CYCLES_LOGGING"] = "1"
        budget_env["CYCLES_LOGGING_LEVEL"] = "debug"
        budget_env.pop("CYCLES_TX_CACHE_DIR", None)
        budget_env.pop("CYCLES_TX_CACHE_ENABLE", None)

        def run_texture_budget(label: str, target_mb: int, texture_limit: int) -> tuple[Path, dict]:
            stem = f"vram_texture_budget_{label}"
            scene_path = write_scene(scenes_dir / f"{stem}.usda", build_texture_budget_scene(target_mb))
            exr_path = out_dir / f"{stem}.exr"
            exr_path.unlink(missing_ok=True)
            proc = subprocess.run(
                [HUSK_EXE, "-R", "HdCyclesPlugin", "--gpu", "-r", "256", "144",
                 "-s", "/Render/rendersettings", "-o", str(exr_path), str(scene_path)],
                env=budget_env, capture_output=True, text=True, timeout=120, check=False,
            )
            log = proc.stdout + "\n" + proc.stderr
            log_path = out_dir / f"{stem}.log"
            log_path.write_text(log, encoding="utf-8")
            policy = (
                f"event=vram_policy target_mb={target_mb} texture_limit={texture_limit} "
                "auto_tile=0 host_fallback=backend_managed"
            )
            scales = re.findall(
                r"Scaling image .*?vram_checker_512\S* by a factor of ([\d.]+)\.", log,
            )
            texture_bytes = [
                int(size.replace(",", "")) for size in re.findall(
                    r"Buffer allocate: (?:tex|full)_image_byte4_\d+, ([\d,]+) bytes\.[^\r\n]* in device memory", log,
                )
            ]
            stats = oiio_stats(exr_path) if proc.returncode == 0 and exr_path.is_file() else {}
            max_rgb = stats.get("max", [])[:3]
            return exr_path, {
                "returncode": proc.returncode,
                "non_black": len(max_rgb) == 3 and max(max_rgb) > 0.05,
                "max_rgb": max_rgb,
                "policy_logged": policy in log,
                "checker_scale_factors": [float(scale) for scale in scales],
                "max_gpu_texture_payload_bytes": max(texture_bytes, default=0),
                "log": str(log_path),
            }

        off_exr, budget_off = run_texture_budget("native", 0, 0)
        on_exr, budget_on = run_texture_budget("limited", 256, 64)
        has_beauties = budget_off["non_black"] and budget_on["non_black"]
        diff = oiio_diff_metrics(on_exr, off_exr, out_dir / "vram_texture_budget_diff.exr") if has_beauties else {"rms_error": 0.0}
        payload_on = budget_on["max_gpu_texture_payload_bytes"]
        payload_off = budget_off["max_gpu_texture_payload_bytes"]
        budget_ok = (
            has_beauties and budget_on["policy_logged"] and budget_off["policy_logged"]
            and 0.125 in budget_on["checker_scale_factors"] and not budget_off["checker_scale_factors"]
            and payload_on > 0 and payload_on * 64 == payload_off
            and diff["rms_error"] > 0.005
        )
        checks.append({
            "name": "vram_texture_budget",
            "status": "pass" if budget_ok else "fail",
            "native": budget_off,
            "limited": budget_on,
            "rms_limited_vs_native": diff["rms_error"],
            "min_rms": 0.005,
        })
        print(f"{'PASS' if budget_ok else 'FAIL'}: vram_texture_budget "
              f"non_black={has_beauties} bytes={payload_on}/{payload_off} "
              f"rms={diff['rms_error']:.6f} (min=0.005)")

        # --- Phase 1 (v0.3.0) Causal Checks ---
        g2_scenes = repo_root / "tests" / "usd_scenes" / "gate2_ablations"

        # light_linking_isolation: SphereB drops near zero while SphereA stays lit
        ll_off_exr = out_dir / "light_link_off.exr"
        ll_on_exr = out_dir / "light_link_on.exr"
        ll_ok0, ll_ms0, ll_err0 = render(g2_scenes / "light_link_off.usda", ll_off_exr, env, extra_args=["-s", "/Render/rendersettings"])
        ll_ok1, ll_ms1, ll_err1 = render(g2_scenes / "light_link_on.usda", ll_on_exr, env, extra_args=["-s", "/Render/rendersettings"])
        ll_diff = oiio_diff_metrics(ll_on_exr, ll_off_exr, out_dir / "light_link_diff.exr") if (ll_ok0 and ll_ok1) else {"rms_error": 0.0}
        ll_left_on = oiio_stats(ll_on_exr, cut="80x90+0+0") if ll_ok1 else {}
        ll_right_on = oiio_stats(ll_on_exr, cut="80x90+80+0") if ll_ok1 else {}
        ll_right_off = oiio_stats(ll_off_exr, cut="80x90+80+0") if ll_ok0 else {}
        ll_left_mean_on = sum(ll_left_on.get("mean", [0.0])[:3]) / 3.0 if ll_left_on.get("mean") else 0.0
        ll_right_mean_on = sum(ll_right_on.get("mean", [0.0])[:3]) / 3.0 if ll_right_on.get("mean") else 1.0
        ll_right_mean_off = sum(ll_right_off.get("mean", [0.0])[:3]) / 3.0 if ll_right_off.get("mean") else 0.0
        ll_pass = (
            ll_ok0 and ll_ok1 and ll_diff["rms_error"] > 0.05
            and ll_right_mean_off > 0.05 and ll_right_mean_on < 0.01
            and ll_left_mean_on > 0.02
        )
        checks.append({
            "name": "light_linking_isolation",
            "status": "pass" if ll_pass else "fail",
            "elapsed_ms": ll_ms0 + ll_ms1,
            "rms_error": ll_diff["rms_error"],
            "left_mean_on": round(ll_left_mean_on, 6),
            "right_mean_off": round(ll_right_mean_off, 6),
            "right_mean_on": round(ll_right_mean_on, 6),
            "error": f"{ll_err0} {ll_err1}".strip(),
        })
        print(f"{'PASS' if ll_pass else 'FAIL'}: light_linking_isolation rms={ll_diff['rms_error']:.6f} "
              f"left_on={ll_left_mean_on:.4f} right_off={ll_right_mean_off:.4f} right_on={ll_right_mean_on:.4f}")

        # light_material_procedural: procedural checker light shader vs plain white light
        run_ablation(
            "light_material_procedural",
            g2_scenes / "light_material_on.usda",
            g2_scenes / "light_material_off.usda",
            min_rms=0.05,
            extra_args=["-s", "/Render/rendersettings"],
        )

        # lpe_karma_syntax: verify all 4 Karma LPE / lightgroup subimages non-zero and distinct
        lpe_exr = out_dir / "lpe_diffuse_vs_glossy.exr"
        lpe_ok, lpe_ms, lpe_err = render(g2_scenes / "lpe_diffuse_vs_glossy.usda", lpe_exr, env, use_gpu=False, extra_args=["-s", "/Render/rendersettings"])
        lpe_subimages = {}
        lpe_pair_rms = {}
        if lpe_ok and lpe_exr.is_file():
            py_lpe = f"""
import json, OpenImageIO as oiio, numpy as np
inp = oiio.ImageInput.open(r"{lpe_exr}")
subs = {{}}
arrs = {{}}
idx = 0
while inp.seek_subimage(idx, 0):
    spec = inp.spec()
    name = spec.get_string_attribute("name", f"subimage_{{idx}}")
    px = np.array(inp.read_image(oiio.FLOAT), dtype=np.float32)
    subs[name] = {{"mean": float(px.mean()), "max": float(px.max())}}
    arrs[name] = px.reshape(spec.height, spec.width, spec.nchannels)[..., :3]
    idx += 1
inp.close()
def _rms(a, b): return float(np.sqrt(np.mean((a - b) ** 2)))
pairs = {{}}
if "lpe_diffuse" in arrs and "lpe_glossy" in arrs:
    pairs["diffuse_vs_glossy"] = _rms(arrs["lpe_diffuse"], arrs["lpe_glossy"])
if "lpe_key_lg" in arrs and "lpe_fill_lg" in arrs:
    pairs["key_vs_fill_lg"] = _rms(arrs["lpe_key_lg"], arrs["lpe_fill_lg"])
print(json.dumps({{"subimages": subs, "pair_rms": pairs}}))
"""
            hython_exe = Path(HUSK_EXE).parent / "hython.exe"
            lpe_proc = subprocess.run([str(hython_exe), "-c", py_lpe], capture_output=True, text=True, timeout=60, check=False)
            if lpe_proc.returncode == 0 and lpe_proc.stdout.strip():
                lpe_data = json.loads(lpe_proc.stdout.strip().splitlines()[-1])
                lpe_subimages = lpe_data.get("subimages", {})
                lpe_pair_rms = lpe_data.get("pair_rms", {})
        req_lpe = ("lpe_diffuse", "lpe_glossy", "lpe_key_lg", "lpe_fill_lg")
        lpe_pass = (
            lpe_ok
            and all(lpe_subimages.get(k, {}).get("mean", 0.0) > 0.01 for k in req_lpe)
            and lpe_pair_rms.get("diffuse_vs_glossy", 0.0) > 0.02
            and lpe_pair_rms.get("key_vs_fill_lg", 0.0) > 0.02
        )
        checks.append({
            "name": "lpe_karma_syntax",
            "status": "pass" if lpe_pass else "fail",
            "elapsed_ms": lpe_ms,
            "subimages": lpe_subimages,
            "pair_rms": lpe_pair_rms,
            "error": lpe_err,
        })
        print(f"{'PASS' if lpe_pass else 'FAIL'}: lpe_karma_syntax pair_rms={lpe_pair_rms}")

        # openpbr12_haze_emission: OpenPBR 1.2 haze/retroreflectivity/emission_weight ablation
        run_ablation(
            "openpbr12_haze_emission",
            g2_scenes / "openpbr12_haze_emission.usda",
            g2_scenes / "openpbr12_base.usda",
            min_rms=0.05,
            extra_args=["-s", "/Render/rendersettings"],
        )

        # --- Phase 2 (v0.4.0) Causal Checks ---
        run_ablation(
            "gltf_pbr_ablation",
            g2_scenes / "gltf_pbr_metal.usda",
            g2_scenes / "gltf_pbr_dielectric.usda",
            min_rms=0.05,
            extra_args=["-s", "/Render/rendersettings"],
        )
        run_ablation(
            "vex_principled_ablation",
            g2_scenes / "vex_principled_red.usda",
            g2_scenes / "vex_principled_blue.usda",
            min_rms=0.05,
            extra_args=["-s", "/Render/rendersettings"],
        )
        run_ablation(
            "kma_hair_ablation",
            g2_scenes / "kma_hair_blonde.usda",
            g2_scenes / "kma_hair_dark.usda",
            min_rms=0.05,
            extra_args=["-s", "/Render/rendersettings"],
        )

        # multi_instancer_shared_proto: verify cross-PointInstancer prototype reuse
        mi_exr = out_dir / "multi_instancer_shared_proto.exr"
        mi_log = out_dir / "multi_instancer_shared_proto.log"
        mi_env = dict(env)
        mi_env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
        mi_ok, mi_ms, mi_err = render(
            g2_scenes / "multi_instancer_shared_proto.usda",
            mi_exr,
            mi_env,
            extra_args=["-s", "/Render/rendersettings"],
            log_path=mi_log,
        )
        mi_stats = oiio_stats(mi_exr) if mi_ok and mi_exr.is_file() else {}
        mi_max = mi_stats.get("max", [])[:3]
        mi_log_text = mi_log.read_text(encoding="utf-8", errors="replace") if mi_log.is_file() else ""
        mi_reused = "HDCYCLES_INSTANCER_DIAG event=shared_prototype_reused" in mi_log_text
        mi_non_black = len(mi_max) == 3 and max(mi_max) > 0.1
        mi_pass = mi_ok and mi_non_black and mi_reused
        checks.append({
            "name": "multi_instancer_shared_proto",
            "status": "pass" if mi_pass else "fail",
            "elapsed_ms": mi_ms,
            "non_black": mi_non_black,
            "max_rgb": mi_max,
            "shared_prototype_reused": mi_reused,
            "log": str(mi_log),
            "error": mi_err,
        })
        print(f"{'PASS' if mi_pass else 'FAIL'}: multi_instancer_shared_proto "
              f"non_black={mi_non_black} reused={mi_reused} max={mi_max}")

        # embree_cpu_bvh: static no-SYCL Embree 4 CPU BVH vs OptiX reference
        emb_cpu_env = dict(env)
        emb_cpu_env["CYCLES_DEVICE"] = "CPU"
        emb_cpu_env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
        emb_optix_env = dict(env)
        emb_optix_env["CYCLES_DEVICE"] = gpu_backend()
        emb_optix_env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
        emb_scene_results = {}
        emb_all_ok = True
        for emb_name in ("bounces_8.usda", "curves_thick.usda"):
            emb_scene = g2_scenes / emb_name
            emb_cpu_exr = out_dir / f"embree_cpu_{emb_scene.stem}.exr"
            emb_optix_exr = out_dir / f"embree_optix_{emb_scene.stem}.exr"
            emb_cpu_log = out_dir / f"embree_cpu_{emb_scene.stem}.log"
            c_ok, c_ms, c_err = render(
                emb_scene, emb_cpu_exr, emb_cpu_env,
                extra_args=["-s", "/Render/rendersettings"],
                use_gpu=False, log_path=emb_cpu_log,
            )
            o_ok, o_ms, o_err = render(
                emb_scene, emb_optix_exr, emb_optix_env,
                extra_args=["-s", "/Render/rendersettings"],
                use_gpu=True,
            )
            c_log_text = emb_cpu_log.read_text(encoding="utf-8", errors="replace") if emb_cpu_log.is_file() else ""
            c_embree_active = "embree_mask=1 embree_compiled=1" in c_log_text
            c_stats = oiio_stats(emb_cpu_exr) if c_ok and emb_cpu_exr.is_file() else {}
            c_max = c_stats.get("max", [])[:3]
            c_non_black = len(c_max) == 3 and max(c_max) > 0.1
            c_diff = oiio_diff_metrics(emb_cpu_exr, emb_optix_exr) if (c_ok and o_ok) else {"rms_error": 1.0}
            c_rms = c_diff.get("rms_error", 1.0)
            s_ok = c_ok and o_ok and c_embree_active and c_non_black and c_rms < 0.05
            emb_all_ok = emb_all_ok and s_ok
            emb_scene_results[emb_name] = {
                "status": "pass" if s_ok else "fail",
                "cpu_ms": c_ms,
                "optix_ms": o_ms,
                "embree_active": c_embree_active,
                "non_black": c_non_black,
                "max_rgb": c_max,
                "rms_vs_optix": c_rms,
                "error": c_err or o_err,
            }
        checks.append({
            "name": "embree_cpu_bvh",
            "status": "pass" if emb_all_ok else "fail",
            "scenes": emb_scene_results,
        })
        print(f"{'PASS' if emb_all_ok else 'FAIL'}: embree_cpu_bvh scenes={emb_scene_results}")

        # karma_vs_cycles_mtlx_parity: side-by-side BRAY_HdKarma vs Cycles OptiX
        from karma_mtlx_parity import run_karma_mtlx_parity
        kp_res = run_karma_mtlx_parity(args.package_dir, out_dir / "karma_mtlx_parity")
        checks.append(kp_res)
        kp_rms = {k: v.get("rms_vs_karma") for k, v in kp_res.get("shaders", {}).items()}
        print(f"{'PASS' if kp_res['status'] == 'pass' else 'FAIL'}: karma_vs_cycles_mtlx_parity rms={kp_rms}")

        from artist_contracts import run_contracts
        checks.extend(run_contracts(sys.modules[__name__], out_dir / "artist", env))

    failed = [c for c in checks if c["status"] != "pass"]
    report = {
        "gate": "gate_2_causal_ablations",
        "status": "pass" if not failed else "fail",
        "skipped_count": 0,
        "total_checks": len(checks),
        "passed_checks": len(checks) - len(failed),
        "checks": checks,
    }
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0 if not failed else 1


if __name__ == "__main__":
    from gate_identity import run_identified_gate
    raise SystemExit(run_identified_gate(main, "gate_2.json"))
