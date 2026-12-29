#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Gate 1: Real UI & Parameter Plumbing (hython).

Instantiates the three spec Solaris HDAs in a clean-profile blank .hip:
  - Lop/cycles::rendersettings::1.0
  - Lop/cycles::geomsettings::1.0
  - Vop/cycles::materialbuilder::1.0

Exercises parameter toggles, disable-when rules, USD stage cooking, and
asserts exact authored cycles:* / cycles:object:* USD attributes plus
Direct HDK cycles_houdini_rop.dll co-load.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys


def run_inner() -> dict:
    import hou  # type: ignore
    from pxr import UsdGeom  # type: ignore

    checks: list[dict] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "status": "pass" if ok else "fail", "detail": detail})

    hou.hipFile.clear(suppress_save_prompt=True)

    # 1. Instantiate Solaris Render Settings LOP & Geometry Settings LOP
    stage_net = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    sphere = stage_net.createNode("sphere", "test_sphere")
    sphere.parm("primpath").set("/World/SphereA")

    rs = stage_net.createNode("cycles::rendersettings::1.0", "cycles_rs")
    rs.setInput(0, sphere)
    gs = stage_net.createNode("cycles::geomsettings::1.0", "cycles_gs")
    gs.setInput(0, rs)
    gs.parm("primpattern").set("/World/SphereA")
    gs.setDisplayFlag(True)

    # Verify disable-when rules on Render Settings LOP (both evaluated conditional rule and parm.isDisabled())
    def _cond_off(parm_name: str, toggle_name: str) -> bool:
        p = rs.parm(parm_name)
        cond = p.parmTemplate().conditionals().get(hou.parmCondType.DisableWhen, "")
        return p.isDisabled() or (f"{toggle_name} == 0" in cond and rs.evalParm(toggle_name) == 0)

    rs.parm("cycles_use_adaptive_sampling").set(0)
    adapt_disabled = _cond_off("cycles_adaptive_threshold", "cycles_use_adaptive_sampling") and _cond_off("cycles_min_samples", "cycles_use_adaptive_sampling")
    rs.parm("cycles_use_adaptive_sampling").set(1)
    adapt_enabled = not rs.parm("cycles_adaptive_threshold").isDisabled() and not rs.parm("cycles_min_samples").isDisabled()
    record("disable_when_adaptive_sampling", adapt_disabled and adapt_enabled, f"off_disabled={adapt_disabled} on_enabled={adapt_enabled}")

    rs.parm("cycles_use_denoising").set(0)
    dn_disabled = (
        _cond_off("cycles_denoiser", "cycles_use_denoising")
        and _cond_off("cycles_denoising_input_passes", "cycles_use_denoising")
        and _cond_off("cycles_denoising_start_sample", "cycles_use_denoising")
    )
    rs.parm("cycles_use_denoising").set(1)
    dn_enabled = not rs.parm("cycles_denoiser").isDisabled()
    record("disable_when_denoising", dn_disabled and dn_enabled, f"off_disabled={dn_disabled} on_enabled={dn_enabled}")

    # Set non-default values and cook stage
    rs.parm("cycles_samples").set(32)
    rs.parm("cycles_max_bounces").set(6)
    rs.parm("cycles_diffuse_bounces").set(3)
    rs.parm("cycles_glossy_bounces").set(3)
    rs.parm("cycles_device_type").set("OPTIX")
    rs.parm("cycles_denoiser").set("OPTIX")
    rs.parm("cycles_vram_limit_mb").set(12000)

    gs.parm("cycles_is_shadow_catcher").set(1)
    gs.parm("cycles_is_holdout").set(0)
    gs.parm("cycles_vis_camera").set(0)
    gs.parm("cycles_vis_shadow").set(1)
    gs.parm("cycles_dicing_rate").set(2.5)

    try:
        gs.cook(force=True)
    except Exception as exc:
        errs = (
            f"exc={exc} | rs_err={rs.errors()} | gs_err={gs.errors()} | "
            f"rs_py_err={rs.node('author_cycles_attrs').errors() if rs.node('author_cycles_attrs') else 'no_py'} | "
            f"gs_py_err={gs.node('author_cycles_geom_attrs').errors() if gs.node('author_cycles_geom_attrs') else 'no_py'}"
        )
        record("stage_cook", False, errs)
        return {
            "gate": "gate_1_ui_plumbing",
            "status": "fail",
            "houdini_version": hou.applicationVersionString(),
            "skipped_count": 0,
            "checks": checks,
        }
    usd_stage = gs.stage()
    if usd_stage is None:
        errs = f"rs_err={rs.errors()} gs_err={gs.errors()} rs_children={[c.name() for c in rs.children()]}"
        record("stage_cook", False, errs)
        return {
            "gate": "gate_1_ui_plumbing",
            "status": "fail",
            "houdini_version": hou.applicationVersionString(),
            "skipped_count": 0,
            "checks": checks,
        }
    rs_prim = usd_stage.GetPrimAtPath("/Render/rendersettings")
    expected_rs = {
        "cycles:samples": 32,
        "cycles:use_adaptive_sampling": True,
        "cycles:max_bounces": 6,
        "cycles:diffuse_bounces": 3,
        "cycles:glossy_bounces": 3,
        "cycles:device_type": "OPTIX",
        "cycles:use_denoising": True,
        "cycles:denoiser": "OPTIX",
        "cycles:vram_limit_mb": 12000,
    }
    rs_missing = []
    rs_mismatch = []
    for attr_name, expected in expected_rs.items():
        attr = rs_prim.GetAttribute(attr_name) if rs_prim.IsValid() else None
        if not attr or not attr.IsValid():
            rs_missing.append(attr_name)
        else:
            val = attr.Get()
            if str(val) != str(expected):
                rs_mismatch.append(f"{attr_name}={val!r} (expected {expected!r})")
    record("rendersettings_usd_attrs", rs_prim.IsValid() and not rs_missing and not rs_mismatch, f"missing={rs_missing} mismatch={rs_mismatch}")

    geom_prim = usd_stage.GetPrimAtPath("/World/SphereA")
    expected_gs = {
        "cycles:object:is_shadow_catcher": True,
        "cycles:object:is_holdout": False,
        "cycles:object:visibility:camera": False,
        "cycles:object:visibility:shadow": True,
        "cycles:object:subdivision_dicing_rate": 2.5,
    }
    gs_missing = []
    gs_mismatch = []
    for attr_name, expected in expected_gs.items():
        attr = geom_prim.GetAttribute(attr_name) if geom_prim.IsValid() else None
        if not attr or not attr.IsValid():
            gs_missing.append(attr_name)
        else:
            val = attr.Get()
            if str(val) != str(expected):
                gs_mismatch.append(f"{attr_name}={val!r} (expected {expected!r})")
    record("geomsettings_usd_attrs", geom_prim.IsValid() and not gs_missing and not gs_mismatch, f"missing={gs_missing} mismatch={gs_mismatch}")

    # 2. Instantiate Cycles Material Builder VOP
    matnet = hou.node("/mat") or hou.node("/").createNode("matnet", "mat")
    mat = matnet.createNode("cycles::materialbuilder::1.0", "cycles_mat")
    mat_ok = mat is not None and mat.parm("roughness") is not None and mat.parm("volume_density") is not None
    record("materialbuilder_vop_instantiate", mat_ok, mat.path() if mat else "none")

    # 3. Direct HDK co-load smoke check
    rop_cat = hou.ropNodeTypeCategory()
    rop_types = [t for t in rop_cat.nodeTypes().keys() if "cycles" in t.lower()]
    record("hdk_rop_coload", len(rop_types) > 0, f"rop_types={rop_types}")

    # 4. Shelf callbacks smoke check (non-UI mode)
    from cycles_houdini import solaris_primary_ux
    diag = solaris_primary_ux.open_cycles_diagnostics()
    record("shelf_diagnostics_callback", bool(diag.get("houdini_version")), str(diag))

    # 5. Live out-of-process OSL compile & dynamic .oso parameter inspection
    import tempfile
    from cycles_houdini import osl_cache
    osl_cache.reset_osl_cache_stats()
    with tempfile.TemporaryDirectory(prefix="hc_g1_osl_") as otd:
        osl_file = Path(otd) / "test_stripe.osl"
        osl_file.write_text(
            'shader test_stripe(float Frequency = 4.0, color ColorA = color(1, 0, 0), output color Result = 0)\n'
            '{\n'
            '    Result = ColorA * (sin(u * Frequency) * 0.5 + 0.5);\n'
            '}\n',
            encoding="utf-8",
        )
        oso_path, osl_err = osl_cache.compile_osl_to_oso(osl_file)
        params = osl_cache.inspect_oso_params(oso_path) if oso_path else []
        pnames = {p["name"] for p in params}
        osl_ok = oso_path is not None and oso_path.is_file() and "Frequency" in pnames and "ColorA" in pnames
        record("osl_vop_dynamic_params", osl_ok, f"oso={oso_path} params={sorted(pnames)} err={osl_err}")

    # 6. Cycles Camera Settings LOP USD attributes & disable-when rules
    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    cam_node = stage.createNode("cycles::camerasettings::1.0", "cycles_cam")
    cam_node.parm("primpattern").set("/cameras/cam1")
    cam_node.parm("cycles_camera_type").set("perspective")
    fov_parm = cam_node.parm("cycles_fisheye_fov")
    fov_cond = fov_parm.parmTemplate().conditionals().get(hou.parmCondType.DisableWhen, "")
    fov_disabled_when_persp = fov_parm.isDisabled() or (
        "cycles_camera_type != 2" in fov_cond and cam_node.evalParm("cycles_camera_type") != 2
    )
    cam_node.parm("cycles_camera_type").set("panoramic")
    cam_node.parm("cycles_panorama_type").set("fisheye_equidistant")
    cam_node.parm("cycles_fisheye_fov").set(210.0)
    cam_node.parm("cycles_rolling_shutter_type").set("top")
    cam_node.parm("cycles_rolling_shutter_duration").set(0.6)
    fov_enabled_when_pano = not cam_node.parm("cycles_fisheye_fov").isDisabled()
    # Attach a camera upstream and cook stage to inspect authored USD attributes
    cam_lop = stage.createNode("camera", "cam1")
    cam_lop.parm("primpath").set("/cameras/cam1")
    cam_node.setInput(0, cam_lop)
    cam_stage = cam_node.stage()
    cam_prim = cam_stage.GetPrimAtPath("/cameras/cam1")
    expected_cam = {
        "cycles:camera:type": "panoramic",
        "cycles:camera:panorama_type": "fisheye_equidistant",
        "cycles:camera:fisheye_fov": 210.0,
        "cycles:camera:rolling_shutter_type": "top",
    }
    cam_bad = []
    for k, exp in expected_cam.items():
        a = cam_prim.GetAttribute(k) if cam_prim.IsValid() else None
        if not a or not a.IsValid() or str(a.Get()) != str(exp):
            cam_bad.append(f"{k}={a.Get() if a and a.IsValid() else None!r}")
    cam_ok = fov_disabled_when_persp and fov_enabled_when_pano and cam_prim.IsValid() and not cam_bad
    record("camerasettings_usd_attrs", cam_ok, f"off_dis={fov_disabled_when_persp} on_en={fov_enabled_when_pano} bad={cam_bad}")

    # 7. Viewport HUD USD attribute & shelf toggle callback
    hud_attr = rs_prim.GetAttribute("cycles:hud:enabled") if rs_prim.IsValid() else None
    hud_toggle = solaris_primary_ux.toggle_cycles_hud()
    hud_ok = hud_attr is not None and hud_attr.IsValid() and bool(hud_attr.Get()) is True and "hud_enabled" in hud_toggle
    record("hud_setting_usd_attr", hud_ok, f"attr={hud_attr.Get() if hud_attr and hud_attr.IsValid() else None} toggle={hud_toggle}")

    failed = [c for c in checks if c["status"] != "pass"]
    return {
        "gate": "gate_1_ui_plumbing",
        "status": "pass" if not failed else "fail",
        "houdini_version": hou.applicationVersionString(),
        "skipped_count": 0,
        "checks": checks,
    }


def main() -> int:
    import argparse
    import subprocess
    import tempfile

    parser = argparse.ArgumentParser()
    parser.add_argument("--inner", action="store_true")
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--receipt", type=Path, default=Path(__file__).resolve().parents[2] / "receipts" / "gate_1.json")
    parser.add_argument("--hython", default=r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin\hython.exe")
    args = parser.parse_args()

    if args.inner:
        result = run_inner()
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "pass" else 1

    with tempfile.TemporaryDirectory(prefix="hc_gate1_") as td:
        tmp_root = Path(td)
        (tmp_root / "houdini21.0").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["HOUDINI_USER_PREF_DIR"] = str(tmp_root / "houdini__HVER__")
        env["HOUDINI_PACKAGE_DIR"] = str(args.package_dir.resolve())
        env["CYCLES_DEVICE"] = "OPTIX"
        env.pop("PXR_PLUGINPATH_NAME", None)
        proc = subprocess.run(
            [args.hython, str(Path(__file__).resolve()), "--inner", "--receipt", str(args.receipt.resolve())],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        print(proc.stdout)
        if proc.stderr.strip():
            print("STDERR:", proc.stderr.strip()[:1200])
        return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
