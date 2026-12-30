#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render one authored concave polygon through the packaged classic Cycles ROP."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

import hou


TILE_SIZE = 2048
SMALL_SIZE = (512, 270)
LARGE_SIZE = (4096, 2160)

# Clockwise OBJ face in normalized camera coordinates. Corner zero cannot see the
# whole polygon. A fan from corner zero covers part of the open notch.
POLYGON = (
    (0.10, 0.10),
    (0.10, 0.98),
    (0.33, 0.98),
    (0.33, 0.40),
    (0.67, 0.40),
    (0.67, 0.98),
    (0.90, 0.98),
    (0.90, 0.10),
)


def build_scene() -> hou.RopNode:
    obj = hou.node("/obj")
    source = obj.createNode("geo", "concave_subject", run_init_scripts=False)
    sop = source.createNode("python", "authored_polygon")
    aspect = LARGE_SIZE[1] / LARGE_SIZE[0]
    sop.parm("python").set(
        f"""import hou
geo = hou.pwd().geometry()
uv = geo.addAttrib(hou.attribType.Vertex, "uv", (0.0, 0.0, 0.0))
poly = geo.createPolygon()
for u, v in {POLYGON!r}:
    point = geo.createPoint()
    point.setPosition((2 * u - 1, (2 * v - 1) * {aspect!r}, 0))
    vertex = poly.addVertex(point)
    vertex.setAttribValue(uv, (0.125 + 0.75 * u, 0.2 + 0.6 * v, 0))
"""
    )
    sop.setDisplayFlag(True)
    sop.setRenderFlag(True)
    polygons = sop.geometry().prims()
    if len(polygons) != 1 or len(polygons[0].vertices()) != len(POLYGON):
        raise RuntimeError("The fixture SOP did not cook the expected concave n-gon")

    cam = obj.createNode("cam", "front")
    cam.parm("tz").set(5.0)
    cam.parm("projection").set("ortho")
    cam.parm("orthowidth").set(2.0)

    light = obj.createNode("hlight", "key")
    light.parm("tz").set(3.0)
    material = hou.node("/mat").createNode("cycles::material_builder::1.0", "subject_mat")

    rop = hou.node("/out").createNode("cycles::rop::2.0", "classic_final")
    rop.setParms(
        {
            "source_obj": source.path(),
            "camera": cam.path(),
            "light": light.path(),
            "material": material.path(),
            "samples": 2,
            "use_adaptive_sampling": 0,
            "use_denoise": 0,
            "transparent_background": 1,
            "aovs": "combined uv cryptomatte_object",
        }
    )
    return rop


