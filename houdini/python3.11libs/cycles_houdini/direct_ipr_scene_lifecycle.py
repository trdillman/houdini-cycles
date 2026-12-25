"""Protect direct Cycles IPR sessions during Houdini scene replacement."""

from __future__ import annotations

from typing import Any, Callable


_CALLBACK_ATTR = "_cycles_direct_ipr_scene_lifecycle_callback"
_DIRECT_ROP_TYPE = "cycles::rop::2.0"
_ACTIVE_STATES = frozenset({"starting", "running", "rendering", "paused"})


def _direct_rop_state(hou_module: Any, node: Any) -> str:
    from . import direct_ipr

    binding = direct_ipr.resolve_direct_ipr_rop(hou_module, node.path())
    return direct_ipr.read_ipr_state(binding).state


def _cancel_direct_rop(hou_module: Any, node: Any) -> None:
    from . import direct_ipr

    binding = direct_ipr.resolve_direct_ipr_rop(hou_module, node.path())
    direct_ipr.run_ipr_action(binding, "cancel")


def cancel_active_direct_ipr(
    hou_module: Any,
    *,
    read_state: Callable[[Any], str] | None = None,
    cancel_node: Callable[[Any], None] | None = None,
) -> tuple[str, ...]:
    """Cancel every direct Cycles ROP before Houdini destroys scene nodes."""

    out = hou_module.node("/out")
    if out is None:
        return ()

    state = read_state or (lambda node: _direct_rop_state(hou_module, node))
    cancel = cancel_node or (lambda node: _cancel_direct_rop(hou_module, node))
    cancelled: list[str] = []
    for node in tuple(out.children()):
        if node.type().name() != _DIRECT_ROP_TYPE:
            continue
        if str(state(node)).strip().lower() not in _ACTIVE_STATES:
            continue
        cancel(node)
        cancelled.append(node.path())
    return tuple(cancelled)


def install_direct_ipr_scene_lifecycle(
    hou_module: Any,
    *,
    cancel_all: Callable[[Any], tuple[str, ...]] = cancel_active_direct_ipr,
) -> bool:
    """Install one idempotent callback guarding load/clear scene transitions."""

    ui_available = getattr(hou_module, "isUIAvailable", None)
    if callable(ui_available) and not ui_available():
        return False

    hip_file = getattr(hou_module, "hipFile", None)
    event_types = getattr(hou_module, "hipFileEventType", None)
    session = getattr(hou_module, "session", None)
    if hip_file is None or event_types is None or session is None:
        return False

    triggers = {
        value
        for name in ("BeforeLoad", "BeforeClear")
        if (value := getattr(event_types, name, None)) is not None
    }
    if not triggers:
        return False

    previous = getattr(session, _CALLBACK_ATTR, None)
    if previous is not None:
        try:
            hip_file.removeEventCallback(previous)
        except Exception:
            pass

    def _before_scene_replacement(event_type: Any) -> None:
        if event_type not in triggers:
            return
        try:
            cancel_all(hou_module)
        except Exception as exc:
            print(f"Cycles IPR scene-lifecycle warning: {exc}")

    hip_file.addEventCallback(_before_scene_replacement)
    setattr(session, _CALLBACK_ATTR, _before_scene_replacement)
    return True
