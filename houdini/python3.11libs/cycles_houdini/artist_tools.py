"""Shelf-callable Houdini helpers for Cycles Solaris render setup.

These helpers create or update Houdini nodes only. They do not claim viewport,
IPR, material correctness, or broad Cycles parity.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any, Iterable
import webbrowser

from cycles_houdini.qt_compat import qt_core_widgets as _qt_core_widgets


RENDERER_NAME = "HdCyclesPlugin"
RENDERER_DISPLAY_NAME = "Cycles"
DEFAULT_NODE_NAME = "cycles_usd_render"
DEFAULT_RENDER_SETTINGS_NODE_NAME = "cycles_render_settings"
DEFAULT_RENDER_SETTINGS_ACTIVE_NODE_NAME = "cycles_render_settings_active"
DEFAULT_RENDER_SETTINGS_PRIM_PATH = "/Render/cycles_settings"
DEFAULT_RENDER_PRODUCT_NODE_NAME = "cycles_render_product"
DEFAULT_RENDER_PRODUCT_PRIM_PATH = "/Render/Products/beauty"
DEFAULT_RENDER_VAR_NODE_NAME = "cycles_render_var_color"
DEFAULT_RENDER_VAR_PRIM_PATH = "/Render/Products/Vars/color"
DEFAULT_OUTPUT = "$HIP/render/cycles.$F4.exr"
DEFAULT_NATIVE_SOP_OUTPUT = "$HIP/render/cycles_native_sop_pighead.$F4.exr"
DEFAULT_NATIVE_SOP_GALLERY_OUTPUT = "$HIP/render/cycles_native_sop_gallery.$F4.exr"
DEFAULT_GUIDED_DEMO_OUTPUT = "$HIP/render/cycles_guided_demo.$F4.exr"
DEFAULT_RESOLUTION = (1280, 720)
RENDER_VAR_SPECS = {
    "color": {"source_name": "color", "data_type": "color3f", "aov_name": "color"},
    "depth": {"source_name": "depth", "data_type": "float", "aov_name": "depth"},
    "alpha": {"source_name": "alpha", "data_type": "float", "aov_name": "alpha"},
    "emissive": {"source_name": "emissive", "data_type": "color3f", "aov_name": "emissive"},
    "emission": {"source_name": "emission", "data_type": "color3f", "aov_name": "emission"},
    "normal": {"source_name": "normal", "data_type": "normal3f", "aov_name": "normal"},
    "position": {"source_name": "position", "data_type": "point3f", "aov_name": "position"},
    "sample_count": {"source_name": "sample_count", "data_type": "float", "aov_name": "sample_count"},
    "motion": {"source_name": "motion", "data_type": "float4", "aov_name": "motion"},
    "uv": {"source_name": "uv", "data_type": "color3f", "aov_name": "uv"},
    "background": {"source_name": "background", "data_type": "color3f", "aov_name": "background"},
    "mist": {"source_name": "mist", "data_type": "float", "aov_name": "mist"},
    "element_id": {"source_name": "elementId", "data_type": "int", "aov_name": "elementId"},
    "volume_direct": {
        "source_name": "volume_direct",
        "data_type": "color3f",
        "aov_name": "volume_direct",
    },
    "volume_indirect": {
        "source_name": "volume_indirect",
        "data_type": "color3f",
        "aov_name": "volume_indirect",
    },
    "ao": {"source_name": "ao", "data_type": "color3f", "aov_name": "ao"},
    "roughness": {
        "source_name": "roughness",
        "data_type": "float",
        "aov_name": "roughness",
    },
    "albedo": {"source_name": "diffuse_color", "data_type": "color3f", "aov_name": "diffuse_color"},
    "diffuse_color": {"source_name": "diffuse_color", "data_type": "color3f", "aov_name": "diffuse_color"},
    "glossy_color": {"source_name": "glossy_color", "data_type": "color3f", "aov_name": "glossy_color"},
    "diffuse_direct": {"source_name": "diffuse_direct", "data_type": "color3f", "aov_name": "diffuse_direct"},
    "diffuse_indirect": {"source_name": "diffuse_indirect", "data_type": "color3f", "aov_name": "diffuse_indirect"},
    "glossy_direct": {"source_name": "glossy_direct", "data_type": "color3f", "aov_name": "glossy_direct"},
    "glossy_indirect": {"source_name": "glossy_indirect", "data_type": "color3f", "aov_name": "glossy_indirect"},
    "cryptomatte_object": {
        "source_name": "cryptomatte_object",
        "data_type": "float4",
        "aov_name": "cryptomatte_object",
    },
    "cryptomatte_object01": {
        "source_name": "cryptomatte_object01",
        "data_type": "float4",
        "aov_name": "cryptomatte_object01",
    },
    "cryptomatte_material": {
        "source_name": "cryptomatte_material",
        "data_type": "float4",
        "aov_name": "cryptomatte_material",
    },
    "cryptomatte_material01": {
        "source_name": "cryptomatte_material01",
        "data_type": "float4",
        "aov_name": "cryptomatte_material01",
    },
    "cryptomatte_asset": {
        "source_name": "cryptomatte_asset",
        "data_type": "float4",
        "aov_name": "cryptomatte_asset",
    },
    "cryptomatte_asset01": {
        "source_name": "cryptomatte_asset01",
        "data_type": "float4",
        "aov_name": "cryptomatte_asset01",
    },
}
BLOCKED_RENDER_VAR_REASONS: dict[str, str] = {
    "object_id": "runtime_probe_writes_constant_zero_part_exr_and_does_not_finalize_output",
}
_CYCLES_HELP_PAGES = {
    "guide": "index.html",
    "quickstart": "quickstart.html",
    "reference": "reference.html",
    "limitations": "known-limitations.html",
}


def open_cycles_help(page: str) -> Path:
    """Open one package-owned Cycles help page.

    Args:
        page: Allowlisted page name: guide, quickstart, reference, or
            limitations.

    Returns:
        The resolved local HTML path passed to the system browser.

    Raises:
        ValueError: If page is not a supported help-page name.
        RuntimeError: If the installed package is missing the requested page.
    """
    try:
        filename = _CYCLES_HELP_PAGES[page]
    except KeyError as exc:
        raise ValueError(f"Unknown Cycles help page: {page}") from exc
    path = houdini_root() / "help" / "cycles" / filename
    if not path.is_file():
        raise RuntimeError(f"Cycles help page is missing from the package: {path}")
    webbrowser.open(path.as_uri())
    return path
CYCLES_USD_MATERIAL_BUILDER_TAB_MASK = " ".join(
    (
        "usdpreviewsurface",
        "usduvtexture",
        "usdprimvarreader",
        "parameter",
        "constant",
        "collect",
        "null",
        "subnet",
        "subnetconnector",
        "suboutput",
        "subinput",
    )
)
CYCLES_USD_MATERIAL_BUILDER_NODE_TYPES = frozenset(
    CYCLES_USD_MATERIAL_BUILDER_TAB_MASK.split()
)


@dataclass
class RenderRopResult:
    node_path: str
    renderer: str
    set_controls: list[str]
    missing_controls: list[str]
    blocked_controls: list[str] = field(default_factory=list)
    render_settings_node_path: str | None = None
    render_settings_prim_path: str | None = None
    configure_layer_node_path: str | None = None
    render_product_node_path: str | None = None
    render_product_prim_path: str | None = None
    render_var_node_path: str | None = None
    render_var_prim_path: str | None = None
    render_var_node_paths: list[str] = field(default_factory=list)
    render_var_prim_paths: list[str] = field(default_factory=list)
    output_path: str | None = None
    resolution: tuple[int, int] | None = None
    frame_range: tuple[int, int] | None = None
    frame_increment: int | None = None
    samples: int | None = None


@dataclass
class ViewportIprResult:
    renderer: str
    selected_renderer: str | None
    pane_count: int
    opened_new_pane: bool
    restart_requested: bool
    restarted_panes: int
    set_controls: list[str]
    missing_controls: list[str]
    messages: list[str]
    scene_viewer: Any | None = field(default=None, repr=False, compare=False)


@dataclass
class NativeSopDemoResult:
    obj_geo_path: str
    test_geometry_path: str
    geometry_type: str
    color_node_path: str
    out_node_path: str
    sopimport_node_path: str
    material_library_node_path: str | None
    material_shader_node_path: str | None
    material_assign_node_path: str | None
    camera_node_path: str | None
    light_node_path: str | None
    render_result: RenderRopResult
    viewport_result: ViewportIprResult | None
    set_controls: list[str]
    missing_controls: list[str]


@dataclass
class NativeSopGallerySource:
    label: str
    obj_geo_path: str
    source_node_path: str
    transform_node_path: str
    color_node_path: str
    out_node_path: str
    sopimport_node_path: str
    prim_path: str
    material_path: str


@dataclass
class NativeSopGalleryResult:
    sources: list[NativeSopGallerySource]
    material_library_node_path: str | None
    material_shader_node_paths: list[str]
    material_assign_node_path: str | None
    camera_node_path: str | None
    light_node_path: str | None
    render_result: RenderRopResult
    viewport_result: ViewportIprResult | None
    set_controls: list[str]
    missing_controls: list[str]


def require_no_missing_controls(
    result: Any,
    *,
    context: str,
    optional_controls: Iterable[str] = (),
) -> None:
    """Reject a workflow result when any non-optional control was unavailable."""
    optional = set(optional_controls)
    failures: list[str] = []
    pending = [result]
    while pending:
        current = pending.pop()
        if current is None:
            continue
        failures.extend(
            label
            for label in getattr(current, "missing_controls", ())
            if label not in optional
        )
        failures.extend(
            label
            for label in getattr(current, "blocked_controls", ())
            if label not in optional
        )
        for child_name in ("render_result", "viewport_result"):
            child = getattr(current, child_name, None)
            if child is not None:
                pending.append(child)

    if failures:
        unique_failures = ", ".join(sorted(set(failures)))
        raise RuntimeError(f"{context} missing required controls: {unique_failures}")


def _parm(node: Any, names: Iterable[str]) -> tuple[str, Any] | tuple[None, None]:
    for name in names:
        parm = node.parm(name)
        if parm is not None:
            return name, parm
    return None, None


def _parm_tuple(node: Any, names: Iterable[str]) -> tuple[str, Any] | tuple[None, None]:
    parm_tuple = getattr(node, "parmTuple", None)
    if parm_tuple is None:
        return None, None
    for name in names:
        try:
            tuple_value = parm_tuple(name)
        except Exception:
            tuple_value = None
        if tuple_value is not None:
            return name, tuple_value
    return None, None


def _set_first(
    node: Any,
    names: Iterable[str],
    value: Any,
    label: str,
    result: RenderRopResult,
    *,
    allow_unlock: bool = False,
) -> bool:
    name, parm = _parm(node, names)
    if parm is None:
        result.missing_controls.append(label)
        return False
    if allow_unlock:
        try:
            if parm.isLocked():
                parm.lock(False)
        except Exception:
            pass
    if hasattr(parm, "deleteAllKeyframes"):
        try:
            parm.deleteAllKeyframes()
        except Exception:
            pass
    try:
        parm.set(value)
    except Exception:
        try:
            if parm.eval() == value:
                result.set_controls.append(f"{label}:{name}")
                return True
        except Exception:
            pass
        reasons: list[str] = []
        try:
            if parm.isLocked():
                reasons.append("locked")
        except Exception:
            pass
        try:
            if parm.isDisabled():
                reasons.append("disabled")
        except Exception:
            pass
        if reasons:
            result.blocked_controls.append(f"{label}:{name}:{'+'.join(reasons)}")
            return False
        result.missing_controls.append(label)
        return False
    result.set_controls.append(f"{label}:{name}")
    return True


def _set_resolution_pair(
    node: Any,
    *,
    tuple_names: Iterable[str],
    x_names: Iterable[str],
    y_names: Iterable[str],
    resolution: tuple[int, int],
    label: str,
    result: RenderRopResult,
) -> bool:
    tuple_name, tuple_parm = _parm_tuple(node, tuple_names)
    if tuple_parm is not None:
        if hasattr(tuple_parm, "deleteAllKeyframes"):
            try:
                tuple_parm.deleteAllKeyframes()
            except Exception:
                pass
        try:
            tuple_parm.set((int(resolution[0]), int(resolution[1])))
            result.set_controls.append(f"{label}:{tuple_name}")
            return True
        except Exception:
            pass

    set_x = _set_first(node, x_names, int(resolution[0]), f"{label}_x", result, allow_unlock=True)
    set_y = _set_first(node, y_names, int(resolution[1]), f"{label}_y", result, allow_unlock=True)
    return set_x and set_y


def _find_or_create_stage(hou: Any) -> Any:
    stage = hou.node("/stage")
    if stage is not None:
        return stage

    obj = hou.node("/obj")
    if obj is None:
        raise RuntimeError("Could not find /stage or /obj to create a Solaris network")
    return obj.createNode("lopnet", "stage")


def create_cycles_usd_material_builder(kwargs: dict[str, Any]) -> Any:
    """Create the ADR-0017 portable USD builder from Houdini's Tab menu."""
    import voptoolutils

    builder = voptoolutils.createMaskedUsdPreviewSubnet(
        kwargs,
        "cyclesmaterial",
        CYCLES_USD_MATERIAL_BUILDER_TAB_MASK,
        "Cycles USD Material Builder",
    )
    builder.setUserData("cycles_usd_material_builder_version", "1")
    return builder


def audit_cycles_usd_material_builder(builder: Any) -> list[dict[str, str]]:
    """Reject children outside the node set approved by ADR-0017."""
    unsupported = sorted(
        (
            {"path": child.path(), "type": child.type().name()}
            for child in builder.allSubChildren()
            if child.type().name().split("::", 1)[0]
            not in CYCLES_USD_MATERIAL_BUILDER_NODE_TYPES
        ),
        key=lambda item: item["path"],
    )
    if unsupported:
        details = "; ".join(
            f"{item['path']} [{item['type']}]" for item in unsupported
        )
        raise RuntimeError(f"Cycles USD Material Builder unsupported children: {details}")
    return unsupported


