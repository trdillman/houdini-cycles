"""Direct Cycles ROP IPR façade with no legacy renderer dependency."""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
import subprocess
from typing import Any, Callable

from .direct_product_graph import DIRECT_DEVICE_BACKENDS


DIRECT_ROP_TYPE = "cycles::rop::2.0"
DIRECT_SETUP_TYPE = "cycles::render_setup::3.0"
DIRECT_TARGET_TYPE = "cycles::render_target::2.0"
DEFAULT_DIRECT_ROP_PATH = "/out/cycles_direct_render"
DIRECT_IPR_AOVS = ("Combined", "Depth", "Normal")
# One named MPlay window, so checking frame after frame replaces the last
# image instead of stacking a new window for every render.
DIRECT_REVIEW_WINDOW = "Cycles Render"

_ACTION_PARMS = {
    "start": "ipr_start",
    "pause": "ipr_pause",
    "resume": "ipr_resume",
    "cancel": "ipr_cancel",
    "restart": "ipr_restart",
    "update": "ipr_update",
    "refresh": "ipr_refresh",
}
_REGION_PARMS = (
    "ipr_region_enable",
    "ipr_region_x",
    "ipr_region_y",
    "ipr_region_width",
    "ipr_region_height",
)
_STATE_PARMS = (
    "ipr_state",
    "ipr_session_id",
    "ipr_update_count",
    "ipr_restart_count",
    "ipr_last_update_kind",
    "ipr_tile_updates",
    "ipr_progress_fraction",
    "ipr_status",
    "ipr_error",
    "active_device_type",
    "active_device_id",
    "active_device_description",
)


class DirectIprError(RuntimeError):
    """The configured direct ROP cannot perform the requested IPR operation."""

    # Its messages are written for the artist; see artist_messages.
    artist_facing = True


@dataclass(frozen=True)
class DirectIprBinding:
    path: str
    node: Any
    session_id: int | None = None

    def __post_init__(self) -> None:
        reader = getattr(self.node, "sessionId", None)
        if self.session_id is None and callable(reader):
            try:
                object.__setattr__(self, "session_id", int(reader()))
            except Exception as exc:
                raise DirectIprError("Cannot establish Cycles ROP identity") from exc


@dataclass(frozen=True)
class DirectGpuDevice:
    backend: str
    device_id: str
    label: str


@dataclass(frozen=True)
class DirectIprRegion:
    enabled: bool
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class DirectIprState:
    state: str
    session_id: str
    update_count: int
    restart_count: int
    last_update_kind: str
    tile_update_count: int
    progress_fraction: float
    status: str
    error: str
    active_device_type: str
    active_device_id: str
    active_device_description: str
    display_aov: str
    region: DirectIprRegion


def _node_path(node: Any) -> str:
    try:
        return str(node.path())
    except Exception:
        return ""


