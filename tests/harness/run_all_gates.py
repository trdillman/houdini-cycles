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

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/package"))
from qualification import LEGACY_GATES, aggregate_native_packets, digest, export_native_packet, parity_errors
from platform_layout import normalize_platform, plugin_paths
from houdini_runtime import gpu_backend, hfs_root
from package_provenance import PACKAGE_MANIFEST, require_current_sources, verify_staged_package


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


def final_package_identity(repo_root: Path, package_dir: Path, manifest_sha: str, plugins: dict[str, str]) -> dict:
    """Observe the complete payload and external engine again after clean install."""
    package, _, encoded = verify_staged_package(repo_root, package_dir)
    actual_manifest = hashlib.sha256(encoded).hexdigest()
    actual_plugins = {name: digest(package_dir / name) for name in plugins}
    if actual_manifest.lower() != manifest_sha.lower() or actual_plugins != plugins or len(actual_plugins) != 4:
        raise ValueError("Final package manifest or renderer identities changed during qualification")
    if (package_dir / PACKAGE_MANIFEST).read_bytes() != encoded:
        raise ValueError("Package manifest changed during final verification")
    require_current_sources(repo_root, package["build"])
    return {"package_manifest_sha256": actual_manifest, "plugins_sha256": actual_plugins, "build": package["build"]}


def _check_receipt(name: str, data: dict, head: str) -> bool:
    if not isinstance(data, dict):
        return False
    if data.get("status") != "pass" or data.get("git_head") != head:
        return False
    if name != "gate_parity" and (data.get("git_dirty") is not False or
            data.get("source_and_artifacts_unchanged") is not True or
            data.get("build", {}).get("source", {}).get("git_head") != head or
            not data.get("package_manifest_sha256") or len(data.get("plugins_sha256", {})) != 4):
        return False
    if name == "gate_abi_audit":
        return (
            data.get("scanned_binary_count", 0) > 0
            and data.get("forbidden_collisions") == []
            and data.get("forbidden_imports", []) == []
            and data.get("leaked_exports", []) == []
        )
    if name == "gate_parity":
        return not parity_errors(data, head, data.get("package_manifest_sha256", ""), data.get("plugins_sha256", {}))
    checks = data.get("checks", [])
    names = {c.get("name") for c in checks}
    minimum, required = LEGACY_GATES[name]

    return (len(checks) >= minimum and required <= names and len(names) == len(checks) and all(names)
            and data.get("skipped_count") == 0 and all(c.get("status") == "pass" for c in checks))