def _find_or_create_render_rop(stage: Any, node_name: str) -> Any:
    existing = stage.node(node_name) if hasattr(stage, "node") else None
    if existing is not None:
        return existing

    for type_name in ("usdrender_rop", "usd_render_rop"):
        try:
            return stage.createNode(type_name, node_name)
        except Exception:
            continue
    raise RuntimeError("Could not create a USD Render ROP in /stage")


def _find_or_create_render_settings(stage: Any, node_name: str) -> Any | None:
    existing = stage.node(node_name) if hasattr(stage, "node") else None
    if existing is not None:
        return existing

    try:
        return stage.createNode("rendersettings", node_name)
    except Exception:
        return None


def _find_or_create_configure_layer(stage: Any, node_name: str) -> Any | None:
    existing = stage.node(node_name) if hasattr(stage, "node") else None
    if existing is not None:
        return existing

    try:
        return stage.createNode("configurelayer", node_name)
    except Exception:
        return None


def _find_or_create_render_product(stage: Any, node_name: str) -> Any | None:
    existing = stage.node(node_name) if hasattr(stage, "node") else None
    if existing is not None:
        return existing

    try:
        return stage.createNode("renderproduct", node_name)
    except Exception:
        return None


def _find_or_create_render_var(stage: Any, node_name: str) -> Any | None:
    existing = stage.node(node_name) if hasattr(stage, "node") else None
    if existing is not None:
        return existing

    try:
        return stage.createNode("rendervar", node_name)
    except Exception:
        return None


def _normalized_render_var_names(aov_names: Iterable[str] | None) -> list[str]:
    requested = list(aov_names or ("beauty",))
    normalized: list[str] = []
    for raw_name in requested:
        name = str(raw_name).strip().lower()
        if name == "beauty":
            name = "color"
        if name not in RENDER_VAR_SPECS or name in normalized:
            continue
        normalized.append(name)
    return normalized or ["color"]


def _blocked_render_var_names(aov_names: Iterable[str] | None) -> list[str]:
    blocked: list[str] = []
    for raw_name in list(aov_names or ()):
        name = str(raw_name).strip().lower()
        if name == "beauty":
            name = "color"
        if name in BLOCKED_RENDER_VAR_REASONS and name not in blocked:
            blocked.append(name)
    return blocked


def _render_var_node_name(aov_name: str) -> str:
    return DEFAULT_RENDER_VAR_NODE_NAME if aov_name == "color" else f"cycles_render_var_{aov_name}"


def render_var_prim_path(aov_name: str) -> str:
    return DEFAULT_RENDER_VAR_PRIM_PATH if aov_name == "color" else f"/Render/Products/Vars/{aov_name}"


_render_var_prim_path = render_var_prim_path


def _find_or_create_child(parent: Any, type_names: Iterable[str], node_name: str, label: str) -> Any:
    existing = parent.node(node_name) if hasattr(parent, "node") else None
    if existing is not None:
        return existing

    last_error: Exception | None = None
    for type_name in type_names:
        try:
            return parent.createNode(type_name, node_name)
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"Could not create {label} node {node_name}") from last_error


def _safe_set_input(node: Any, input_index: int, input_node: Any) -> bool:
    try:
        node.setInput(input_index, input_node)
        return True
    except Exception:
        return False


def _record_set_input(
    node: Any,
    input_index: int,
    input_node: Any,
    label: str,
    set_controls: list[str],
    missing_controls: list[str],
) -> bool:
    if _safe_set_input(node, input_index, input_node):
        set_controls.append(label)
        return True
    missing_controls.append(label)
    return False


def _record_set_parm(
    node: Any,
    names: Iterable[str],
    value: Any,
    label: str,
    set_controls: list[str],
    missing_controls: list[str],
) -> bool:
    name, parm = _parm(node, names)
    if parm is None:
        missing_controls.append(label)
        return False
    try:
        parm.set(value)
        set_controls.append(f"{label}:{name}")
        return True
    except Exception:
        missing_controls.append(label)
        return False