def _node_type(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _parm(node: Any, name: str) -> Any:
    reader = getattr(node, "parm", None)
    parm = reader(name) if callable(reader) else None
    if parm is None:
        raise DirectIprError(
            f"Direct ROP {_node_path(node) or '<unknown>'} is missing required parm {name!r}"
        )
    return parm


def _read_string(node: Any, name: str) -> str:
    parm = _parm(node, name)
    reader = getattr(parm, "evalAsString", None)
    if callable(reader):
        try:
            return str(reader()).strip()
        except Exception as exc:
            raise DirectIprError(f"Could not read direct ROP parm {name!r}: {exc}") from exc
    reader = getattr(parm, "eval", None)
    if not callable(reader):
        raise DirectIprError(f"Direct ROP parm {name!r} cannot be read")
    try:
        return str(reader()).strip()
    except Exception as exc:
        raise DirectIprError(f"Could not read direct ROP parm {name!r}: {exc}") from exc


def _read_int(node: Any, name: str) -> int:
    parm = _parm(node, name)
    reader = getattr(parm, "eval", None)
    try:
        return int(reader() if callable(reader) else _read_string(node, name))
    except (TypeError, ValueError) as exc:
        raise DirectIprError(f"Direct ROP parm {name!r} is not an integer") from exc


def _read_progress_fraction(node: Any, name: str) -> float:
    parm = _parm(node, name)
    reader = getattr(parm, "eval", None)
    try:
        value = float(reader() if callable(reader) else _read_string(node, name))
    except (TypeError, ValueError) as exc:
        raise DirectIprError(f"Direct ROP parm {name!r} is not a numeric progress fraction") from exc
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise DirectIprError(
            f"Direct ROP parm {name!r} must be a finite progress fraction in [0, 1]"
        )
    return value


def _read_bool(node: Any, name: str) -> bool:
    value = _parm(node, name)
    reader = getattr(value, "eval", None)
    try:
        return bool(reader() if callable(reader) else _read_string(node, name))
    except Exception as exc:
        raise DirectIprError(f"Could not read direct ROP parm {name!r}: {exc}") from exc


def _set(node: Any, name: str, value: Any) -> None:
    parm = _parm(node, name)
    writer = getattr(parm, "set", None)
    if not callable(writer):
        raise DirectIprError(f"Direct ROP parm {name!r} cannot be set")
    try:
        writer(value)
    except Exception as exc:
        raise DirectIprError(f"Could not set direct ROP parm {name!r}: {exc}") from exc


def _validate_rop(node: Any, path: str) -> DirectIprBinding:
    if node is None:
        raise DirectIprError(f"Configured direct ROP is missing: {path}")
    actual = _node_type(node)
    if actual != DIRECT_ROP_TYPE:
        raise DirectIprError(
            f"Configured ROP {path} has type {actual!r}; expected {DIRECT_ROP_TYPE!r}"
        )
    return DirectIprBinding(path=_node_path(node) or path, node=node)


def _optional_string(node: Any, name: str) -> str:
    reader = getattr(node, "parm", None)
    parm = reader(name) if callable(reader) else None
    if parm is None:
        return ""
    string_reader = getattr(parm, "evalAsString", None)
    value_reader = string_reader if callable(string_reader) else getattr(parm, "eval", None)
    try:
        return str(value_reader()).strip() if callable(value_reader) else ""
    except Exception:
        return ""


def _children(hou_module: Any, path: str) -> tuple[Any, ...]:
    node_reader = getattr(hou_module, "node", None)
    parent = node_reader(path) if callable(node_reader) else None
    child_reader = getattr(parent, "children", None)
    try:
        return tuple(child_reader()) if callable(child_reader) else ()
    except Exception:
        return ()


def _fallback_direct_rop(hou_module: Any) -> DirectIprBinding:
    candidates = tuple(
        child for child in _children(hou_module, "/out") if _node_type(child) == DIRECT_ROP_TYPE
    )
    if len(candidates) == 1:
        return _validate_rop(candidates[0], _node_path(candidates[0]))
    if len(candidates) > 1:
        raise DirectIprError(
            f"This scene has {len(candidates)} Cycles ROPs. Select the Cycles Render Setup "
            "or Cycles ROP you want, then try again."
        )
    node_reader = getattr(hou_module, "node", None)
    return _validate_rop(
        node_reader(DEFAULT_DIRECT_ROP_PATH) if callable(node_reader) else None,
        DEFAULT_DIRECT_ROP_PATH,
    )


def _binding_from_setup(hou_module: Any, setup: Any) -> DirectIprBinding | None:
    path = _optional_string(setup, "direct_rop_path")
    if not path:
        return None
    node_reader = getattr(hou_module, "node", None)
    return _validate_rop(node_reader(path) if callable(node_reader) else None, path)


def _binding_from_target(hou_module: Any, target: Any) -> DirectIprBinding | None:
    target_path = _node_path(target)
    linked_setups = tuple(
        setup
        for setup in _children(hou_module, "/obj")
        if _node_type(setup) == DIRECT_SETUP_TYPE
        and _optional_string(setup, "material_target_path") == target_path
        and _optional_string(setup, "direct_rop_path")
    )
    if len(linked_setups) != 1:
        return None
    return _binding_from_setup(hou_module, linked_setups[0])


def retain_direct_ipr_binding(hou_module: Any, binding: DirectIprBinding) -> DirectIprBinding:
    """Follow a surviving node on rename, never a replacement at its former path."""
    try:
        path = _node_path(binding.node)
        current = hou_module.node(path) if path else None
        if current is None:
            raise DirectIprError("The previously bound Cycles ROP no longer exists; select a product")
        if binding.session_id is not None:
            reader = getattr(current, "sessionId", None)
            same_node = callable(reader) and int(reader()) == binding.session_id
        else:
            # Test doubles and non-Houdini adapters must preserve object identity.
            same_node = current is binding.node
        if not same_node:
            raise DirectIprError("The previously bound Cycles ROP no longer exists; select a product")
        return _validate_rop(current, path)
    except DirectIprError:
        raise
    except Exception as exc:
        raise DirectIprError(
            "The previously bound Cycles ROP no longer exists; select a product"
        ) from exc


def resolve_direct_ipr_rop(
    hou_module: Any, rop_path: str | None = None, *, previous_rop_path: str | None = None,
    allow_fallback: bool = True,
    blocked_selection_paths: tuple[str, ...] | None = None,
) -> DirectIprBinding:
    """Resolve exactly one direct ROP without consulting legacy scene state."""
    if rop_path:
        reader = getattr(hou_module, "node", None)
        return _validate_rop(reader(rop_path) if callable(reader) else None, rop_path)

    selected_reader = getattr(hou_module, "selectedNodes", None)
    selected = tuple(selected_reader()) if callable(selected_reader) else ()
    if blocked_selection_paths is not None and tuple(_node_path(n) for n in selected) == blocked_selection_paths:
        raise DirectIprError("The previously bound Cycles ROP no longer exists; change selection to choose a product")
    if selected:
        selected_node = selected[-1]
        selected_type = _node_type(selected_node)
        if selected_type == DIRECT_ROP_TYPE:
            return _validate_rop(selected_node, _node_path(selected_node) or "<selected>")
        if selected_type.startswith("cycles::rop::"):
            return _validate_rop(selected_node, _node_path(selected_node) or "<selected>")
        if selected_type == DIRECT_SETUP_TYPE:
            binding = _binding_from_setup(hou_module, selected_node)
            if binding is not None:
                return binding
        elif selected_type == DIRECT_TARGET_TYPE:
            binding = _binding_from_target(hou_module, selected_node)
            if binding is not None:
                return binding
    if previous_rop_path:
        return resolve_direct_ipr_rop(hou_module, previous_rop_path)
    if not allow_fallback:
        raise DirectIprError("The previously bound Cycles ROP no longer exists; select a product")
    return _fallback_direct_rop(hou_module)


def run_ipr_action(binding: DirectIprBinding, action: str) -> str:
    """Press one renderer-owned IPR button and return its public action name."""
    parm_name = _ACTION_PARMS.get(str(action).strip().lower())
    if parm_name is None:
        raise DirectIprError(f"Unsupported direct IPR action: {action!r}")
    button = _parm(binding.node, parm_name)
    press = getattr(button, "pressButton", None)
    if not callable(press):
        raise DirectIprError(f"Direct ROP action {parm_name!r} is unavailable")
    try:
        press()
    except Exception as exc:
        raise DirectIprError(f"Direct ROP action {parm_name!r} failed: {exc}") from exc
    return str(action).strip().lower()


def _device_backend(value: str) -> str:
    backend = str(value).strip().upper()
    if backend not in DIRECT_DEVICE_BACKENDS:
        raise DirectIprError(f"Unsupported Direct Cycles device backend: {value!r}")
    return backend


def device_backend_index(node: Any, backend: str, parm_name: str = "device_type") -> int:
    """Resolve the loaded node's menu, rejecting a backend its package lacks."""
    requested = _device_backend(backend)
    reader = getattr(_parm(node, parm_name), "menuItems", None)
    if not callable(reader):
        raise DirectIprError(f"The loaded Cycles node cannot enumerate {parm_name}")
    try:
        tokens = tuple(str(token).strip().upper() for token in reader())
    except Exception as exc:
        raise DirectIprError(f"Could not read the Cycles device backend menu: {exc}") from exc
    if requested not in tokens:
        raise DirectIprError(
            f"The loaded Cycles node does not expose {requested}; install a matching package"
        )
    return tokens.index(requested)


def list_available_devices(
    binding: DirectIprBinding, backend: str
) -> tuple[DirectGpuDevice, ...]:
    """Read the exact native device catalog discovered by the loaded renderer DSO."""
    requested_backend = _device_backend(backend)
    device_type = device_backend_index(binding.node, requested_backend)
    # The ROP device menu lists the catalog of its current device_type, so a
    # different backend must be written first. Setup's device menu script calls
    # this on every parameter-pane redraw, and Houdini marks the scene modified
    # on any Parm.set, even an unchanged value: write only a real change.
    type_parm = _parm(binding.node, "device_type")
    type_reader = getattr(type_parm, "eval", None)
    if not callable(type_reader):
        raise DirectIprError("The loaded Direct Cycles ROP cannot read its selected GPU backend")
    try:
        current_type = type_reader()
    except Exception as exc:
        raise DirectIprError(f"Could not read the selected GPU backend: {exc}") from exc
    device_parm = _parm(binding.node, "device_id")
    item_reader = getattr(device_parm, "menuItems", None)
    label_reader = getattr(device_parm, "menuLabels", None)
    if not callable(item_reader) or not callable(label_reader):
        raise DirectIprError("The loaded Direct Cycles ROP does not expose renderer-discovered GPUs")
    changed_backend = current_type != device_type
    if changed_backend:
        try:
            _set(binding.node, "device_type", device_type)
        except DirectIprError:
            try:
                type_parm.set(current_type)
            except Exception as restore_exc:
                raise DirectIprError(
                    f"Could not select {requested_backend} or restore the previous GPU backend: "
                    f"{restore_exc}"
                ) from restore_exc
            raise
    try:
        items = tuple(str(item).strip() for item in item_reader())
        labels = tuple(str(label).strip() for label in label_reader())
    except Exception as exc:
        raise DirectIprError(f"Could not read the {requested_backend} device menu: {exc}") from exc
    finally:
        if changed_backend:
            _set(binding.node, "device_type", current_type)
    if len(items) != len(labels):
        raise DirectIprError("The loaded Direct Cycles ROP returned an invalid GPU device menu")
    devices = tuple(
        DirectGpuDevice(requested_backend, device_id, label or device_id)
        for device_id, label in zip(items, labels)
        if device_id
    )
    if not devices:
        raise DirectIprError(
            f"Direct Cycles found no {requested_backend} devices. Check the backend's driver "
            "and packaged runtime before starting IPR."
        )
    return devices


def _linked_setup(hou_module: Any, binding: DirectIprBinding) -> Any | None:
    setups = tuple(
        node
        for node in _children(hou_module, "/obj")
        if _node_type(node) == DIRECT_SETUP_TYPE
        and _optional_string(node, "direct_rop_path") == binding.path
    )
    if len(setups) > 1:
        raise DirectIprError(
            f"Multiple Direct Render Setup nodes link to {binding.path}; keep one setup per ROP"
        )
    return setups[0] if setups else None


def select_device(
    hou_module: Any, binding: DirectIprBinding, device: DirectGpuDevice
) -> DirectGpuDevice:
    """Apply one renderer-discovered device to the ROP and its linked Render Setup."""
    backend = _device_backend(device.backend)
    available = list_available_devices(binding, backend)
    selected = next((item for item in available if item.device_id == device.device_id), None)
    if selected is None:
        raise DirectIprError(
            f"{backend} device {device.device_id!r} is no longer reported by the renderer"
        )
    setup = _linked_setup(hou_module, binding)
    target = None
    if setup is not None:
        target_path = _optional_string(setup, "material_target_path")
        if target_path:
            target_reader = getattr(hou_module, "node", None)
            target = target_reader(target_path) if callable(target_reader) else None
            if target is None or _node_type(target) != DIRECT_TARGET_TYPE:
                raise DirectIprError(
                    f"Direct Render Setup links an invalid Render Target: {target_path}"
                )

    updates = [
        (_parm(binding.node, "device_type"), device_backend_index(binding.node, backend)),
        (_parm(binding.node, "device_id"), selected.device_id),
    ]
    if setup is not None:
        updates.extend(
            (
                (_parm(setup, "requested_device_type"),
                 device_backend_index(setup, backend, "requested_device_type")),
                (_parm(setup, "requested_device_id"), selected.device_id),
            )
        )
    if target is not None:
        updates.extend(
            (
                (_parm(target, "cycles_device"),
                 device_backend_index(target, backend, "cycles_device")),
                (_parm(target, "cycles_device_id"), selected.device_id),
            )
        )
    previous = []
    for parm, _value in updates:
        reader = getattr(parm, "eval", None)
        if not callable(reader):
            raise DirectIprError("A direct device selection parameter cannot be read for rollback")
        try:
            previous.append((parm, reader()))
        except Exception as exc:
            raise DirectIprError(f"Could not snapshot direct device selection: {exc}") from exc
    try:
        for parm, value in updates:
            parm.set(value)
    except Exception as exc:
        rollback_errors = []
        for parm, value in reversed(previous):
            try:
                parm.set(value)
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if rollback_errors:
            raise DirectIprError(
                f"Device selection failed ({exc}); restoring the previous selection also failed "
                f"({'; '.join(rollback_errors)})"
            ) from exc
        raise DirectIprError(f"Device selection failed; the previous selection was restored: {exc}") from exc
    return selected


def set_display_aov(
    binding: DirectIprBinding, aov: str, *, hou_module: Any | None = None
) -> str:
    requested = str(aov).strip()
    available = {value.casefold(): value for value in DIRECT_IPR_AOVS}
    value = available.get(requested.casefold())
    if value is None:
        raise DirectIprError(
            f"Invalid direct IPR AOV {requested!r}; choose one of {', '.join(DIRECT_IPR_AOVS)}"
        )
    target = None
    if hou_module is not None:
        setup = _linked_setup(hou_module, binding)
        target_path = _optional_string(setup, "material_target_path") if setup is not None else ""
        target = hou_module.node(target_path) if target_path else None
        if target is None or _node_type(target) != DIRECT_TARGET_TYPE:
            raise DirectIprError("Direct IPR could not resolve its authoritative Render Target")
        canonical = value.casefold()
        enabled = tuple(_optional_string(target, "cycles_aovs").casefold().split())
        if canonical not in enabled:
            raise DirectIprError(
                f"Direct IPR AOV {value!r} is not enabled on the linked Render Target"
            )
    _set(binding.node, "ipr_display_aov", value)
    if target is not None:
        _set(target, "cycles_display_aov", value.casefold())
    return value


def set_render_region(
    binding: DirectIprBinding, *, enabled: bool, x: int, y: int, width: int, height: int
) -> DirectIprRegion:
    region = DirectIprRegion(bool(enabled), int(x), int(y), int(width), int(height))
    if region.enabled and (region.x < 0 or region.y < 0):
        raise DirectIprError("Direct IPR region x and y must be zero or greater")
    if region.enabled and region.width <= 0:
        raise DirectIprError("Direct IPR region width must be greater than zero")
    if region.enabled and region.height <= 0:
        raise DirectIprError("Direct IPR region height must be greater than zero")
    for name, value in zip(_REGION_PARMS, (region.enabled, region.x, region.y, region.width, region.height)):
        _set(binding.node, name, value)
    return region


def read_ipr_state(
    binding: DirectIprBinding,
    *,
    requested_device_type: str | None = None,
    requested_device_id: str | None = None,
) -> DirectIprState:
    node = binding.node
    for name in _STATE_PARMS:
        _parm(node, name)
    state = DirectIprState(
        state=_read_string(node, "ipr_state"),
        session_id=_read_string(node, "ipr_session_id"),
        update_count=_read_int(node, "ipr_update_count"),
        restart_count=_read_int(node, "ipr_restart_count"),
        last_update_kind=_read_string(node, "ipr_last_update_kind"),
        tile_update_count=_read_int(node, "ipr_tile_updates"),
        progress_fraction=_read_progress_fraction(node, "ipr_progress_fraction"),
        status=_read_string(node, "ipr_status"),
        error=_read_string(node, "ipr_error"),
        active_device_type=_read_string(node, "active_device_type"),
        active_device_id=_read_string(node, "active_device_id"),
        active_device_description=_read_string(node, "active_device_description"),
        display_aov=_read_string(node, "ipr_display_aov"),
        region=DirectIprRegion(
            _read_bool(node, "ipr_region_enable"),
            _read_int(node, "ipr_region_x"),
            _read_int(node, "ipr_region_y"),
            _read_int(node, "ipr_region_width"),
            _read_int(node, "ipr_region_height"),
        ),
    )
    requested_type = str(requested_device_type or "").strip().upper()
    requested_id = str(requested_device_id or "").strip()
    active_state = state.state.strip().lower() in {"rendering", "paused"}
    if active_state and requested_type and state.active_device_type.upper() != requested_type:
        raise DirectIprError(
            f"GPU mismatch: selected {requested_type}, but the renderer reports "
            f"{state.active_device_type or 'no active GPU'}. Stop IPR, reselect the GPU, and restart."
        )
    if active_state and requested_id and state.active_device_id != requested_id:
        raise DirectIprError(
            f"GPU mismatch: the renderer's active {state.active_device_type or 'GPU'} device "
            f"({state.active_device_description or 'unknown model'}) does not match the selected "
            f"{requested_type or 'GPU'} device. Stop IPR, reselect the GPU, and restart."
        )
    return state


def refresh_ipr_state(
    binding: DirectIprBinding,
    *,
    requested_device_type: str | None = None,
    requested_device_id: str | None = None,
) -> DirectIprState:
    """Publish renderer-owned progress on Houdini's main thread, then read it."""
    run_ipr_action(binding, "refresh")
    return read_ipr_state(
        binding,
        requested_device_type=requested_device_type,
        requested_device_id=requested_device_id,
    )


def _hou(hou_module: Any | None) -> Any:
    if hou_module is not None:
        return hou_module
    import hou  # type: ignore

    return hou


def open_panel(
    *, hou_module: Any | None = None, docked: bool = True, opener: Callable[[bool], Any] | None = None
) -> Any:
    """Open the direct IPR panel, with an injected opener for menu/hotkey tests."""
    if opener is not None:
        return opener(bool(docked))
    from cycles_houdini import direct_ipr_panel

    return direct_ipr_panel.open_direct_ipr_panel(hou_module=_hou(hou_module), docked=docked)


def toggle_ipr(*, hou_module: Any | None = None, rop_path: str | None = None) -> str:
    binding = resolve_direct_ipr_rop(_hou(hou_module), rop_path)
    state = read_ipr_state(binding)
    active_states = {"running", "rendering", "starting", "paused"}
    return run_ipr_action(binding, "cancel" if state.state.lower() in active_states else "start")


def restart_ipr(*, hou_module: Any | None = None, rop_path: str | None = None) -> str:
    return run_ipr_action(resolve_direct_ipr_rop(_hou(hou_module), rop_path), "restart")


def _expand_frame_tokens(hou: Any, output_path: str, frame: int) -> str:
    """Resolve $F4 and friends for one frame the way the ROP writer does."""
    expander = getattr(getattr(hou, "text", None), "expandStringAtFrame", None)
    if not callable(expander):
        return output_path
    return str(expander(output_path, frame))


def _rendered_frame_path(hou: Any, node: Any, frame: int) -> str:
    """Return the file the ROP wrote for this frame, or "" when there is none.

    Review is a convenience on top of a render that already succeeded, so an
    output parm that is absent, empty, unreadable, or names a file the renderer
    did not actually write is answered with "" rather than an error.
    """
    reader = getattr(node, "parm", None)
    parm = reader("output") if callable(reader) else None
    evaluator = getattr(parm, "eval", None) if parm is not None else None
    if not callable(evaluator):
        return ""
    try:
        raw = str(evaluator()).strip()
        if not raw:
            return ""
        expanded = _expand_frame_tokens(hou, raw, frame)
        return expanded if os.path.isfile(expanded) else ""
    except Exception:
        return ""


def _launch_detached(command: Any) -> bool:
    """Start a review helper without waiting on it or letting it raise."""
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return False
    return True


def display_rendered_frame(hou: Any, path: str) -> bool:
    """Show a written frame in MPlay without blocking Houdini."""
    if not path:
        return False
    hfs = ""
    expander = getattr(hou, "expandString", None)
    if callable(expander):
        try:
            hfs = str(expander("$HFS")).strip()
        except Exception:
            hfs = ""
    hfs = hfs or os.environ.get("HFS", "")
    if not hfs:
        return False
    imdisplay = os.path.join(hfs, "bin", "imdisplay.exe" if os.name == "nt" else "imdisplay")
    if not os.path.isfile(imdisplay):
        return False
    return _launch_detached([imdisplay, "-n", DIRECT_REVIEW_WINDOW, path])


def reveal_rendered_frame(path: str) -> bool:
    """Select a written frame in the OS file browser."""
    if not path:
        return False
    target = os.path.normpath(path)
    if os.name == "nt":
        # explorer wants /select and its path as a single argument and exits
        # non-zero even when it succeeds, so the detached launch is the whole
        # contract here.
        return _launch_detached('explorer /select,"' + target + '"')
    opener = getattr(os, "startfile", None)
    if not callable(opener):
        return False
    try:
        opener(os.path.dirname(target))
    except OSError:
        return False
    return True


def render_current_frame(
    *, hou_module: Any | None = None, rop_path: str | None = None, review: bool = True
) -> str:
    """Render precisely the current Houdini frame without touching the IPR session.

    Returns the file the render wrote, or "" when the ROP exposes no readable
    output path. With review on, that file is also shown in MPlay and selected
    in the file browser, both detached so neither can delay or fail a render
    that already succeeded.
    """
    hou = _hou(hou_module)
    binding = resolve_direct_ipr_rop(hou, rop_path)
    frame_reader = getattr(hou, "frame", None)
    if not callable(frame_reader):
        raise DirectIprError("Houdini current frame is unavailable for direct render")
    renderer = getattr(binding.node, "render", None)
    if not callable(renderer):
        raise DirectIprError(f"Direct ROP {binding.path} cannot render the current frame")
    try:
        frame = int(frame_reader())
        renderer(frame_range=(frame, frame), verbose=True)
    except Exception as exc:
        raise DirectIprError(f"Direct current-frame render failed: {exc}") from exc
    path = _rendered_frame_path(hou, binding.node, frame)
    if review and path:
        display_rendered_frame(hou, path)
        reveal_rendered_frame(path)
    return path
