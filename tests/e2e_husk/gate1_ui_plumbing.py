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


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
from houdini_runtime import executable_name, gpu_backend, houdini_executable, houdini_major_minor, ocio_config

def check_tx_pixel() -> tuple[bool, str]:
    import re
    import struct
    import subprocess
    import tempfile
    import zlib
    import hou
    from cycles_houdini.solaris_primary_ux import export_tx_cache

    def chunk(kind, payload):
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload)))

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "gray.png"
        header = struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)
        data = (bytes([0]) + bytes([128]) * (64 * 3)) * 64
        src.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                        + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b""))
        bin_dir = Path(hou.getenv("HFS")) / "bin"
        result, = export_tx_cache([src], "sRGB", str(bin_dir / executable_name("imaketx")))
        if result["status"] != "ok":
            return False, str(result)
        stats = subprocess.check_output([str(bin_dir / executable_name("hoiiotool")), "--stats", result["tx"]], text=True)
        match = re.search(r"Stats Avg:\s+(\S+)\s+(\S+)\s+(\S+)", stats)
        values = list(map(float, match.groups())) if match else []
        expected = ((128 / 255 + 0.055) / 1.055) ** 2.4
        return len(values) == 3 and all(abs(v - expected) < 0.001 for v in values), str(values)


def run_inner(package_dir: Path) -> dict:
    import hou  # type: ignore
    from pxr import UsdGeom  # type: ignore

    checks: list[dict] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "status": "pass" if ok else "fail", "detail": detail})

    expected_cache = os.environ["HC_GATE_EXPECTED_DELEGATE_CACHE"]
    actual_cache = hou.getenv("HOUDINI_ACTIVE_RENDER_DELEGATE_COUNT")
    record("package_delegate_cache_default", actual_cache == expected_cache,
           f"expected={expected_cache}, actual={actual_cache}")

    hou.hipFile.clear(suppress_save_prompt=True)

    # 1. Instantiate Solaris Render Settings LOP & Geometry Settings LOP
    stage_net = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    sphere = stage_net.createNode("sphere", "test_sphere")
    sphere.parm("primpath").set("/World/SphereA")

    rs = stage_net.createNode("cycles::rendersettings::1.0", "cycles_rs")
    camera = stage_net.createNode("camera", "custom_camera")
    camera.setInput(0, sphere)
    camera.parm("primpath").set("/cameras/custom")
    rs.setInput(0, camera)

    def camera_targets():
        stage = rs.stage()
        return [str(t) for t in stage.GetPrimAtPath("/Render/rendersettings").GetRelationship("camera").GetTargets()]

    automatic = camera_targets()
    second = stage_net.createNode("camera", "shot_camera")
    second.setInput(0, camera)
    second.parm("primpath").set("/cameras/shot")
    rs.setInput(0, second)
    rs.parm("camera").set("/cameras/shot")
    explicit = camera_targets()
    if automatic != ["/cameras/custom"] or explicit != ["/cameras/shot"]:
        raise AssertionError(f"Unexpected camera bindings: {automatic}, {explicit}")
    for name in ("camera", "cycles_samples", "cycles_hud_enabled"):
        assert rs.parm(name).parmTemplate().help(), name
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
    legacy_ooc = rs.parm("cycles_out_of_core")
    if legacy_ooc is not None:
        legacy_ooc.set(0)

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
        "cycles:out_of_core": False,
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
    texture_target = rs.parmTemplateGroup().find("cycles_vram_limit_mb")
    texture_target_label = texture_target.label() if texture_target else None
    legacy_hidden = legacy_ooc is not None and legacy_ooc.parmTemplate().isHidden()
    record(
        "rendersettings_usd_attrs",
        rs_prim.IsValid() and not rs_missing and not rs_mismatch
        and texture_target_label == "Texture Memory Target (MB)" and legacy_hidden,
        f"missing={rs_missing} mismatch={rs_mismatch} "
        f"texture_target_label={texture_target_label!r} legacy_out_of_core_hidden={legacy_hidden}",
    )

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

    record("tx_srgb_pixel", *check_tx_pixel())

    from cycles_houdini import (material_builder, node_catalog, object_render_setup,
                                quick_material, render_output, render_target_graph, universal_light)
    catalog = node_catalog.load_catalog()
    node_catalog.load_ui_annotations(catalog)
    for creator in (material_builder.create_cycles_material_builder_node,
                    object_render_setup.create_object_render_setup,
                    render_output.create_render_output,
                    render_target_graph.create_render_target_graph,
                    universal_light.create_universal_light):
        try:
            created = creator()
            record(creator.__name__, bool(created and created.path()), str(created))
        except Exception as exc:
            record(creator.__name__, False, str(exc))
    quick_path = quick_material.package_hda_path()
    hou.hda.installFile(str(quick_path), change_oplibraries_file=False, force_use_assets=True)
    quick = hou.node("/obj").createNode("geo").createNode(quick_material.HDA_TYPE_NAME)
    record("quick_material_sop", quick.type().name() == quick_material.HDA_TYPE_NAME, quick.path())
    check_tab_menu_creators(hou, record)
    import hashlib
    package_dir = package_dir.resolve()
    manifest = json.loads((package_dir / "cycles/package_manifest.json").read_bytes())
    definitions = []
    for node in hou.node("/").allSubChildren():
        if not node.type().name().startswith("cycles::"):
            continue
        definition = node.type().definition()
        library = Path(definition.libraryFilePath()).resolve() if definition else None
        relative = library.relative_to(package_dir).as_posix() if library and library.is_relative_to(package_dir) else None
        actual = hashlib.sha256(library.read_bytes()).hexdigest() if library and library.is_file() else None
        expected = manifest["files"].get(relative, {}).get("sha256", "").lower()
        definitions.append({"node": node.path(), "type": node.type().name(), "library": str(library),
                            "sha256": actual, "candidate_definition": bool(relative and actual == expected)})
    record("staged_hda_definitions", bool(definitions) and all(item["candidate_definition"] for item in definitions),
           json.dumps(definitions))
    modules = []
    for name, module in sorted(sys.modules.items()):
        if name != "cycles_houdini" and not name.startswith("cycles_houdini."):
            continue
        filename = getattr(module, "__file__", None)
        source = Path(filename).resolve() if filename else None
        relative = source.relative_to(package_dir).as_posix() if source and source.is_relative_to(package_dir) else None
        actual = hashlib.sha256(source.read_bytes()).hexdigest() if source and source.is_file() else None
        expected = manifest["files"].get(relative, {}).get("sha256", "").lower()
        modules.append({"module": name, "path": str(source), "sha256": actual,
                        "candidate_module": bool(relative and actual == expected)})
    record("staged_python_modules", bool(modules) and all(item["candidate_module"] for item in modules), json.dumps(modules))
    failed = [c for c in checks if c["status"] != "pass"]
    return {
        "gate": "gate_1_ui_plumbing",
        "status": "pass" if not failed else "fail",
        "houdini_version": hou.applicationVersionString(),
        "skipped_count": 0,
        "checks": checks,
    }


