"""How a Cycles menu, shelf, hotkey or node button reports that it cannot act.

Every artist-facing entry point runs through ``run_for_artist`` or the
``artist_action`` decorator, so each one behaves the same wherever it appears:

- A refusal the artist can act on (``ArtistRefusal``, or any exception whose
  class sets ``artist_facing``) is one warning sentence, never a traceback.
- A Houdini error, such as a failed render, is shown as Houdini words it.
- A plain ``ValueError`` or ``RuntimeError`` is how the scene, render and
  device checks refuse, so it is the same warning sentence, with the
  traceback kept under Details in case it came from a bug.
- ``ArtistCancelled`` (the artist closed a dialog) is silent.
- Anything else is a bug. It is still shown in a dialog rather than dropped,
  with the traceback under Details so it can be reported.

Without Houdini's UI (hython, tests) every exception is raised as it was.
"""

from __future__ import annotations

import contextvars
import functools
import traceback
from typing import Any, Callable, TypeVar

_F = TypeVar("_F", bound=Callable[..., Any])
_INSIDE_ACTION: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "cycles_inside_artist_action", default=False
)


class ArtistRefusal(ValueError, RuntimeError):
    """An action cannot run in the current scene; the message says what to do."""

    artist_facing = True


class ArtistCancelled(ArtistRefusal):
    """The artist cancelled a dialog; nothing happened and nothing is reported."""


def _hou(hou_module: Any | None) -> Any:
    if hou_module is not None:
        return hou_module
    import hou

    return hou


def _is_hou_error(hou: Any, error: BaseException) -> bool:
    hou_error = getattr(hou, "Error", None)
    return isinstance(hou_error, type) and isinstance(error, hou_error)


def _message_of(error: BaseException) -> str:
    describe = getattr(error, "instanceMessage", None)
    try:
        text = describe() if callable(describe) else str(error)
    except Exception:
        text = str(error)
    return str(text).strip() or type(error).__name__


def _display(hou: Any, message: str, severity_name: str, details: str = "") -> None:
    display = hou.ui.displayMessage
    options: dict[str, Any] = {"title": "Cycles"}
    severity = getattr(getattr(hou, "severityType", None), severity_name, None)
    if severity is not None:
        options["severity"] = severity
    if details:
        options["details"] = details
    display(message, **options)


def _ui_available(hou: Any) -> bool:
    display = getattr(getattr(hou, "ui", None), "displayMessage", None)
    if not callable(display):
        return False
    available = getattr(hou, "isUIAvailable", None)
    return not callable(available) or bool(available())


def run_for_artist(action: Callable[[], Any], *, hou_module: Any | None = None) -> Any:
    """Run one artist action, reporting any failure in a dialog instead of a traceback.

    Returns the action's result, or None when it was refused or cancelled. A
    nested call (one artist action calling another) raises instead, so only the
    outermost action reports and its caller never continues with a None.
    """
    if _INSIDE_ACTION.get():
        return action()
    token = _INSIDE_ACTION.set(True)
    try:
        return action()
    except Exception as error:
        try:
            hou = _hou(hou_module)
        except ImportError:
            raise error from None
        if not _ui_available(hou):
            raise
        if isinstance(error, ArtistCancelled):
            return None
        if getattr(error, "artist_facing", False) or _is_hou_error(hou, error):
            report = (_message_of(error), "Warning", "")
        elif isinstance(error, (ValueError, RuntimeError)):
            report = (_message_of(error), "Warning", traceback.format_exc())
        else:
            report = (
                f"Cycles hit an unexpected error: {_message_of(error)}\n\n"
                "Nothing else was changed. Details has the report to send.",
                "Error",
                traceback.format_exc(),
            )
    finally:
        _INSIDE_ACTION.reset(token)
    # The dialog runs Houdini's event loop; a callback it lets through is a
    # new action of its own, not a nested one.
    _display(hou, *report)
    return None


def artist_action(function: _F) -> _F:
    """Decorate a menu, shelf or hotkey entry point with ``run_for_artist``."""

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return run_for_artist(
            lambda: function(*args, **kwargs), hou_module=kwargs.get("hou_module")
        )

    return wrapper  # type: ignore[return-value]
