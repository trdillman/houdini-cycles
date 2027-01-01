#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Gate 4: Commit-First, Hash-Matched Release Gate Orchestrator.

Enforces clean committed git tree (unless --allow-dirty is explicitly passed for dev),
records git_head, package manifest/DLL sha256, Houdini build version, GPU model/driver,
runs Gates 1, 2, 3, and writes `receipts/gate_4.json`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def git_info(repo_root: Path) -> tuple[str, str]:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_root, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo_root, text=True).strip()
    return head, dirty


def check_receipt(name: str, data: dict, head: str) -> bool:
    if data.get("status") != "pass" or data.get("git_head", head) != head:
        return False
    if name == "gate_abi_audit":
        return (
            data.get("scanned_binary_count", 0) > 0
            and data.get("forbidden_collisions") == []
            and data.get("forbidden_imports", []) == []
            and data.get("leaked_exports", []) == []
        )
    checks = data.get("checks", [])
    names = {c.get("name") for c in checks}
    minimum, required = {
        "gate_1": (24, {"package_delegate_cache_default", "package_delegate_cache_override", "create_quick_material_node", "create_cycles_vop_quick_material",
            "create_cycles_material_builder", "classic_tiled_concave_reopen", "classic_environment_direction", "quick_material_sop", "create_cycles_material_builder_node",
            "create_object_render_setup", "create_render_output", "create_render_target_graph",
            "create_universal_light", "tx_srgb_pixel"}),
        "gate_2": (67, {
            "karma_vs_cycles_mtlx_parity",
            "dome_centre", "dome_yaw", "dome_pitch", "dome_pole_z",
            "analytic_shapes",
            "camera_fisheye_equisolid_stage_scale",
            "vram_texture_budget",
            "light_linking_isolation",
            "light_material_procedural",
            "lpe_karma_syntax",
            "openpbr12_haze_emission",
            "gltf_pbr_ablation",
            "vex_principled_ablation",
            "kma_hair_ablation",
            "multi_instancer_shared_proto",
            "native_glossy",
            "native_noise",
            "artist_emit_tex",
            "artist_z_mx_emit",
            "artist_q_red_mtlx_green_preview",
            "artist_inst_red",
            "orm_channels",
            "corner_normal_matches_vertex",
            "corner_normal_changes_light",
            "neutral_tangent_map",
            "subdivision_hole",
            "varying_width_visible",
            "varying_width_matches_vertex",
            "curve_bspline",
            "curve_catmullRom",
            "curve_cubic_bases",
            "packed_r",
            "packed_g",
            "scalar_primvar",
            "mtlx_transmission",
            "mtlx_mix",
            "prototype_attribute_isolation", "prototype_width_isolation", "asymmetric_crop",
            "curve_shutter",
            "point_shutter",
            "mtlx_image_float",
            "mtlx_normalmap",
            "osl_discovered_identifier",
            "composition_volume_cryptomatte",
        }),
        "gate_3": (9, {"live_copernicus_op_texture", "live_aperture_reset", "live_shutter_edit", "live_depth_only_restore",
                      "live_classic_timeline", "viewport_hud_overlay", "windowed_viewport_ipr"}),
    }[name]
    return (len(checks) >= minimum and required <= names and len(names) == len(checks) and all(names)
            and data.get("skipped_count") == 0 and all(c.get("status") == "pass" for c in checks))


