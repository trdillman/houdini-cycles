# SPDX-License-Identifier: Apache-2.0
"""Pixel contracts for artist-authored USD, run by Gate 2 on the staged delegate."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess


def run_contracts(gate, output: Path, env: dict[str, str]) -> list[dict]:
    source = Path(__file__).resolve().parents[1] / "usd_scenes" / "artist_contracts"
    output.mkdir(parents=True, exist_ok=True)
    env = dict(env, CYCLES_DEVICE="CPU", CYCLES_TX_CACHE_ENABLE="0",
               CYCLES_TX_CACHE_DIR=str(output / "disabled_tx"))
    for name, color in {"emit": "0.8,0.4,0.2", "orm": "0,1,0", "nflat": "0.5,0.5,1"}.items():
        subprocess.run([gate.OIIO_EXE, "--pattern", f"constant:color={color}", "16x16", "3",
                        "-o", str(output / f"{name}.exr")], check=True, env=env)

    def body(name: str) -> str:
        return (source / f"{name}.usda").read_text(encoding="utf-8")

    checks = []
    def check(name: str, ok: bool, **detail) -> None:
        checks.append(dict(name=name, status="pass" if ok else "fail", **detail))
        print(checks[-1]["status"], name, detail, flush=True)

    def image(name: str, text: str | None = None) -> list[float]:
        scene = output / f"{name}.usda"
        scene.write_text(text or body(name), encoding="utf-8")
        log = scene.with_suffix(".log")
        exr = scene.with_suffix(".exr")
        ok, _, error = gate.render(scene, exr, env, use_gpu=False, log_path=log)
        messages = log.read_text(encoding="utf-8", errors="replace")
        if not ok or "HDCYCLES_MATERIAL_REJECTED" in messages or "HDCYCLES_TX_CACHE event=" in messages:
            check("render_" + name, False, error=error, log=str(log))
            return [float("-1")] * 4
        stats = gate.oiio_stats(exr)
        if len(stats.get("mean", [])) != 4 or stats["finite"] != 160 * 90 * 4:
            check("finite_" + name, False, stats=stats)
            return [-1.0] * 4
        return stats["mean"]

    def compare(name: str, a: str, b: str, low: float, high: float) -> None:
        files = [output / f"{s}.exr" for s in (a, b)]
        if all(f.is_file() for f in files):
            metrics = gate.oiio_diff_metrics(*files)
            check(name, metrics["rms_reported"] and low <= metrics["rms_error"] <= high, **metrics)
        else:
            check(name, False, error="missing render")

    for name, text in [("glossy", body("nat_diffuse").replace("diffuse_bsdf", "glossy_bsdf")),
                       ("noise", body("noise"))]:
        rgb = image(name, text)[:3]
        check("native_" + name, max(rgb) > 0.01, rgb=rgb)
    for name, expected in [("emit_tex", (0.8, 0.4, 0.2)), ("z_mx_emit", (0.2, 0.6, 0.9)),
                           ("q_red_mtlx_green_preview", (0.8, 0, 0)), ("inst_red", (1, 0, 0))]:
        rgb = image(name)[:3]
        check("artist_" + name, max(abs(a-b) for a, b in zip(rgb, expected)) < 0.01, rgb=rgb)
    # The mirror shows the dome along +Z. Red is image u, green is image v from the bottom.
    subprocess.run([gate.OIIO_EXE, "--pattern",
                    "fill:topleft=0,1,0.25:topright=1,1,0.25:bottomleft=0,0,0.25:bottomright=1,0,0.25",
                    "512x256", "3", "-d", "float", "-o", str(output / "direction.exr")], check=True, env=env)
    dome = body("dome_direction")
    for name, text, expected in [
            ("dome_centre", dome, (0.5, 0.5)),
            ("dome_yaw", dome.replace("(0, 0, 0)", "(0, 60, 0)"), (0.5 + 60 / 360, 0.5)),
            ("dome_pitch", dome.replace("(0, 0, 0)", "(40, 0, 0)"), (0.5, 0.5 + 40 / 180)),
            ("dome_pole_z", dome.replace('def DomeLight "Env"', 'def DomeLight_1 "Env"').replace(
                "(0, 0, 0)", "(0, 40, 0)").replace("float inputs:intensity",
                'uniform token poleAxis = "Z"\n        float inputs:intensity'), (0.75, 0.5 + 50 / 180))]:
        rgb = image(name, text)[:3]
        check(name, max(abs(a - b) for a, b in zip(rgb, expected)) < 0.01, rgb=rgb)
    image("chan_r")
    image("chan_g", body("chan_r").replace("Img.outputs:r>", "Img.outputs:g>"))
    compare("orm_channels", "chan_r", "chan_g", 0.01, 1.0)
    image("nrm_fv_tilt")
    image("nrm_vertex", body("nrm_fv_tilt").replace('"faceVarying"', '"vertex"'))
    compare("corner_normal_matches_vertex", "nrm_fv_tilt", "nrm_vertex", 0, 0.001)
    image("nrm_flat", body("nrm_fv_tilt").replace("(0.8,0,0.6)", "(0,0,1)"))
    compare("corner_normal_changes_light", "nrm_fv_tilt", "nrm_flat", 0.1, 2)
    normal = body("y_n_flat").replace('asset inputs:texture:file = @./sky.exr@', '').replace(
        'token inputs:texture:format = "latlong"', '').replace('def DomeLight "Env"', 'def DistantLight "Env"')
    image("tangent_flat", normal)
    image("tangent_none", normal.replace("normal3f inputs:normal.connect = </World/M/Img.outputs:rgb>", ""))
    compare("neutral_tangent_map", "tangent_flat", "tangent_none", 0, 0.005)
    alpha = image("x_hole1")[3]
    check("subdivision_hole", 0.45 < alpha < 0.55, alpha=alpha)
    curve = body("z_w_varying")
    alpha = image("bezier", curve)[3]
    check("varying_width_visible", 0.04 < alpha < 0.5, alpha=alpha)
    # husk returns a cropped EXR with the original display window. Read
    # the actual integer rectangle because NDC edges round outwards.
    scene = gate.write_scene(output / "crop.usda", curve.replace(
        "rel camera =", "uniform float4 dataWindowNDC = (0.2,0.2,0.7,0.6)\n        rel camera ="))
    cropped = output / "crop.exr"
    ok, _, error = gate.render(scene, cropped, env, use_gpu=False)
    info = subprocess.run([gate.OIIO_EXE, "--info", "-v", str(cropped)],
                          capture_output=True, text=True).stdout if ok else ""
    position = re.search(r"pixel data origin: x=(\d+), y=(\d+)", info)
    size = re.search(r":\s+(\d+) x\s+(\d+),", info)
    if position and size and position[1] == "32" and size[1] == "80" and int(size[2]) in (36, 37):
        rect = f"{size[1]}x{size[2]}+{position[1]}+{position[2]}"
        subprocess.run([gate.OIIO_EXE, str(output / "bezier.exr"), "--crop", rect,
                        "-o", str(output / "reference_crop.exr")], check=True)
        compare("asymmetric_crop", "reference_crop", "crop", 0, 0.005)
    else:
        check("asymmetric_crop", False, error=error or info[:500])

    image("vertex", curve.replace('[0.3,0.3] (interpolation = "varying")',
                                  '[0.3,0.3,0.3,0.3] (interpolation = "vertex")'))
    compare("varying_width_matches_vertex", "bezier", "vertex", 0, 0.003)
    for basis in ("bspline", "catmullRom"):
        image(basis, curve.replace('"bezier"', f'"{basis}"'))
        compare("curve_" + basis, basis, "bezier", 0.02, 1)
    compare("curve_cubic_bases", "bspline", "catmullRom", 0.02, 1)
    metallic = "float inputs:metallic.connect = </World/M/Img.outputs:r>"
    for value, channel in enumerate(("r", "g")):
        image("metal_" + channel, body("chan_r").replace(metallic, f"float inputs:metallic = {value}"))
        compare("packed_" + channel, "chan_" + channel, "metal_" + channel, 0, 0.001)
    scalar = body("chan_r").replace("Img.outputs:r>", "Read.outputs:result>").replace(
        "rel material:binding", 'float[] primvars:mask = [0,0,0,0] (interpolation = "vertex")\n        rel material:binding'
    ).replace('def Shader "Img"', """def Shader "Read" {
            uniform token info:id = "UsdPrimvarReader_float"
            string inputs:varname = "mask"
            float outputs:result
        }
        def Shader "Img" """)
    image("read_scalar", scalar)
    compare("scalar_primvar", "read_scalar", "metal_r", 0, 0.001)

    mx = body("z_mx_emit")
    opaque = mx.replace("inputs:emission = 1", "inputs:emission = 0").replace("inputs:intensity = 0", "inputs:intensity = 1")
    image("opaque", opaque)
    image("glass", opaque.replace("float inputs:emission =", "float inputs:transmission = 1\n            float inputs:emission ="))
    compare("mtlx_transmission", "glass", "opaque", 0.05, 2)
    mix = mx.replace("inputs:emission_color = (0.2,0.6,0.9)", "inputs:emission_color.connect = </World/M/Mix.outputs:out>").replace(
        'def Shader "S"', """def Shader "Mix" {
            uniform token info:id = "ND_mix_color3"
            color3f inputs:bg = (1,0,0)
            color3f inputs:fg = (0,0,1)
            float inputs:mix = 0.25
            color3f outputs:out
        }
        def Shader "S" """)
    rgb = image("mx_mix", mix)[:3]
    check("mtlx_mix", abs(rgb[0]-0.75) < 0.01 and abs(rgb[2]-0.25) < 0.01, rgb=rgb)

    mask = mx.replace("float inputs:emission = 1", "float inputs:emission.connect = </World/M/Mask.outputs:out>").replace(
        'def Shader "S"', """def Shader "Mask" {
            uniform token info:id = "ND_image_float"
            asset inputs:file = @./mask.exr@
            float outputs:out
        }
        def Shader "S" """)
    subprocess.run([gate.OIIO_EXE, "--pattern", "constant:color=0.5", "16x16", "1",
                    "-o", str(output / "mask.exr")], check=True, env=env)
    rgb = image("mx_image", mask)[:3]
    check("mtlx_image_float", max(abs(a-b) for a,b in zip(rgb, (0.1,0.3,0.45))) < 0.01, rgb=rgb)
    mapped = opaque.replace('def Shader "S"', """def Shader "N" {
            uniform token info:id = "ND_normalmap"
            vector3f inputs:in = (0.9,0.5,0.8)
            vector3f outputs:out
        }
        def Shader "S" """).replace("float inputs:emission =", "vector3f inputs:normal.connect = </World/M/N.outputs:out>\n            float inputs:emission =")
    mapped = mapped.replace('def DomeLight', 'def DistantLight').replace(
        'float inputs:intensity = 1', 'float inputs:intensity = 3\n        bool inputs:normalize = true\n        float inputs:angle = 0.5')
    image("mx_tilt", mapped)
    image("mx_flat", mapped.replace("(0.9,0.5,0.8)", "(0.5,0.5,1)"))
    compare("mtlx_normalmap", "mx_tilt", "mx_flat", 0.01, 2)

    proto = body("inst_red")
    section = proto[proto.index('    def PointInstancer'):proto.index('    def DomeLight')]
    pair = section.replace("[(-0.8,0,0),(0.8,0,0)]", "[(-0.8,0,0)]").replace("[0,0]", "[0]")
    other = pair.replace('"I"', '"J"').replace("/I/", "/J/").replace("[(-0.8,0,0)]", "[(0.8,0,0)]")
    env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
    rgb = image("separate", proto.replace(section, pair + other.replace("[(1,0,0)]", "[(0,0,1)]")))[:3]
    log = (output / "separate.log").read_text(errors="replace")
    check("prototype_attribute_isolation", "shared_prototype_reused" not in log and
          abs(rgb[0]-0.5) < 0.02 and abs(rgb[2]-0.5) < 0.02, rgb=rgb)

    start = curve.index("    def BasisCurves")
    end = curve.index("    def Material")
    strand = curve[start:end].replace("0.8,0)", "0,0)").replace("-0.6,0)", "0,0)")

    def hair_instance(name: str, y: float, width: float) -> str:
        hair = strand.replace("[0.3,0.3]", f"[{width},{width}]")
        return f"""    def PointInstancer "{name}" {{
        point3f[] positions = [(0,{y},0)]
        int[] protoIndices = [0]
        rel prototypes = </World/{name}/Prototypes/C>
        def Scope "Prototypes" {{
{hair}
        }}
    }}