def check_tab_menu_creators(hou, record) -> None:
    """Run the Tab-menu creators through Houdini's real SOP/VOP tool functions.

    hython has no network editor, so only the final pane-level placement is replaced.
    """
    import toolutils
    from cycles_houdini import quick_material, shader_nodes, vop_quick_material

    def place(scriptargs, nodetypename, nodename=None, nodetypecategory=None, exact_node_type=True):
        return scriptargs["parent"].createNode(nodetypename, nodename, exact_type_name=exact_node_type)

    geo = hou.node("/obj").createNode("geo", "tab_menu_creators")
    mat = hou.node("/mat") or hou.node("/").createNode("mat")
    original = toolutils.genericTool, toolutils.activePane
    toolutils.genericTool, toolutils.activePane = place, lambda scriptargs: None
    try:
        for creator, parent, name in (
                (quick_material.create_quick_material_node, geo, "cycles_quick_material"),
                (vop_quick_material.create_cycles_vop_quick_material, mat, vop_quick_material.HDA_NODE_NAME),
                (shader_nodes.create_cycles_material_builder, mat, "cyclesmaterial")):
            try:
                node = creator({"parent": parent})
                record(creator.__name__, node.parent() == parent and node.name().startswith(name), node.path())
            except Exception as exc:
                record(creator.__name__, False, f"{type(exc).__name__}: {exc}")
    finally:
        toolutils.genericTool, toolutils.activePane = original


