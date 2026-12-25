# SPDX-License-Identifier: Apache-2.0
"""Solaris-first primary UX helpers for Cycles-for-Houdini.

Provides one-click Solaris viewport switching, Cycles Material Library creation,
Cycles Render Settings LOP authoring, and background OIIO maketx .tx cache export.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from typing import Iterable


def get_tx_cache_dir() -> Path:
    base = os.environ.get("HOUDINI_TEMP_DIR") or os.environ.get("TEMP") or "."
    cache_dir = Path(base) / "cycles_tx_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def resolve_tx_path(source_path: Path, colorspace: str = "") -> Path:
    digest = hashlib.sha256(f"{source_path.as_posix()}|{colorspace}".encode("utf-8")).hexdigest()[:16]
    return get_tx_cache_dir() / f"{source_path.stem}_{digest}.tx"


def export_tx_cache(
    texture_paths: Iterable[str | Path],
    colorspace: str = "",
    maketx_executable: str = "maketx",
    dry_run: bool = False,
) -> list[dict]:
    """Convert texture files to tiled mipmapped .tx files via OIIO maketx."""
    results: list[dict] = []
    maketx_bin = shutil.which(maketx_executable) or maketx_executable

    for raw in texture_paths:
        src = Path(raw)
        if not src.exists():
            results.append({"source": str(src), "status": "missing"})
            continue
        if src.suffix.lower() == ".tx":
            results.append({"source": str(src), "tx": str(src), "status": "already_tx"})
            continue

        dst = resolve_tx_path(src, colorspace=colorspace)
        cmd = [maketx_bin, "--oiio", "--tile", "64", "64", "--compression", "zip", "--format", "exr"]
        if colorspace:
            cmd.extend(["--colorconvert", colorspace, "linear"])
        cmd.extend(["-o", str(dst), str(src)])

        if dry_run:
            results.append({"source": str(src), "tx": str(dst), "status": "dry_run", "cmd": cmd})
            continue

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        results.append({
            "source": str(src),
            "tx": str(dst),
            "status": "ok" if proc.returncode == 0 else "error",
            "returncode": proc.returncode,
            "stderr": proc.stderr.strip(),
        })
    return results


def switch_to_cycles_solaris() -> dict:
    """Switch the active Solaris Scene Viewer to HdCyclesPlugin ('Cycles')."""
    import hou  # type: ignore

    stage = hou.node("/stage")
    if stage is None:
        stage = hou.node("/").createNode("lopnet", "stage")

    # Ensure a Render Settings LOP exists with Cycles defaults
    rs = stage.node("cycles_rendersettings")
    if rs is None:
        rs = stage.createNode("rendersettings", "cycles_rendersettings")
        _ensure_cycles_render_settings_parms(rs)

    switched_viewports = 0
    if hou.isUIAvailable():
        for pane in hou.ui.paneTabs():
            if pane.type() == hou.paneTabType.SceneViewer:
                try:
                    pane.setHydraRenderer("Cycles")
                    switched_viewports += 1
                except Exception:
                    pass

    return {"stage": stage.path(), "render_settings": rs.path(), "switched_viewports": switched_viewports}


def create_cycles_material_library(name: str = "cycles_materiallibrary") -> str:
    """Create a Solaris Material Library LOP ready for Cycles / OpenPBR / MaterialX."""
    import hou  # type: ignore

    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    matlib = stage.createNode("materiallibrary", name)
    matlib.layoutChildren()
    return matlib.path()


def drop_cycles_render_settings(name: str = "cycles_rendersettings") -> str:
    """Drop a Cycles Render Settings LOP HDA in /stage (falling back to spare parms)."""
    import hou  # type: ignore

    stage = hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    if hou.nodeType(hou.lopNodeTypeCategory(), "cycles::rendersettings::1.0") is not None:
        rs = stage.createNode("cycles::rendersettings::1.0", name)
    else:
        rs = stage.createNode("rendersettings", name)
        _ensure_cycles_render_settings_parms(rs)
    rs.setDisplayFlag(True)
    return rs.path()


def convert_selected_to_cycles_material() -> dict:
    """Create a Cycles Material Builder VOP for the current selection or /mat."""
    import hou  # type: ignore

    matnet = hou.node("/mat") or hou.node("/").createNode("matnet", "mat")
    if hou.nodeType(hou.vopNodeTypeCategory(), "cycles::materialbuilder::1.0") is not None:
        node = matnet.createNode("cycles::materialbuilder::1.0", "cycles_material")
    else:
        node = matnet.createNode("subnet", "cycles_material")
    return {"material": node.path(), "selection_count": len(hou.selectedNodes())}


def open_cycles_diagnostics() -> dict:
    """Collect active Cycles backend, package root, and GPU VRAM diagnostics."""
    import hou  # type: ignore

    info = {
        "houdini_version": hou.applicationVersionString(),
        "cycles_root": os.environ.get("CYCLES_HOUDINI_ROOT", ""),
        "cycles_device": os.environ.get("CYCLES_DEVICE", "OPTIX"),
        "tx_cache_dir": str(get_tx_cache_dir()),
        "osl_cache_dir": os.path.join(os.environ.get("HOUDINI_TEMP_DIR", ""), "cycles_osl_cache"),
    }
    if hou.isUIAvailable():
        hou.ui.displayMessage(
            "\n".join(f"{k}: {v}" for k, v in info.items()),
            title="Cycles for Houdini Diagnostics",
        )
    return info


def _ensure_cycles_render_settings_parms(node) -> None:
    """Attach Cycles-specific USD RenderSettings spare parameters to a Render Settings LOP."""
    import hou  # type: ignore

    ptg = node.parmTemplateGroup()
    if ptg.findFolder("Cycles") is not None:
        return

    folder = hou.FolderParmTemplate("cycles_settings", "Cycles")
    device_menu = hou.MenuParmTemplate(
        "cycles_device",
        "Device",
        menu_items=("OPTIX", "CUDA", "CPU"),
        menu_labels=("OptiX (GPU)", "CUDA (GPU)", "CPU"),
        default_value=0,
    )
    folder.addParmTemplate(device_menu)
    folder.addParmTemplate(hou.ToggleParmTemplate("cycles_adaptive_sampling", "Adaptive Sampling", default_value=True))
    folder.addParmTemplate(hou.IntParmTemplate("cycles_max_bounces", "Max Bounces", 1, default_value=(8,), min=0, max=64))
    denoiser_menu = hou.MenuParmTemplate(
        "cycles_denoiser",
        "Denoiser",
        menu_items=("OPTIX", "OIDN", "NONE"),
        menu_labels=("OptiX AI Denoiser", "OpenImageDenoise", "Off"),
        default_value=0,
    )
    folder.addParmTemplate(denoiser_menu)
    folder.addParmTemplate(hou.ToggleParmTemplate("cycles_out_of_core", "Out-of-Core Host Fallback", default_value=True))
    ptg.append(folder)
    node.setParmTemplateGroup(ptg)