def inspect_pixels(
    oiiotool: Path, output: Path, width: int, height: int
) -> dict[str, dict[str, object]]:
    # The EXR uses a top-left origin. These coordinates are safely inside the
    # polygon or notch, and probe one- and two-axis boundaries in the large render.
    witnesses = {
        "left_arm": (int(0.2 * width), int(0.26 * height), True),
        "right_arm": (int(0.8 * width), int(0.26 * height), True),
        "notch": (width // 2, int(0.44 * height), False),
        "base": (width // 2, int(0.74 * height), True),
    }
    if (width, height) == LARGE_SIZE:
        witnesses.update(
            {
                "before_x_tile": (TILE_SIZE - 2, int(0.74 * height), True),
                "after_x_tile": (TILE_SIZE + 2, int(0.74 * height), True),
                "before_y_tile": (int(0.2 * width), height - TILE_SIZE - 2, True),
                "after_y_tile": (int(0.2 * width), height - TILE_SIZE + 2, True),
            }
        )

    command = [str(oiiotool), str(output), "--printinfo", "--ch", "Combined.A,UV.U,UV.V"]
    for x, y, _ in witnesses.values():
        command.extend(("--dup", "--crop", f"1x1+{x}+{y}", "--printstats", "--pop"))
    inspection = subprocess.run(command, capture_output=True, text=True, check=False)
    stats = inspection.stdout
    output.with_suffix(".txt").write_text(stats + inspection.stderr, encoding="utf-8")
    inspection.check_returncode()
    if not re.search(rf"\b{width}\s*x\s*{height}\b", stats):
        raise RuntimeError(f"{output} does not have the expected {width} x {height} data window")
    header = subprocess.run([str(oiiotool), "--info", "-v", "-a", str(output)],
                            capture_output=True, text=True, check=True).stdout
    manifest = re.search(r'cryptomatte/([0-9a-f]+)/manifest: "(.*)"', header)
    if not manifest or "CryptoObject00.R" not in header or "/obj/concave_subject" not in json.loads(manifest[2]):
        raise RuntimeError("Object Cryptomatte channels or subject manifest missing")
    if f'cryptomatte/{manifest[1]}/name: "CryptoObject"' not in header:
        raise RuntimeError("Object manifest does not identify the CryptoObject layer")
    rows = re.findall(r"Stats Avg:\s+(\S+)\s+(\S+)\s+(\S+)", stats)
    if len(rows) != len(witnesses):
        raise RuntimeError(f"Could not read all pixel witnesses from {output}")

    measured = {}
    for (name, (x, y, inside)), samples in zip(witnesses.items(), rows):
        alpha, u, v = map(float, samples)
        expected_u = 0.125 + 0.75 * (x + 0.5) / width
        expected_v = 0.2 + 0.6 * (1.0 - (y + 0.5) / height)
        if not math.isfinite(alpha) or abs(alpha - float(inside)) > 0.02:
            raise RuntimeError(f"{output.name} {name} {(x, y)} has unexpected alpha {alpha}")
        if inside and not (
            math.isclose(u, expected_u, abs_tol=0.006)
            and math.isclose(v, expected_v, abs_tol=0.006)
        ):
            raise RuntimeError(
                f"{output.name} {name} {(x, y)} has UV {(u, v)}, expected {(expected_u, expected_v)}"
            )
        measured[name] = {"pixel": [x, y], "alpha": alpha, "uv": [u, v]}
    return measured


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--device", choices=("OPTIX", "CUDA"), default="OPTIX")
    parser.add_argument("--device-id", help="Exact device ID. Defaults to the first menu item.")
    parser.add_argument("--oiiotool", type=Path, default=Path(hou.getenv("HFS")) / "bin/hoiiotool.exe")
    args = parser.parse_args()

    runtime = (args.package_dir / "cycles/runtime_stage").resolve()
    active_root = hou.getenv("CYCLES_HOUDINI_ROOT")
    if not active_root or Path(active_root).resolve() != runtime:
        raise RuntimeError(f"Launch hython with HOUDINI_PACKAGE_DIR={args.package_dir.resolve()}")
    dll = runtime / "houdini/dso/cycles_houdini_rop.dll"
    report = {
        "houdini": hou.applicationVersionString(),
        "runtime": str(runtime),
        "rop_dll_sha256": hashlib.sha256(dll.read_bytes()).hexdigest(),
        "renders": [],
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="classic-final-", dir=args.out_dir.resolve()))
    print(f"Classic regression artifacts: {run_dir}", flush=True)
    rop = build_scene()
    rop.parm("device_type").set(1 if args.device == "OPTIX" else 0)
    device_parm = rop.parm("device_id")
    device_id = args.device_id
    if not device_id:
        devices = device_parm.menuItems()
        if not devices:
            raise RuntimeError(f"The classic ROP did not enumerate an {args.device} device")
        device_id = devices[0]
    device_parm.set(device_id)
    rop.parm("output").set((run_dir / "classic_$F4.exr").as_posix())
    rop.parmTuple("resolution").set(LARGE_SIZE)
    scene = run_dir / "classic_concave.hip"
    hou.hipFile.save(str(scene))
    rop_path = rop.path()
    hou.hipFile.clear(suppress_save_prompt=True)
    hou.hipFile.load(str(scene), suppress_save_prompt=True)
    rop = hou.node(rop_path)
    if not rop or rop.parmTuple("resolution").eval() != LARGE_SIZE:
        raise RuntimeError("Classic ROP or resolution lost on reopen")
    report["reopened"] = str(scene)

    for width, height in (SMALL_SIZE, LARGE_SIZE):
        output = run_dir / f"classic_{width}x{height}.exr"
        rop.parm("output").set(output.as_posix())
        rop.parmTuple("resolution").set((width, height))
        rop.render(frame_range=(1, 1), verbose=True, output_progress=True)
        if rop.errors() or not output.is_file():
            raise RuntimeError(f"Classic render did not write {output}: {rop.errors()}")
        selected = (rop.parm("active_device_type").eval(), rop.parm("active_device_id").eval())
        if selected != (args.device, device_id):
            raise RuntimeError(f"Classic ROP reported an unexpected active device: {selected}")
        report["renders"].append(
            {
                "file": str(output),
                "size": [width, height],
                "device": selected,
                "warnings": rop.warnings(),
                "pixels": inspect_pixels(args.oiiotool, output, width, height),
            }
        )
        (run_dir / "receipt.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
    if args.receipt:
        args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Verified classic 512 x 270 and 4096 x 2160 renders: {run_dir / 'receipt.json'}")


if __name__ == "__main__":
    main()