def create_cycles_usd_render_rop(
    *,
    hou_module: Any | None = None,
    lop_parent: Any | None = None,
    node_name: str = DEFAULT_NODE_NAME,
    output_path: str = DEFAULT_OUTPUT,
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
    frame_range: tuple[int, int] | None = None,
    frame_increment: int = 1,
    samples: int | None = None,
    render_settings_prim_path: str = DEFAULT_RENDER_SETTINGS_PRIM_PATH,
    render_product_prim_path: str = DEFAULT_RENDER_PRODUCT_PRIM_PATH,
    render_var_prim_path: str = DEFAULT_RENDER_VAR_PRIM_PATH,
    aov_names: Iterable[str] | None = None,
    camera_prim_path: str | None = None,
    upstream_lop_node: Any | None = None,
    render_now: bool = False,
) -> RenderRopResult:
    """Create/update a Solaris USD Render ROP configured for HdCyclesPlugin."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    stage = lop_parent if lop_parent is not None else _find_or_create_stage(hou)
    node = _find_or_create_render_rop(stage, node_name)
    result = RenderRopResult(
        node_path=node.path(),
        renderer=RENDERER_NAME,
        set_controls=[],
        missing_controls=[],
        output_path=output_path,
        resolution=(int(resolution[0]), int(resolution[1])),
        frame_range=(int(frame_range[0]), int(frame_range[1])) if frame_range is not None else None,
        frame_increment=int(frame_increment) if frame_range is not None else None,
        samples=int(samples) if samples is not None else None,
    )
    for blocked_name in _blocked_render_var_names(aov_names):
        result.blocked_controls.append(f"render_var_{blocked_name}:{BLOCKED_RENDER_VAR_REASONS[blocked_name]}")

    _set_first(
        node,
        ("renderer", "renderdelegate", "render_delegate", "hydra_renderer", "delegate"),
        RENDERER_NAME,
        "renderer",
        result,
    )
    _set_first(node, ("husk_delegateprod",), 1, "delegate_products", result)
    _set_first(node, ("outputimage", "picture", "output", "vm_picture", "lopoutput"), output_path, "output_path", result)
    _set_first(node, ("override_res", "resolution_override", "res_override"), "specific", "resolution_override", result)
    _set_first(node, ("res_user1", "resx", "resolutionx", "xres"), int(resolution[0]), "resolution_x", result)
    _set_first(node, ("res_user2", "resy", "resolutiony", "yres"), int(resolution[1]), "resolution_y", result)
    if camera_prim_path is not None:
        _set_first(node, ("override_camera",), camera_prim_path, "override_camera", result)
    _set_first(node, ("mkpath",), 1, "make_output_path", result)
    _set_first(node, ("soho_foreground",), 1, "render_foreground", result)
    _set_first(node, ("verbose",), 2, "render_verbose", result)
    _set_first(node, ("savestyle",), "flattenstage", "save_style", result)

    render_vars: list[Any] = []
    render_var_prim_paths = []
    for aov_name in _normalized_render_var_names(aov_names):
        node_name = _render_var_node_name(aov_name)
        prim_path = render_var_prim_path if aov_name == "color" else _render_var_prim_path(aov_name)
        spec = RENDER_VAR_SPECS[aov_name]
        render_var = _find_or_create_render_var(stage, node_name)
        if render_var is None:
            result.missing_controls.append(f"render_var_node:{aov_name}")
            continue
        if result.render_var_node_path is None:
            result.render_var_node_path = render_var.path()
            result.render_var_prim_path = prim_path
        result.render_var_node_paths.append(render_var.path())
        result.render_var_prim_paths.append(prim_path)
        render_vars.append(render_var)
        render_var_prim_paths.append(prim_path)
        _set_first(render_var, ("primpath",), prim_path, f"render_var_{aov_name}_prim_path", result)
        _set_first(render_var, ("dataType",), spec["data_type"], f"render_var_{aov_name}_data_type", result)
        _set_first(render_var, ("sourceName",), spec["source_name"], f"render_var_{aov_name}_source_name", result)
        _set_first(render_var, ("sourceType",), "raw", f"render_var_{aov_name}_source_type", result)
        _set_first(
            render_var,
            ("xn__driverparametersaovformat_control_tubkd",),
            "set",
            f"render_var_{aov_name}_format_control",
            result,
        )
        _set_first(
            render_var,
            ("xn__driverparametersaovformat_shbkd",),
            spec["data_type"],
            f"render_var_{aov_name}_format",
            result,
        )
        _set_first(
            render_var,
            ("xn__driverparametersaovkarmafilter_control_y2bkdf",),
            "set",
            f"render_var_{aov_name}_karma_filter_control",
            result,
        )
        _set_first(
            render_var,
            ("xn__driverparametersaovkarmafilter_xpbkdf",),
            "",
            f"render_var_{aov_name}_karma_filter",
            result,
        )
        _set_first(
            render_var,
            ("xn__driverparametersaovname_jebkd",),
            spec["aov_name"],
            f"render_var_{aov_name}_aov_name",
            result,
        )
        if len(render_vars) == 1 and upstream_lop_node is not None:
            if _safe_set_input(render_var, 0, upstream_lop_node):
                result.set_controls.append(f"render_var_{aov_name}_scene_input:0")
            else:
                result.missing_controls.append(f"render_var_{aov_name}_scene_input:0")
        elif len(render_vars) > 1:
            previous_render_var = render_vars[-2]
            if _safe_set_input(render_var, 0, previous_render_var):
                result.set_controls.append(f"render_var_{aov_name}_input:0")
            else:
                result.missing_controls.append(f"render_var_{aov_name}_input:0")

    render_product = _find_or_create_render_product(stage, DEFAULT_RENDER_PRODUCT_NODE_NAME)
    if render_product is None:
        result.missing_controls.append("render_product_node")
    else:
        result.render_product_node_path = render_product.path()
        result.render_product_prim_path = render_product_prim_path
        if render_vars and not _safe_set_input(render_product, 0, render_vars[-1]):
            result.missing_controls.append("render_product_input:0")
        _set_first(render_product, ("primpath",), render_product_prim_path, "render_product_prim_path", result)
        _set_first(render_product, ("orderedVars_control",), "set", "render_product_ordered_vars_control", result)
        _set_first(render_product, ("orderedVars",), " ".join(render_var_prim_paths), "render_product_ordered_vars", result)
        _set_first(
            render_product,
            ("xn__driverparametershuskOpenEXRcompression_control_zgckeh",),
            "set",
            "render_product_husk_exr_compression_control",
            result,
        )
        _set_first(
            render_product,
            ("xn__driverparametershuskOpenEXRcompression_y2bkeh",),
            "zips",
            "render_product_husk_exr_compression",
            result,
        )
        _set_first(render_product, ("productName",), output_path, "render_product_output_path", result)
        if camera_prim_path is not None:
            _set_first(render_product, ("camera_control",), "set", "render_product_camera_control", result)
            _set_first(render_product, ("camera",), camera_prim_path, "render_product_camera", result)
        _set_first(render_product, ("resolution_control",), "set", "render_product_resolution_control", result)
        _set_resolution_pair(
            render_product,
            tuple_names=("resolution",),
            x_names=("resolution1",),
            y_names=("resolution2",),
            resolution=(int(resolution[0]), int(resolution[1])),
            label="render_product_resolution",
            result=result,
        )

    settings = _find_or_create_render_settings(stage, DEFAULT_RENDER_SETTINGS_NODE_NAME)
    if settings is None:
        result.missing_controls.append("render_settings_node")
    else:
        result.render_settings_node_path = settings.path()
        result.render_settings_prim_path = render_settings_prim_path
        if render_product is not None:
            if not _safe_set_input(settings, 0, render_product):
                result.missing_controls.append("render_settings_input:0")
        _set_first(settings, ("primpath",), render_settings_prim_path, "render_settings_prim_path", result)
        _set_first(settings, ("products",), render_product_prim_path, "render_settings_products", result)
        if camera_prim_path is not None:
            _set_first(settings, ("camera", "camera_path", "camera_prim", "rendercamera"), camera_prim_path, "render_settings_camera", result)
        _set_resolution_pair(
            settings,
            tuple_names=("resolution",),
            x_names=("resolution1",),
            y_names=("resolution2",),
            resolution=(int(resolution[0]), int(resolution[1])),
            label="render_settings_resolution",
            result=result,
        )
        _set_first(node, ("rendersettings",), render_settings_prim_path, "render_settings_override", result)
        configure = _find_or_create_configure_layer(
            stage,
            DEFAULT_RENDER_SETTINGS_ACTIVE_NODE_NAME,
        )
        if configure is None:
            result.missing_controls.append("render_settings_active_node")
            _set_first(node, ("loppath",), settings.path(), "lop_path", result)
            _record_set_input(
                node,
                0,
                settings,
                "render_rop_input:0",
                result.set_controls,
                result.missing_controls,
            )
        else:
            result.configure_layer_node_path = configure.path()
            _record_set_input(
                configure,
                0,
                settings,
                "render_settings_active_input:0",
                result.set_controls,
                result.missing_controls,
            )
            _set_first(
                configure,
                ("setrendersettings",),
                1,
                "render_settings_active_enable",
                result,
            )
            _set_first(
                configure,
                ("rendersettings",),
                render_settings_prim_path,
                "render_settings_active_path",
                result,
            )
            _set_first(node, ("loppath",), configure.path(), "lop_path", result)
            _record_set_input(
                node,
                0,
                configure,
                "render_rop_input:0",
                result.set_controls,
                result.missing_controls,
            )
        try:
            settings.setDisplayFlag(True)
            result.set_controls.append("render_settings_display_flag")
        except Exception:
            result.missing_controls.append("render_settings_display_flag")

    if frame_range is not None:
        start, end = frame_range
        _set_first(node, ("trange",), 1, "frame_range_mode", result)
        _set_first(node, ("f1", "startframe"), int(start), "frame_start", result)
        _set_first(node, ("f2", "endframe"), int(end), "frame_end", result)
        _set_first(node, ("f3", "frameinc"), int(frame_increment), "frame_increment", result)

    if samples is not None:
        set_direct_samples = _set_first(
            node,
            ("samples", "cycles_samples", "maxsamples", "pixel_samples", "render_samples"),
            int(samples),
            "samples",
            result,
        )
        if settings is not None:
            if not set_direct_samples and "samples" in result.missing_controls:
                result.missing_controls.remove("samples")
            _set_first(settings, ("sample_count",), int(samples), "render_settings_samples", result)
        elif not set_direct_samples:
            if "samples" in result.missing_controls:
                result.missing_controls.remove("samples")
            result.missing_controls.append("render_settings_samples")

    if hasattr(node, "moveToGoodPosition"):
        node.moveToGoodPosition()

    if render_now:
        _, execute = _parm(node, ("execute", "render", "rendernow"))
        if execute is None:
            result.missing_controls.append("render_now")
        else:
            execute.pressButton()
            result.set_controls.append("render_now")

    return result


def create_native_sop_pighead_demo(
    *,
    hou_module: Any | None = None,
    geo_node_name: str = "cycles_native_sop_pighead_geo",
    sopimport_node_name: str = "cycles_native_sop_pighead_import",
    geometry_type: str = "pighead",
    output_path: str = DEFAULT_OUTPUT,
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    color: tuple[float, float, float] = (0.8, 0.62, 0.42),
    material_base_color: tuple[float, float, float] | None = None,
    material_path: str = "/cyclesDemo/Looks/PigHeadPreview",
    material_target_prim: str = "/cyclesDemo/pighead",
    material_roughness: float = 0.5,
    material_metallic: float = 0.0,
    material_opacity: float = 1.0,
    material_emissive_color: tuple[float, float, float] = (0.0, 0.0, 0.0),
    strip_source_material_paths: bool = False,
    light_prim_path: str = "/cyclesDemo/lights/key",
    light_intensity: float = 1.25,
    camera_prim_path: str = "/cyclesDemo/cameras/camera1",
    camera_translate: tuple[float, float, float] = (0.0, 1.35, 8.5),
    camera_rotate: tuple[float, float, float] = (-5.0, 0.0, 0.0),
    camera_focal_length: float = 50.0,
    aov_names: Iterable[str] | None = None,
    open_viewport: bool = False,
    render_now: bool = False,
) -> NativeSopDemoResult:
    """Create a native Houdini SOP Pig Head scene and bridge it into Solaris.

    The scene source is a real /obj SOP network. Solaris receives it through a
    SOP Import LOP so viewport/IPR tests exercise the package workflow artists
    use inside Houdini instead of an imported USD fixture.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    geometry_type = geometry_type.lower()
    if geometry_type not in {"pighead", "sphere", "box"}:
        raise ValueError(f"Unsupported native SOP demo geometry_type: {geometry_type}")
    if geometry_type != "pighead":
        if geo_node_name == "cycles_native_sop_pighead_geo":
            geo_node_name = f"cycles_native_sop_{geometry_type}_geo"
        if sopimport_node_name == "cycles_native_sop_pighead_import":
            sopimport_node_name = f"cycles_native_sop_{geometry_type}_import"
        if material_target_prim == "/cyclesDemo/pighead":
            material_target_prim = f"/cyclesDemo/{geometry_type}"

    set_controls: list[str] = []
    missing_controls: list[str] = []
    base_color = material_base_color if material_base_color is not None else color

    obj = hou.node("/obj")
    if obj is None:
        raise RuntimeError("Could not find /obj to create native SOP demo geometry")
    geo = _find_or_create_child(obj, ("geo",), geo_node_name, "geometry container")

    if geometry_type == "pighead":
        source_node = _find_or_create_child(geo, ("testgeometry_pighead",), "testgeometry_pighead1", "Test Geometry Pig Head")
        out_node_name = "OUT_CYCLES_PIGHEAD"
    elif geometry_type == "sphere":
        source_node = _find_or_create_child(geo, ("sphere",), "sphere1", "SOP Sphere")
        out_node_name = "OUT_CYCLES_SPHERE"
        _record_set_parm(source_node, ("type",), "poly", "geometry_sphere_type", set_controls, missing_controls)
    else:
        source_node = _find_or_create_child(geo, ("box",), "box1", "SOP Box")
        out_node_name = "OUT_CYCLES_BOX"
    set_controls.append(f"geometry_type:{geometry_type}")

    sop_tail = source_node
    if strip_source_material_paths:
        delete_node = _find_or_create_child(
            geo,
            ("attribdelete", "attribdelete::2.0"),
            "cycles_delete_source_material_paths",
            "source material path cleanup",
        )
        _record_set_input(delete_node, 0, sop_tail, "material_path_delete_input:0", set_controls, missing_controls)
        for names, value, label in (
            (("ptdel", "pointdel", "pointattribs"), "shop_materialpath", "material_path_delete_point"),
            (("vtxdel", "vertexdel", "vertexattribs"), "shop_materialpath", "material_path_delete_vertex"),
            (("primdel", "primattribs"), "shop_materialpath", "material_path_delete_primitive"),
            (("dtldel", "detaildel", "detailattribs"), "shop_materialpath", "material_path_delete_detail"),
        ):
            _record_set_parm(delete_node, names, value, label, set_controls, missing_controls)
        set_controls.append("strip_source_material_paths")
        sop_tail = delete_node

    color_node = _find_or_create_child(geo, ("color",), "cycles_demo_sop_color", "SOP Color")
    _record_set_input(color_node, 0, sop_tail, "color_input:0", set_controls, missing_controls)
    for names, value, label in (
        (("class", "attribclass"), 2, "color_class"),
        (("colortype", "color_type"), 0, "color_type"),
        (("colorr", "r", "cr", "diffuse_r"), float(base_color[0]), "color_r"),
        (("colorg", "g", "cg", "diffuse_g"), float(base_color[1]), "color_g"),
        (("colorb", "b", "cb", "diffuse_b"), float(base_color[2]), "color_b"),
    ):
        name, parm = _parm(color_node, names)
        if parm is None:
            missing_controls.append(label)
            continue
        try:
            parm.set(value)
            set_controls.append(f"{label}:{name}")
        except Exception:
            missing_controls.append(label)

    out_node = _find_or_create_child(geo, ("null",), out_node_name, "SOP output null")
    _record_set_input(out_node, 0, color_node, "out_node_input:0", set_controls, missing_controls)
    for flag_name in ("setDisplayFlag", "setRenderFlag", "setCurrent"):
        method = getattr(out_node, flag_name, None)
        if method is None:
            continue
        try:
            method(True)
            set_controls.append(f"out_node:{flag_name}")
        except Exception:
            missing_controls.append(f"out_node_{flag_name}")

    stage = _find_or_create_stage(hou)
    sopimport = _find_or_create_child(stage, ("sopimport",), sopimport_node_name, "SOP Import LOP")
    name, parm = _parm(sopimport, ("soppath", "sop_path", "source"))
    if parm is None:
        missing_controls.append("sopimport_soppath")
    else:
        parm.set(out_node.path())
        set_controls.append(f"sopimport_soppath:{name}")
    name, parm = _parm(sopimport, ("enable_pathprefix",))
    if parm is not None:
        parm.set(1)
        set_controls.append(f"sopimport_enable_pathprefix:{name}")
    name, parm = _parm(sopimport, ("pathprefix", "importpathprefix"))
    if parm is not None:
        parm.set(material_target_prim)
        set_controls.append(f"sopimport_pathprefix:{name}")
    name, parm = _parm(sopimport, ("primpath", "pathprefix", "importpathprefix"))
    if parm is None:
        missing_controls.append("sopimport_primpath")
    else:
        parm.set(material_target_prim)
        set_controls.append(f"sopimport_primpath:{name}")

    matlib = None
    shader = None
    assign = None
    try:
        matlib = stage.node("cycles_native_sop_material_library") or stage.createNode(
            "materiallibrary", "cycles_native_sop_material_library"
        )
        shader = matlib.node("PigHeadPreviewSurface") or matlib.createNode(
            "usdpreviewsurface", "PigHeadPreviewSurface"
        )
        if hasattr(shader, "setMaterialFlag"):
            shader.setMaterialFlag(True)
        for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), base_color):
            _record_set_parm(
                shader,
                (f"diffuseColor{suffix}",),
                float(value),
                f"material_diffuse_color_{component}",
                set_controls,
                missing_controls,
            )
        for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), material_emissive_color):
            _record_set_parm(
                shader,
                (f"emissiveColor{suffix}",),
                float(value),
                f"material_emissive_color_{component}",
                set_controls,
                missing_controls,
            )
        _record_set_parm(shader, ("roughness",), float(material_roughness), "material_roughness", set_controls, missing_controls)
        _record_set_parm(shader, ("metallic",), float(material_metallic), "material_metallic", set_controls, missing_controls)
        _record_set_parm(shader, ("opacity",), float(material_opacity), "material_opacity", set_controls, missing_controls)
        _record_set_parm(matlib, ("materials",), 1, "material_library_count", set_controls, missing_controls)
        _record_set_parm(matlib, ("matnode1",), shader.path(), "material_library_shader_node", set_controls, missing_controls)
        _record_set_parm(matlib, ("matpath1",), material_path, "material_library_material_path", set_controls, missing_controls)
        _record_set_parm(matlib, ("assign1",), 0, "material_library_disable_internal_assign", set_controls, missing_controls)
        _record_set_input(matlib, 0, sopimport, "material_library_input:0", set_controls, missing_controls)
        if hasattr(matlib, "layoutChildren"):
            matlib.layoutChildren()

        assign = stage.node("cycles_native_sop_assign_material") or stage.createNode(
            "assignmaterial", "cycles_native_sop_assign_material"
        )
        _record_set_input(assign, 0, matlib, "material_assign_input:0", set_controls, missing_controls)
        _record_set_parm(assign, ("nummaterials",), 1, "material_assign_count", set_controls, missing_controls)
        _record_set_parm(assign, ("primpattern1",), material_target_prim, "material_assign_target_prim", set_controls, missing_controls)
        _record_set_parm(assign, ("matspecmethod1",), "path", "material_assign_spec_method", set_controls, missing_controls)
        _record_set_parm(assign, ("matspecpath1",), material_path, "material_assign_material_path", set_controls, missing_controls)
        _record_set_parm(assign, ("bindstrength1",), "strong", "material_assign_bind_strength", set_controls, missing_controls)
        _record_set_parm(assign, ("bindmethod1",), "direct", "material_assign_bind_method", set_controls, missing_controls)
    except Exception:
        missing_controls.append("material_setup")

    scene_tail = assign or sopimport

    light_node = None
    for type_name, node_name in (("distantlight", "cycles_demo_key_light"), ("spherelight", "cycles_demo_key_light")):
        try:
            light_node = stage.node(node_name) or stage.createNode(type_name, node_name)
            break
        except Exception:
            continue
    if light_node is None:
        missing_controls.append("light_node")
    else:
        _record_set_input(light_node, 0, scene_tail, "light_input:0", set_controls, missing_controls)
        for names, value, label in (
            (("primpath",), light_prim_path, "light_primpath"),
            (("xn__inputsintensity_control_jeb",), "set", "light_intensity_control"),
            (("intensity", "xn__inputsintensity_i0a"), float(light_intensity), "light_intensity"),
        ):
            _record_set_parm(light_node, names, value, label, set_controls, missing_controls)

    camera_node = None
    try:
        camera_node = stage.node("cycles_demo_camera") or stage.createNode("camera", "cycles_demo_camera")
    except Exception:
        missing_controls.append("camera_node")
    if camera_node is not None:
        _record_set_input(camera_node, 0, light_node or scene_tail, "camera_input:0", set_controls, missing_controls)
        for names, value, label in (
            (("primpath",), camera_prim_path, "camera_primpath"),
            (("tx", "t1"), float(camera_translate[0]), "camera_tx"),
            (("ty", "t2"), float(camera_translate[1]), "camera_ty"),
            (("tz", "t3"), float(camera_translate[2]), "camera_tz"),
            (("rx", "r1"), float(camera_rotate[0]), "camera_rx"),
            (("ry", "r2"), float(camera_rotate[1]), "camera_ry"),
            (("rz", "r3"), float(camera_rotate[2]), "camera_rz"),
            (("focalLength",), float(camera_focal_length), "camera_focal_length"),
        ):
            _record_set_parm(camera_node, names, value, label, set_controls, missing_controls)

    render_result = create_cycles_usd_render_rop(
        hou_module=hou,
        output_path=output_path,
        resolution=resolution,
        frame_range=frame_range,
        samples=samples,
        aov_names=aov_names,
        camera_prim_path=camera_prim_path if camera_node is not None else None,
        upstream_lop_node=camera_node or light_node or scene_tail,
        render_now=False,
    )
    render_node = hou.node(render_result.node_path)
    if render_node is not None:
        if camera_node is not None:
            name, parm = _parm(render_node, ("camera", "camera_path", "camera_prim", "rendercamera"))
            if parm is not None:
                parm.set(camera_prim_path)
                set_controls.append(f"render_camera:{name}")
            if render_result.render_settings_node_path is not None:
                settings_node = hou.node(render_result.render_settings_node_path)
                if settings_node is not None:
                    name, parm = _parm(settings_node, ("camera", "camera_path", "camera_prim", "rendercamera"))
                    if parm is not None:
                        parm.set(camera_prim_path)
                        set_controls.append(f"render_settings_camera:{name}")
        if render_now:
            _, execute = _parm(render_node, ("execute", "render", "rendernow"))
            if execute is None:
                render_result.missing_controls.append("render_now")
            else:
                execute.pressButton()
                render_result.set_controls.append("render_now")

    for owner in (geo, stage):
        layout = getattr(owner, "layoutChildren", None)
        if layout is not None:
            try:
                layout()
            except Exception:
                pass

    viewport_result = open_cycles_scene_viewer_ipr(hou_module=hou) if open_viewport else None
    return NativeSopDemoResult(
        obj_geo_path=geo.path(),
        test_geometry_path=source_node.path(),
        geometry_type=geometry_type,
        color_node_path=color_node.path(),
        out_node_path=out_node.path(),
        sopimport_node_path=sopimport.path(),
        material_library_node_path=matlib.path() if matlib is not None else None,
        material_shader_node_path=shader.path() if shader is not None else None,
        material_assign_node_path=assign.path() if assign is not None else None,
        camera_node_path=camera_node.path() if camera_node is not None else None,
        light_node_path=light_node.path() if light_node is not None else None,
        render_result=render_result,
        viewport_result=viewport_result,
        set_controls=set_controls,
        missing_controls=missing_controls,
    )


