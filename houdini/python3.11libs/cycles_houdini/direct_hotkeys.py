"""Non-destructive Hotkey Manager registration for direct Cycles actions.

The registrations intentionally only *suggest* a shortcut when Houdini reports
the exact chord unused in the root context hierarchy.  Existing user mappings
are never cleared, replaced, or saved by this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


GLOBAL_CONTEXT = "h"
COMMAND_PREFIX = "h.cycles_houdini"


@dataclass(frozen=True)
class DirectHotkey:
    symbol: str
    label: str
    description: str
    suggested_chord: str


@dataclass(frozen=True)
class HotkeyRegistrationResult:
    registered: tuple[str, ...]
    assigned: tuple[str, ...]
    skipped_bound: tuple[str, ...]
    warnings: tuple[str, ...]


DIRECT_HOTKEYS = (
    DirectHotkey(
        f"{COMMAND_PREFIX}.open_panel",
        "Open Cycles IPR",
        "Open Cycles IPR and start or reuse direct viewport rendering.",
        "Ctrl+Alt+C",
    ),
)

OPEN_IPR = DIRECT_HOTKEYS[0]
OPEN_PANEL = OPEN_IPR


def _hotkeys(hou_module: Any | None) -> Any:
    if hou_module is None:
        import hou  # type: ignore

        hou_module = hou
    return hou_module.hotkeys


def _has_conflict(hotkeys: Any, spec: DirectHotkey) -> bool:
    """Return whether Houdini reports this exact chord in the root hierarchy."""
    finder = getattr(hotkeys, "findConflicts", None)
    if not callable(finder):
        raise RuntimeError(
            "Houdini Hotkey Manager does not expose findConflicts; "
            "direct shortcut suggestions were not applied."
        )
    return bool(finder(GLOBAL_CONTEXT, spec.symbol, spec.suggested_chord))


def register_direct_hotkeys(
    *, hou_module: Any | None = None
) -> HotkeyRegistrationResult:
    """Register commands and add only conflict-free suggested assignments.

    Command registration and suggestion assignment are deliberately separate:
    all actions remain configurable in the Hotkey Manager even if a preferred
    chord is already bound by Houdini or the user.
    """
    hotkeys = _hotkeys(hou_module)
    registered: list[str] = []
    assigned: list[str] = []
    skipped_bound: list[str] = []
    warnings: list[str] = []
    for spec in DIRECT_HOTKEYS:
        try:
            hotkeys.addCommand(spec.symbol, spec.label, spec.description)
            hotkeys.addCommandBinding(GLOBAL_CONTEXT, spec.symbol)
            registered.append(spec.symbol)
        except Exception as exc:
            warnings.append(f"Could not register {spec.label}: {exc}")
            continue
        try:
            if _has_conflict(hotkeys, spec):
                skipped_bound.append(spec.symbol)
                continue
            if hotkeys.addAssignment(
                GLOBAL_CONTEXT, spec.symbol, spec.suggested_chord
            ):
                assigned.append(spec.symbol)
            else:
                warnings.append(
                    f"Houdini rejected suggested shortcut {spec.suggested_chord} "
                    f"for {spec.label}."
                )
        except Exception as exc:
            warnings.append(
                f"Could not inspect or suggest {spec.suggested_chord} for "
                f"{spec.label}: {exc}"
            )
    return HotkeyRegistrationResult(
        registered=tuple(registered),
        assigned=tuple(assigned),
        skipped_bound=tuple(skipped_bound),
        warnings=tuple(warnings),
    )


def install_direct_hotkeys_at_startup(*, hou_module: Any | None = None) -> HotkeyRegistrationResult:
    """Register direct shortcuts without allowing startup failures to abort Houdini."""
    if hou_module is not None:
        ui_available = getattr(hou_module, "isUIAvailable", None)
        if callable(ui_available) and not ui_available():
            # hython deliberately omits hou.hotkeys. Hotkeys are GUI state, so
            # headless package discovery should be a quiet no-op, not a warning.
            return HotkeyRegistrationResult((), (), (), ())
    try:
        result = register_direct_hotkeys(hou_module=hou_module)
    except Exception as exc:  # pragma: no cover - exercised by Houdini startup.
        result = HotkeyRegistrationResult(
            registered=(),
            assigned=(),
            skipped_bound=(),
            warnings=(f"Cycles direct hotkey registration failed: {exc}",),
        )
    for warning in result.warnings:
        print(f"Cycles direct hotkey startup warning: {warning}")
    return result