def gpu_info() -> dict:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"gpu_name": "unknown", "driver_version": "unknown"}
    proc = subprocess.run(
        [smi, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"gpu_name": "unknown", "driver_version": "unknown"}
    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    return {
        "gpu_name": parts[0] if len(parts) > 0 else "unknown",
        "driver_version": parts[1] if len(parts) > 1 else "unknown",
        "vram_total": parts[2] if len(parts) > 2 else "unknown",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", type=Path, default=Path(__file__).resolve().parents[2] / "dist" / "h21")
    parser.add_argument("--hfs", type=Path, help="Native Houdini installation; inherited by every gate")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--skip-gui", action="store_true")
    args = parser.parse_args()
    args.package_dir = args.package_dir.resolve()
    if args.hfs is not None:
        os.environ["HFS"] = str(args.hfs.resolve())
        os.environ["HOUDINI_ROOT"] = str(args.hfs.resolve())
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

    repo_root = Path(__file__).resolve().parents[2]
    receipts_dir = repo_root / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)

    head, dirty = git_info(repo_root)
    if dirty and not args.allow_dirty:
        print("FAIL (Gate 4): Dirty working tree detected:\n" + dirty, file=sys.stderr)
        return 1

    manifest_path = args.package_dir / "cycles" / "package_manifest.json"
    # Never reuse a passing receipt left behind by a failed or interrupted subprocess.
    archive = receipts_dir / "previous" / uuid.uuid4().hex
    archive.mkdir(parents=True)
    for filename in ("gate_abi_audit", "gate_1", "gate_2", "gate_3", "gate_clean_install", "gate_4"):
        previous = receipts_dir / (filename + ".json")
        if previous.exists():
            previous.replace(archive / previous.name)
    package_sha256 = sha256_file(manifest_path) if manifest_path.is_file() else ""
    gpu = gpu_info()

    gates = [
        ("gate_abi_audit", [sys.executable, str(repo_root / "tools" / "ci" / "check_dll_abi.py"), "--package-dir", str(args.package_dir), "--out", str(receipts_dir / "gate_abi_audit.json")]),
        ("gate_1", [sys.executable, str(repo_root / "tests" / "e2e_husk" / "gate1_ui_plumbing.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_1.json")]),
        ("gate_2", [sys.executable, str(repo_root / "tests" / "e2e_husk" / "gate2_causal_ablations.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_2.json")]),
        ("gate_3", [sys.executable, str(repo_root / "tests" / "e2e_viewport" / "gate3_viewport_ipr.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_3.json")] + (["--skip-gui"] if args.skip_gui else [])),
    ]

    gate_summaries = []
    total_skipped = 0
    all_passed = True

    for name, cmd in gates:
        print(f"=== Running {name} ===")
        proc = subprocess.run(cmd, cwd=repo_root, check=False)
        receipt_path = receipts_dir / f"{name}.json"
        data = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
        skipped = int(data.get("skipped_count", 0))
        total_skipped += skipped
        passed = proc.returncode == 0 and check_receipt(name, data, head) and skipped == 0
        if passed:
            data.update(git_head=head, package_manifest_sha256=package_sha256)
            receipt_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        if not passed:
            all_passed = False
        gate_summaries.append({
            "gate": name,
            "status": "pass" if passed else "fail",
            "returncode": proc.returncode,
            "skipped_count": skipped,
            "receipt": str(receipt_path),
        })

    # Build versioned release ZIP and run isolated clean-install ZIP gate
    zip_sha256 = ""
    zip_path_str = ""
    zip_verified = False
    ci_data = {}
    clean_install_ok = False
    clean_receipt_path = receipts_dir / "gate_clean_install.json"
    print("=== Building versioned release ZIP ===")
    zip_proc = subprocess.run(
        [sys.executable, str(repo_root / "tools" / "package" / "build_release_zip.py"),
         "--package-dir", str(args.package_dir), "--receipts-dir", str(receipts_dir)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if zip_proc.returncode == 0 and zip_proc.stdout.strip():
        zip_info = json.loads(zip_proc.stdout.strip())
        zip_sha256 = zip_info.get("zip_sha256", "")
        zip_path_str = zip_info.get("zip_path", "")
        zip_verified = (
            zip_info.get("git_head") == head
            and zip_info.get("git_dirty") is False
            and zip_info.get("package_manifest_sha256") == package_sha256
            and set(zip_info.get("receipts_included", [])) == {name + ".json" for name, _ in gates}
        )
        print(f"ZIP built: {zip_path_str} ({zip_sha256})")
        print("=== Running gate_clean_install_zip ===")
        ci_proc = subprocess.run(
            [sys.executable, str(repo_root / "tests" / "e2e_husk" / "gate_clean_install_zip.py"),
             "--zip-path", zip_path_str, "--receipt", str(clean_receipt_path)],
            cwd=repo_root,
            check=False,
        )
        ci_data = json.loads(clean_receipt_path.read_text(encoding="utf-8")) if clean_receipt_path.is_file() else {}
        clean_install_ok = (
            ci_proc.returncode == 0
            and ci_data.get("status") == "pass"
            and ci_data.get("clean_env_verified") is True
            and ci_data.get("zip_sha256") == zip_sha256
            and ci_data.get("git_head") == head
        )
        gate_summaries.append({
            "gate": "gate_clean_install_zip",
            "status": "pass" if clean_install_ok else "fail",
            "returncode": ci_proc.returncode,
            "skipped_count": 0,
            "receipt": str(clean_receipt_path),
        })
    else:
        print("FAIL: build_release_zip.py failed:\n" + (zip_proc.stderr or zip_proc.stdout), file=sys.stderr)
        gate_summaries.append({
            "gate": "gate_clean_install_zip",
            "status": "fail",
            "returncode": zip_proc.returncode,
            "skipped_count": 0,
            "error": "build_release_zip_failed",
        })

    if not clean_install_ok:
        all_passed = False

    abi_receipt_path = receipts_dir / "gate_abi_audit.json"
    abi_ok = (
        abi_receipt_path.is_file()
        and json.loads(abi_receipt_path.read_text(encoding="utf-8")).get("status") == "pass"
    )
    final_head, final_dirty = git_info(repo_root)
    unchanged = (final_head == head and not final_dirty and manifest_path.is_file()
                 and sha256_file(manifest_path) == package_sha256 and bool(zip_path_str)
                 and Path(zip_path_str).is_file() and sha256_file(Path(zip_path_str)) == zip_sha256)
    gate4 = {
        "gate": "gate_4_commit_receipts",
        "status": "pass" if (all_passed and abi_ok and not dirty and total_skipped == 0 and unchanged and zip_verified) else "fail",
        "git_head": head,
        "git_dirty": bool(dirty or final_dirty),
        "source_and_artifacts_unchanged": unchanged,
        "abi_audit_passed": abi_ok,
        "abi_audit_receipt": str(abi_receipt_path),
        "package_manifest_sha256": package_sha256,
        "release_zip_path": zip_path_str,
        "release_zip_sha256": zip_sha256,
        "clean_install_verified": clean_install_ok,
        "zip_receipts_verified": zip_verified,
        "houdini_version": ci_data.get("houdini_version", "unverified"),
        "active_backend": ci_data.get("active_backend", "OPTIX" if ci_data.get("optix_active") else "unverified"),
        "platform": sys.platform,
        "hfs": os.environ.get("HFS", os.environ.get("HOUDINI_ROOT", "")),
        "gpu": gpu,
        "skipped_count": total_skipped,
        "gates": gate_summaries,
    }
    (receipts_dir / "gate_4.json").write_text(json.dumps(gate4, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(gate4, indent=2))
    return 0 if gate4["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