def quick_render_native_sop_pighead_demo(
    *,
    hou_module: Any | None = None,
    output_path: str = DEFAULT_NATIVE_SOP_OUTPUT,
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    aov_names: Iterable[str] | None = None,
    open_viewport: bool = False,
) -> NativeSopDemoResult:
    """Create the native SOP demo and press the configured USD Render ROP render button."""
    return create_native_sop_pighead_demo(
        hou_module=hou_module,
        output_path=output_path,
        resolution=resolution,
        frame_range=frame_range,
        samples=samples,
        aov_names=aov_names,
        open_viewport=open_viewport,
        render_now=True,
    )


def create_native_sop_gallery_demo(
    *,
    hou_module: Any | None = None,
    lop_parent: Any | None = None,
    output_path: str = DEFAULT_OUTPUT,
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    aov_names: Iterable[str] | None = None,
    open_viewport: bool = False,
    render_now: bool = False,
) -> NativeSopGalleryResult:
    """Create a small lookdev gallery from real Houdini SOP nodes.

    Geometry is authored in /obj with standard SOP operators, then bridged into
    Solaris through SOP Import LOPs for package-delivered HdCycles rendering.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    set_controls: list[str] = []
    missing_controls: list[str] = []

    obj = hou.node("/obj")
    if obj is None:
        raise RuntimeError("Could not find /obj to create native SOP gallery geometry")

    specs = (
        {
            "label": "pighead",
            "geo_name": "cycles_native_sop_gallery_pighead_geo",
            "type_names": ("testgeometry_pighead",),
            "source_name": "testgeometry_pighead1",
            "xform_name": "cycles_gallery_pighead_place",
            "color_name": "cycles_gallery_pighead_color",
            "out_name": "OUT_CYCLES_GALLERY_PIGHEAD",
            "offset": (-1.15, 0.0, 0.0),
            "color": (0.82, 0.48, 0.32),
            "prim_path": "/cyclesDemo/gallery/pighead",
            "material_path": "/cyclesDemo/Looks/GalleryPigHead",
            "roughness": 0.38,
            "metallic": 0.0,
            "opacity": 1.0,
            "emissive_color": (0.0, 0.0, 0.0),
        },
        {
            "label": "box",
            "geo_name": "cycles_native_sop_gallery_box_geo",
            "type_names": ("box",),
            "source_name": "box1",
            "xform_name": "cycles_gallery_box_place",
            "color_name": "cycles_gallery_box_color",
            "out_name": "OUT_CYCLES_GALLERY_BOX",
            "offset": (0.0, -0.15, 0.0),
            "color": (0.22, 0.58, 0.92),
            "prim_path": "/cyclesDemo/gallery/box",
            "material_path": "/cyclesDemo/Looks/GalleryBox",
            "roughness": 0.82,
            "metallic": 0.0,
            "opacity": 1.0,
            "emissive_color": (0.0, 0.0, 0.0),
        },
        {
            "label": "sphere",
            "geo_name": "cycles_native_sop_gallery_sphere_geo",
            "type_names": ("sphere",),
            "source_name": "sphere1",
            "xform_name": "cycles_gallery_sphere_place",
            "color_name": "cycles_gallery_sphere_color",
            "out_name": "OUT_CYCLES_GALLERY_SPHERE",
            "offset": (1.15, 0.0, 0.0),
            "color": (0.95, 0.76, 0.26),
            "prim_path": "/cyclesDemo/gallery/sphere",
            "material_path": "/cyclesDemo/Looks/GallerySphere",
            "roughness": 0.22,
            "metallic": 0.35,
            "opacity": 1.0,
            "emissive_color": (0.18, 0.12, 0.0),
        },
    )

    stage = lop_parent if lop_parent is not None else _find_or_create_stage(hou)
    sources: list[NativeSopGallerySource] = []
    import_tail = None

    for spec in specs:
        geo = _find_or_create_child(obj, ("geo",), str(spec["geo_name"]), "gallery geometry container")
        source = _find_or_create_child(geo, spec["type_names"], str(spec["source_name"]), f"{spec['label']} SOP source")
        if str(spec["label"]) == "sphere":
            _record_set_parm(source, ("type",), "poly", "sphere_polygon_primitive_type", set_controls, missing_controls)
        xform = _find_or_create_child(geo, ("xform",), str(spec["xform_name"]), f"{spec['label']} SOP transform")
        _record_set_input(xform, 0, source, f"{spec['label']}_xform_input:0", set_controls, missing_controls)
        offset = spec["offset"]
        for names, value, label in (
            (("tx", "t1"), float(offset[0]), f"{spec['label']}_tx"),
            (("ty", "t2"), float(offset[1]), f"{spec['label']}_ty"),
            (("tz", "t3"), float(offset[2]), f"{spec['label']}_tz"),
        ):
            _record_set_parm(xform, names, value, label, set_controls, missing_controls)

        color_node = _find_or_create_child(geo, ("color",), str(spec["color_name"]), f"{spec['label']} SOP color")
        _record_set_input(color_node, 0, xform, f"{spec['label']}_color_input:0", set_controls, missing_controls)
        color = spec["color"]
        for names, value, label in (
            (("class", "attribclass"), 2, f"{spec['label']}_color_class"),
            (("colortype", "color_type"), 0, f"{spec['label']}_color_type"),
            (("colorr", "r", "cr", "diffuse_r"), float(color[0]), f"{spec['label']}_color_r"),
            (("colorg", "g", "cg", "diffuse_g"), float(color[1]), f"{spec['label']}_color_g"),
            (("colorb", "b", "cb", "diffuse_b"), float(color[2]), f"{spec['label']}_color_b"),
        ):
            _record_set_parm(color_node, names, value, label, set_controls, missing_controls)

        out_node = _find_or_create_child(geo, ("null",), str(spec["out_name"]), f"{spec['label']} SOP output null")
        _record_set_input(out_node, 0, color_node, f"{spec['label']}_out_input:0", set_controls, missing_controls)
        for flag_name in ("setDisplayFlag", "setRenderFlag", "setCurrent"):
            method = getattr(out_node, flag_name, None)
            if method is None:
                continue
            try:
                method(True)
                set_controls.append(f"{spec['label']}_out:{flag_name}")
            except Exception:
                missing_controls.append(f"{spec['label']}_out_{flag_name}")

        sopimport = _find_or_create_child(
            stage,
            ("sopimport",),
            f"cycles_gallery_import_{spec['label']}",
            f"{spec['label']} SOP Import LOP",
        )
        if import_tail is not None:
            _record_set_input(sopimport, 0, import_tail, f"{spec['label']}_sopimport_input:0", set_controls, missing_controls)
        _record_set_parm(sopimport, ("soppath", "sop_path", "source"), out_node.path(), f"{spec['label']}_sopimport_soppath", set_controls, missing_controls)
        _record_set_parm(
            sopimport,
            ("enable_pathprefix",),
            1,
            f"{spec['label']}_sopimport_enable_pathprefix",
            set_controls,
            missing_controls,
        )
        _record_set_parm(
            sopimport,
            ("pathprefix", "importpathprefix"),
            spec["prim_path"],
            f"{spec['label']}_sopimport_pathprefix",
            set_controls,
            missing_controls,
        )
        _record_set_parm(sopimport, ("primpath", "pathprefix", "importpathprefix"), spec["prim_path"], f"{spec['label']}_sopimport_primpath", set_controls, missing_controls)
        import_tail = sopimport

        sources.append(
            NativeSopGallerySource(
                label=str(spec["label"]),
                obj_geo_path=geo.path(),
                source_node_path=source.path(),
                transform_node_path=xform.path(),
                color_node_path=color_node.path(),
                out_node_path=out_node.path(),
                sopimport_node_path=sopimport.path(),
                prim_path=str(spec["prim_path"]),
                material_path=str(spec["material_path"]),
            )
        )

    matlib = None
    assign = None
    shader_paths: list[str] = []
    try:
        matlib = stage.node("cycles_gallery_material_library") or stage.createNode(
            "materiallibrary", "cycles_gallery_material_library"
        )
        if import_tail is not None:
            _record_set_input(matlib, 0, import_tail, "gallery_material_library_input:0", set_controls, missing_controls)
        _record_set_parm(matlib, ("materials",), len(specs), "gallery_material_library_count", set_controls, missing_controls)
        for index, spec in enumerate(specs, start=1):
            shader_name = f"Gallery{str(spec['label']).title()}PreviewSurface"
            shader = matlib.node(shader_name) or matlib.createNode("usdpreviewsurface", shader_name)
            shader_paths.append(shader.path())
            if hasattr(shader, "setMaterialFlag"):
                shader.setMaterialFlag(True)
            color = spec["color"]
            for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), color):
                _record_set_parm(
                    shader,
                    (f"diffuseColor{suffix}",),
                    float(value),
                    f"{spec['label']}_material_diffuse_color_{component}",
                    set_controls,
                    missing_controls,
                )
            _record_set_parm(shader, ("roughness",), float(spec["roughness"]), f"{spec['label']}_material_roughness", set_controls, missing_controls)
            _record_set_parm(shader, ("metallic",), float(spec["metallic"]), f"{spec['label']}_material_metallic", set_controls, missing_controls)
            _record_set_parm(shader, ("opacity",), float(spec["opacity"]), f"{spec['label']}_material_opacity", set_controls, missing_controls)
            for suffix, component, value in zip(("r", "g", "b"), ("red", "green", "blue"), spec["emissive_color"]):
                _record_set_parm(
                    shader,
                    (f"emissiveColor{suffix}",),
                    float(value),
                    f"{spec['label']}_material_emissive_color_{component}",
                    set_controls,
                    missing_controls,
                )
            _record_set_parm(matlib, (f"matnode{index}",), shader.path(), f"{spec['label']}_material_library_shader_node", set_controls, missing_controls)
            _record_set_parm(matlib, (f"matpath{index}",), spec["material_path"], f"{spec['label']}_material_library_material_path", set_controls, missing_controls)
            _record_set_parm(matlib, (f"assign{index}",), 0, f"{spec['label']}_material_library_disable_internal_assign", set_controls, missing_controls)
        if hasattr(matlib, "layoutChildren"):
            matlib.layoutChildren()

        assign = stage.node("cycles_gallery_assign_materials") or stage.createNode(
            "assignmaterial", "cycles_gallery_assign_materials"
        )
        _record_set_input(assign, 0, matlib or import_tail, "gallery_material_assign_input:0", set_controls, missing_controls)
        _record_set_parm(assign, ("nummaterials",), len(specs), "gallery_material_assign_count", set_controls, missing_controls)
        for index, spec in enumerate(specs, start=1):
            _record_set_parm(assign, (f"primpattern{index}",), spec["prim_path"], f"{spec['label']}_material_assign_target_prim", set_controls, missing_controls)
            _record_set_parm(assign, (f"matspecmethod{index}",), "path", f"{spec['label']}_material_assign_spec_method", set_controls, missing_controls)
            _record_set_parm(assign, (f"matspecpath{index}",), spec["material_path"], f"{spec['label']}_material_assign_material_path", set_controls, missing_controls)
            _record_set_parm(assign, (f"bindstrength{index}",), "strong", f"{spec['label']}_material_assign_bind_strength", set_controls, missing_controls)
            _record_set_parm(assign, (f"bindmethod{index}",), "direct", f"{spec['label']}_material_assign_bind_method", set_controls, missing_controls)
    except Exception:
        missing_controls.append("gallery_material_setup")

    scene_tail = assign or matlib or import_tail

    light_node = None
    for type_name, node_name in (("distantlight", "cycles_gallery_key_light"), ("spherelight", "cycles_gallery_key_light")):
        try:
            light_node = stage.node(node_name) or stage.createNode(type_name, node_name)
            break
        except Exception:
            continue
    if light_node is None:
        missing_controls.append("gallery_light_node")
    else:
        if scene_tail is not None:
            _record_set_input(light_node, 0, scene_tail, "gallery_light_input:0", set_controls, missing_controls)
        for names, value, label in (
            (("primpath",), "/cyclesDemo/lights/gallery_key", "gallery_light_primpath"),
            (("xn__inputsintensity_control_jeb",), "set", "gallery_light_intensity_control"),
            (("intensity", "xn__inputsintensity_i0a"), 0.8, "gallery_light_intensity"),
        ):
            _record_set_parm(light_node, names, value, label, set_controls, missing_controls)

    camera_node = None
    try:
        camera_node = stage.node("cycles_gallery_camera") or stage.createNode("camera", "cycles_gallery_camera")
    except Exception:
        missing_controls.append("gallery_camera_node")
    if camera_node is not None:
        _record_set_input(camera_node, 0, light_node or scene_tail, "gallery_camera_input:0", set_controls, missing_controls)
        for names, value, label in (
            (("primpath",), "/cyclesDemo/cameras/gallery_camera", "gallery_camera_primpath"),
            (("tx", "t1"), 0.0, "gallery_camera_tx"),
            (("ty", "t2"), 1.55, "gallery_camera_ty"),
            (("tz", "t3"), 10.75, "gallery_camera_tz"),
            (("rx", "r1"), -6.0, "gallery_camera_rx"),
            (("ry", "r2"), 0.0, "gallery_camera_ry"),
            (("rz", "r3"), 0.0, "gallery_camera_rz"),
            (("focalLength_control",), "set", "gallery_camera_focal_length_control"),
            (("focalLength",), 30.0, "gallery_camera_focal_length"),
        ):
            _record_set_parm(camera_node, names, value, label, set_controls, missing_controls)

    render_result = create_cycles_usd_render_rop(
        hou_module=hou,
        lop_parent=stage,
        output_path=output_path,
        resolution=resolution,
        frame_range=frame_range,
        samples=samples,
        aov_names=aov_names,
        camera_prim_path="/cyclesDemo/cameras/gallery_camera" if camera_node is not None else None,
        upstream_lop_node=camera_node or light_node or scene_tail,
        render_now=False,
    )
    render_node = hou.node(render_result.node_path)
    if render_node is not None:
        if camera_node is not None:
            name, parm = _parm(render_node, ("camera", "camera_path", "camera_prim", "rendercamera"))
            if parm is not None:
                parm.set("/cyclesDemo/cameras/gallery_camera")
                set_controls.append(f"gallery_render_camera:{name}")
            if render_result.render_settings_node_path is not None:
                settings_node = hou.node(render_result.render_settings_node_path)
                if settings_node is not None:
                    name, parm = _parm(settings_node, ("camera", "camera_path", "camera_prim", "rendercamera"))
                    if parm is not None:
                        parm.set("/cyclesDemo/cameras/gallery_camera")
                        set_controls.append(f"gallery_render_settings_camera:{name}")
        if render_now:
            _, execute = _parm(render_node, ("execute", "render", "rendernow"))
            if execute is None:
                render_result.missing_controls.append("render_now")
            else:
                execute.pressButton()
                render_result.set_controls.append("render_now")

    for owner in (obj, stage, matlib):
        layout = getattr(owner, "layoutChildren", None)
        if layout is not None:
            try:
                layout()
            except Exception:
                pass

    viewport_result = open_cycles_scene_viewer_ipr(hou_module=hou) if open_viewport else None
    return NativeSopGalleryResult(
        sources=sources,
        material_library_node_path=matlib.path() if matlib is not None else None,
        material_shader_node_paths=shader_paths,
        material_assign_node_path=assign.path() if assign is not None else None,
        camera_node_path=camera_node.path() if camera_node is not None else None,
        light_node_path=light_node.path() if light_node is not None else None,
        render_result=render_result,
        viewport_result=viewport_result,
        set_controls=set_controls,
        missing_controls=missing_controls,
    )


def quick_render_native_sop_gallery_demo(
    *,
    hou_module: Any | None = None,
    output_path: str = DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
    frame_range: tuple[int, int] | None = (1, 1),
    samples: int | None = 64,
    aov_names: Iterable[str] | None = None,
    open_viewport: bool = False,
) -> NativeSopGalleryResult:
    """Create the native SOP gallery and press the configured USD Render ROP render button."""
    return create_native_sop_gallery_demo(
        hou_module=hou_module,
        output_path=output_path,
        resolution=resolution,
        frame_range=frame_range,
        samples=samples,
        aov_names=aov_names,
        open_viewport=open_viewport,
        render_now=True,
    )


def _safe_call(obj: Any, method_name: str, *args: Any) -> Any:
    method = getattr(obj, method_name, None)
    if method is None:
        return None
    try:
        return method(*args)
    except TypeError:
        if args:
            return method()
        raise


def _pane_type_name(pane: Any) -> str:
    pane_type = _safe_call(pane, "type")
    if pane_type is None:
        pane_type = getattr(pane, "pane_type", None)
    return str(pane_type) if pane_type is not None else ""


def _is_scene_viewer_pane(pane: Any, hou: Any) -> bool:
    scene_viewer_type = getattr(getattr(hou, "paneTabType", None), "SceneViewer", None)
    if scene_viewer_type is not None and _pane_type_name(pane) == str(scene_viewer_type):
        return True
    return hasattr(pane, "setHydraRenderer")


def _unique_by_identity(values: Iterable[Any]) -> list[Any]:
    unique: list[Any] = []
    for value in values:
        if value is not None and not any(value is existing for existing in unique):
            unique.append(value)
    return unique


def _available_desktops(ui: Any) -> list[Any]:
    current = _safe_call(ui, "curDesktop")
    try:
        desktops = tuple(_safe_call(ui, "desktops") or ())
    except TypeError:
        desktops = ()
    return _unique_by_identity((current, *desktops))


def _pane_tabs(owner: Any) -> list[Any]:
    if owner is None or not hasattr(owner, "paneTabs"):
        return []
    try:
        return list(owner.paneTabs())
    except (AttributeError, TypeError):
        return []


def _existing_scene_viewer_panes(hou: Any) -> list[Any]:
    panes: list[Any] = []
    ui = getattr(hou, "ui", None)
    owners = _unique_by_identity((_safe_call(ui, "curDesktop"), ui))
    for owner in owners:
        for pane in _pane_tabs(owner):
            if _is_scene_viewer_pane(pane, hou) and not any(
                pane is existing for existing in panes
            ):
                panes.append(pane)
    panes.sort(
        key=lambda pane: _safe_call(pane, "isViewingSceneGraph") is True,
        reverse=True,
    )
    return panes


def _scene_viewer_panes_across_desktops(hou: Any) -> list[Any]:
    panes = _existing_scene_viewer_panes(hou)
    ui = getattr(hou, "ui", None)
    for desktop in _available_desktops(ui):
        for pane in _pane_tabs(desktop):
            if _is_scene_viewer_pane(pane, hou) and not any(
                pane is existing for existing in panes
            ):
                panes.append(pane)
    panes.sort(
        key=lambda pane: (
            _scene_viewer_is_stage_root(pane),
            _safe_call(pane, "isViewingSceneGraph") is True,
            _is_solaris_scene_viewer(pane, ui),
        ),
        reverse=True,
    )
    return panes


def _scene_viewer_desktop(pane: Any, ui: Any) -> Any | None:
    try:
        pane_container = _safe_call(pane, "pane")
        owner = _safe_call(pane_container, "desktop")
    except Exception:
        owner = None
    if owner is not None:
        return owner
    for desktop in _available_desktops(ui):
        if any(pane is candidate for candidate in _pane_tabs(desktop)):
            return desktop
    return None


def _scene_viewer_desktop_label(desktop: Any) -> str:
    return str(_safe_call(desktop, "name") or "solaris").casefold()


def _is_solaris_scene_viewer(pane: Any, ui: Any) -> bool:
    desktop = _scene_viewer_desktop(pane, ui)
    return desktop is not None and _scene_viewer_desktop_label(desktop) in (
        "solaris",
        "stage",
    )


def _scene_viewer_is_stage_root(pane: Any) -> bool:
    current_node = _safe_call(pane, "pwd")
    return current_node is not None and _safe_call(current_node, "path") == "/stage"


def _settle_scene_viewer_desktop_transition(
    hou: Any,
    result: ViewportIprResult,
) -> Any | None:
    """Let Houdini finish activating a Solaris desktop, without user input."""
    stage = _safe_call(hou, "node", "/stage")
    set_pwd = getattr(hou, "setPwd", None)
    if stage is not None and callable(set_pwd):
        try:
            set_pwd(stage)
            result.set_controls.append("scene_viewer_stage:hou.setPwd")
        except Exception as exc:
            result.messages.append(f"Houdini Solaris context selection failed: {exc}")
        display_node = _safe_call(stage, "displayNode")
        set_selected = getattr(display_node, "setSelected", None)
        if callable(set_selected):
            try:
                set_selected(True, clear_all_selected=True)
                result.set_controls.append("scene_viewer_stage:display_selected")
            except Exception as exc:
                result.messages.append(f"Solaris display-node selection failed: {exc}")

    try:
        QtCore, QtWidgets = _qt_core_widgets()

        # Desktop activation is committed on the next Qt cycle in Houdini.
        # Exclude user input so this bounded pump cannot consume mouse/keyboard
        # events while it makes the already-requested desktop transition real.
        QtWidgets.QApplication.processEvents(
            QtCore.QEventLoop.ExcludeUserInputEvents,
            100,
        )
        result.set_controls.append("scene_viewer_desktop:processEvents")
    except (ImportError, AttributeError, TypeError) as exc:
        result.messages.append(f"Solaris desktop transition did not settle: {exc}")

    panes = _existing_scene_viewer_panes(hou)
    return panes[0] if panes else None


def _scene_viewer_renderer_candidates(renderer_name: str) -> list[str]:
    display_names = {
        RENDERER_NAME: RENDERER_DISPLAY_NAME,
    }
    display_name = display_names.get(renderer_name)
    return [display_name, renderer_name] if display_name else [renderer_name]


def _selected_scene_viewer_renderer(pane: Any) -> str | None:
    for method_name in ("currentHydraRenderer", "hydraRenderer", "renderer"):
        try:
            selected = _safe_call(pane, method_name)
        except Exception:
            continue
        if selected is not None:
            return str(selected)
    return None


def _scene_viewer_renderer_matches(selected: str | None, renderer_name: str) -> bool:
    if selected is None:
        return False
    if selected == renderer_name:
        return True
    display_names = {
        RENDERER_NAME: RENDERER_DISPLAY_NAME,
    }
    return selected == display_names.get(renderer_name)


def _set_scene_viewer_stage_context(pane: Any, hou: Any, result: ViewportIprResult) -> None:
    stage = _safe_call(hou, "node", "/stage")
    if stage is None:
        result.missing_controls.append("scene_viewer_stage")
        return
    if _safe_call(pane, "isViewingSceneGraph") is True:
        # A Solaris viewer can remain graph-capable while its linked network
        # reports /obj. Forcing setPwd("/stage") in that state makes Houdini
        # leave the scene-graph view and invalidates Hydra renderer selection.
        result.set_controls.append("scene_viewer_stage:already_scene_graph")
        set_pin = getattr(pane, "setPin", None)
        if callable(set_pin):
            try:
                set_pin(True)
                result.set_controls.append("scene_viewer_stage:setPin")
            except Exception as exc:
                result.missing_controls.append("scene_viewer_stage_pin")
                result.messages.append(f"Scene Viewer Solaris stage pin failed: {exc}")
        return
    current_node = _safe_call(pane, "pwd")
    current_path = _safe_call(current_node, "path") if current_node is not None else None
    if current_path == "/stage":
        result.set_controls.append("scene_viewer_stage:already_selected")
    else:
        set_pwd = getattr(pane, "setPwd", None)
        if set_pwd is None:
            result.missing_controls.append("scene_viewer_stage_setter")
            return
        try:
            set_pwd(stage)
            result.set_controls.append("scene_viewer_stage:setPwd")
        except Exception as exc:
            result.missing_controls.append("scene_viewer_stage_setter")
            result.messages.append(f"Scene Viewer Solaris stage selection failed: {exc}")
            return

    # Houdini can commit SceneViewer.setPwd("/stage") on the next event-loop
    # turn. Pinning the pane while it still reports /obj freezes the wrong
    # network and makes Hydra selection/camera binding fail. Only pin a pane
    # whose scene-graph transition is already observable.
    if _safe_call(pane, "isViewingSceneGraph") is True:
        set_pin = getattr(pane, "setPin", None)
        if callable(set_pin):
            try:
                set_pin(True)
                result.set_controls.append("scene_viewer_stage:setPin")
            except Exception as exc:
                result.missing_controls.append("scene_viewer_stage_pin")
                result.messages.append(f"Scene Viewer Solaris stage pin failed: {exc}")
                return

    display_node = _safe_call(stage, "displayNode")
    attempts: list[tuple[str, Any]] = []
    if display_node is not None and hasattr(pane, "setCurrentNode"):
        attempts.append(("setCurrentNode", lambda: pane.setCurrentNode(display_node, False)))
    if hasattr(pane, "setCurrentState"):
        attempts.append(("setCurrentState", lambda: pane.setCurrentState("select", False)))
    for label, action in attempts:
        try:
            action()
        except TypeError:
            if label == "setCurrentNode":
                pane.setCurrentNode(display_node)
            else:
                pane.setCurrentState("select")
        except Exception as exc:
            result.messages.append(f"Scene Viewer {label} activation failed: {exc}")
            continue
        result.set_controls.append(f"scene_viewer_stage:{label}")
        if _safe_call(pane, "isViewingSceneGraph") is True:
            break


def _load_registered_renderer_plugin(renderer_name: str) -> str:
    if renderer_name != RENDERER_NAME:
        return "not_required"

    try:
        from pxr import Plug
    except ImportError:
        return "unavailable"

    plugin = Plug.Registry().GetPluginWithName("hdCycles")
    if plugin is None:
        raise RuntimeError("USD plugin registry does not contain hdCycles")
    if bool(plugin.isLoaded):
        return "already_loaded"
    if not plugin.Load() or not bool(plugin.isLoaded):
        raise RuntimeError("USD plugin registry could not load hdCycles")
    return "loaded"


def existing_scene_viewer_panes(hou: Any) -> list[Any]:
    return _existing_scene_viewer_panes(hou)


def current_scene_viewer_pane(hou: Any) -> Any | None:
    """Return the current desktop's Scene Viewer without reacquiring another desktop."""
    ui = getattr(hou, "ui", None)
    desktop = _safe_call(ui, "curDesktop") if ui is not None else None
    scene_viewer_type = getattr(getattr(hou, "paneTabType", None), "SceneViewer", None)
    if desktop is not None and scene_viewer_type is not None:
        pane = _safe_call(desktop, "paneTabOfType", scene_viewer_type)
        if pane is not None:
            return pane
    panes = _existing_scene_viewer_panes(hou)
    return panes[0] if panes else None


