#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render the 6 reproducible 1280x720 Cycles for Houdini showcase PNGs and write gallery/BENCHMARKS.md.

Uses `husk` + `hoiiotool` (OCIO/sRGB 8-bit PNG) and measures wall-clock render
time (`elapsed_s`) plus peak per-process Windows WDDM PDH dedicated VRAM when
`tests/e2e_viewport/vram_tracker.py` is available.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HUSK = r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\husk.exe"
DEFAULT_HOIIOTOOL = r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hoiiotool.exe"
DEFAULT_OCIO_CONFIG = (
    r"C:\Program Files\Side Effects Software\Houdini 21.0.440"
    r"\packages\ocio\houdini-config-v2.1.0_aces-v1.3_ocio-v2.3.ocio"
)


@dataclass(frozen=True)
class GalleryScene:
    output_png: str
    title: str
    feature: str
    scene_rel: str
    settings_prim: str | None = "/Render/rendersettings"


GALLERY_SCENES: tuple[GalleryScene, ...] = (
    GalleryScene(
        output_png="01_multi_instancer.png",
        title="Multi-Instancer (Shared Prototype)",
        feature="Nested/shared-prototype USD PointInstancer instancing",
        scene_rel="tests/usd_scenes/gate2_ablations/multi_instancer_shared_proto.usda",
        settings_prim="/Render/rendersettings",
    ),
    GalleryScene(
        output_png="02_openvdb_volume.png",
        title="OpenVDB Variable-Density Volume",
        feature="Heterogeneous OpenVDB volume density & inside/outside scattering",
        scene_rel="tests/usd_scenes/alpha_volumes/ia_alpha_vol_017_variable_density_inside_outside_witness.usda",
        settings_prim=None,
    ),
    GalleryScene(
        output_png="03_kma_hair.png",
        title="Karma Hair (Blonde)",
        feature="`kma_hair` / Principled Hair BSDF translation on curves",
        scene_rel="tests/usd_scenes/gate2_ablations/kma_hair_blonde.usda",
        settings_prim="/Render/rendersettings",
    ),
    GalleryScene(
        output_png="04_openpbr12_lookdev.png",
        title="OpenPBR 1.2 Lookdev (Haze & Emission)",
        feature="OpenPBR 1.2 dielectric/haze and emissive surface shading",
        scene_rel="tests/usd_scenes/gate2_ablations/openpbr12_haze_emission.usda",
        settings_prim="/Render/rendersettings",
    ),
    GalleryScene(
        output_png="05_light_material_procedural.png",
        title="Procedural Light Material",
        feature="Area/mesh light shader graphs with procedural emission",
        scene_rel="tests/usd_scenes/gate2_ablations/light_material_on.usda",
        settings_prim="/Render/rendersettings",
    ),
    GalleryScene(
        output_png="06_lpe_diffuse_glossy.png",
        title="LPE Diffuse & Glossy AOVs",
        feature="Light Path Expressions (`lpe_diffuse`, `lpe_glossy`, light groups)",
        scene_rel="tests/usd_scenes/gate2_ablations/lpe_diffuse_vs_glossy.usda",
        settings_prim="/Render/rendersettings",
    ),
)


def _load_vram_sampler():
    tracker_dir = REPO_ROOT / "tests" / "e2e_viewport"
    if not (tracker_dir / "vram_tracker.py").is_file() or os.name != "nt":
        return None
    try:
        sys.path.insert(0, str(tracker_dir))
        from vram_tracker import sample_pid_tree  # type: ignore[import-not-found]
        return sample_pid_tree
    except Exception:
        return None


def _resolve_tool(explicit: str, fallback_name: str) -> str:
    if explicit and Path(explicit).is_file():
        return explicit
    found = shutil.which(fallback_name)
    if found:
        return found
    return explicit


def _detect_gpu_name() -> str:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass
    return "Unknown GPU"


def _make_render_env(package_dir: Path | None, temp_prefs: Path, device: str = "OPTIX") -> dict[str, str]:
    env = os.environ.copy()
    env["HOUDINI_USER_PREF_DIR"] = str(temp_prefs)
    env["CYCLES_DEVICE"] = device
    if package_dir is not None and package_dir.exists():
        # Point HOUDINI_PACKAGE_DIR at the directory containing cycles.json if present.
        if (package_dir / "cycles.json").is_file():
            env["HOUDINI_PACKAGE_DIR"] = str(package_dir)
        elif (package_dir.parent / "cycles.json").is_file():
            env["HOUDINI_PACKAGE_DIR"] = str(package_dir.parent)
    return env


