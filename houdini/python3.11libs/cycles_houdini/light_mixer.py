# SPDX-License-Identifier: Apache-2.0
"""Pure-Python Solaris Light Mixer model, USD stage discovery, and optional Qt panel widget."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence

LIGHT_TYPE_NAMES: frozenset[str] = frozenset({
    "RectLight",
    "SphereLight",
    "DiskLight",
    "CylinderLight",
    "DistantLight",
    "DomeLight",
    "PortalLight",
    "GeometryLight",
    "MeshLight",
    "CyclesLight",
})


@dataclass
class LightEntry:
    """Represents a single USD/Solaris light inside the Cycles Light Mixer."""

    prim_path: str
    name: str
    light_type: str
    lightgroup: str = ""
    intensity: float = 1.0
    exposure: float = 0.0
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    muted: bool = False
    soloed: bool = False


def _get_attr_value(prim: Any, attr_names: Sequence[str], default: Any = None) -> Any:
    """Read the first valid, non-None attribute value from a real or mock USD prim."""
    get_attr = getattr(prim, "GetAttribute", None)
    if not callable(get_attr):
        return default
    for name in attr_names:
        try:
            attr = get_attr(name)
        except Exception:
            continue
        if attr is None or not attr:
            continue
        is_valid = getattr(attr, "IsValid", None)
        if callable(is_valid) and not is_valid():
            continue
        get_val = getattr(attr, "Get", None)
        if not callable(get_val):
            continue
        try:
            value = get_val()
        except Exception:
            continue
        if value is not None:
            return value
    return default


def _normalize_color(value: Any) -> tuple[float, float, float]:
    """Convert a sequence or Gf.Vec3f-like object to a 3-tuple of floats."""
    if value is None:
        return (1.0, 1.0, 1.0)
    try:
        items = list(value)
    except TypeError:
        return (1.0, 1.0, 1.0)
    if len(items) < 3:
        return (1.0, 1.0, 1.0)
    return (float(items[0]), float(items[1]), float(items[2]))


def _is_light_prim(prim: Any) -> bool:
    """Return True if a real or duck-typed USD prim represents a light."""
    get_type_name = getattr(prim, "GetTypeName", None)
    type_name = str(get_type_name()) if callable(get_type_name) else ""
    if type_name in LIGHT_TYPE_NAMES or (type_name.endswith("Light") and type_name != "Light"):
        return True
    has_api = getattr(prim, "HasAPI", None)
    if callable(has_api):
        try:
            if has_api("LightAPI"):
                return True
        except Exception:
            pass
    return False


def discover_lights_from_stage(stage: Any) -> list[LightEntry]:
    """Discover lights and their Cycles attributes from a real or mock USD stage."""
    if stage is None:
        return []
    traverse = getattr(stage, "Traverse", None)
    if not callable(traverse):
        return []

    entries: list[LightEntry] = []
    for prim in traverse():
        if not _is_light_prim(prim):
            continue

        prim_path = str(prim.GetPath())
        get_name = getattr(prim, "GetName", None)
        name = str(get_name()) if callable(get_name) else prim_path.rsplit("/", 1)[-1]
        get_type = getattr(prim, "GetTypeName", None)
        light_type = str(get_type()) if callable(get_type) else "Light"

        lightgroup = _get_attr_value(
            prim,
            ("cycles:lightgroup", "inputs:lightgroup", "primvars:cycles:lightgroup", "lightgroup"),
            "",
        )
        intensity = _get_attr_value(prim, ("inputs:intensity", "intensity"), 1.0)
        exposure = _get_attr_value(prim, ("inputs:exposure", "exposure"), 0.0)
        color = _get_attr_value(prim, ("inputs:color", "color"), (1.0, 1.0, 1.0))
        muted = _get_attr_value(prim, ("cycles:mute", "muted"), False)
        soloed = _get_attr_value(prim, ("cycles:solo", "soloed"), False)

        entries.append(
            LightEntry(
                prim_path=prim_path,
                name=name,
                light_type=light_type,
                lightgroup="" if lightgroup is None else str(lightgroup),
                intensity=float(intensity),
                exposure=float(exposure),
                color=_normalize_color(color),
                muted=bool(muted),
                soloed=bool(soloed),
            )
        )
    return entries


class LightMixerState:
    """In-memory state manager for the Cycles Light Mixer."""

    def __init__(self, lights: Iterable[LightEntry] = ()) -> None:
        self.entries: dict[str, LightEntry] = {}
        for entry in lights:
            self.add_light(entry)

    @property
    def lights(self) -> list[LightEntry]:
        return list(self.entries.values())

    def add_light(self, entry: LightEntry) -> None:
        self.entries[entry.prim_path] = entry

    def get(self, prim_path: str) -> LightEntry:
        if prim_path not in self.entries:
            raise KeyError(f"Unknown light prim path: {prim_path}")
        return self.entries[prim_path]

    def load_from_stage(self, stage: Any) -> list[LightEntry]:
        discovered = discover_lights_from_stage(stage)
        self.entries = {entry.prim_path: entry for entry in discovered}
        return discovered

    def lightgroups(self) -> list[str]:
        """Return sorted unique non-empty lightgroup names."""
        return sorted({entry.lightgroup for entry in self.entries.values() if entry.lightgroup})

    def lights_by_group(self) -> dict[str, list[LightEntry]]:
        """Group lights by lightgroup name, using '' for ungrouped lights."""
        grouped: dict[str, list[LightEntry]] = {}
        for entry in self.entries.values():
            grouped.setdefault(entry.lightgroup, []).append(entry)
        return grouped

    def set_intensity(self, prim_path: str, value: float) -> float:
        entry = self.get(prim_path)
        entry.intensity = float(value)
        return entry.intensity

    def set_exposure(self, prim_path: str, value: float) -> float:
        entry = self.get(prim_path)
        entry.exposure = float(value)
        return entry.exposure

    def set_color(self, prim_path: str, color: tuple[float, float, float]) -> tuple[float, float, float]:
        entry = self.get(prim_path)
        entry.color = _normalize_color(color)
        return entry.color

    def toggle_mute(self, prim_path: str) -> bool:
        entry = self.get(prim_path)
        entry.muted = not entry.muted
        return entry.muted

    def toggle_solo(self, prim_path: str) -> bool:
        entry = self.get(prim_path)
        entry.soloed = not entry.soloed
        return entry.soloed

    def has_solo(self) -> bool:
        return any(entry.soloed for entry in self.entries.values())

    def effective_intensity(self, prim_path: str) -> float:
        """Compute final multiplier with solo precedence and mute handling."""
        entry = self.get(prim_path)
        if entry.muted:
            return 0.0
        if self.has_solo() and not entry.soloed:
            return 0.0
        return float(entry.intensity) * (2.0 ** float(entry.exposure))

    def apply_to_usd_edit_dict(self) -> dict[str, dict[str, Any]]:
        """Build a USD prim attribute edit dictionary for all managed lights."""
        edits: dict[str, dict[str, Any]] = {}
        for prim_path, entry in self.entries.items():
            edits[prim_path] = {
                "inputs:intensity": entry.intensity,
                "inputs:exposure": entry.exposure,
                "inputs:color": entry.color,
                "cycles:lightgroup": entry.lightgroup,
                "cycles:mute": entry.muted,
                "cycles:solo": entry.soloed,
                "effective_intensity": self.effective_intensity(prim_path),
            }
        return edits


def _get_active_usd_stage() -> Any:
    """Return the active Solaris USD stage if running inside Houdini, else None."""
    try:
        import hou  # type: ignore
    except ImportError:
        return None
    stage_node = hou.node("/stage")
    if stage_node is None:
        return None
    display_node = stage_node.displayNode()
    if display_node is None:
        return None
    get_stage = getattr(display_node, "stage", None)
    return get_stage() if callable(get_stage) else None


try:
    from cycles_houdini.qt_compat import qt_core_widgets as _qt_core_widgets

    _QtCore, _QtWidgets = _qt_core_widgets()
    QT_AVAILABLE = True
except Exception:  # pragma: no cover - Qt is unavailable in headless unit tests
    _QtCore = None
    _QtWidgets = None
    QT_AVAILABLE = False


if QT_AVAILABLE:  # pragma: no cover - requires PySide2/PySide6 inside Houdini

    class CyclesLightMixerWidget(_QtWidgets.QWidget):
        """Interactive Qt panel widget for the Cycles Solaris Light Mixer."""

        def __init__(self, parent: Any = None, state: LightMixerState | None = None) -> None:
            super().__init__(parent)
            self.state = state if state is not None else LightMixerState()
            self._build_ui()
            if state is None:
                self.refresh_from_stage()
            else:
                self._rebuild_table()

        def _build_ui(self) -> None:
            layout = _QtWidgets.QVBoxLayout(self)
            toolbar = _QtWidgets.QHBoxLayout()

            self.refresh_btn = _QtWidgets.QPushButton("Refresh Stage", self)
            self.refresh_btn.clicked.connect(self.refresh_from_stage)
            toolbar.addWidget(self.refresh_btn)

            self.apply_btn = _QtWidgets.QPushButton("Apply to Stage", self)
            self.apply_btn.clicked.connect(self.apply_to_stage)
            toolbar.addWidget(self.apply_btn)
            toolbar.addStretch(1)

            layout.addLayout(toolbar)

            self.table = _QtWidgets.QTableWidget(0, 7, self)
            self.table.setHorizontalHeaderLabels(
                ["Light", "Group", "Intensity", "Exposure", "Mute", "Solo", "Effective"]
            )
            self.table.horizontalHeader().setStretchLastSection(True)
            layout.addWidget(self.table)

            self.status_label = _QtWidgets.QLabel("Ready", self)
            layout.addWidget(self.status_label)

        def refresh_from_stage(self, stage: Any = None) -> list[LightEntry]:
            active_stage = stage if stage is not None else _get_active_usd_stage()
            lights = self.state.load_from_stage(active_stage)
            self._rebuild_table()
            self.status_label.setText(f"Discovered {len(lights)} light(s)")
            return lights

        def _rebuild_table(self) -> None:
            lights = self.state.lights
            self.table.setRowCount(len(lights))
            for row, entry in enumerate(lights):
                self.table.setItem(row, 0, _QtWidgets.QTableWidgetItem(entry.name))
                self.table.setItem(row, 1, _QtWidgets.QTableWidgetItem(entry.lightgroup))

                int_spin = _QtWidgets.QDoubleSpinBox(self.table)
                int_spin.setRange(0.0, 1_000_000.0)
                int_spin.setValue(entry.intensity)
                int_spin.valueChanged.connect(
                    lambda val, path=entry.prim_path: self._on_intensity_changed(path, val)
                )
                self.table.setCellWidget(row, 2, int_spin)

                exp_spin = _QtWidgets.QDoubleSpinBox(self.table)
                exp_spin.setRange(-32.0, 32.0)
                exp_spin.setValue(entry.exposure)
                exp_spin.valueChanged.connect(
                    lambda val, path=entry.prim_path: self._on_exposure_changed(path, val)
                )
                self.table.setCellWidget(row, 3, exp_spin)

                mute_btn = _QtWidgets.QPushButton("M", self.table)
                mute_btn.setCheckable(True)
                mute_btn.setChecked(entry.muted)
                mute_btn.clicked.connect(
                    lambda _checked, path=entry.prim_path: self._on_mute_toggled(path)
                )
                self.table.setCellWidget(row, 4, mute_btn)

                solo_btn = _QtWidgets.QPushButton("S", self.table)
                solo_btn.setCheckable(True)
                solo_btn.setChecked(entry.soloed)
                solo_btn.clicked.connect(
                    lambda _checked, path=entry.prim_path: self._on_solo_toggled(path)
                )
                self.table.setCellWidget(row, 5, solo_btn)

                eff_item = _QtWidgets.QTableWidgetItem(f"{self.state.effective_intensity(entry.prim_path):.3f}")
                self.table.setItem(row, 6, eff_item)

        def _update_effective_column(self) -> None:
            for row, entry in enumerate(self.state.lights):
                eff = self.state.effective_intensity(entry.prim_path)
                self.table.setItem(row, 6, _QtWidgets.QTableWidgetItem(f"{eff:.3f}"))

        def _on_intensity_changed(self, prim_path: str, value: float) -> None:
            self.state.set_intensity(prim_path, value)
            self._update_effective_column()

        def _on_exposure_changed(self, prim_path: str, value: float) -> None:
            self.state.set_exposure(prim_path, value)
            self._update_effective_column()

        def _on_mute_toggled(self, prim_path: str) -> None:
            self.state.toggle_mute(prim_path)
            self._update_effective_column()

        def _on_solo_toggled(self, prim_path: str) -> None:
            self.state.toggle_solo(prim_path)
            self._update_effective_column()

        def apply_to_stage(self) -> dict[str, Any]:
            edits = self.state.apply_to_usd_edit_dict()
            self.status_label.setText(f"Prepared edits for {len(edits)} light(s)")
            return {"status": "ok", "count": len(edits), "edits": edits}

else:

    class CyclesLightMixerWidget:  # type: ignore[no-redef]
        """Placeholder raised cleanly when Qt bindings are unavailable."""

        def __init__(self, parent: Any = None, state: LightMixerState | None = None) -> None:
            raise RuntimeError("CyclesLightMixerWidget requires PySide2 or PySide6.")


def create_light_mixer_widget(parent: Any = None, state: LightMixerState | None = None) -> CyclesLightMixerWidget:
    """Factory entry point called by cycles_lightmixer.pypanel."""
    return CyclesLightMixerWidget(parent=parent, state=state)
