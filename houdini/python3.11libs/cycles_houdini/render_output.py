"""Dedicated Cycles Driver/OUT execution node for the shared product graph."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
import re
from typing import Any


HDA_TYPE_NAME = "cycles::rop::1.0"
HDA_LABEL = "Legacy Solaris Cycles Render"
HDA_FILE_NAME = "cycles_rop.hda"
HDA_NODE_NAME = "cycles_render"
ICON = "Cycles_ROP.svg"
CONTROLLER_PARM = "cycles_render_setup_path"
SCOPE_PARM = "cycles_render_scope"
STATUS_PARM = "cycles_render_status"
ACTIVE_DEVICE_PARM = "cycles_active_device"
LAST_OUTPUT_PARM = "cycles_last_output"
LAST_FRAMES_PARM = "cycles_last_frames"
LAST_REVISION_PARM = "cycles_last_revision"
LAST_ERROR_PARM = "cycles_last_error"
DIAGNOSTICS_FILE_PARM = "cycles_diagnostics_file"

_FRAME_TOKEN_RE = re.compile(r"\$F(?:\d+)?|@Frame\b|<F\d*>", re.IGNORECASE)


@dataclass(frozen=True)
class RenderRequest:
    controller_path: str
    bridge_path: str
    render_rop_path: str
    scope: str
    frames: tuple[int, int, int]
    output_path: str
    output_files: tuple[str, ...]
    requested_device: str
    requested_device_id: str
    aov_products: tuple[str, ...]
    revision: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RenderResult:
    status: str
    request: RenderRequest
    active_device_proof: str
    diagnostics_file: str

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["request"] = self.request.as_dict()
        return payload


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _hou(hou_module: Any | None) -> Any:
    if hou_module is not None:
        return hou_module
    import hou  # type: ignore

    return hou


def _set(node: Any, name: str, value: Any) -> None:
    parm = node.parm(name)
    if parm is not None:
        parm.set(value)


def _eval_string(node: Any, name: str, default: str = "") -> str:
    parm = node.parm(name)
    if parm is None:
        return default
    return str(parm.evalAsString()).strip()


def _linked_controller(node: Any, hou: Any) -> Any:
    path = _eval_string(node, CONTROLLER_PARM)
    controller = hou.node(path) if path else None
    if controller is None:
        raise RuntimeError(
            f"Cycles Render has no valid Render Setup link: {path or '<blank>'}"
        )
    return controller


def _render_scope(node: Any, override: str | None) -> str:
    scope = (override or _eval_string(node, SCOPE_PARM, "current")).lower()
    if scope not in {"current", "range"}:
        raise RuntimeError(f"Unsupported Cycles render scope: {scope!r}")
    return scope


def _render_frames(scope: str, settings: Any, hou: Any) -> tuple[int, int, int]:
    if scope == "current":
        current = int(round(float(hou.frame())))
        return current, current, 1
    frame_range = settings.frame_range
    if frame_range is None or len(frame_range) != 2:
        raise RuntimeError(
            "Cycles range render requires a frame range on Cycles Output Settings"
        )
    start, end = (int(frame_range[0]), int(frame_range[1]))
    increment = int(settings.frame_increment or 1)
    if increment <= 0:
        raise RuntimeError("Cycles frame increment must be greater than zero")
    if end < start:
        raise RuntimeError(
            f"Cycles frame range is reversed: start {start}, end {end}"
        )
    return start, end, increment


def _validate_output_path(output_path: str, frames: tuple[int, int, int]) -> None:
    if not output_path.strip():
        raise RuntimeError("Cycles Output Settings has no output image path")
    start, end, _increment = frames
    if start != end and not _FRAME_TOKEN_RE.search(output_path):
        raise RuntimeError(
            "A multi-frame Cycles render requires a frame token such as $F4 in "
            f"the output path: {output_path}"
        )


def _relationship_targets(prim: Any, name: str) -> tuple[str, ...]:
    relationship = prim.GetRelationship(name) if prim is not None else None
    if relationship is None:
        return ()
    reader = getattr(relationship, "GetForwardedTargets", None)
    if not callable(reader):
        reader = getattr(relationship, "GetTargets", None)
    return tuple(str(path) for path in reader()) if callable(reader) else ()


def _valid_prim(prim: Any) -> bool:
    if prim is None:
        return False
    checker = getattr(prim, "IsValid", None)
    return bool(checker()) if callable(checker) else bool(prim)


def _validate_compiled_products(bridge: Any, settings: Any) -> tuple[str, ...]:
    """Fail before process launch when configured AOVs are absent from cooked USD."""
    stage = bridge.stage()
    settings_path = str(settings.render_settings_prim_path)
    settings_prim = stage.GetPrimAtPath(settings_path)
    if not _valid_prim(settings_prim):
        raise RuntimeError(
            f"Compiled Cycles Render Settings prim is missing: {settings_path}"
        )
    products = _relationship_targets(settings_prim, "products")
    if not products:
        raise RuntimeError(
            f"Compiled Cycles Render Settings has no Render Product: {settings_path}"
        )
    ordered_vars: set[str] = set()
    missing_products: list[str] = []
    missing_vars: list[str] = []
    for path in products:
        product = stage.GetPrimAtPath(path)
        if not _valid_prim(product):
            missing_products.append(path)
            continue
        for var_path in _relationship_targets(product, "orderedVars"):
            if not _valid_prim(stage.GetPrimAtPath(var_path)):
                missing_vars.append(var_path)
                continue
            ordered_vars.add(var_path)
    if missing_products:
        raise RuntimeError(
            "Compiled Cycles Render Products are missing: "
            + ", ".join(missing_products)
        )
    if missing_vars:
        raise RuntimeError(
            "Compiled Cycles Render Vars are missing: "
            + ", ".join(sorted(set(missing_vars)))
        )
    configured = {
        token
        for token in re.split(r"[\s,]+", str(settings.aov_prim_paths or "").strip())
        if token
    }
    missing_aovs = sorted(configured - ordered_vars)
    if missing_aovs:
        raise RuntimeError(
            "Compiled Cycles Render Product is missing configured AOVs: "
            + ", ".join(missing_aovs)
        )
    return products


def _frame_numbers(frames: tuple[int, int, int]) -> tuple[int, ...]:
    start, end, increment = frames
    return tuple(range(start, end + 1, increment))


def _expand_output_at_frame(hou: Any, output_path: str, frame: int) -> str:
    expander = getattr(getattr(hou, "text", None), "expandStringAtFrame", None)
    if not callable(expander):
        expander = getattr(hou, "expandStringAtFrame", None)
    if callable(expander):
        return str(expander(output_path, frame))
    # Unit-test fallback. Real Houdini execution always uses expandStringAtFrame.
    match = _FRAME_TOKEN_RE.search(output_path)
    if match:
        token = match.group(0)
        width_match = re.search(r"\d+", token)
        replacement = f"{frame:0{int(width_match.group())}d}" if width_match else str(frame)
        return output_path[: match.start()] + replacement + output_path[match.end() :]
    return output_path


def _output_files(hou: Any, output_path: str, frames: tuple[int, int, int]) -> tuple[str, ...]:
    return tuple(
        _expand_output_at_frame(hou, output_path, frame)
        for frame in _frame_numbers(frames)
    )


def prepare_render(
    node: Any,
    *,
    scope: str | None = None,
    hou_module: Any | None = None,
) -> tuple[RenderRequest, Any, Any]:
    """Compile and validate the product graph without launching a render process."""
    hou = _hou(hou_module)
    controller = _linked_controller(node, hou)
    from . import product_graph, render_setup

    compiled = product_graph.compile_product_graph(hou, controller.path())
    bridge = hou.node(compiled.paths.stage_bridge)
    if bridge is None:
        raise RuntimeError(
            f"Generated Cycles Solaris bridge is missing: {compiled.paths.stage_bridge}"
        )
    render_rop = bridge.node(product_graph.BRIDGE_ROP_NAME)
    if render_rop is None or not callable(getattr(render_rop, "render", None)):
        raise RuntimeError(
            f"Generated Cycles USD Render ROP is unavailable below {bridge.path()}"
        )

    requested_device, requested_device_id = render_setup._validated_device(bridge)
    render_scope = _render_scope(node, scope)
    frames = _render_frames(render_scope, compiled.settings, hou)
    output_path = str(compiled.settings.output_path or "")
    _validate_output_path(output_path, frames)
    products = _validate_compiled_products(bridge, compiled.settings)
    request = RenderRequest(
        controller_path=controller.path(),
        bridge_path=bridge.path(),
        render_rop_path=render_rop.path(),
        scope=render_scope,
        frames=frames,
        output_path=output_path,
        output_files=_output_files(hou, output_path, frames),
        requested_device=requested_device,
        requested_device_id=requested_device_id,
        aov_products=products,
        revision=compiled.revision,
    )
    return request, bridge, render_rop


def _operation_was_cancelled(exc: Exception, hou: Any) -> bool:
    operation_interrupted = getattr(hou, "OperationInterrupted", None)
    return (
        isinstance(operation_interrupted, type)
        and isinstance(exc, operation_interrupted)
    ) or exc.__class__.__name__ == "OperationInterrupted"


def _output_file_state(path: str) -> tuple[int, int, int] | None:
    output = Path(path)
    if not output.is_file():
        return None
    stat = output.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _snapshot_output_files(
    request: RenderRequest,
) -> dict[str, tuple[int, int, int] | None]:
    return {path: _output_file_state(path) for path in request.output_files}


def _verify_output_files(
    request: RenderRequest,
    before: dict[str, tuple[int, int, int] | None],
) -> None:
    missing = [
        path
        for path in request.output_files
        if (state := _output_file_state(path)) is None or state[0] <= 0
    ]
    if missing:
        raise RuntimeError(
            "Cycles render process completed without the expected EXR output: "
            + ", ".join(missing)
        )
    stale = [
        path
        for path in request.output_files
        if before.get(path) is not None and _output_file_state(path) == before[path]
    ]
    if stale:
        raise RuntimeError(
            "Cycles render process completed but expected EXR output was not updated: "
            + ", ".join(stale)
        )


def execute(
    node: Any,
    *,
    scope: str | None = None,
    hou_module: Any | None = None,
) -> RenderResult:
    """Render the linked graph and require renderer-originated device proof."""
    hou = _hou(hou_module)
    diagnostics_path: Path | None = None
    request: RenderRequest | None = None
    from . import render_setup

    _set(node, LAST_ERROR_PARM, "")
    try:
        request, bridge, render_rop = prepare_render(
            node, scope=scope, hou_module=hou
        )
        _set(node, STATUS_PARM, f"Rendering {request.scope}")
        _set(node, LAST_FRAMES_PARM, "/".join(str(value) for value in request.frames))
        _set(node, LAST_REVISION_PARM, request.revision)
        _set(node, LAST_OUTPUT_PARM, "\n".join(request.output_files))
        _set(node, ACTIVE_DEVICE_PARM, "Waiting for renderer device selection")
        diagnostics_path = render_setup._prepare_gpu_diagnostics(bridge)
        _set(node, DIAGNOSTICS_FILE_PARM, str(diagnostics_path))
        output_before = _snapshot_output_files(request)

        render_rop.render(
            frame_range=request.frames,
            verbose=True,
            output_progress=True,
        )
        if not diagnostics_path.is_file():
            raise RuntimeError(
                f"Cycles renderer diagnostics were not written: {diagnostics_path}"
            )
        diagnostics = diagnostics_path.read_text(
            encoding="utf-8", errors="replace"
        )
        proof = render_setup._parse_active_device_proof(
            diagnostics,
            request.requested_device,
            request.requested_device_id,
        )
        _verify_output_files(request, output_before)
        _set(node, ACTIVE_DEVICE_PARM, proof)
        _set(node, STATUS_PARM, "Complete")
        return RenderResult("Complete", request, proof, str(diagnostics_path))
    except Exception as exc:
        cancelled = _operation_was_cancelled(exc, hou)
        _set(node, STATUS_PARM, "Cancelled" if cancelled else "Failed")
        _set(node, ACTIVE_DEVICE_PARM, "Not verified")
        _set(node, LAST_ERROR_PARM, str(exc))
        raise
    finally:
        if diagnostics_path is not None:
            render_setup._disable_gpu_diagnostics()


def execute_current(node: Any, *, hou_module: Any | None = None) -> RenderResult:
    return execute(node, scope="current", hou_module=hou_module)


def execute_range(node: Any, *, hou_module: Any | None = None) -> RenderResult:
    return execute(node, scope="range", hou_module=hou_module)


def select_render_setup(node: Any, *, hou_module: Any | None = None) -> Any:
    hou = _hou(hou_module)
    controller = _linked_controller(node, hou)
    controller.setSelected(True, clear_all_selected=True)
    controller.setCurrent(True)
    from . import artist_tools

    artist_tools.focus_network_editor(hou, controller.parent(), controller)
    return controller


def select_output_settings(node: Any, *, hou_module: Any | None = None) -> Any:
    """Select the one authoritative MAT Output Settings node for this ROP."""
    hou = _hou(hou_module)
    controller = _linked_controller(node, hou)
    from . import artist_tools, product_graph, render_target_graph

    status = product_graph.inspect_product_graph(hou, controller.path())
    target = hou.node(status.paths.render_target)
    if target is None:
        raise RuntimeError(
            f"Linked Cycles Render Target is missing: {status.paths.render_target}"
        )
    output_settings = render_target_graph.connected_settings_nodes(target)["output"]
    artist_tools.focus_network_editor(
        hou, output_settings.parent(), output_settings, fit_all=False
    )
    return output_settings


def _button(hou: Any, name: str, label: str, callback: str, help_text: str) -> Any:
    return hou.ButtonParmTemplate(
        name,
        label,
        script_callback=callback,
        script_callback_language=hou.scriptLanguage.Python,
        help=help_text,
    )


def _hide_native_range_controls(group: Any) -> None:
    for name in ("trange", "f1", "f2", "f3"):
        template = group.find(name)
        if template is not None:
            template.hide(True)
            group.replace(name, template)


def _install_standard_render_entrypoint(source: Any) -> Any:
    """Route Houdini's standard ROP render API through the Cycles product."""
    internal = source.createNode("shell", "cycles_execute")
    values = {
        "command": "",
        "tpreframe": 1,
        "lpreframe": "python",
        "preframe": (
            "from cycles_houdini import render_output; "
            "render_output.execute_current(hou.pwd().parent())"
        ),
    }
    for name, value in values.items():
        parm = internal.parm(name)
        if parm is None:
            raise RuntimeError(
                f"Cycles ROP execution child is missing required parameter {name!r}"
            )
        parm.set(value)
    return internal