def check_receipt(name: str, data: dict, head: str) -> bool:
    try:
        return _check_receipt(name, data, head)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return False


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
    parser.add_argument("--native-build-dir", type=Path, required=True, help="Same native build as the package; GPU CTests must be ON")
    parser.add_argument("--gallery-assets", type=Path, required=True, help="Complete seven generated production gallery workloads")
    parser.add_argument("--aces-config", type=Path, required=True, help="Actual OCIO config using ACEScg scene_linear and aces_interchange")
    parser.add_argument("--materialx-corpus-dir", type=Path, required=True, help="Pinned official ASWF MaterialX corpus with complete native inventory")
    parser.add_argument("--subdivision-reference", type=Path, required=True, help="Actual independent native Karma subdivision reference receipt and its eighteen retained renders")
    parser.add_argument("--catalog", type=Path, default=Path(__file__).resolve().parents[2] / "src/hdCycles/resources/cycles_node_catalog.json")
    parser.add_argument("--backend", choices=["CUDA", "OPTIX", "HIP", "METAL"], default=gpu_backend())
    parser.add_argument("--native-packet", type=Path, action="append", default=[], help="Transferred qualification packets for the other native workers/backends")
    parser.add_argument("--qualification-packet-dir", type=Path, help="Fresh output directory for this native packet and its raw evidence")
    parser.add_argument("--parity-out-dir", type=Path, help="Fresh raw parity output directory; defaults inside the native build")
    parser.add_argument("--release-dir", type=Path, help="Release ZIP directory; defaults beside the staged package")
    parser.add_argument("--release-profile", choices=("full", "windows-h21"), default="full",
                        help="windows-h21 records the user's explicit deferral; all Windows/CPU gates remain mandatory")
    for field in ("mcp-config", "preference-root", "display-trace", "native-log"):
        parser.add_argument("--artist-" + field, type=Path, help="Existing leased Phase2 GUI input; the harness never launches a GUI")
    for field in ("session-id", "agent-id", "run-token"):
        parser.add_argument("--artist-" + field, help="Exact existing leased Phase2 GUI identity")
    args = parser.parse_args()
    args.package_dir = args.package_dir.resolve()
    if args.hfs is not None:
        os.environ["HFS"] = str(args.hfs.resolve())
        os.environ["HOUDINI_ROOT"] = str(args.hfs.resolve())
    args.hfs = args.hfs or hfs_root()
    if args.hfs is None:
        parser.error("A real native Houdini installation is required (--hfs)")
    os.environ["HC_TEST_DEVICE"] = args.backend
    os.environ["CYCLES_DEVICE"] = args.backend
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
    for filename in ("gate_abi_audit", "gate_1", "gate_2", "gate_3", "gate_parity", "gate_clean_install", "gate_4", "qualification"):
        previous = receipts_dir / (filename + ".json")
        if previous.exists():
            previous.replace(archive / previous.name)
    package_sha256 = sha256_file(manifest_path) if manifest_path.is_file() else ""
    native_platform = normalize_platform(sys.platform)
    plugins_sha256 = {name: digest(args.package_dir / name) for name in plugin_paths(native_platform).values()
                      if (args.package_dir / name).is_file()}
    gpu = gpu_info()

    gates = [
        ("gate_abi_audit", [sys.executable, str(repo_root / "tools" / "ci" / "check_dll_abi.py"), "--package-dir", str(args.package_dir), "--out", str(receipts_dir / "gate_abi_audit.json")]),
        ("gate_1", [sys.executable, str(repo_root / "tests" / "e2e_husk" / "gate1_ui_plumbing.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_1.json")]),
        ("gate_2", [sys.executable, str(repo_root / "tests" / "e2e_husk" / "gate2_causal_ablations.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_2.json")]),
        ("gate_3", [sys.executable, str(repo_root / "tests" / "e2e_viewport" / "gate3_viewport_ipr.py"), "--package-dir", str(args.package_dir), "--receipt", str(receipts_dir / "gate_3.json")] + (["--skip-gui"] if args.skip_gui else [])),
        ("gate_parity", [sys.executable, str(repo_root / "tests/harness/run_parity_gates.py"),
         "--package-dir", str(args.package_dir), "--native-build-dir", str(args.native_build_dir.resolve()),
         "--gallery-assets", str(args.gallery_assets.resolve()), "--hfs", str(args.hfs.resolve()),
         "--aces-config", str(args.aces_config.resolve()),
         "--materialx-corpus-dir", str(args.materialx_corpus_dir.resolve()),
         "--subdivision-reference", str(args.subdivision_reference.resolve()),
         "--catalog", str(args.catalog.resolve()), "--backend", args.backend,
         "--out-dir", str(args.parity_out_dir or args.native_build_dir.resolve() / "qualification" / uuid.uuid4().hex),
         "--receipt", str(receipts_dir / "gate_parity.json")]),
    ]
    if normalize_platform(sys.platform) == "windows":
        for field in ("mcp_config", "preference_root", "display_trace", "native_log", "session_id", "agent_id", "run_token"):
            value = getattr(args, "artist_" + field)
            if not value:
                parser.error("Windows qualification requires --artist-" + field.replace("_", "-") + " for an explicitly leased GUI")
            next(command for name, command in gates if name == "gate_parity").extend(
                ["--artist-" + field.replace("_", "-"), str(value.resolve() if isinstance(value, Path) else value)])

    gate_summaries = []
    total_skipped = 0
    all_passed = True

    for name, cmd in gates:
        print(f"=== Running {name} ===")
        proc = subprocess.run(cmd, cwd=repo_root, check=False)
        receipt_path = receipts_dir / f"{name}.json"
        try:
            data = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
            if not isinstance(data, dict):
                raise ValueError("receipt must be an object")
            skipped = int(data.get("skipped_count", 0))
        except (OSError, ValueError, TypeError) as error:
            data, skipped = {"status": "fail", "error": str(error)}, 0
        total_skipped += skipped
        passed = proc.returncode == 0 and check_receipt(name, data, head) and skipped == 0
        passed = passed and data.get("plugins_sha256") == plugins_sha256 and str(data.get("package_manifest_sha256", "")).upper() == package_sha256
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
         "--package-dir", str(args.package_dir), "--receipts-dir", str(receipts_dir), "--require-qualification",
         "--out-dir", str(args.release_dir or args.package_dir.parent / "releases")],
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
    unchanged = unchanged and len(plugins_sha256) == 4 and plugins_sha256 == {
        name: digest(args.package_dir / name) for name in plugins_sha256 if (args.package_dir / name).is_file()}
    final_identity, final_identity_error = {}, None
    try:
        final_identity = final_package_identity(repo_root, args.package_dir, package_sha256, plugins_sha256)
    except (OSError, ValueError, KeyError, TypeError) as error:
        unchanged = False
        final_identity_error = str(error)
    gate4 = {
        "gate": "gate_4_commit_receipts",
        "status": "pass" if (all_passed and abi_ok and not dirty and total_skipped == 0 and unchanged and zip_verified) else "fail",
        "git_head": head,
        "git_dirty": bool(dirty or final_dirty),
        "source_and_artifacts_unchanged": unchanged,
        "final_package_identity": final_identity,
        "final_package_identity_error": final_identity_error,
        "abi_audit_passed": abi_ok,
        "abi_audit_receipt": str(abi_receipt_path),
        "package_manifest_sha256": package_sha256,
        "plugins_sha256": plugins_sha256,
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
    packets = list(args.native_packet)
    packet_error = None
    if gate4["status"] == "pass":
        try:
            packet_dir = args.qualification_packet_dir or args.native_build_dir.resolve() / "qualification_packets" / uuid.uuid4().hex
            packets.append(export_native_packet(receipts_dir / "gate_4.json", receipts_dir / "gate_parity.json", packet_dir))
        except (OSError, ValueError, KeyError, TypeError) as error:
            packet_error = str(error)
    qualification = aggregate_native_packets(packets, head, args.release_profile)
    qualification.update(native_gate_4_status=gate4["status"], native_gate_4_sha256=digest(receipts_dir / "gate_4.json"))
    if packet_error:
        qualification.update(status="blocked", native_packet_error=packet_error)
    if gate4["status"] != "pass":
        qualification["status"] = "fail"
    (receipts_dir / "qualification.json").write_text(json.dumps(qualification, indent=2) + "\n", encoding="utf-8")
    (receipts_dir / "qualification_full_matrix.json").write_text(
        json.dumps(qualification.get("global_matrix", qualification), indent=2) + "\n", encoding="utf-8")
    print(json.dumps(qualification, indent=2))
    return 0 if gate4["status"] == "pass" and qualification["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
