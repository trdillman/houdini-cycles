#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stages the self-contained houdini-cycles Windows Houdini 21.0.440 package."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def stage(
    repo_root: Path,
    build_dir: Path,
    out_dir: Path,
    deps_provider: Path,
    runtime_bin_source: Path,
) -> dict:
    stage_root = out_dir / "cycles" / "runtime_stage"
    if out_dir.exists():
        shutil.rmtree(out_dir)

    hd_dir = stage_root / "hdCycles"
    hd_res = hd_dir / "hdCycles" / "resources"
    disc_res = hd_dir / "hdCyclesDiscovery" / "resources"
    sdr_dir = stage_root / "sdrCycles"
    sdr_res = sdr_dir / "sdrCycles" / "resources"
    bin_dir = stage_root / "bin"
    lib_dir = stage_root / "lib"
    houdini_dir = stage_root / "houdini"
    dso_dir = houdini_dir / "dso"
    osl_dir = stage_root / "osl"

    for d in (hd_res, disc_res, sdr_res, bin_dir, lib_dir, dso_dir, osl_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. Stage compiled DLLs
    shutil.copy2(build_dir / "src" / "hdCycles" / "hdCycles.dll", hd_dir / "hdCycles.dll")
    shutil.copy2(build_dir / "src" / "hdCycles" / "hdCyclesDiscovery.dll", hd_dir / "hdCyclesDiscovery.dll")
    shutil.copy2(build_dir / "src" / "sdrCycles" / "sdrCycles.dll", sdr_dir / "sdrCycles.dll")
    shutil.copy2(build_dir / "houdini" / "dso" / "cycles_houdini_rop.dll", dso_dir / "cycles_houdini_rop.dll")

    # 2. Stage USD plugInfo.json files
    (hd_dir / "plugInfo.json").write_text(
        json.dumps({"Includes": ["*/resources/"]}, indent=2) + "\n", encoding="utf-8"
    )
    (hd_res / "plugInfo.json").write_text(
        json.dumps(
            {
                "Plugins": [
                    {
                        "Info": {
                            "Types": {
                                "HdCyclesPlugin": {
                                    "bases": ["HdRendererPlugin"],
                                    "displayName": "Cycles",
                                    "priority": 0,
                                },
                                "HdCyclesSceneIndexPlugin": {
                                    "bases": ["HdSceneIndexPlugin"],
                                    "loadWithRenderer": "Cycles",
                                    "priority": 0,
                                },
                            }
                        },
                        "LibraryPath": "../hdCycles.dll",
                        "Name": "hdCycles",
                        "ResourcePath": "resources",
                        "Root": "..",
                        "Type": "library",
                    }
                ]
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (disc_res / "plugInfo.json").write_text(
        json.dumps(
            {
                "Plugins": [
                    {
                        "Info": {
                            "Types": {
                                "HdCyclesDisplacementDiscoveryPlugin": {
                                    "bases": ["NdrDiscoveryPlugin"]
                                },
                                "HdCyclesDisplacementParserPlugin": {
                                    "bases": ["NdrParserPlugin"]
                                },
                            }
                        },
                        "LibraryPath": "../hdCyclesDiscovery.dll",
                        "Name": "hdCyclesDiscovery",
                        "ResourcePath": "resources",
                        "Root": "..",
                        "Type": "library",
                    }
                ]
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (sdr_dir / "plugInfo.json").write_text(
        json.dumps({"Includes": ["*/resources/"]}, indent=2) + "\n", encoding="utf-8"
    )
    (sdr_res / "plugInfo.json").write_text(
        json.dumps(
            {
                "Plugins": [
                    {
                        "Info": {
                            "Types": {
                                "SdrCyclesDiscoveryPlugin": {
                                    "bases": ["NdrDiscoveryPlugin"]
                                }
                            }
                        },
                        "LibraryPath": "../sdrCycles.dll",
                        "Name": "sdrCycles",
                        "ResourcePath": "resources",
                        "Root": "..",
                        "Type": "library",
                    }
                ]
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 3. Stage compiled CUDA/OptiX kernels next to hdCycles resources/lib & runtime_stage/lib
    kernel_src = build_dir / "third_party" / "cycles" / "src" / "kernel"
    hd_res_lib = hd_res / "lib"
    hd_res_lib.mkdir(parents=True, exist_ok=True)
    staged_kernels = []
    for kp in sorted(kernel_src.rglob("*.zst")):
        shutil.copy2(kp, lib_dir / kp.name)
        shutil.copy2(kp, hd_res / kp.name)
        shutil.copy2(kp, hd_res_lib / kp.name)
        staged_kernels.append(kp.name)

    # 4. Stage Houdini UX assets
    for sub in ("otls", "python3.11libs", "toolbar", "python_panels"):
        src_sub = repo_root / "houdini" / sub
        if src_sub.exists():
            shutil.copytree(src_sub, houdini_dir / sub, dirs_exist_ok=True)
    for fname in ("UsdRenderers.json", "MainMenuCommon.xml", "OPmenu.xml", "NetworkViewMenu.xml"):
        fp = repo_root / "houdini" / fname
        if fp.is_file():
            shutil.copy2(fp, houdini_dir / fname)

    # 5. Stage complete transitive runtime DLL closure into bin/
    staged_deps = []
    if runtime_bin_source.is_dir():
        for src_dll in sorted(runtime_bin_source.glob("*.dll")):
            shutil.copy2(src_dll, bin_dir / src_dll.name)
            staged_deps.append(src_dll.name)
    else:
        dep_dlls = [
            "OpenImageIO/bin/OpenImageIO.dll",
            "OpenImageIO/bin/OpenImageIO_Util.dll",
            "openexr/bin/OpenEXR.dll",
            "openexr/bin/OpenEXRCore.dll",
            "openexr/bin/OpenEXRUtil.dll",
            "openexr/bin/Iex.dll",
            "openexr/bin/IlmThread.dll",
            "imath/bin/imath.dll",
            "openjph/bin/openjph.0.25.dll",
            "aom/bin/aom.dll",
        ]
        for rel in dep_dlls:
            src_dll = deps_provider / rel
            if src_dll.is_file():
                shutil.copy2(src_dll, bin_dir / src_dll.name)
                staged_deps.append(src_dll.name)

    # Ensure epoxy-0.dll is staged for WITH_HYDRA_DISPLAY_DRIVER (HgiGL).
    epoxy_dll = Path(
        "C:/Users/Tyler/Downloads/cycles_houdini_agent_ops_package_v2/upstream/cycles/lib/legacy/windows_x64/epoxy/bin/epoxy-0.dll"
    )
    if epoxy_dll.is_file() and not (bin_dir / epoxy_dll.name).is_file():
        shutil.copy2(epoxy_dll, bin_dir / epoxy_dll.name)
        staged_deps.append(epoxy_dll.name)

    # Stage OSL runtime DLLs and out-of-process compiler tools (oslc.exe / oslinfo.exe).
    # houdini.exe never loads oslcomp.dll in-process; it is only used when spawning oslc.exe.
    osl_bin = deps_provider / "osl" / "bin"
    staged_osl_bins = []
    for osl_name in ("oslexec.dll", "oslquery.dll", "oslnoise.dll", "oslcomp.dll", "oslc.exe", "oslinfo.exe"):
        src_osl = osl_bin / osl_name
        if src_osl.is_file():
            shutil.copy2(src_osl, bin_dir / osl_name)
            staged_osl_bins.append(osl_name)

    # Stage compiled Cycles standard OSL shaders (.oso) and shader headers into osl/ & hdCycles/resources/shader/.
    osl_src_shaders = repo_root / "third_party" / "cycles" / "src" / "kernel" / "osl" / "shaders"
    osl_built_shaders = build_dir / "third_party" / "cycles" / "src" / "kernel" / "osl" / "shaders"
    osl_std_shaders = deps_provider / "osl" / "share" / "OSL" / "shaders"
    hd_res_shader = hd_res / "shader"
    stage_shader = stage_root / "shader"
    hd_res_shader.mkdir(parents=True, exist_ok=True)
    stage_shader.mkdir(parents=True, exist_ok=True)
    staged_oso = 0
    if osl_built_shaders.is_dir():
        for oso in sorted(osl_built_shaders.glob("*.oso")):
            shutil.copy2(oso, osl_dir / oso.name)
            shutil.copy2(oso, hd_res_shader / oso.name)
            shutil.copy2(oso, stage_shader / oso.name)
            staged_oso += 1
    for hdr_dir in (osl_std_shaders, osl_src_shaders):
        if hdr_dir.is_dir():
            for hdr in sorted(hdr_dir.glob("*.h")):
                shutil.copy2(hdr, osl_dir / hdr.name)
                shutil.copy2(hdr, hd_res_shader / hdr.name)
                shutil.copy2(hdr, stage_shader / hdr.name)

    # 6. Copy package descriptor cycles.json and Apache 2.0 / third-party notices
    # (keep package_manifest.json inside cycles/ so Houdini does not parse it as a package JSON).
    shutil.copy2(repo_root / "houdini" / "packages" / "cycles.json", out_dir / "cycles.json")
    for notice_name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.txt"):
        src_notice = repo_root / notice_name
        if src_notice.is_file():
            shutil.copy2(src_notice, out_dir / "cycles" / notice_name)

    manifest = {
        "cycles_json_sha256": sha256_file(out_dir / "cycles.json"),
        "license_sha256": sha256_file(out_dir / "cycles" / "LICENSE"),
        "notice_sha256": sha256_file(out_dir / "cycles" / "NOTICE"),
        "third_party_notices_sha256": sha256_file(out_dir / "cycles" / "THIRD_PARTY_NOTICES.txt"),
        "hdCycles_dll_sha256": sha256_file(hd_dir / "hdCycles.dll"),
        "hdCyclesDiscovery_dll_sha256": sha256_file(hd_dir / "hdCyclesDiscovery.dll"),
        "sdrCycles_dll_sha256": sha256_file(sdr_dir / "sdrCycles.dll"),
        "cycles_houdini_rop_dll_sha256": sha256_file(dso_dir / "cycles_houdini_rop.dll"),
        "staged_kernels": staged_kernels,
        "staged_dep_dlls": staged_deps,
    }
    (out_dir / "cycles" / "package_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument(
        "--deps-provider",
        type=Path,
        default=Path(
            "C:/Users/Tyler/Downloads/cycles_houdini_agent_ops_package_v2/gpu010_deps/blender-v5.1-release-osl-oiio-openexr-provider"
        ),
    )
    parser.add_argument(
        "--runtime-bin-source",
        type=Path,
        default=Path(
            "C:/Users/Tyler/Downloads/cycles_houdini_agent_ops_package_v2/artifacts/packages/TASK-R125-W7-W10/cycles_houdini/runtime_stage/bin"
        ),
    )
    args = parser.parse_args()
    manifest = stage(args.repo_root, args.build_dir, args.out_dir, args.deps_provider, args.runtime_bin_source)
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