def prepare_cycles_scene_viewer_desktop(
    *,
    hou_module: Any | None = None,
) -> bool:
    """Request a Solaris desktop transition that must finish on the next UI cycle."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    if any(
        _safe_call(pane, "isViewingSceneGraph") is True
        for pane in _existing_scene_viewer_panes(hou)
    ):
        return False

    ui = getattr(hou, "ui", None)
    current_desktop = _safe_call(ui, "curDesktop")
    panes = _scene_viewer_panes_across_desktops(hou)
    if not panes:
        return False
    pane = panes[0]
    target_desktop = _scene_viewer_desktop(pane, ui)
    if target_desktop is not None and target_desktop is not current_desktop:
        target_desktop.setAsCurrent()
    active_desktop = _safe_call(ui, "curDesktop") or target_desktop
    if active_desktop is not None and hasattr(active_desktop, "setCurrentPaneTab"):
        active_desktop.setCurrentPaneTab(pane)

    stage = _safe_call(hou, "node", "/stage")
    set_pwd = getattr(hou, "setPwd", None)
    if stage is not None and callable(set_pwd):
        set_pwd(stage)
        display_node = _safe_call(stage, "displayNode")
        set_selected = getattr(display_node, "setSelected", None)
        if callable(set_selected):
            set_selected(True, clear_all_selected=True)
    return True


def selected_scene_viewer_renderer(pane: Any) -> str | None:
    return _selected_scene_viewer_renderer(pane)


def scene_viewer_renderer_matches(selected: str | None, requested: str) -> bool:
    return _scene_viewer_renderer_matches(selected, requested)


def bind_cycles_scene_viewer_camera(
    pane: Any,
    camera_path: str,
    *,
    renderer_name: str = RENDERER_NAME,
) -> str:
    """Bind a USD camera only after the selected Cycles pane is stable in LOPs."""
    requested = camera_path.strip()
    if not requested:
        return ""
    if _safe_call(pane, "isViewingSceneGraph") is not True:
        raise RuntimeError("Scene Viewer is not in stable Solaris scene-graph mode")
    selected = _selected_scene_viewer_renderer(pane)
    if not _scene_viewer_renderer_matches(selected, renderer_name):
        raise RuntimeError(
            f"Scene Viewer reports {selected or 'no Hydra renderer'} instead of {renderer_name}"
        )
    set_pin = getattr(pane, "setPin", None)
    if callable(set_pin):
        set_pin(True)
    viewport = pane.curViewport()
    viewport.setCamera(requested)
    retained = (
        str(viewport.cameraPath())
        if hasattr(viewport, "cameraPath")
        else requested
    )
    if retained != requested:
        raise RuntimeError(f"Scene Viewer did not retain render camera {requested}")
    return retained


def open_cycles_scene_viewer_ipr_legacy(
    *,
    hou_module: Any | None = None,
    renderer_name: str = RENDERER_NAME,
    restart_renderer: bool = False,
    camera_path: str = "",
) -> ViewportIprResult:
    """Select Cycles in a Solaris Scene Viewer and optionally restart its delegate."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    result = ViewportIprResult(
        renderer=renderer_name,
        selected_renderer=None,
        pane_count=0,
        opened_new_pane=False,
        restart_requested=restart_renderer,
        restarted_panes=0,
        set_controls=[],
        missing_controls=[],
        messages=[],
    )

    ui = getattr(hou, "ui", None)
    desktop = _safe_call(ui, "curDesktop") if ui is not None else None
    panes = _scene_viewer_panes_across_desktops(hou)
    if not panes:
        for selected_desktop in _available_desktops(ui):
            target = _scene_viewer_desktop_label(selected_desktop)
            if target not in ("solaris", "stage"):
                continue
            if selected_desktop is not desktop:
                try:
                    selected_desktop.setAsCurrent()
                    result.set_controls.append(
                        f"scene_viewer_desktop:setAsCurrent:{target}"
                    )
                except Exception as exc:
                    result.messages.append(f"Solaris desktop activation failed: {exc}")
            break
        desktop = _safe_call(ui, "curDesktop") if ui is not None else None
        panes = _scene_viewer_panes_across_desktops(hou)
    if not panes and desktop is not None and hasattr(desktop, "createFloatingPaneTab"):
        scene_viewer_type = getattr(getattr(hou, "paneTabType", None), "SceneViewer", None)
        if scene_viewer_type is not None:
            pane = desktop.createFloatingPaneTab(scene_viewer_type)
            result.opened_new_pane = True
            panes = [pane] if _is_scene_viewer_pane(pane, hou) else []

    if not panes:
        result.missing_controls.append("scene_viewer_pane")
        result.messages.append("No Solaris Scene Viewer pane was available or creatable.")
        return result

    pane = panes[0]
    result.pane_count = 1
    pane_desktop = _scene_viewer_desktop(pane, ui)
    if pane_desktop is not None and pane_desktop is not desktop:
        try:
            pane_desktop.setAsCurrent()
            result.set_controls.append(
                "scene_viewer_desktop:setAsCurrent:"
                + _scene_viewer_desktop_label(pane_desktop)
            )
            desktop = pane_desktop
            settled_pane = _settle_scene_viewer_desktop_transition(hou, result)
            if settled_pane is not None:
                pane = settled_pane
                desktop = _safe_call(ui, "curDesktop") or desktop
        except Exception as exc:
            result.messages.append(f"Solaris desktop activation failed: {exc}")
    result.scene_viewer = pane
    if _safe_call(hou, "isUIAvailable") is True:
        try:
            plugin_status = _load_registered_renderer_plugin(renderer_name)
        except RuntimeError as exc:
            result.missing_controls.append("hydra_renderer_plugin_load")
            result.messages.append(f"Cycles renderer plugin load failed: {exc}")
            return result
        if plugin_status == "unavailable":
            result.missing_controls.append("hydra_renderer_plugin_load")
            result.messages.append(
                "Cycles renderer plugin load failed: Houdini's pxr.Plug API is unavailable."
            )
            return result
        if plugin_status in ("loaded", "already_loaded"):
            result.set_controls.append(f"hydra_renderer_plugin:{plugin_status}")

    if desktop is not None and hasattr(desktop, "setCurrentPaneTab"):
        try:
            desktop.setCurrentPaneTab(pane)
            result.set_controls.append("scene_viewer_focus:setCurrentPaneTab")
        except Exception as exc:
            result.missing_controls.append("scene_viewer_focus")
            result.messages.append(f"Scene Viewer focus failed: {exc}")
    _set_scene_viewer_stage_context(pane, hou, result)
    renderer_was_selected = _scene_viewer_renderer_matches(
        _selected_scene_viewer_renderer(pane),
        renderer_name,
    )
    if restart_renderer and any(
        control in result.missing_controls
        for control in ("scene_viewer_stage", "scene_viewer_stage_setter")
    ):
        result.messages.append(
            "Scene Viewer restart was not attempted because Solaris /stage context is unavailable."
        )
        return result

    setter_name = None
    setter = None
    if hasattr(pane, "setHydraRenderer"):
        setter_name = "setHydraRenderer"
        setter = pane.setHydraRenderer
    elif hasattr(pane, "setRenderer"):
        setter_name = "setRenderer"
        setter = pane.setRenderer

    selection_required = not renderer_was_selected
    if selection_required and setter is not None and setter_name is not None:
        setter_errors: list[str] = []
        renderer_set = False
        for candidate in _scene_viewer_renderer_candidates(renderer_name):
            try:
                setter(candidate)
                result.set_controls.append(f"hydra_renderer:{setter_name}:{candidate}")
                renderer_set = True
            except Exception as exc:
                setter_errors.append(f"{candidate}: {exc}")
                continue

            result.selected_renderer = _selected_scene_viewer_renderer(pane)
            if _scene_viewer_renderer_matches(result.selected_renderer, renderer_name):
                break

        if renderer_set and not _scene_viewer_renderer_matches(result.selected_renderer, renderer_name):
            result.missing_controls.append("hydra_renderer_selection")
        elif not renderer_set:
            result.missing_controls.append("hydra_renderer_setter")
            verb = "Hydra renderer" if setter_name == "setHydraRenderer" else "renderer"
            details = "; ".join(setter_errors) if setter_errors else "setter did not run"
            result.messages.append(f"Scene Viewer {verb} selection failed: {details}")
    elif selection_required:
        result.missing_controls.append("hydra_renderer_setter")
    else:
        result.selected_renderer = _selected_scene_viewer_renderer(pane)

    if result.selected_renderer is None:
        result.selected_renderer = _selected_scene_viewer_renderer(pane)

    if restart_renderer:
        if not _scene_viewer_renderer_matches(result.selected_renderer, renderer_name):
            result.missing_controls.append("scene_viewer_restart_requires_cycles")
            result.messages.append(
                "Scene Viewer restart was not attempted because the selected renderer is not Cycles."
            )
        else:
            restart = getattr(pane, "restartRenderer", None)
            if restart is None:
                result.missing_controls.append("scene_viewer_restart")
                result.messages.append("Scene Viewer does not expose restartRenderer().")
            else:
                try:
                    restart()
                    result.restarted_panes = 1
                    result.set_controls.append("hydra_renderer:restartRenderer")
                except Exception as exc:
                    result.missing_controls.append("scene_viewer_restart")
                    result.messages.append(f"Scene Viewer renderer restart failed: {exc}")

    camera_path = camera_path.strip()
    if camera_path and _scene_viewer_renderer_matches(
        result.selected_renderer,
        renderer_name,
    ):
        try:
            bind_cycles_scene_viewer_camera(
                pane,
                camera_path,
                renderer_name=renderer_name,
            )
            result.set_controls.append("scene_viewer_camera:setCamera")
        except Exception as exc:
            result.missing_controls.append("scene_viewer_camera")
            result.messages.append(f"Scene Viewer render-camera binding failed: {exc}")

    try:
        ui.triggerUpdate()
    except (AttributeError, TypeError):
        pass

    if _scene_viewer_renderer_matches(result.selected_renderer, renderer_name):
        if result.selected_renderer == renderer_name:
            result.messages.append(f"Scene Viewer Hydra renderer selected: {renderer_name}")
        else:
            result.messages.append(f"Scene Viewer Hydra renderer selected: {result.selected_renderer} ({renderer_name})")
    elif result.selected_renderer is None:
        result.messages.append("Scene Viewer renderer setter ran, but no readable selected renderer was available.")
    else:
        result.messages.append(f"Scene Viewer reports selected renderer: {result.selected_renderer}")

    return result


