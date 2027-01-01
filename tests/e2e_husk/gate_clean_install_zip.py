#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Isolated Clean-Install ZIP Verification Gate.

1. Verifies release ZIP SHA-256 and extracts into an empty temp directory outside the repo.
2. Re-hashes every extracted file against SHA256SUMS.txt inside the archive.
3. Launches `hython` in a scrubbed environment (only HOUDINI_PACKAGE_DIR=<extract_dir>),
   loads HDAs and hdCycles plugin, enumerates loaded DLL full paths via Win32
   EnumProcessModules/GetModuleFileNameW, and asserts hdCycles.dll, hdCyclesDiscovery.dll,
   sdrCycles.dll, and epoxy-0.dll resolve strictly inside <extract_dir>.
4. Runs standalone `husk -R HdCyclesPlugin --gpu` in the scrubbed env on a self-contained
   USD scene and asserts exit 0, non-black EXR (rms > 0.05 vs black), and OPTIX active.
5. Emits `receipts/gate_clean_install.json`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
from houdini_runtime import executable_name, gpu_backend, houdini_executable, houdini_major_minor, ocio_config, hfs_root

HYTHON_EXE = houdini_executable("hython")
HUSK_EXE = houdini_executable("husk")
OIIO_EXE = houdini_executable("hoiiotool")


def native_module_family(name: str) -> str:
    name = name.lower()
    if name.startswith("lib"):
        name = name[3:]
    name = re.sub(r"(?:\.so(?:\.[0-9]+)*|(?:\.[0-9]+)*\.dylib|\.dll)$", "", name)
    return "epoxy" if name == "epoxy-0" else name


def extract_native_zip(archive: zipfile.ZipFile, directory: Path) -> None:
    for info in archive.infolist():
        target = (directory / info.filename).resolve()
        if not target.is_relative_to(directory.resolve()):
            raise ValueError(f"ZIP entry escapes extraction directory: {info.filename}")
        mode = info.external_attr >> 16
        if mode & 0o170000 == 0o120000:
            raise ValueError(f"Unexpected symlink in qualified ZIP: {info.filename}")
        path = Path(archive.extract(info, directory))
        if os.name != "nt" and not info.is_dir() and mode & 0o777:
            path.chmod(mode & 0o777)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def build_scrubbed_env(extract_dir: Path, prefs_root: Path, repo_root: Path) -> dict[str, str]:
    (prefs_root / f"houdini{houdini_major_minor()}").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    for key in (
        "PXR_PLUGINPATH_NAME",
        "HOUDINI_OTLSCAN_PATH",
        "HOUDINI_TOOLBAR_PATH",
        "PYTHONPATH",
        "CYCLES_HOUDINI_ROOT",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
    ):
        env.pop(key, None)

    repo_str = str(repo_root.resolve()).lower()
    raw_path = env.get("PATH", "")
    clean_parts = []
    for entry in raw_path.split(os.pathsep):
        low = entry.lower()
        if repo_str in low or "\\dist\\h21" in low or "\\build\\win-h21" in low:
            continue
        clean_parts.append(entry)
    env["PATH"] = os.pathsep.join(clean_parts)
    env["HOUDINI_PACKAGE_DIR"] = str(extract_dir.resolve())
    env["HOUDINI_USER_PREF_DIR"] = str(prefs_root / "houdini__HVER__")
    env["CYCLES_DEVICE"] = gpu_backend()
    env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
    return env