def build_cycles_rop_hda(
    output_path: str | Path, *, hou_module: Any | None = None
) -> dict[str, str]:
    hou = _hou(hou_module)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    out = hou.node("/out")
    source = out.createNode("subnet", "build_cycles_render")
    group = source.parmTemplateGroup()
    execute_template = group.find("execute")
    if execute_template is None:
        raise RuntimeError("Houdini Driver subnet has no native Execute button")
    execute_template.setLabel("Render to Disk")
    execute_template.setScriptCallback(
        "from cycles_houdini import render_output; render_output.execute(hou.pwd())"
    )
    execute_template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    group.replace("execute", execute_template)
    _hide_native_range_controls(group)

    render_folder = hou.FolderParmTemplate(
        "cycles_output",
        "Cycles Render",
        (
            hou.LabelParmTemplate(
                "cycles_output_intro",
                "Final rendering through the linked Cycles product and generated USD Render ROP.",
            ),
            hou.StringParmTemplate(
                CONTROLLER_PARM,
                "Cycles Render Setup",
                1,
                default_value=("/obj/cycles_render_setup",),
                string_type=hou.stringParmType.NodeReference,
            ),
            _button(
                hou,
                "cycles_open_render_setup",
                "Open Render Setup",
                "from cycles_houdini import render_output; render_output.select_render_setup(hou.pwd())",
                "Select the linked Object-level Cycles Render Setup.",
            ),
            _button(
                hou,
                "cycles_open_output_settings",
                "Edit Output Settings",
                "from cycles_houdini import render_output; render_output.select_output_settings(hou.pwd())",
                "Open the authoritative output path, resolution, and frame range node.",
            ),
            hou.StringParmTemplate(
                SCOPE_PARM,
                "Render Scope",
                1,
                default_value=("current",),
                menu_items=("current", "range"),
                menu_labels=("Current Frame", "Output Settings Frame Range"),
                menu_type=hou.menuType.Normal,
                help=(
                    "The frame range and output path live on the connected Cycles "
                    "Output Settings node; this ROP only chooses current frame or range."
                ),
            ),
            _button(
                hou,
                "cycles_render_current",
                "Render Current Frame",
                "from cycles_houdini import render_output; render_output.execute_current(hou.pwd())",
                "Render the current Houdini frame through HdCyclesPlugin.",
            ),
            _button(
                hou,
                "cycles_render_range",
                "Render Frame Range",
                "from cycles_houdini import render_output; render_output.execute_range(hou.pwd())",
                "Render the range authored on the connected Cycles Output Settings node.",
            ),
        ),
    )
    diagnostics_folder = hou.FolderParmTemplate(
        "cycles_output_diagnostics",
        "Diagnostics",
        tuple(
            hou.StringParmTemplate(name, label, 1, default_value=(default,))
            for name, label, default in (
                (STATUS_PARM, "Render Status", "Ready"),
                (ACTIVE_DEVICE_PARM, "Active Renderer Device", "Not verified"),
                (LAST_OUTPUT_PARM, "Last Output", ""),
                (LAST_FRAMES_PARM, "Last Frames", ""),
                (LAST_REVISION_PARM, "Compiled Revision", ""),
                (DIAGNOSTICS_FILE_PARM, "Renderer Diagnostics", ""),
                (LAST_ERROR_PARM, "Last Error", ""),
            )
        ),
    )
    group.append(render_folder)
    group.append(diagnostics_folder)
    source.setParmTemplateGroup(group)
    _install_standard_render_entrypoint(source)
    asset = source.createDigitalAsset(
        name=HDA_TYPE_NAME,
        hda_file_name=str(output),
        description=HDA_LABEL,
        min_num_inputs=0,
        max_num_inputs=0,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = asset.type().definition()
    definition.setParmTemplateGroup(group)
    definition.setIcon(ICON)
    return {"hda_path": str(output), "type_name": HDA_TYPE_NAME}


def create_render_output(*, hou_module: Any | None = None) -> Any:
    hou = _hou(hou_module)
    hou.hda.installFile(
        str(package_hda_path()),
        change_oplibraries_file=False,
        force_use_assets=True,
    )
    out = hou.node("/out")
    existing = out.node(HDA_NODE_NAME)
    if existing is not None:
        if existing.type().name() != HDA_TYPE_NAME:
            raise RuntimeError(
                f"/out/{HDA_NODE_NAME} exists with type {existing.type().name()}"
            )
        return existing
    return out.createNode(HDA_TYPE_NAME, HDA_NODE_NAME)