def main() -> int:
    import argparse
    import subprocess
    import tempfile

    parser = argparse.ArgumentParser()
    parser.add_argument("--inner", action="store_true")
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--receipt", type=Path, default=Path(__file__).resolve().parents[2] / "receipts" / "gate_1.json")
    parser.add_argument("--hython", default=houdini_executable("hython"))
    args = parser.parse_args()

    if args.inner:
        result = run_inner(args.package_dir)
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "pass" else 1

    with tempfile.TemporaryDirectory(prefix="hc_gate1_") as td:
        tmp_root = Path(td)
        (tmp_root / f"houdini{houdini_major_minor()}").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["HOUDINI_USER_PREF_DIR"] = str(tmp_root / "houdini__HVER__")
        env["HOUDINI_PACKAGE_DIR"] = str(args.package_dir.resolve())
        env["HOUDINI_TEMP_DIR"] = str(tmp_root)
        env["CYCLES_DEVICE"] = gpu_backend()
        env["HC_GATE_EXPECTED_DELEGATE_CACHE"] = os.environ.get("HOUDINI_ACTIVE_RENDER_DELEGATE_COUNT", "2")
        env.pop("PXR_PLUGINPATH_NAME", None)
        proc = subprocess.run(
            [args.hython, str(Path(__file__).resolve()), "--inner", "--package-dir", str(args.package_dir.resolve()),
             "--receipt", str(args.receipt.resolve())],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        print(proc.stdout)
        if proc.stderr.strip():
            print("STDERR:", proc.stderr.strip()[:1200])
        if proc.returncode:
            return proc.returncode

        # Verify Houdini package expansion preserves an explicit user override.
        override_env = dict(env, HOUDINI_ACTIVE_RENDER_DELEGATE_COUNT="1")
        override = subprocess.run(
            [args.hython, "-c", "import hou; value = hou.getenv('HOUDINI_ACTIVE_RENDER_DELEGATE_COUNT'); print('delegate_cache=' + str(value)); assert value == '1'"],
            env=override_env, capture_output=True, text=True, timeout=60, check=False,
        )
        result = json.loads(args.receipt.read_text(encoding="utf-8"))
        override_ok = override.returncode == 0 and "delegate_cache=1" in override.stdout
        result["checks"].append({"name": "package_delegate_cache_override",
                                 "status": "pass" if override_ok else "fail",
                                 "detail": (override.stdout + override.stderr)[-1200:]})
        if not override_ok:
            result["status"] = "fail"
        args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

        # Exercise the classic output driver in its own process, including HIP reload.
        classic = Path(__file__).resolve().parents[1] / "classic" / "final_tiled_concave.py"
        witness = tmp_root / "classic.json"
        render = subprocess.run(
            [args.hython, str(classic), "--package-dir", str(args.package_dir.resolve()),
             "--out-dir", str(args.receipt.resolve().parent), "--receipt", str(witness)],
            env=env, capture_output=True, text=True, timeout=480, check=False,
        )
        result = json.loads(args.receipt.read_text(encoding="utf-8"))
        detail = json.loads(witness.read_text(encoding="utf-8")) if witness.is_file() else {}
        ok = render.returncode == 0 and len(detail.get("renders", [])) == 2
        if not ok:
            result["status"] = "fail"
            detail["error"] = (render.stdout + render.stderr)[-2400:]
        result["checks"].append({"name": "classic_tiled_concave_reopen",
                                 "status": "pass" if ok else "fail", "detail": detail})
        print(json.dumps(result["checks"][-1]))

        direction = subprocess.run(
            [args.hython, str(classic.with_name("environment_direction.py")),
             "--package-dir", str(args.package_dir.resolve()),
             "--out-dir", str(args.receipt.resolve().parent)],
            env=env, capture_output=True, text=True, timeout=240, check=False,
        )
        aligned = direction.returncode == 0
        if not aligned:
            result["status"] = "fail"
        result["checks"].append({"name": "classic_environment_direction",
                                 "status": "pass" if aligned else "fail",
                                 "detail": (direction.stdout + direction.stderr)[-2400:]})
        args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result["checks"][-1]))
        return 0 if override_ok and ok and aligned else 1


if __name__ == "__main__":
    from gate_identity import run_identified_gate
    raise SystemExit(run_identified_gate(main, "gate_1.json"))
