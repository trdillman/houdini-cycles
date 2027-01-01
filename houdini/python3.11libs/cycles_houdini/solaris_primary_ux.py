# SPDX-License-Identifier: Apache-2.0
"""Solaris-first primary UX helpers for Cycles-for-Houdini.

Provides one-click Solaris viewport switching, Cycles Material Library creation,
Cycles Render Settings LOP authoring, and background OIIO maketx .tx cache export.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import math
import os
from pathlib import Path
import shutil


def create_cycles_lookdev_lop(kind: str, *, parent=None, input_node=None, **values) -> dict:
    """Create the same packaged lookdev asset exposed in Solaris's Cycles TAB menu."""
    import hou
    from cycles_houdini.hda_registry import ensure_node_type_available
    from cycles_houdini.package_paths import houdini_root
    allowed = ("sunsky", "world", "cryptomatte", "water", "brushedmetal", "cameraglass")
    if kind not in allowed:
        raise ValueError(f"Unknown lookdev LOP {kind!r}; choose one of {allowed}")
    parent = parent or hou.node("/stage") or hou.node("/").createNode("lopnet", "stage")
    type_name = f"cycles::{kind}::1.0"
    asset = houdini_root() / "otls" / f"lop_cycles_{kind}.hda"
    ensure_node_type_available(hou, type_name, asset)
    node = parent.createNode(type_name, f"cycles_{kind}")
    if input_node is not None:
        node.setInput(0, input_node)
    for name, value in values.items():
        parameter = node.parmTuple(name) if isinstance(value, (tuple, list)) else node.parm(name)
        if parameter is None:
            node.destroy()
            raise ValueError(f"{type_name} has no parameter {name!r}")
        parameter.set(value)
    node.moveToGoodPosition()
    node.setDisplayFlag(True)
    return {"node": node, "node_path": node.path(), "node_type": type_name}
import subprocess
import uuid
from typing import Any, Iterable


def get_tx_cache_dir() -> Path:
    base = os.environ.get("HOUDINI_TEMP_DIR") or os.environ.get("TEMP") or "."
    cache_dir = Path(base) / "cycles_tx_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def find_maketx_executable(preferred: str = "") -> tuple[str, str]:
    """Locate Houdini imaketx or OIIO maketx. Returns (path, flavor)."""
    if preferred:
        resolved = shutil.which(preferred) or (preferred if Path(preferred).is_file() else "")
        if resolved:
            flavor = "imaketx" if "imaketx" in Path(resolved).stem.lower() else "maketx"
            return resolved, flavor

    search_dirs: list[Path] = []
    for env_name in ("HFS", "HOUDINI_ROOT"):
        val = os.environ.get(env_name, "")
        if val:
            search_dirs.append(Path(val) / "bin")
    default_h21 = Path(r"C:\Program Files\Side Effects Software\Houdini 21.0.440\bin")
    if default_h21.is_dir():
        search_dirs.append(default_h21)

    for exe_name, flavor in (("imaketx.exe", "imaketx"), ("imaketx", "imaketx"), ("maketx.exe", "maketx"), ("maketx", "maketx")):
        for d in search_dirs:
            cand = d / exe_name
            if cand.is_file():
                return str(cand), flavor
        found = shutil.which(exe_name)
        if found:
            return found, flavor
    return "", ""


def resolve_tx_path(source_path: Path, colorspace: str = "") -> Path:
    size = 0
    mtime_ns = 0
    try:
        st = source_path.stat()
        size = st.st_size
        mtime_ns = st.st_mtime_ns
    except OSError:
        pass
    # Invalidate entries produced with the old, unresolved OCIO "linear" alias.
    payload = f"v2|{source_path.resolve().as_posix()}|{size}|{mtime_ns}|{colorspace}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return get_tx_cache_dir() / f"{source_path.stem}_{digest}.tx"