def _build_husk_cmd(
    husk_exe: str,
    renderer: str,
    use_gpu: bool,
    width: int,
    height: int,
    scene: GalleryScene,
    scene_path: Path,
    out_exr: Path,
) -> list[str]:
    cmd = [husk_exe, "--renderer", renderer]
    if use_gpu:
        cmd.append("--gpu")
    cmd.extend(["-r", str(width), str(height)])
    if scene.settings_prim:
        cmd.extend(["-s", scene.settings_prim])
    cmd.extend(["-o", str(out_exr), str(scene_path)])
    return cmd


def _build_hoiiotool_cmd(
    hoiiotool_exe: str,
    in_exr: Path,
    out_png: Path,
    ocio_config: str,
    ocio_display: str,
    ocio_view: str,
) -> list[str]:
    if ocio_config and Path(ocio_config).is_file():
        return [
            hoiiotool_exe,
            "--colorconfig", ocio_config,
            str(in_exr),
            "--ociodisplay", ocio_display, ocio_view,
            "--clamp:min=0:max=1",
            "-d", "uint8",
            "-o", str(out_png),
        ]
    return [
        hoiiotool_exe,
        str(in_exr),
        "--colorconvert", "linear", "sRGB",
        "--clamp:min=0:max=1",
        "-d", "uint8",
        "-o", str(out_png),
    ]


def _probe_png_stats(hoiiotool_exe: str, png_path: Path, env: dict[str, str]) -> tuple[list[float], list[float]]:
    proc = subprocess.run(
        [hoiiotool_exe, "--stats", str(png_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    avg_rgb: list[float] = []
    max_rgb: list[float] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Stats Avg:"):
            nums = re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])
            avg_rgb = [float(x) for x in nums[:3]]
        elif s.startswith("Stats Max:"):
            nums = re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s.split(":", 1)[1])
            max_rgb = [float(x) for x in nums[:3]]
    return avg_rgb, max_rgb


