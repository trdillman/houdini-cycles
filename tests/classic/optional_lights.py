#!/usr/bin/env hython
# SPDX-License-Identifier: Apache-2.0
"""Real classic CPU extraction/render regression for optional light objects.

Run under hython with the candidate package loaded. This focused regression is
separate from full release qualification. --python-root supports a source overlay
diagnostic; the exact loaded native DLL and Python module are recorded.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

CASES = ("environment_only", "emissive_only", "black", "invalid_light", "invalid_environment")


def main() -> int:
    import hou
    import numpy as np
    import OpenImageIO as oiio
    from cycles_houdini import direct_hdas

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--python-root", type=Path)
    parser.add_argument("--renderer-library", type=Path, required=True)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    if args.python_root:
        path = args.python_root / "cycles_houdini/direct_hdas.py"
        spec = importlib.util.spec_from_file_location("cycles_houdini.direct_hdas", path)
        direct_hdas = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = direct_hdas
        spec.loader.exec_module(direct_hdas)
    results = {}
    for case in CASES:
        record = {"status": "fail"}
        try:
            hou.hipFile.clear(suppress_save_prompt=True)
            obj = hou.node("/obj")
            subject = obj.createNode("geo", "subject", run_init_scripts=False)
            sop = subject.createNode("box", "render_mesh")
            sop.setDisplayFlag(True)
            sop.setRenderFlag(True)
            camera = obj.createNode("cam", "camera")
            camera.parm("tz").set(5)
            camera.parm("projection").set("ortho")
            camera.parm("orthowidth").set(2)
            material = hou.node("/mat").createNode("cycles::material_builder::1.0", "material")
            if case == "emissive_only":
                emission = material.createNode("cycles::emission::1.0", "visible_emission")
                emission.parmTuple("color").set((.2, .5, .8))
                emission.parm("strength").set(2)
                material.node("cycles_material_output").setNamedInput("Closure1", emission, "emission")
            environment = ""
            if case == "environment_only":
                dome = obj.createNode("envlight", "dome")
                dome.parm("light_intensity").set(1)
                environment = dome.path()
            rop = hou.node("/out").createNode("cycles::rop::2.0", "render")
            if sys.platform == "win32":
                import ctypes
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.GetModuleHandleW.restype = ctypes.c_void_p
                handle = kernel.GetModuleHandleW(args.renderer_library.name)
                buffer = ctypes.create_unicode_buffer(32768)
                kernel.GetModuleFileNameW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32)
                if not handle or not kernel.GetModuleFileNameW(handle, buffer, len(buffer)):
                    raise RuntimeError("Could not attest the actually loaded classic renderer DLL")
                if Path(buffer.value).resolve() != args.renderer_library.resolve():
                    raise RuntimeError("Houdini loaded a different classic renderer: " + buffer.value)
            rop.parm("device_type").set("cpu")
            cpu_ids = rop.parm("device_id").menuItems()
            if not cpu_ids:
                raise RuntimeError("Actual native ROP did not enumerate a CPU")
            rop.parm("device_id").set(cpu_ids[0])
            setup = obj.createNode("cycles::render_setup::3.0", "setup")
            setup.setParms(dict(direct_rop_path=rop.path(), source_obj_paths=subject.path(),
                                source_sop_paths=sop.path(), camera_path=camera.path(),
                                material_target_path=material.path(), material_path="",
                                light_paths="", environment_path=environment,
                                requested_device_type="CPU", requested_device_id=cpu_ids[0]))
            direct_hdas.apply_setup_to_rop(setup, hou_module=hou)
            if rop.evalParm("lights") or rop.evalParm("light") or rop.evalParm("environment") != environment:
                raise RuntimeError("Public Setup did not clear legacy/direct lights or preserve the dome")
            output = out / (case + ".exr")
            rop.setParms(dict(samples=4, use_denoise=0, output=str(output), transparent_background=0,
                             use_adaptive_sampling=0, aovs="combined"))
            rop.parmTuple("resolution").set((64, 36))
            expected_rejection = case.startswith("invalid_")
            if expected_rejection:
                invalid = obj.createNode("geo", "invalid_explicit_light", run_init_scripts=False)
                rop.parm("lights" if case == "invalid_light" else "environment").set(invalid.path())
            try:
                rop.render(frame_range=(1, 1))
            except hou.OperationFailed as error:
                diagnostic = str(error) + " " + " ".join(rop.errors())
                required_diagnostic = ("light path does not resolve to a standard OBJ light" if case == "invalid_light"
                                       else "environment must be a standard OBJ envlight node")
                if not expected_rejection or required_diagnostic not in diagnostic or output.exists():
                    raise
                record.update(status="pass", rejected=True, diagnostic=diagnostic)
            else:
                if expected_rejection:
                    raise RuntimeError("Invalid explicitly supplied light was accepted")
                if rop.errors() or not output.is_file() or rop.evalParm("active_device_type").upper() != "CPU":
                    raise RuntimeError("Native CPU render did not complete: " + str(rop.errors()))
                image = oiio.ImageBuf(str(output))
                pixels = image.get_pixels(oiio.FLOAT)
                if pixels is None or not np.isfinite(pixels).all():
                    raise RuntimeError("Image is unreadable or nonfinite")
                names = image.spec().channelnames
                rgb = [next(i for i, n in enumerate(names) if n == c or n.endswith("." + c)) for c in ("R", "G", "B")]
                mean = pixels[14:22, 28:36, rgb].mean(axis=(0, 1))
                if case == "black" and np.max(np.abs(pixels[..., rgb])) > 1e-7:
                    raise RuntimeError("Unlit scene unexpectedly acquired illumination")
                if case == "environment_only" and float(mean.mean()) <= .01:
                    raise RuntimeError("Dome-only scene is black")
                if case == "emissive_only" and not np.allclose(mean, (.4, 1., 1.6), atol=.01, rtol=0):
                    raise RuntimeError("Emission did not produce the authored radiance: " + str(mean))
                record.update(status="pass", device=rop.evalParm("active_device_type"),
                              device_id=rop.evalParm("active_device_id"), center_rgb=mean.tolist(),
                              image_sha256=hashlib.sha256(output.read_bytes()).hexdigest())
            hou.hipFile.save(str(out / (case + ".hip")))
        except Exception as error:
            record["error"] = str(error)
        results[case] = record
        print(case, json.dumps(record), flush=True)
    report = dict(schema=1, kind="classic_optional_lights_cpu_regression", final_package_qualification=False,
                  houdini_version=hou.applicationVersionString(), cases=results,
                  python_module=str(Path(direct_hdas.__file__).resolve()),
                  renderer_library=str(args.renderer_library.resolve()),
                  renderer_sha256=hashlib.sha256(args.renderer_library.read_bytes()).hexdigest(),
                  python_sha256=hashlib.sha256(Path(direct_hdas.__file__).read_bytes()).hexdigest(),
                  status="pass" if all(v["status"] == "pass" for v in results.values()) else "fail")
    (out / "optional_lights.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