def open_cycles_scene_viewer_ipr(
    *,
    hou_module: Any | None = None,
    renderer_name: str = RENDERER_NAME,
    restart_renderer: bool = False,
    stage_path: str = "/stage",
    device: str = "",
    device_id: str = "",
    camera_path: str = "",
    device_applier: Any | None = None,
    device_reader: Any | None = None,
) -> ViewportIprResult:
    """Compatibility adapter for the canonical IPR session lifecycle."""
    from cycles_houdini import ipr_tools

    session = ipr_tools.start_session(
        ipr_tools.IprSessionRequest(
            renderer_name=renderer_name,
            stage_path=stage_path,
            device=device,
            device_id=device_id,
            restart=restart_renderer,
        ),
        hou_module=hou_module,
        device_applier=device_applier,
        device_reader=device_reader,
        _legacy_opener=lambda request, hou: open_cycles_scene_viewer_ipr_legacy(
            hou_module=hou,
            renderer_name=request.renderer_name,
            restart_renderer=request.restart,
            camera_path=camera_path,
        ),
    )
    if session.legacy_result is not None:
        legacy_missing = tuple(
            getattr(session.legacy_result, "missing_controls", ())
        )
        # Preserve the detailed legacy diagnostics when delegate/pane setup is
        # what failed. Only replace an otherwise successful legacy result when
        # canonical device application or readback failed.
        if session.ok or not device or legacy_missing:
            return session.legacy_result
    return ViewportIprResult(
        renderer=renderer_name,
        selected_renderer=session.snapshot.active_renderer,
        pane_count=0,
        opened_new_pane=False,
        restart_requested=restart_renderer,
        restarted_panes=0,
        set_controls=[],
        missing_controls=["ipr_session"],
        messages=[session.error or "Cycles IPR session could not be started"],
    )


def _parse_int(text: str, default: int) -> int:
    text = text.strip()
    return int(text) if text else default


def _named_network_item(items: Iterable[Any], name: str) -> Any | None:
    for item in items:
        try:
            if item.name() == name:
                return item
        except Exception:
            continue
    return None


def _guide_color(hou: Any, rgb: tuple[float, float, float]) -> Any | None:
    color_type = getattr(hou, "Color", None)
    if color_type is None:
        return None
    try:
        return color_type(rgb)
    except Exception:
        return None


def _create_or_update_guide_note(
    stage: Any,
    hou: Any,
    *,
    name: str,
    text: str,
    position: tuple[float, float],
    size: tuple[float, float],
    color: tuple[float, float, float],
    text_size: float = 0.34,
) -> Any | None:
    notes = _safe_call(stage, "stickyNotes") or ()
    note = _named_network_item(notes, name)
    if note is None:
        creator = getattr(stage, "createStickyNote", None)
        if creator is None:
            return None
        try:
            note = creator(name)
        except Exception:
            return None
    try:
        note.setText(text)
        note.setPosition(position)
        note.setSize(size)
        note.setTextSize(text_size)
        note.setDrawBackground(True)
        note_color = _guide_color(hou, color)
        if note_color is not None:
            note.setColor(note_color)
    except Exception:
        return None
    return note


def _create_or_update_guide_box(
    stage: Any,
    hou: Any,
    *,
    name: str,
    label: str,
    items: Iterable[Any],
    color: tuple[float, float, float],
) -> Any | None:
    boxes = _safe_call(stage, "networkBoxes") or ()
    box = _named_network_item(boxes, name)
    if box is None:
        creator = getattr(stage, "createNetworkBox", None)
        if creator is None:
            return None
        try:
            box = creator(name)
        except Exception:
            return None
    try:
        box.setComment(label)
        box_color = _guide_color(hou, color)
        if box_color is not None:
            box.setColor(box_color)
        for item in items:
            if item is not None:
                box.addItem(item)
        box.fitAroundContents()
    except Exception:
        return None
    return box


def _set_network_position(node: Any | None, position: tuple[float, float]) -> None:
    if node is None:
        return
    try:
        node.setPosition(position)
    except Exception:
        pass