HYTHON_DLL_PROBE = r'''
import ctypes
import json, os, sys
from pathlib import Path

# Suppress missing-DLL modal dialogs
if sys.platform == "win32":
    ctypes.windll.kernel32.SetErrorMode(0x0003)

extract_root = os.path.normcase(os.path.realpath(os.environ["HC_CLEAN_EXTRACT_DIR"]))

import hou
from pxr import Plug

# Instantiate all 3 Solaris HDAs
stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
rs = stage.createNode("cycles::rendersettings::1.0", "rs")
gs = stage.createNode("cycles::geomsettings::1.0", "gs")
mat = hou.node("/mat") or hou.node("/").createNode("matnet", "mat")
mb = mat.createNode("cycles::materialbuilder::1.0", "mb")

# Resolve through the extracted package, not a development Python path.
from cycles_houdini import (material_builder, node_catalog, object_render_setup,
                            quick_material, render_output, render_target_graph, universal_light)
if os.path.commonpath([extract_root, os.path.normcase(os.path.realpath(node_catalog.__file__))]) != extract_root:
    raise RuntimeError("Artist modules loaded outside the extracted ZIP")
catalog = node_catalog.load_catalog()
node_catalog.load_ui_annotations(catalog)
created = [material_builder.create_cycles_material_builder_node(),
           object_render_setup.create_object_render_setup(),
           render_output.create_render_output(),
           render_target_graph.create_render_target_graph(),
           universal_light.create_universal_light()]
quick_path = quick_material.package_hda_path()
if not quick_path.is_file():
    raise RuntimeError(f"Missing Quick Material asset {quick_path}")
hou.hda.installFile(str(quick_path), change_oplibraries_file=False, force_use_assets=True)
geo = hou.node("/obj").createNode("geo")
created.append(geo.createNode(quick_material.HDA_TYPE_NAME))
if any(node is None or not node.path() for node in created):
    raise RuntimeError("Package artist action did not create a live node")

# Load Hydra & Sdr plugins explicitly
reg = Plug.Registry()
loaded_plugins = []
for pname in ("hdCycles", "hdCyclesDiscovery", "sdrCycles"):
    p = reg.GetPluginWithName(pname)
    if p is not None:
        p.Load()
        loaded_plugins.append(pname)

# Inspect the modules actually loaded by this process on the native OS.
loaded_paths = []
if sys.platform == "win32":
    from ctypes import wintypes
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    psapi.EnumProcessModules.restype = wintypes.BOOL
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    psapi.GetModuleFileNameExW.restype = wintypes.DWORD
    proc = kernel32.GetCurrentProcess()
    hmods = (wintypes.HMODULE * 4096)()
    needed = wintypes.DWORD(0)
    if not psapi.EnumProcessModules(proc, hmods, ctypes.sizeof(hmods), ctypes.byref(needed)) or needed.value > ctypes.sizeof(hmods):
        raise RuntimeError("Could not enumerate all loaded modules")
    buf = ctypes.create_unicode_buffer(32768)
    for index in range(needed.value // ctypes.sizeof(wintypes.HMODULE)):
        if psapi.GetModuleFileNameExW(proc, hmods[index], buf, len(buf)) > 0:
            loaded_paths.append(buf.value)
elif sys.platform.startswith("linux"):
    for line in Path("/proc/self/maps").read_text().splitlines():
        fields = line.split(None, 5)
        if len(fields) == 6 and fields[5].startswith("/"):
            loaded_paths.append(fields[5].removesuffix(" (deleted)"))
elif sys.platform == "darwin":
    dyld = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    dyld._dyld_image_count.restype = ctypes.c_uint32
    dyld._dyld_get_image_name.argtypes = [ctypes.c_uint32]
    dyld._dyld_get_image_name.restype = ctypes.c_char_p
    for index in range(dyld._dyld_image_count()):
        name = dyld._dyld_get_image_name(index)
        if name:
            loaded_paths.append(os.fsdecode(name))
else:
    raise RuntimeError("No loaded-module provenance collector for " + sys.platform)
prefixes = ("hdcycles", "sdrcycles", "epoxy", "oslexec", "openimagedenoise", "embree4", "oslcomp")
resolved = {}
for path in loaded_paths:
    base = os.path.basename(path).lower()
    short = base[3:] if base.startswith("lib") else base
    if short.startswith(prefixes):
        resolved[base] = os.path.realpath(path)

print("PROBE_JSON:" + json.dumps({
    "loaded_plugins": loaded_plugins,
    "resolved_dlls": resolved,
    "extract_root": extract_root,
    "nodes": [rs.path(), gs.path(), mb.path()],
    "artist_nodes": [node.path() for node in created],
}))
'''