def _convert_single_tx(
    raw: str | Path,
    colorspace: str,
    exe: str,
    flavor: str,
    dry_run: bool,
) -> dict:
    src = Path(raw)
    if not src.exists():
        return {"source": str(src), "status": "missing"}
    if src.suffix.lower() == ".tx":
        return {"source": str(src), "tx": str(src), "status": "already_tx"}

    dst = resolve_tx_path(src, colorspace=colorspace)
    if dst.is_file() and dst.stat().st_size > 0:
        return {"source": str(src), "tx": str(dst), "status": "cached", "tool": flavor}

    tmp_dst = dst.with_name(f"{dst.name}.tmp.{uuid.uuid4().hex}.tx")
    if flavor == "imaketx":
        cmd = [exe or "imaketx", str(src), str(tmp_dst), "-x", "64", "-y", "64", "-F", "OpenEXR", "--newer"]
        if colorspace:
            cmd.extend(["-c", colorspace, "scene_linear"])
    else:
        cmd = [exe or "maketx", "--oiio", "--tile", "64", "64", "--compression", "zip", "--format", "exr"]
        if colorspace:
            cmd.extend(["--colorconvert", colorspace, "linear"])
        cmd.extend(["-o", str(tmp_dst), str(src)])

    if dry_run:
        return {"source": str(src), "tx": str(dst), "status": "dry_run", "tool": flavor or "maketx", "cmd": cmd}
    if not exe:
        return {"source": str(src), "tx": str(dst), "status": "error", "error": "maketx_not_found"}

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    # imaketx can return success and write unconverted pixels on OCIO failure.
    transform_failed = "unable to create ocio transform" in (proc.stderr + proc.stdout).lower()
    if proc.returncode != 0 or transform_failed or not tmp_dst.is_file() or not tmp_dst.stat().st_size:
        try:
            tmp_dst.unlink(missing_ok=True)
        except OSError:
            pass
        return {
            "source": str(src),
            "tx": str(dst),
            "status": "error",
            "tool": flavor,
            "returncode": proc.returncode,
            "stderr": (proc.stderr or proc.stdout).strip(),
        }

    try:
        os.replace(tmp_dst, dst)
    except OSError as exc:
        try:
            tmp_dst.unlink(missing_ok=True)
        except OSError:
            pass
        return {"source": str(src), "tx": str(dst), "status": "error", "tool": flavor, "error": str(exc)}

    return {
        "source": str(src),
        "tx": str(dst),
        "status": "ok",
        "tool": flavor,
        "returncode": 0,
        "stderr": proc.stderr.strip(),
    }


def export_tx_cache(
    texture_paths: Iterable[str | Path],
    colorspace: str = "",
    maketx_executable: str = "",
    dry_run: bool = False,
    max_workers: int = 4,
) -> list[dict]:
    """Convert texture files to tiled mipmapped .tx files via imaketx or OIIO maketx."""
    paths = list(texture_paths)
    if not paths:
        return []
    exe, flavor = find_maketx_executable(maketx_executable)
    if max_workers <= 1 or len(paths) == 1:
        return [_convert_single_tx(raw, colorspace, exe, flavor, dry_run) for raw in paths]
    with ThreadPoolExecutor(max_workers=min(max_workers, len(paths))) as pool:
        return list(pool.map(lambda p: _convert_single_tx(p, colorspace, exe, flavor, dry_run), paths))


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
                    target = next((name for name in pane.hydraRenderers()
                                   if name == "Cycles" or name.startswith("Cycles (")), None)
                    if target:
                        pane.setHydraRenderer(target)
                        if pane.currentHydraRenderer() == target:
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


def focus_solaris_camera_on_world_point(
    stage: Any,
    camera_prim_path: str,
    world_point: Any,
    *,
    time_code: Any = None,
) -> dict[str, Any]:
    """Set a USD Camera prim's ``focusDistance`` from a world-space hit point."""
    target_coords = tuple(float(c) for c in world_point)
    if len(target_coords) != 3 or not all(math.isfinite(c) for c in target_coords):
        raise ValueError(f"world_point must be 3 finite coordinates, got {world_point!r}")

    camera_prim = stage.GetPrimAtPath(camera_prim_path)
    if camera_prim is None:
        raise ValueError(f"USD camera prim not found: {camera_prim_path}")

    cam_origin: tuple[float, float, float] = (0.0, 0.0, 0.0)
    resolved_origin = False
    try:
        from pxr import Usd, UsdGeom  # type: ignore

        if isinstance(camera_prim, Usd.Prim):
            xformable = UsdGeom.Xformable(camera_prim)
            if time_code is None:
                mat = xformable.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            else:
                mat = xformable.ComputeLocalToWorldTransform(time_code)
            translation = mat.ExtractTranslation()
            cam_origin = (float(translation[0]), float(translation[1]), float(translation[2]))
            resolved_origin = True
    except ImportError:
        pass

    if not resolved_origin and hasattr(camera_prim, "GetAttribute"):
        translate_attr = camera_prim.GetAttribute("xformOp:translate")
        if translate_attr is not None:
            raw_val = translate_attr.Get() if hasattr(translate_attr, "Get") else None
            if raw_val is not None and len(raw_val) == 3:
                cam_origin = (float(raw_val[0]), float(raw_val[1]), float(raw_val[2]))

    dx = target_coords[0] - cam_origin[0]
    dy = target_coords[1] - cam_origin[1]
    dz = target_coords[2] - cam_origin[2]
    distance = math.sqrt(dx * dx + dy * dy + dz * dz)
    if not math.isfinite(distance) or distance <= 1e-6:
        raise ValueError(
            f"focus distance must be finite and positive (camera={cam_origin}, target={target_coords})"
        )

    try:
        from pxr import Sdf  # type: ignore

        float_type: Any = Sdf.ValueTypeNames.Float
    except ImportError:
        float_type = "float"

    attr = camera_prim.CreateAttribute("focusDistance", float_type)
    attr.Set(distance)

    return {
        "camera_prim_path": camera_prim_path,
        "focus_distance": distance,
        "world_point": target_coords,
    }