"""

    image("radii", curve[:start] + hair_instance("A", 0.32, 0.3) +
          hair_instance("B", -0.32, 0.08) + curve[end:])
    coverage = [gate.oiio_stats(output / "radii.exr", f"160x45+0+{y}")["mean"][3] for y in (0, 45)]
    log = (output / "radii.log").read_text(errors="replace")
    check("prototype_width_isolation", "shared_prototype_reused" not in log and
          0.1 < coverage[1] < 0.17 and 3.5 < coverage[0] / coverage[1] < 4.0, coverage=coverage)

    for kind in ("curve", "point"):
        env[f"HDCYCLES_{kind.upper()}_MOTION_DIAGNOSTICS"] = "1"
        moving = curve.replace("float focalLength", "double shutter:open = 0.1\n        double shutter:close = 0.4\n        float focalLength")
        moving = re.sub(r"point3f\[\] points = .*", """point3f[] points.timeSamples = {
            0: [(-0.8,-0.4,0),(-0.8,-0.15,0),(-0.8,0.15,0),(-0.8,0.4,0)],
            1: [(0,-0.4,0),(0,-0.15,0),(0,0.15,0),(0,0.4,0)],
            2: [(0.8,-0.4,0),(0.8,-0.15,0),(0.8,0.15,0),(0.8,0.4,0)]
        }""", moving)
        if kind == "point":
            moving = moving.replace("def BasisCurves", "def Points").replace(
                '[0.3,0.3] (interpolation = "varying")', '[0.3,0.3,0.3,0.3] (interpolation = "vertex")')
        image(kind, moving)
        log = (output / f"{kind}.log").read_text(errors="replace")
        check(kind + "_shutter", f"HDCYCLES_{kind.upper()}_MOTION " in log and "open=0.1 close=0.4" in log)
    return checks