SELF_CONTAINED_SCENE = """#usda 1.0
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
        float focalLength = 28
        float horizontalAperture = 24
        float verticalAperture = 13.5
        float2 clippingRange = (0.1, 100)
        double3 xformOp:translate = (0, 0.8, 5.0)
        float3 xformOp:rotateXYZ = (-8, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }

    def Scope "Looks"
    {
        def Material "Mat"
        {
            token outputs:surface.connect = </World/Looks/Mat/Preview.outputs:surface>
            def Shader "Preview"
            {
                uniform token info:id = "UsdPreviewSurface"
                color3f inputs:diffuseColor = (0.9, 0.35, 0.15)
                float inputs:roughness = 0.4
                token outputs:surface
            }
        }
    }

    def Mesh "Hero" (prepend apiSchemas = ["MaterialBindingAPI"])
    {
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0, 1, 2, 3, 4, 7, 6, 5, 0, 4, 5, 1, 1, 5, 6, 2, 2, 6, 7, 3, 3, 7, 4, 0]
        point3f[] points = [(-0.8, -0.8, 0.8), (0.8, -0.8, 0.8), (0.8, 0.8, 0.8), (-0.8, 0.8, 0.8), (-0.8, -0.8, -0.8), (0.8, -0.8, -0.8), (0.8, 0.8, -0.8), (-0.8, 0.8, -0.8)]
        rel material:binding = </World/Looks/Mat>
        uniform token subdivisionScheme = "none"
    }

    def SphereLight "Key"
    {
        float inputs:intensity = 50
        float inputs:radius = 0.8
        double3 xformOp:translate = (-1.5, 3.0, 2.5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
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


def find_latest_zip(repo_root: Path) -> Path | None:
    rel_dir = repo_root / "dist" / "releases"
    if not rel_dir.is_dir():
        return None
    zips = sorted(rel_dir.glob("cycles-for-houdini-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    return zips[0] if zips else None


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip-path", type=Path, default=None)
    parser.add_argument("--receipt", type=Path, default=repo_root / "receipts" / "gate_clean_install.json")
    args = parser.parse_args()

    zip_path = args.zip_path.resolve() if args.zip_path else find_latest_zip(repo_root)
    if zip_path is None or not zip_path.is_file():
        report = {"gate": "gate_clean_install_zip", "status": "fail", "error": "release_zip_not_found"}
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 1

    zip_sha = sha256_file(zip_path)
    extract_dir = Path(tempfile.gettempdir()) / f"cycles_clean_gate_{uuid.uuid4().hex[:10]}"
    prefs_root = Path(tempfile.gettempdir()) / f"cycles_clean_prefs_{uuid.uuid4().hex[:10]}"
    extract_dir.mkdir(parents=True, exist_ok=True)
    prefs_root.mkdir(parents=True, exist_ok=True)

    try:
        # 1. Extract & verify SHA256SUMS.txt
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"Corrupt ZIP entry: {bad}")
            extract_native_zip(zf, extract_dir)

        manifest = json.loads((extract_dir / "release_manifest.json").read_text(encoding="utf-8"))
        sums_lines = (extract_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").strip().splitlines()
        expected: dict[str, str] = {}
        for line in sums_lines:
            digest, rel = line.split("  ", 1)
            expected[rel.strip()] = digest.strip().upper()

        mismatched: list[str] = []
        missing: list[str] = []
        for rel, exp_sha in expected.items():
            fp = extract_dir / rel
            if not fp.is_file():
                missing.append(rel)
            elif sha256_file(fp) != exp_sha:
                mismatched.append(rel)

        # Check no extra unmanifested files (excluding release_manifest.json & SHA256SUMS.txt)
        actual_rels = {
            p.relative_to(extract_dir).as_posix()
            for p in extract_dir.rglob("*")
            if p.is_file()
        }
        extra = sorted(actual_rels - set(expected.keys()) - {"release_manifest.json", "SHA256SUMS.txt"})

        hash_ok = not (missing or mismatched or extra)
        required_notices = ["cycles/LICENSE", "cycles/NOTICE", "cycles/THIRD_PARTY_NOTICES.txt"]
        missing_notices = [n for n in required_notices if n not in expected or not (extract_dir / n).is_file()]
        notices_verified = not missing_notices

        # 2. Scrubbed-env hython DLL provenance check
        env = build_scrubbed_env(extract_dir, prefs_root, repo_root)
        env["HC_CLEAN_EXTRACT_DIR"] = str(extract_dir)
        probe_py = prefs_root / "dll_probe.py"
        probe_py.write_text(HYTHON_DLL_PROBE, encoding="utf-8")
        hp = subprocess.run([HYTHON_EXE, str(probe_py)], env=env, capture_output=True, text=True, timeout=60, check=False)
        probe_data = {}
        for line in (hp.stdout or "").splitlines():
            if line.startswith("PROBE_JSON:"):
                probe_data = json.loads(line[len("PROBE_JSON:"):])

        resolved_dlls = probe_data.get("resolved_dlls", {})
        required_dlls = ["hdcycles.dll", "hdcyclesdiscovery.dll", "sdrcycles.dll", "epoxy-0.dll",
                         "oslexec.dll", "openimagedenoise.dll"]
        if sys.platform != "win32":
            # Match runtime SONAMEs while requiring every same-family loaded
            # module to originate inside the extracted candidate.
            families = ("hdcycles", "hdcyclesdiscovery", "sdrcycles", "epoxy", "oslexec", "openimagedenoise")
            required_dlls = []
            for family in families:
                matches = [name for name in resolved_dlls if native_module_family(name) == family]
                required_dlls.extend(matches or [family + ":missing"])

        dll_checks = {}
        # The Windows build uses BVH2. OSL compilation belongs in the child only.
        forbidden = sorted(name for name in resolved_dlls if native_module_family(name) in {"embree4", "oslcomp"})
        all_dlls_isolated = not forbidden
        for name in required_dlls:
            path = resolved_dlls.get(name, "")
            inside = bool(path) and Path(path).resolve().is_relative_to(extract_dir.resolve())
            valid = (bool(path) and Path(path).resolve().parent == Path(HYTHON_EXE).resolve().parent
                     if name == "openimagedenoise.dll" else inside)
            if sys.platform != "win32" and native_module_family(name) == "openimagedenoise" and path:
                sdk = hfs_root()
                valid = inside or (sdk is not None and Path(path).resolve().is_relative_to(sdk.resolve()))
            dll_checks[name] = {"path": path, "inside_extract_dir": inside, "valid_origin": valid}
            if not valid:
                all_dlls_isolated = False

        # 3. Standalone husk render in scrubbed env
        scene_path = prefs_root / "clean_scene.usda"
        scene_path.write_text(SELF_CONTAINED_SCENE, encoding="utf-8")
        out_exr = prefs_root / "clean_out.exr"
        black_exr = prefs_root / "black.exr"
        diag_log = prefs_root / "gpu_diag.log"
        husk_env = dict(env)
        husk_env["HDCYCLES_GPU_DIAGNOSTICS"] = "1"
        husk_env["HDCYCLES_GPU_DIAGNOSTICS_FILE"] = str(diag_log)
        subprocess.run([OIIO_EXE, "--create", "160x90", "4", "-o", str(black_exr)], capture_output=True, check=False)
        import sys as _sys
        _sys.path.insert(0, str(repo_root / "tests" / "e2e_viewport"))
        from vram_tracker import sample_pid_tree as _sample_pid_tree
        import time as _time
        husk_cmd = [HUSK_EXE, "-R", "HdCyclesPlugin", "--gpu", "-V", "2", "-r", "160", "90", "-s", "/Render/rendersettings", "-o", str(out_exr), str(scene_path)]
        husk_stdout_log = prefs_root / "husk_stdout.log"
        husk_stderr_log = prefs_root / "husk_stderr.log"
        with husk_stdout_log.open("w", encoding="utf-8") as fh_out, husk_stderr_log.open("w", encoding="utf-8") as fh_err:
            husk_p = subprocess.Popen(husk_cmd, env=husk_env, stdout=fh_out, stderr=fh_err, text=True)
            husk_peak_dedicated_mb = 0.0
            telemetry_available = False
            _t0 = _time.perf_counter()
            while husk_p.poll() is None:
                s = _sample_pid_tree(husk_p.pid, "clean_husk")
                if s.get("available", False):
                    telemetry_available = True
                    husk_peak_dedicated_mb = max(husk_peak_dedicated_mb, float(s.get("dedicated_mb", 0.0)))
                if _time.perf_counter() - _t0 > 120:
                    husk_p.kill()
                    break
                _time.sleep(0.15)
            husk_rc = husk_p.wait()
        h_out = husk_stdout_log.read_text(encoding="utf-8", errors="replace") if husk_stdout_log.is_file() else ""
        h_err = husk_stderr_log.read_text(encoding="utf-8", errors="replace") if husk_stderr_log.is_file() else ""
        diag_text = diag_log.read_text(encoding="utf-8", errors="replace") if diag_log.is_file() else ""
        husk_log = (h_out or "") + "\n" + (h_err or "") + "\n" + diag_text
        backend = gpu_backend()
        optix_active = (f"active_session_device type={backend}" in husk_log) and (husk_peak_dedicated_mb >= 200.0) and telemetry_available
        diff_rms = 0.0
        if out_exr.is_file() and black_exr.is_file():
            dp = subprocess.run([OIIO_EXE, str(out_exr), str(black_exr), "--diff"], capture_output=True, text=True, check=False)
            m = re.search(r"RMS error\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", (dp.stdout or "") + "\n" + (dp.stderr or ""))
            if m:
                diff_rms = float(m.group(1))

        husk_ok = husk_rc == 0 and out_exr.is_file() and diff_rms > 0.05 and optix_active

        # Verify out-of-process oslc.exe executes strictly from extract_dir
        oslc_exe = extract_dir / "cycles" / "runtime_stage" / "bin" / executable_name("oslc")
        oslc_ok = False
        if oslc_exe.is_file():
            oslc_env = dict(env)
            oslc_env["PATH"] = os.pathsep.join([
                str(oslc_exe.parent),
                str(Path(HUSK_EXE).parent),
                oslc_env.get("PATH", ""),
            ])
            op = subprocess.run([str(oslc_exe), "--help"], env=oslc_env, capture_output=True, text=True, timeout=15, check=False)
            oslc_ok = (op.returncode == 0 or "usage:" in ((op.stdout or "") + (op.stderr or "")).lower())

        passed = hash_ok and notices_verified and hp.returncode == 0 and all_dlls_isolated and husk_ok and oslc_ok

        report = {
            "gate": "gate_clean_install_zip",
            "status": "pass" if passed else "fail",
            "zip_path": str(zip_path),
            "zip_sha256": zip_sha,
            "git_head": manifest.get("git_head", ""),
            "houdini_version": manifest.get("build", {}).get("houdini_version", "unverified"),
            "verified_file_count": len(expected),
            "missing_files": missing,
            "mismatched_files": mismatched,
            "extra_files": extra,
            "hash_verified": hash_ok,
            "notices_verified": notices_verified,
            "missing_notices": missing_notices,
            "hython_rc": hp.returncode,
            "hython_stderr": (hp.stderr or "")[-400:] if hp.returncode != 0 else "",
            "loaded_plugins": probe_data.get("loaded_plugins", []),
            "resolved_dlls": dll_checks,
            "forbidden_loaded_dlls": forbidden,
            "all_dlls_isolated": all_dlls_isolated,
            "oslc_isolated_path": str(oslc_exe),
            "oslc_isolated_ok": oslc_ok,
            "husk_rc": husk_rc,
            "husk_peak_dedicated_mb": husk_peak_dedicated_mb,
            "husk_rms_vs_black": diff_rms,
            "optix_active": optix_active if backend == "OPTIX" else False,
            "active_backend": backend,
            "gpu_backend_active": optix_active,
            "telemetry_available": telemetry_available,
            "diag_log_tail": diag_text[-400:] if not optix_active else "",
            "clean_env_verified": passed,
        }
    except Exception as exc:
        report = {
            "gate": "gate_clean_install_zip",
            "status": "fail",
            "zip_path": str(zip_path),
            "zip_sha256": zip_sha,
            "error": repr(exc),
            "clean_env_verified": False,
        }
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)
        shutil.rmtree(prefs_root, ignore_errors=True)

    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