def _fit_network_editor_to_stage(
    hou: Any,
    pane: Any,
    stage: Any,
    *,
    padding: float = 0.75,
) -> bool:
    bounding_rect = getattr(hou, "BoundingRect", None)
    if bounding_rect is None or not hasattr(pane, "setVisibleBounds"):
        return False

    extents: list[tuple[float, float, float, float]] = []
    for collection_name in ("children", "networkBoxes", "stickyNotes"):
        for item in _safe_call(stage, collection_name) or ():
            try:
                position_value = getattr(item, "position")
                size_value = getattr(item, "size")
                position = position_value() if callable(position_value) else position_value
                size = size_value() if callable(size_value) else size_value
                x0 = float(position[0])
                y0 = float(position[1])
                x1 = x0 + float(size[0])
                y1 = y0 + float(size[1])
            except (AttributeError, IndexError, TypeError, ValueError):
                continue
            extents.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
    if not extents:
        return False

    pane.setVisibleBounds(
        bounding_rect(
            min(item[0] for item in extents) - padding,
            min(item[1] for item in extents) - padding,
            max(item[2] for item in extents) + padding,
            max(item[3] for item in extents) + padding,
        )
    )
    return True


def focus_network_editor(
    hou: Any,
    stage: Any,
    node: Any | None = None,
    *,
    fit_all: bool = False,
) -> bool:
    ui = getattr(hou, "ui", None)
    desktop = _safe_call(ui, "curDesktop") if ui is not None else None
    pane_type = getattr(getattr(hou, "paneTabType", None), "NetworkEditor", None)
    pane = None
    if desktop is not None and pane_type is not None:
        pane = _safe_call(desktop, "paneTabOfType", pane_type)
    if pane is None:
        return False
    try:
        pane.setPwd(stage)
        framed_all = fit_all and _fit_network_editor_to_stage(hou, pane, stage)
        if node is not None:
            node.setSelected(True, clear_all_selected=True)
            node.setCurrent(True)
        if not framed_all and hasattr(pane, "homeToSelection") and node is not None:
            pane.homeToSelection()
        if hasattr(desktop, "setCurrentPaneTab"):
            desktop.setCurrentPaneTab(pane)
    except Exception:
        return False
    return True


_focus_network_editor = focus_network_editor


def _capture_solaris_render_context(scene_source: Any | None) -> dict[str, Any]:
    """Read the active scene's camera and resolution before adding a Render Target."""
    if scene_source is None:
        return {}
    try:
        scene_source.cook(force=True)
        stage = scene_source.stage()
        prims = list(stage.Traverse()) if stage is not None else []
    except Exception:
        return {}

    settings = [prim for prim in prims if prim.GetTypeName() == "RenderSettings"]
    camera_paths: list[str] = []
    resolution = None
    if settings:
        selected = settings[-1]
        try:
            camera_paths = [str(path) for path in selected.GetRelationship("camera").GetTargets()]
        except Exception:
            camera_paths = []
        try:
            resolution = selected.GetAttribute("resolution").Get()
        except Exception:
            resolution = None
    if not camera_paths:
        camera_paths = [str(prim.GetPath()) for prim in prims if prim.GetTypeName() == "Camera"]

    context: dict[str, Any] = {}
    if camera_paths:
        context["camera_prim_path"] = camera_paths[0]
    if resolution is not None and len(resolution) == 2:
        context["resolution"] = (int(resolution[0]), int(resolution[1]))
    return context


def create_cycles_render_node_from_main_menu(
    *,
    hou_module: Any | None = None,
) -> Any:
    """Create the dedicated cross-context Cycles renderer product."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    from cycles_houdini import object_render_setup

    setup = object_render_setup.create_object_render_setup(hou_module=hou)
    focus_network_editor(hou, setup.parent(), setup, fit_all=False)
    return setup


def create_cycles_solaris_render_nodes(
    *,
    hou_module: Any | None = None,
) -> Any:
    """Create the retained Solaris-only Material and Render Target workflow."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    from cycles_houdini import material_target, render_controls_panel, render_setup

    stage = _find_or_create_stage(hou)
    scene_source = None
    selected_nodes = getattr(hou, "selectedNodes", lambda: ())()
    for candidate in reversed(tuple(selected_nodes)):
        parent = candidate.parent()
        if parent is not None and parent.path() == stage.path() and candidate.name() not in {
            material_target.HDA_NODE_NAME,
            render_setup.HDA_NODE_NAME,
        }:
            scene_source = candidate
            break
    if scene_source is None:
        display_node = getattr(stage, "displayNode", None)
        candidate = display_node() if callable(display_node) else None
        if candidate is not None and candidate.name() not in {
            material_target.HDA_NODE_NAME,
            render_setup.HDA_NODE_NAME,
        }:
            scene_source = candidate
    if scene_source is not None and scene_source.type().name() in {
        "usdrender_rop",
        "usd_render_rop",
    }:
        render_input = scene_source.input(0)
        if render_input is None:
            raise RuntimeError(
                "The selected USD Render node has no upstream Solaris scene to adopt."
            )
        scene_source = render_input
    render_context = _capture_solaris_render_context(scene_source)

    material = material_target.create_cycles_material_node(
        hou_module=hou,
        show_message=False,
    )
    setup = render_setup.create_cycles_render_setup_node(
        hou_module=hou,
        show_message=False,
    )
    camera_path = render_context.get("camera_prim_path")
    camera_parm = setup.parm("camera_prim_path")
    if camera_path and camera_parm is not None:
        camera_parm.set(camera_path)
    resolution = render_context.get("resolution")
    resolution_parm = setup.parmTuple("resolution")
    if resolution and resolution_parm is not None:
        resolution_parm.set(resolution)
    upstream = setup.input(0)
    if upstream is not None and upstream.path() != material.path():
        scene_source = upstream
    material_upstream = material.input(0)
    if scene_source is not None and material_upstream is None:
        material.setInput(0, scene_source)
    elif (
        scene_source is not None
        and material_upstream is not None
        and material_upstream.path() != scene_source.path()
    ):
        raise RuntimeError(
            "Cycles Render Target and Cycles Material already have different "
            "upstream scene inputs. Reconcile the graph before adopting it."
        )
    setup.setInput(0, material)
    _focus_network_editor(hou, setup.parent(), setup, fit_all=True)
    render_controls_panel.open_render_controls_panel(hou_module=hou, docked=True)
    return setup


def _install_guided_cycles_product_workflow(
    *,
    hou: Any,
    result: NativeSopDemoResult,
    output_path: str,
    resolution: tuple[int, int],
    samples: int,
    material_base_color: tuple[float, float, float],
) -> tuple[Any, Any, Any]:
    """Replace the legacy guided outputs with the shipping Cycles graph workflow."""
    from cycles_houdini import render_setup, shader_nodes

    material_library = hou.node(result.material_library_node_path)
    if material_library is None:
        raise RuntimeError("Cycles guided demo Material Library is unavailable")
    original_material = hou.node(result.material_shader_node_path)
    if original_material is not None:
        original_material.destroy()
    material_builder = material_library.createNode(
        shader_nodes.MATERIAL_BUILDER_TYPE_NAME,
        "cyclesmaterial",
    )
    shader_nodes.audit_cycles_material_builder(material_builder)
    material_output = material_builder.node("cycles_material_output")
    principled = material_builder.node("cycles_principled_surface")
    if material_output is None:
        raise RuntimeError("Cycles guided demo could not create Cycles Material Output")
    if principled is None:
        raise RuntimeError("Cycles guided demo could not create Cycles Principled Surface")
    base_color = principled.parmTuple("base_color")
    if base_color is None:
        raise RuntimeError("Cycles Principled Surface has no Base Color parameter")
    base_color.set(material_base_color)

    material_node_parm = material_library.parm("matnode1")
    if material_node_parm is None:
        raise RuntimeError("Cycles guided demo Material Library has no shader-node parameter")
    material_node_parm.set(material_builder.path())

    camera = hou.node(result.camera_node_path)
    setup = render_setup.create_cycles_render_setup_node(
        hou_module=hou,
        node_name=render_setup.HDA_NODE_NAME,
        show_message=False,
    )
    setup.setInput(0, camera or hou.node(result.material_assign_node_path))
    environment = render_setup.create_bound_environment_lop(setup)
    for parm_name, value in (
        ("camera_prim_path", "/cyclesDemo/cameras/camera1"),
        ("output_path", output_path),
        ("cycles_samples", int(samples)),
        ("aov_preset", "lookdev"),
    ):
        parm = setup.parm(parm_name)
        if parm is None:
            raise RuntimeError(f"Cycles Render Setup has no {parm_name} parameter")
        parm.set(value)
    for tuple_name, value in (
        ("resolution", (int(resolution[0]), int(resolution[1]))),
        ("frame_range", (1, 1)),
    ):
        parm_tuple = setup.parmTuple(tuple_name)
        if parm_tuple is None:
            raise RuntimeError(f"Cycles Render Setup has no {tuple_name} parameter")
        parm_tuple.set(value)
    render_setup.apply_aov_preset(setup)

    old_render_paths = (
        result.render_result.node_path,
        result.render_result.configure_layer_node_path,
        result.render_result.render_settings_node_path,
        result.render_result.render_product_node_path,
        *result.render_result.render_var_node_paths,
    )
    for node_path in old_render_paths:
        old_node = hou.node(node_path) if node_path else None
        if old_node is not None and not old_node.path().startswith(setup.path() + "/"):
            old_node.destroy()

    selected_aovs = render_setup.AOV_PRESETS["lookdev"]
    selected_aov_keys = tuple("color" if name == "beauty" else name for name in selected_aovs)
    result.render_result.node_path = f"{setup.path()}/{render_setup.RENDER_ROP_NODE_NAME}"
    result.render_result.render_settings_node_path = (
        f"{setup.path()}/{DEFAULT_RENDER_SETTINGS_NODE_NAME}"
    )
    result.render_result.render_product_node_path = (
        f"{setup.path()}/{DEFAULT_RENDER_PRODUCT_NODE_NAME}"
    )
    result.render_result.configure_layer_node_path = None
    result.render_result.render_var_node_paths = [
        f"{setup.path()}/{_render_var_node_name(name)}" for name in selected_aov_keys
    ]
    result.render_result.render_var_prim_paths = [
        _render_var_prim_path(name) for name in selected_aov_keys
    ]
    result.render_result.render_var_node_path = result.render_result.render_var_node_paths[0]
    result.render_result.render_var_prim_path = result.render_result.render_var_prim_paths[0]
    result.render_result.output_path = output_path
    result.render_result.resolution = resolution
    result.render_result.samples = samples
    result.material_shader_node_path = material_builder.path()
    result.set_controls.extend(
        (
            f"cycles_material_builder:{material_builder.path()}",
            f"cycles_material_output:{material_output.path()}",
            f"cycles_render_setup:{setup.path()}",
            f"cycles_environment_dome:{environment.path()}",
            "cycles_render_setup_aov_preset:lookdev",
        )
    )
    return setup, material_builder, environment


