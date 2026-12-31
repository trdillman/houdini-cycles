#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check which way an /obj environment image faces in the packaged classic Cycles ROP."""

from __future__ import annotations

import argparse
import math
import tempfile
from pathlib import Path

import hou
import numpy as np
import OpenImageIO as oiio

SIZE = (64, 36)
TOLERANCE = 0.01
CASES = {
    # name: (light type, camera rotation, light rotation)
    "unrotated": ("envlight", (0, 0, 0), (0, 0, 0)),
    "camera_right": ("envlight", (0, -90, 0), (0, 0, 0)),
    "camera_up": ("envlight", (60, 0, 0), (0, 0, 0)),
    "light_y": ("envlight", (0, 0, 0), (0, 60, 0)),
    "light_x": ("envlight", (0, 0, 0), (40, 0, 0)),
    "light_xyz": ("envlight", (10, 20, 0), (20, 35, 50)),
    "cycles_light_dome": ("cycles::light::1.0", (10, 20, 0), (20, 35, 50)),
}


def write_direction_image(path: Path) -> None:
    """Red is the image position from the left, green from the bottom."""
    width, height = 1024, 512
    pixels = np.zeros((height, width, 3), np.float32)
    pixels[..., 0] = (np.arange(width) + 0.5) / width
    pixels[..., 1] = 1 - (np.arange(height)[:, None] + 0.5) / height
    pixels[..., 2] = 0.25
    image = oiio.ImageBuf(oiio.ImageSpec(width, height, 3, oiio.FLOAT))
    image.set_pixels(oiio.ROI(0, width, 0, height, 0, 1, 0, 3), pixels)
    if not image.write(str(path)):
        raise RuntimeError(image.geterror())


def expected_uv(camera: hou.ObjNode, light: hou.ObjNode) -> tuple[float, float]:
    """Houdini and Karma put the light's -Z at the image centre and +X at u = 0.75."""
    view = hou.Vector3(0, 0, -1).multiplyAsDir(camera.worldTransform())
    x, y, z = view.multiplyAsDir(light.worldTransform().inverted()).normalized()
    return (0.5 + math.atan2(x, -z) / math.tau) % 1, 0.5 + math.asin(y) / math.pi


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--device", choices=("OPTIX", "CUDA"), default="OPTIX")
    args = parser.parse_args()

    runtime = (args.package_dir / "cycles/runtime_stage").resolve()
    active_root = hou.getenv("CYCLES_HOUDINI_ROOT")
    if not active_root or Path(active_root).resolve() != runtime:
        raise RuntimeError(f"Launch hython with HOUDINI_PACKAGE_DIR={args.package_dir.resolve()}")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="environment-", dir=args.out_dir.resolve()))
    image = run_dir / "direction.exr"
    write_direction_image(image)

    obj = hou.node("/obj")
    subject = obj.createNode("geo", "subject")
    subject.createNode("box")
    subject.parmTuple("t").set((0, -500, 0))
    camera = obj.createNode("cam", "camera")
    # The ROP requires one ordinary light; this one is too weak to matter.
    key = obj.createNode("hlight", "key")
    key.parm("light_intensity").set(1e-6)
    material = hou.node("/mat").createNode("cycles::material_builder::1.0", "subject_mat")
    rop = hou.node("/out").createNode("cycles::rop::2.0", "classic_environment")
    rop.setParms(
        {
            "source_obj": subject.path(),
            "camera": camera.path(),
            "light": key.path(),
            "material": material.path(),
            "samples": 16,
            "use_denoise": 0,
            "transparent_background": 0,
            "device_type": 1 if args.device == "OPTIX" else 0,
        }
    )
    rop.parmTuple("resolution").set(SIZE)
    devices = rop.parm("device_id").menuItems()
    if not devices:
        raise RuntimeError(f"The classic ROP did not enumerate an {args.device} device")
    rop.parm("device_id").set(devices[0])

    failed = []
    for name, (light_type, camera_rotation, light_rotation) in CASES.items():
        light = obj.createNode(light_type, name)
        if light_type == "envlight":
            light.parm("env_map").set(image.as_posix())
            light.parm("light_contribprimary").set(1)
        else:
            light.parm("light_mode").set("dome")
            light.parm("texture_file").set(image.as_posix())
        light.parmTuple("r").set(light_rotation)
        camera.parmTuple("r").set(camera_rotation)
        output = run_dir / f"{name}.exr"
        rop.setParms({"environment": light.path(), "output": output.as_posix()})
        rop.render(frame_range=(1, 1))
        if rop.errors() or not output.is_file():
            raise RuntimeError(f"Classic render did not write {output}: {rop.errors()}")
        pixels = oiio.ImageBuf(str(output)).get_pixels(oiio.FLOAT)
        # The middle four pixels straddle the view axis. Blue is a constant in the
        # image, so dividing by it cancels the light's brightness.
        red, green, blue = pixels[17:19, 31:33, :3].mean(axis=(0, 1))
        u, v = 0.25 * red / blue, 0.25 * green / blue
        want_u, want_v = expected_uv(camera, light)
        ok = abs((u - want_u + 0.5) % 1 - 0.5) < TOLERANCE and abs(v - want_v) < TOLERANCE
        print(f"{'pass' if ok else 'FAIL'} {name}: saw {(round(float(u), 3), round(float(v), 3))}, "
              f"expected {(round(want_u, 3), round(want_v, 3))}", flush=True)
        if not ok:
            failed.append(name)
        light.destroy()
    if failed:
        raise SystemExit(f"Environment image faces the wrong way: {', '.join(failed)}")
    print(f"Verified {len(CASES)} environment directions: {run_dir}")


if __name__ == "__main__":
    main()