def _render_one_scene(
    scene: GalleryScene,
    *,
    husk_exe: str,
    hoiiotool_exe: str,
    renderer: str,
    use_gpu: bool,
    width: int,
    height: int,
    out_dir: Path,
    exr_dir: Path,
    ocio_config: str,
    ocio_display: str,
    ocio_view: str,
    env: dict[str, str],
    timeout_s: int,
    vram_sampler,
    poll_interval_s: float = 0.25,
) -> dict:
    scene_path = REPO_ROOT / scene.scene_rel
    out_png = out_dir / scene.output_png
    out_exr = exr_dir / (Path(scene.output_png).stem + ".exr")
    if out_exr.exists():
        out_exr.unlink()

    result: dict = {
        "scene": scene,
        "status": "fail",
        "elapsed_s": None,
        "peak_vram_mb": None,
        "peak_shared_mb": None,
        "nvml_peak_mb": None,
        "vram_source": "unavailable",
        "husk_cmd": "",
        "oiio_cmd": "",
        "error": "",
    }
    if not scene_path.is_file():
        result["status"] = "missing"
        result["error"] = f"Scene not found: {scene_path}"
        return result

    husk_cmd = _build_husk_cmd(husk_exe, renderer, use_gpu, width, height, scene, scene_path, out_exr)
    oiio_cmd = _build_hoiiotool_cmd(hoiiotool_exe, out_exr, out_png, ocio_config, ocio_display, ocio_view)
    display_exr = Path("gallery/exr") / out_exr.name
    display_husk = _build_husk_cmd(husk_exe, renderer, use_gpu, width, height, scene, scene_path, display_exr)
    display_oiio = _build_hoiiotool_cmd(hoiiotool_exe, display_exr, Path("gallery") / out_png.name, ocio_config, ocio_display, ocio_view)
    result["husk_cmd"] = " ".join(
        f'"{a}"' if " " in a else a for a in _relativize_cmd(display_husk)
    )
    result["oiio_cmd"] = " ".join(
        f'"{a}"' if " " in a else a for a in _relativize_cmd(display_oiio)
    )

    peak_dedicated = 0.0
    peak_shared = 0.0
    peak_nvml: float | None = None
    saw_sample = False
    stop_event = threading.Event()

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        husk_cmd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def _poll_vram() -> None:
        nonlocal peak_dedicated, peak_shared, peak_nvml, saw_sample
        while not stop_event.is_set() and proc.poll() is None:
            try:
                sample = vram_sampler(proc.pid, "render")
                saw_sample = True
                ded = float(sample.get("dedicated_mb") or 0.0)
                shr = float(sample.get("shared_mb") or 0.0)
                if ded > peak_dedicated:
                    peak_dedicated = ded
                if shr > peak_shared:
                    peak_shared = shr
                nvml_val = sample.get("nvml_pid_mb")
                if nvml_val is not None:
                    nvml_f = float(nvml_val)
                    peak_nvml = nvml_f if peak_nvml is None else max(peak_nvml, nvml_f)
            except Exception:
                pass
            stop_event.wait(poll_interval_s)

    poller: threading.Thread | None = None
    if vram_sampler is not None:
        poller = threading.Thread(target=_poll_vram, daemon=True)
        poller.start()

    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        result["elapsed_s"] = round(time.perf_counter() - t0, 3)
        result["status"] = "timeout"
        result["error"] = f"Timed out after {timeout_s}s"
        return result
    finally:
        stop_event.set()
        if poller is not None:
            poller.join(timeout=2.0)

    elapsed_s = round(time.perf_counter() - t0, 3)
    result["elapsed_s"] = elapsed_s
    if saw_sample:
        result["peak_vram_mb"] = round(peak_dedicated, 2)
        result["peak_shared_mb"] = round(peak_shared, 2)
        result["nvml_peak_mb"] = round(peak_nvml, 2) if peak_nvml is not None else None
        result["vram_source"] = "pdh_wddm"

    if proc.returncode != 0 or not out_exr.is_file():
        tail = (stderr or stdout or "").strip()[-400:]
        result["status"] = "husk_fail"
        result["error"] = f"husk exited {proc.returncode}: {tail}"
        return result

    oiio_proc = subprocess.run(
        oiio_cmd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if oiio_proc.returncode != 0 or not out_png.is_file():
        tail = (oiio_proc.stderr or oiio_proc.stdout or "").strip()[-400:]
        result["status"] = "oiio_fail"
        result["error"] = f"hoiiotool exited {oiio_proc.returncode}: {tail}"
        return result

    avg_rgb, max_rgb = _probe_png_stats(hoiiotool_exe, out_png, env)
    result["avg_rgb"] = avg_rgb
    result["max_rgb"] = max_rgb
    if len(avg_rgb) < 3 or len(max_rgb) < 3 or max(max_rgb) <= 10.0 or (sum(avg_rgb) / 3.0) <= 0.5:
        result["status"] = "blank_fail"
        result["error"] = f"Output PNG failed non-black check: avg_rgb={avg_rgb}, max_rgb={max_rgb}"
        return result

    result["status"] = "pass"
    return result


def _relativize_cmd(cmd: list[str]) -> list[str]:
    root_str = str(REPO_ROOT)
    out: list[str] = []
    for arg in cmd:
        if arg.startswith(root_str):
            rel = arg[len(root_str):].lstrip("\\/").replace("\\", "/")
            out.append(rel)
        else:
            out.append(arg)
    return out


def write_benchmarks_md(
    path: Path,
    results: list[dict],
    *,
    width: int,
    height: int,
    renderer: str,
    device: str,
    use_gpu: bool,
    gpu_name: str,
    ocio_display: str,
    ocio_view: str,
    vram_available: bool,
) -> None:
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    device_label = f"{gpu_name} (`CYCLES_DEVICE={device}`{', `--gpu`' if use_gpu else ''})"
    vram_note = (
        "Peak dedicated VRAM measured per `husk` PID tree via Windows PDH (`tests/e2e_viewport/vram_tracker.py`, 250 ms polling)."
        if vram_available
        else "PDH VRAM tracker unavailable on this platform; VRAM column reports `n/a`."
    )

    lines: list[str] = [
        "# Cycles for Houdini — Showcase Gallery & Benchmarks",
        "",
        f"- **Captured:** {timestamp}",
        f"- **OS:** {platform.platform()}",
        f"- **Device:** {device_label}",
        f"- **Renderer:** `husk --renderer {renderer}`",
        f"- **Resolution:** `{width}x{height}` (8-bit sRGB PNG via `hoiiotool`, OCIO `{ocio_display}` / `{ocio_view}`)",
        f"- **Non-Black Guard:** Every render must pass `max(RGB) > 10` and `mean(RGB) > 0.5` (0–255 scale).",
        f"- **VRAM Methodology:** {vram_note}",
        "",
        "## Measured Results",
        "",
        "| Image | Feature | Scene | Status | Elapsed (s) | Peak VRAM (MB) | Avg RGB | Max RGB |",
        "| --- | --- | --- | --- | ---: | ---: | --- | --- |",
    ]

    for item in results:
        scene: GalleryScene = item["scene"]
        status = item["status"].upper()
        elapsed = f"{item['elapsed_s']:.3f}" if item["elapsed_s"] is not None else "n/a"
        vram = f"{item['peak_vram_mb']:.2f}" if item["peak_vram_mb"] is not None else "n/a"
        avg_s = ", ".join(f"{v:.1f}" for v in item.get("avg_rgb", [])) or "n/a"
        max_s = ", ".join(f"{v:.0f}" for v in item.get("max_rgb", [])) or "n/a"
        img_link = f"[`{scene.output_png}`]({scene.output_png})"
        lines.append(
            f"| {img_link} | {scene.title} | `{scene.scene_rel}` | {status} | {elapsed} | {vram} | {avg_s} | {max_s} |"
        )

    lines.extend([
        "",
        "## Reproducible Commands",
        "",
        "Regenerate the full gallery and this report from the repository root:",
        "",
        "```powershell",
        f"python tools/docs/render_gallery.py --package-dir dist/h21 --width {width} --height {height} --renderer {renderer}",
        "```",
        "",
        "Per-scene `husk` + `hoiiotool` invocations:",
        "",
        "```powershell",
    ])

    for item in results:
        scene: GalleryScene = item["scene"]
        lines.append(f"# {scene.title}")
        if item["husk_cmd"]:
            lines.append(item["husk_cmd"])
        if item["oiio_cmd"]:
            lines.append(item["oiio_cmd"])
        lines.append("")

    lines.append("```")

    failures = [item for item in results if item["status"] != "pass"]
    if failures:
        lines.extend(["", "## Errors", ""])
        for item in failures:
            scene: GalleryScene = item["scene"]
            lines.append(f"- `{scene.output_png}` ({item['status']}): {item['error']}")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, default=REPO_ROOT / "dist" / "h21")
    parser.add_argument("--husk", default=DEFAULT_HUSK)
    parser.add_argument("--hoiiotool", default=DEFAULT_HOIIOTOOL)
    parser.add_argument("--renderer", default="HdCyclesPlugin", help="Hydra renderer name passed to `husk --renderer`.")
    parser.add_argument("--device", default="OPTIX", help="Value for CYCLES_DEVICE (default: OPTIX).")
    parser.add_argument("--husk-gpu-flag", action="store_true", help="Pass --gpu to husk (default off so OutputDriver writes full EXR pixels).")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--ocio-config", default=DEFAULT_OCIO_CONFIG)
    parser.add_argument("--ocio-display", default="sRGB - Display")
    parser.add_argument("--ocio-view", default="ACES 1.0 - SDR Video")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "gallery")
    parser.add_argument("--benchmarks-md", type=Path, default=REPO_ROOT / "gallery" / "BENCHMARKS.md")
    parser.add_argument("--keep-exr", action="store_true", help="Keep intermediate EXRs under <out-dir>/exr.")
    parser.add_argument("--timeout", type=int, default=300, help="Per-scene render timeout in seconds.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    husk_exe = _resolve_tool(args.husk, "husk")
    hoiiotool_exe = _resolve_tool(args.hoiiotool, "hoiiotool")
    use_gpu = bool(args.husk_gpu_flag)
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    vram_sampler = _load_vram_sampler()
    gpu_name = _detect_gpu_name() if args.device.upper() != "CPU" else "CPU"

    with tempfile.TemporaryDirectory(prefix="hc_gallery_") as td:
        tmp_path = Path(td)
        exr_dir = (out_dir / "exr") if args.keep_exr else (tmp_path / "exr")
        exr_dir.mkdir(parents=True, exist_ok=True)
        env = _make_render_env(args.package_dir, tmp_path / "prefs", device=args.device)

        results: list[dict] = []
        for scene in GALLERY_SCENES:
            print(f"[gallery] Rendering {scene.output_png} ({scene.scene_rel}) ...", flush=True)
            res = _render_one_scene(
                scene,
                husk_exe=husk_exe,
                hoiiotool_exe=hoiiotool_exe,
                renderer=args.renderer,
                use_gpu=use_gpu,
                width=args.width,
                height=args.height,
                out_dir=out_dir,
                exr_dir=exr_dir,
                ocio_config=args.ocio_config,
                ocio_display=args.ocio_display,
                ocio_view=args.ocio_view,
                env=env,
                timeout_s=args.timeout,
                vram_sampler=vram_sampler,
            )
            results.append(res)
            print(
                f"[gallery]   -> {res['status']} elapsed_s={res['elapsed_s']} "
                f"peak_vram_mb={res['peak_vram_mb']}",
                flush=True,
            )

    write_benchmarks_md(
        args.benchmarks_md,
        results,
        width=args.width,
        height=args.height,
        renderer=args.renderer,
        device=args.device,
        use_gpu=use_gpu,
        gpu_name=gpu_name,
        ocio_display=args.ocio_display,
        ocio_view=args.ocio_view,
        vram_available=vram_sampler is not None,
    )
    print(f"[gallery] Wrote {args.benchmarks_md}", flush=True)

    failed = sum(1 for r in results if r["status"] != "pass")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