def toggle_cycles_hud() -> dict:
    """Toggle cycles:hud:enabled on the active Cycles Render Settings LOP (and env flag)."""
    import hou  # type: ignore

    cur = os.environ.get("HDCYCLES_HUD_ENABLED", "1") != "0"
    nxt = not cur
    os.environ["HDCYCLES_HUD_ENABLED"] = "1" if nxt else "0"
    updated_nodes = []
    stage = hou.node("/stage")
    if stage is not None:
        for child in stage.children():
            p = child.parm("cycles_hud_enabled")
            if p is not None:
                p.set(1 if nxt else 0)
                updated_nodes.append(child.path())
    return {"hud_enabled": nxt, "updated_nodes": updated_nodes}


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


def open_light_mixer_panel(panel_name: str = "cycles_houdini_light_mixer") -> dict:
    """Open or focus the Cycles Light Mixer Python Panel in Solaris."""
    try:
        import hou  # type: ignore
    except ImportError:
        return {"status": "unavailable", "interface": panel_name, "opened": False, "reason": "hou_not_installed"}

    if not hou.isUIAvailable():
        return {"status": "unavailable", "interface": panel_name, "opened": False, "reason": "ui_unavailable"}

    try:
        for tab in hou.ui.paneTabs():
            if tab.type() == hou.paneTabType.PythonPanel:
                iface = tab.activeInterface()
                if iface is not None and iface.name() == panel_name:
                    tab.setIsCurrentTab()
                    return {"status": "focused", "interface": panel_name, "opened": True}

        desktop = hou.ui.curDesktop()
        tab = desktop.createFloatingPaneTab(hou.paneTabType.PythonPanel)
        iface = hou.pypanel.interfaceByName(panel_name)
        if iface is not None:
            tab.setActiveInterface(iface)
        return {"status": "opened", "interface": panel_name, "opened": True}
    except Exception as exc:
        return {"status": "error", "interface": panel_name, "opened": False, "error": str(exc)}


def _ensure_cycles_render_settings_parms(node) -> None:
    """Attach Cycles-specific USD RenderSettings spare parameters to a Render Settings LOP."""
    import hou  # type: ignore
    from cycles_houdini.render_settings_bridge import CYCLES_DEVICE_TOKENS

    ptg = node.parmTemplateGroup()
    if ptg.findFolder("Cycles") is not None:
        existing = ptg.find("cycles_device")
        if existing is not None and tuple(existing.menuItems()) != CYCLES_DEVICE_TOKENS:
            saved = node.parm("cycles_device").evalAsString()
            existing.setMenuItems(CYCLES_DEVICE_TOKENS)
            existing.setMenuLabels(CYCLES_DEVICE_TOKENS)
            ptg.replace("cycles_device", existing)
            node.setParmTemplateGroup(ptg)
            node.parm("cycles_device").set(saved)
        return

    folder = hou.FolderParmTemplate("cycles_settings", "Cycles")
    device_menu = hou.MenuParmTemplate(
        "cycles_device",
        "Device",
        menu_items=CYCLES_DEVICE_TOKENS,
        menu_labels=CYCLES_DEVICE_TOKENS,
        default_value=CYCLES_DEVICE_TOKENS.index("AUTO"),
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
    ptg.append(folder)
    node.setParmTemplateGroup(ptg)