def create_cycles_guided_demo(
    *,
    hou_module: Any | None = None,
    output_path: str = DEFAULT_GUIDED_DEMO_OUTPUT,
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
    samples: int = 64,
    open_viewport: bool = False,
    render_now: bool = False,
) -> NativeSopDemoResult:
    """Create a renderable Cycles lesson with numbered guidance inside /stage."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]

    result = create_native_sop_pighead_demo(
        hou_module=hou,
        output_path=output_path,
        resolution=resolution,
        samples=samples,
        aov_names=("color", "depth", "normal", "cryptomatte_object"),
        camera_translate=(0.0, 1.35, 11.5),
        open_viewport=open_viewport,
        render_now=render_now,
    )
    stage = _find_or_create_stage(hou)
    setup = None
    environment = None
    if hasattr(hou, "hda"):
        try:
            setup, _material_output, environment = _install_guided_cycles_product_workflow(
                hou=hou,
                result=result,
                output_path=output_path,
                resolution=resolution,
                samples=samples,
                material_base_color=(0.8, 0.62, 0.42),
            )
        except Exception as exc:
            result.missing_controls.append(f"cycles_product_workflow:{exc}")
    nodes = {
        "import": hou.node(result.sopimport_node_path),
        "material": hou.node(result.material_library_node_path) if result.material_library_node_path else None,
        "assign": hou.node(result.material_assign_node_path) if result.material_assign_node_path else None,
        "light": hou.node(result.light_node_path) if result.light_node_path else None,
        "camera": hou.node(result.camera_node_path) if result.camera_node_path else None,
        "environment": environment,
        "product": (
            hou.node(result.render_result.render_product_node_path)
            if result.render_result.render_product_node_path
            else None
        ),
        "settings": (
            hou.node(result.render_result.render_settings_node_path)
            if result.render_result.render_settings_node_path
            else None
        ),
        "render": hou.node(result.render_result.node_path),
        "setup": setup,
    }
    render_vars = [hou.node(path) for path in result.render_result.render_var_node_paths]

    for key, position in {
        "import": (-8.0, 0.0),
        "material": (-4.5, 0.0),
        "assign": (-1.0, 0.0),
        "light": (2.5, 0.0),
        "camera": (6.0, 0.0),
        "environment": (9.5, 0.0),
        "product": (2.5, -5.0),
        "settings": (6.0, -5.0),
        "render": (9.5, -5.0),
        "setup": (5.5, -5.0),
    }.items():
        _set_network_position(nodes[key], position)
    for index, render_var in enumerate(render_vars):
        _set_network_position(render_var, (-8.0 + index * 2.35, -5.0))

    boxes = (
        _create_or_update_guide_box(
            stage,
            hou,
            name="cycles_guide_01_scene",
            label="1 — GEOMETRY / SOP IMPORT",
            items=(nodes["import"],),
            color=(0.23, 0.45, 0.72),
        ),
        _create_or_update_guide_box(
            stage,
            hou,
            name="cycles_guide_02_material",
            label="2 — MATERIAL AUTHORING",
            items=(nodes["material"], nodes["assign"]),
            color=(0.38, 0.63, 0.35),
        ),
        _create_or_update_guide_box(
            stage,
            hou,
            name="cycles_guide_03_camera_light",
            label="3 — LIGHTING / CAMERA",
            items=(nodes["light"], nodes["camera"], nodes["environment"]),
            color=(0.75, 0.54, 0.20),
        ),
        _create_or_update_guide_box(
            stage,
            hou,
            name="cycles_guide_04_outputs",
            label="4 — AOVS / SETTINGS / FINAL RENDER",
            items=(
                nodes["setup"],
                *(() if nodes["setup"] is not None else render_vars),
                *(
                    ()
                    if nodes["setup"] is not None
                    else (nodes["product"], nodes["settings"], nodes["render"])
                ),
            ),
            color=(0.56, 0.35, 0.72),
        ),
    )

    notes = (
        _create_or_update_guide_note(
            stage,
            hou,
            name="cycles_guide_00_welcome",
            text=(
                "CYCLES FOR HOUDINI — GUIDED START\n"
                "Follow the numbered boxes left-to-right, then the purple render row.\n"
                "Every node is live: select it, inspect parameters, change a value, and render again.\n"
                "Render > Create Render Nodes > Cycles creates the same visible Cycles Render Setup."
            ),
            position=(-9.5, 7.2),
            size=(20.5, 4.2),
            color=(0.18, 0.32, 0.48),
            text_size=0.55,
        ),
        _create_or_update_guide_note(
            stage,
            hou,
            name="cycles_guide_01_geometry_note",
            text=(
                "1  GEOMETRY\n"
                "Dive into /obj/cycles_native_sop_pighead_geo and edit the real Houdini SOP chain.\n"
                "Return here: SOP Import brings OUT_CYCLES_PIGHEAD into Solaris.\n"
                "BEST PRACTICE: import from a named OUT null and keep a stable USD prim path."
            ),
            position=(-9.5, 1.7),
            size=(5.0, 5.0),
            color=(0.20, 0.39, 0.62),
        ),
        _create_or_update_guide_note(
            stage,
            hou,
            name="cycles_guide_02_material_note",
            text=(
                "2  MATERIAL\n"
                "Dive into cycles_native_sop_material_library, then cyclesmaterial.\n"
                "Select cycles_principled_surface inside the filtered Cycles Material Builder.\n"
                "Change Base Color, Roughness, Metallic, Alpha, Transmission, or Emission.\n"
                "Add Image Texture, Normal/Bump, Emission, Mix, Displacement, or Volume from its Cycles-only Tab menu.\n"
                "Create another with Cycles > Material Creator: choose Solaris, set Target Prims, and keep Assign enabled to create a visible Assign Material node.\n"
                "For SOP geometry use Tab > Cycles > Cycles Quick Material, then Create / Update Material and Take Me to Material."
            ),
            position=(-4.25, 1.7),
            size=(6.4, 6.4),
            color=(0.31, 0.54, 0.30),
        ),
        _create_or_update_guide_note(
            stage,
            hou,
            name="cycles_guide_03_camera_light_note",
            text=(
                "3  LIGHT + CAMERA\n"
                "Select the key light or graph-visible environment dome to edit lighting; select the camera to change framing/focal length.\n"
                "BEST PRACTICE: make exposure changes on lights and keep the render camera explicit."
            ),
            position=(1.1, 1.7),
            size=(5.2, 5.0),
            color=(0.64, 0.46, 0.18),
        ),
        _create_or_update_guide_note(
            stage,
            hou,
            name="cycles_guide_04_render_note",
            text=(
                "4  SETTINGS + AOVS\n"
                "Select cycles_render_setup. Render Target owns camera, output, device, quality, material, AOV, and final-render actions; IPR has its own visible tab.\n"
                "Choose Lookdev or Cryptomatte, then press Apply AOV Preset.\n"
                "Use Create Cycles Material Builder to enter the filtered native Cycles node context. Film / Color sets mist; Environment creates/selects a standard USD Dome Light visible in the graph.\n"
                "On Render Target choose CPU/CUDA/OptiX and All compatible devices, or a live exact GPU.\n"
                "Use Best GPU prefers OptiX, then CUDA."
            ),
            position=(-9.5, -11.0),
            size=(8.6, 5.8),
            color=(0.47, 0.30, 0.62),
        ),
        _create_or_update_guide_note(
            stage,
            hou,
            name="cycles_guide_05_render_ipr_note",
            text=(
                "5  RENDER + IPR\n"
                "Select cycles_render_setup. On IPR press Start Scene Viewer IPR; no hidden panel is required.\n"
                "Edit cyclesmaterial/cycles_principled_surface, the key light, or camera and watch the Scene Viewer update.\n"
                "On IPR confirm Active Renderer Device; Diagnostics > Refresh Runtime Diagnostics shows GPU/VRAM/sample activity.\n"
                "Use Pause/Resume/Restart while editing and Stop IPR to return to Houdini GL.\n"
                "Render Region is unavailable in Houdini 20.5.278 Solaris and is not part of this lesson.\n"
                "On Render Target set the EXR path and press Render to Disk for the same authored device/settings.\n"
                "Save the HIP, reopen it, and render again: the graph and settings are persistent."
            ),
            position=(-0.55, -11.0),
            size=(7.0, 5.8),
            color=(0.47, 0.30, 0.62),
        ),
        _create_or_update_guide_note(
            stage,
            hou,
            name="cycles_guide_06_next_lessons",
            text=(
                "NEXT LESSONS\n"
                "• Cycles Render Setup: device, sampling, light paths, denoising, film/mist, environment/camera, AOV, IPR, diagnostics.\n"
                "• Cycles Material Builder: textures, normal/bump, emission, mixing, displacement, and volume.\n"
                "• Start low-sample while authoring; increase samples/denoising only for final output.\n"
                "• Keep one explicit camera, one Render Settings prim, predictable EXR paths, and saved HIP versions."
            ),
            position=(6.7, -11.0),
            size=(6.8, 5.8),
            color=(0.18, 0.32, 0.48),
        ),
    )

    created_boxes = sum(item is not None for item in boxes)
    created_notes = sum(item is not None for item in notes)
    result.set_controls.extend(
        (
            f"guided_demo_network_boxes:{created_boxes}",
            f"guided_demo_sticky_notes:{created_notes}",
        )
    )
    if created_boxes != len(boxes):
        result.missing_controls.append("guided_demo_network_boxes")
    if created_notes != len(notes):
        result.missing_controls.append("guided_demo_sticky_notes")
    if _focus_network_editor(
        hou,
        stage,
        nodes["setup"] or nodes["render"],
        fit_all=True,
    ):
        result.set_controls.append("guided_demo_network_editor_focus")
    return result


def prompt_and_create_cycles_guided_demo() -> NativeSopDemoResult | None:
    import hou  # type: ignore

    button = hou.ui.displayMessage(
        "Create the Cycles Guided Start scene?\n\n"
        "This adds a real SOP Pig Head scene, Solaris material/light/camera/render nodes, "
        "four AOVs, and numbered teaching notes inside /stage.",
        buttons=("Create Guided Scene", "Cancel"),
        default_choice=0,
        close_choice=1,
        title="Cycles Guided Start",
    )
    if button != 0:
        return None
    result = create_cycles_guided_demo(hou_module=hou)
    missing = result.missing_controls + result.render_result.missing_controls
    hou.ui.displayMessage(
        "Cycles Guided Start is ready in /stage.\n\n"
        "Follow notes 1–5, then select cycles_render_setup and use IPR or Render to Disk.\n"
        f"Output: {result.render_result.output_path}\n"
        f"Missing optional controls: {', '.join(missing) if missing else 'none'}",
        title="Cycles Guided Start",
    )
    return result


def prompt_and_create_render_rop() -> RenderRopResult | None:
    import hou  # type: ignore

    labels = (
        "Output EXR",
        "Width",
        "Height",
        "Start frame",
        "End frame",
        "Render Settings sample count",
        "Render now (0/1)",
    )
    defaults = (DEFAULT_OUTPUT, str(DEFAULT_RESOLUTION[0]), str(DEFAULT_RESOLUTION[1]), "1", "1", "", "0")
    button, values = hou.ui.readMultiInput(
        "Create Cycles USD Render ROP",
        labels,
        initial_contents=defaults,
        buttons=("Create", "Cancel"),
        default_choice=0,
        close_choice=1,
    )
    if button != 0:
        return None

    output_path, width, height, start, end, samples, render_now = values
    parsed_samples = _parse_int(samples, 0) if samples.strip() else None
    result = create_cycles_usd_render_rop(
        hou_module=hou,
        output_path=output_path.strip() or DEFAULT_OUTPUT,
        resolution=(_parse_int(width, DEFAULT_RESOLUTION[0]), _parse_int(height, DEFAULT_RESOLUTION[1])),
        frame_range=(_parse_int(start, 1), _parse_int(end, 1)),
        samples=parsed_samples,
        render_now=_parse_int(render_now, 0) != 0,
    )

    missing = ", ".join(result.missing_controls) if result.missing_controls else "none"
    lines = [
        f"Cycles USD Render ROP: {result.node_path}",
        f"Renderer: {result.renderer}",
    ]
    if result.render_settings_node_path:
        lines.append(f"Render Settings: {result.render_settings_node_path} ({result.render_settings_prim_path})")
    lines.append(f"Missing optional controls: {missing}")
    hou.ui.displayMessage("\n".join(lines))
    return result


def prompt_and_open_scene_viewer_ipr() -> ViewportIprResult:
    import hou  # type: ignore
    from cycles_houdini import render_setup

    setup = hou.node("/stage/cycles_render_setup")
    if setup is None:
        setup = render_setup.create_cycles_render_setup_node(
            hou_module=hou,
            show_message=False,
        )
    result = render_setup.start_ipr(setup, restart=True)
    missing = ", ".join(result.missing_controls) if result.missing_controls else "none"
    lines = [
        "Cycles Scene Viewer IPR",
        f"Requested renderer: {result.renderer}",
        f"Selected renderer: {result.selected_renderer or 'unreadable'}",
        f"Scene Viewer panes: {result.pane_count}",
        f"Opened new pane: {result.opened_new_pane}",
        f"Missing controls: {missing}",
    ]
    lines.extend(result.messages)
    hou.ui.displayMessage("\n".join(lines))
    return result


def prompt_and_create_native_sop_pighead_demo() -> NativeSopDemoResult | None:
    import hou  # type: ignore

    labels = (
        "Output EXR",
        "Width",
        "Height",
        "Samples",
        "Open Scene Viewer IPR (0/1)",
        "Render now (0/1)",
    )
    defaults = (
        DEFAULT_NATIVE_SOP_OUTPUT,
        str(DEFAULT_RESOLUTION[0]),
        str(DEFAULT_RESOLUTION[1]),
        "64",
        "1",
        "0",
    )
    button, values = hou.ui.readMultiInput(
        "Create Native SOP Pig Head Cycles Demo",
        labels,
        initial_contents=defaults,
        buttons=("Create", "Cancel"),
        default_choice=0,
        close_choice=1,
    )
    if button != 0:
        return None

    output_path, width, height, samples, open_viewport, render_now = values
    result = create_native_sop_pighead_demo(
        hou_module=hou,
        output_path=output_path.strip() or DEFAULT_NATIVE_SOP_OUTPUT,
        resolution=(_parse_int(width, DEFAULT_RESOLUTION[0]), _parse_int(height, DEFAULT_RESOLUTION[1])),
        samples=_parse_int(samples, 64),
        open_viewport=_parse_int(open_viewport, 1) != 0,
        render_now=_parse_int(render_now, 0) != 0,
    )

    missing = result.missing_controls + result.render_result.missing_controls
    if result.viewport_result is not None:
        missing += result.viewport_result.missing_controls
    lines = [
        "Cycles Native SOP Pig Head Demo",
        f"SOP source: {result.test_geometry_path}",
        f"SOP color: {result.color_node_path}",
        f"Solaris import: {result.sopimport_node_path}",
        f"Render ROP: {result.render_result.node_path}",
        f"Camera: {result.camera_node_path or 'not created'}",
        f"Light: {result.light_node_path or 'not created'}",
        f"Missing optional controls: {', '.join(missing) if missing else 'none'}",
    ]
    if result.viewport_result is not None:
        lines.append(f"Scene Viewer renderer: {result.viewport_result.selected_renderer or 'unreadable'}")
    hou.ui.displayMessage("\n".join(lines))
    return result


def prompt_and_create_native_sop_gallery_demo() -> NativeSopGalleryResult | None:
    import hou  # type: ignore

    labels = (
        "Output EXR",
        "Width",
        "Height",
        "Samples",
        "Open Scene Viewer IPR (0/1)",
        "Render now (0/1)",
    )
    defaults = (
        DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
        str(DEFAULT_RESOLUTION[0]),
        str(DEFAULT_RESOLUTION[1]),
        "64",
        "1",
        "0",
    )
    button, values = hou.ui.readMultiInput(
        "Create Native SOP Gallery Cycles Demo",
        labels,
        initial_contents=defaults,
        buttons=("Create", "Cancel"),
        default_choice=0,
        close_choice=1,
    )
    if button != 0:
        return None

    output_path, width, height, samples, open_viewport, render_now = values
    result = create_native_sop_gallery_demo(
        hou_module=hou,
        output_path=output_path.strip() or DEFAULT_NATIVE_SOP_GALLERY_OUTPUT,
        resolution=(_parse_int(width, DEFAULT_RESOLUTION[0]), _parse_int(height, DEFAULT_RESOLUTION[1])),
        samples=_parse_int(samples, 64),
        open_viewport=_parse_int(open_viewport, 1) != 0,
        render_now=_parse_int(render_now, 0) != 0,
    )

    missing = result.missing_controls + result.render_result.missing_controls
    if result.viewport_result is not None:
        missing += result.viewport_result.missing_controls
    source_lines = [f"{source.label}: {source.out_node_path}" for source in result.sources]
    lines = [
        "Cycles Native SOP Gallery Demo",
        f"SOP sources: {len(result.sources)}",
        *source_lines,
        f"Render ROP: {result.render_result.node_path}",
        f"Camera: {result.camera_node_path or 'not created'}",
        f"Light: {result.light_node_path or 'not created'}",
        f"Missing optional controls: {', '.join(missing) if missing else 'none'}",
    ]
    if result.viewport_result is not None:
        lines.append(f"Scene Viewer renderer: {result.viewport_result.selected_renderer or 'unreadable'}")
    hou.ui.displayMessage("\n".join(lines))
    return result
