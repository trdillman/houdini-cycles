# SPDX-License-Identifier: Apache-2.0
"""Pure-Python Solaris Light Mixer model, USD stage discovery, and optional Qt panel widget."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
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
            ("karma:light:lpetag", "inputs:karma:light:lpetag", "karma:object:lpetag",
             "inputs:karma:object:lpetag", "cycles:light:lpetag", "inputs:cycles:light:lpetag",
             "cycles:light:lightgroup", "inputs:cycles:light:lightgroup",
             "cycles:light_group", "inputs:cycles:light_group", "cycles:lightgroup",
             "inputs:lightgroup", "primvars:cycles:lightgroup", "lightgroup"),
            "",
        )
        intensity = _get_attr_value(prim, ("cycles:mixer:intensity", "inputs:intensity", "intensity"), 1.0)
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
        if not math.isfinite(float(value)) or value < 0:
            raise ValueError("Light intensity must be finite and nonnegative")
        entry.intensity = float(value)
        return entry.intensity

    def set_exposure(self, prim_path: str, value: float) -> float:
        entry = self.get(prim_path)
        if not math.isfinite(float(value)) or not -32 <= value <= 32:
            raise ValueError("Light exposure must be finite and between -32 and 32")
        entry.exposure = float(value)
        return entry.exposure

    def set_color(self, prim_path: str, color: tuple[float, float, float]) -> tuple[float, float, float]:
        entry = self.get(prim_path)
        normalized = _normalize_color(color)
        if any(not math.isfinite(v) or v < 0 for v in normalized):
            raise ValueError("Light color must contain finite nonnegative components")
        entry.color = normalized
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


def apply_state_to_lop(state: LightMixerState, source_node: Any = None, *, hou_module: Any = None) -> Any:
    """Author persistent light opinions on a real downstream Python LOP.

    Never mutate a composed stage returned by LopNode.stage(), which is not an
    editable artist layer. Keep mute/solo's base intensity separate so refresh,
    repeated edits and HIP save/reopen cannot compound or lose the light value.
    """
    if hou_module is None:
        import hou as hou_module
    source = source_node or hou_module.node("/stage").displayNode()
    if source is None:
        raise RuntimeError("Display a Solaris LOP before applying the Light Mixer")
    candidates = [source, *source.inputAncestors()]
    edit = next((node for node in candidates if node.userData("cycles_light_mixer") == "1"), None)
    if edit is None:
        edit = source.parent().createNode("pythonscript", "cycles_light_mixer_edits")
        edit.setUserData("cycles_light_mixer", "1")
        edit.setInput(0, source)
        edit.moveToGoodPosition()
    data = state.apply_to_usd_edit_dict()
    payload = json.dumps(data, allow_nan=False, sort_keys=True)
    # Exposure remains its own USD input; do not fold it into intensity twice.
    code = '''import json
import hou
from pxr import Gf, Sdf
stage = hou.pwd().editableStage()
data = json.loads(PAYLOAD)
for path, values in data.items():
    prim = stage.GetPrimAtPath(path)
    if not prim:
        raise RuntimeError("Light Mixer target no longer exists: " + path)
    effective = values['effective_intensity'] / (2.0 ** values['inputs:exposure'])
    for name, type_, value in (
        ('inputs:intensity', Sdf.ValueTypeNames.Float, effective),
        ('inputs:exposure', Sdf.ValueTypeNames.Float, values['inputs:exposure']),
        ('inputs:color', Sdf.ValueTypeNames.Color3f, Gf.Vec3f(*values['inputs:color'])),
        ('cycles:mixer:intensity', Sdf.ValueTypeNames.Float, values['inputs:intensity']),
        ('cycles:mute', Sdf.ValueTypeNames.Bool, values['cycles:mute']),
        ('cycles:solo', Sdf.ValueTypeNames.Bool, values['cycles:solo']),
        ('karma:light:lpetag', Sdf.ValueTypeNames.String, values['cycles:lightgroup']),
        ('inputs:karma:light:lpetag', Sdf.ValueTypeNames.String, values['cycles:lightgroup']),
        ('inputs:cycles:light_group', Sdf.ValueTypeNames.Token, values['cycles:lightgroup'])):
        prim.CreateAttribute(name, type_, custom=True).Set(value)
'''.replace("PAYLOAD", repr(payload))
    edit.parm("python").set(code)
    edit.cook(force=True)
    if edit.errors():
        raise RuntimeError("Light Mixer cook failed: " + "; ".join(edit.errors()))
    if edit not in source.inputAncestors() and edit is not source:
        edit.setDisplayFlag(True)
        if hou_module.isUIAvailable():
            for pane in hou_module.ui.paneTabs():
                if (pane.type() == hou_module.paneTabType.SceneViewer
                        and not pane.isPin() and pane.currentNode() == source):
                    pane.setCurrentNode(edit)
    else:
        source.cook(force=True)
    return edit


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
            self.refresh_btn.clicked.connect(lambda _checked=False: self.refresh_from_stage())
            toolbar.addWidget(self.refresh_btn)

            self.apply_btn = _QtWidgets.QPushButton("Apply to Stage", self)
            self.apply_btn.clicked.connect(self.apply_to_stage)
            toolbar.addWidget(self.apply_btn)
            self.live_toggle = _QtWidgets.QCheckBox("Live", self)
            self.live_toggle.setObjectName("cycles_mixer_live")
            self.live_toggle.setChecked(True)
            toolbar.addWidget(self.live_toggle)
            toolbar.addStretch(1)

            layout.addLayout(toolbar)

            groupbar = _QtWidgets.QHBoxLayout()
            self.group_choice = _QtWidgets.QComboBox(self)
            self.group_choice.setObjectName("cycles_mixer_group")
            self.group_choice.currentIndexChanged.connect(self._sync_group_controls)
            groupbar.addWidget(self.group_choice)
            self.group_exposure = _QtWidgets.QDoubleSpinBox(self)
            self.group_exposure.setObjectName("cycles_mixer_group_exposure")
            self.group_exposure.setRange(-32, 32)
            groupbar.addWidget(_QtWidgets.QLabel("Group Exposure", self))
            groupbar.addWidget(self.group_exposure)
            self.group_color = self._color_controls((1, 1, 1), None)
            self.group_color.setToolTip("Apply Group sets every selected group's light color to these linear RGB values")
            groupbar.addWidget(_QtWidgets.QLabel("Group Tint", self))
            groupbar.addWidget(self.group_color)
            for label, operation in (("Apply Group", "values"), ("Mute Group", "mute"), ("Solo Group", "solo")):
                button = _QtWidgets.QPushButton(label, self)
                button.setObjectName("cycles_mixer_group_" + operation)
                button.setCheckable(operation != "values")
                button.clicked.connect(lambda checked=False, op=operation: self._apply_group(op, checked))
                groupbar.addWidget(button)
            layout.addLayout(groupbar)

            self.table = _QtWidgets.QTableWidget(0, 8, self)
            self.table.setObjectName("cycles_mixer_lights")
            self.table.setHorizontalHeaderLabels(
                ["Light", "Group", "Intensity", "Exposure", "Mute", "Solo", "Effective", "Tint RGB"]
            )
            self.table.horizontalHeader().setStretchLastSection(True)
            layout.addWidget(self.table)

            self.status_label = _QtWidgets.QLabel("Ready", self)
            layout.addWidget(self.status_label)

        def _color_controls(self, color: tuple, prim_path: str | None) -> Any:
            widget = _QtWidgets.QWidget(self)
            layout = _QtWidgets.QHBoxLayout(widget)
            layout.setContentsMargins(0, 0, 0, 0)
            for index, value in enumerate(color):
                spin = _QtWidgets.QDoubleSpinBox(widget)
                spin.setObjectName("cycles_mixer_color_" + str(index))
                spin.setRange(0, 1000000)
                spin.setDecimals(4)
                spin.setValue(value)
                if prim_path is not None:
                    spin.valueChanged.connect(lambda value, path=prim_path, axis=index: self._on_color_changed(path, axis, value))
                layout.addWidget(spin)
            return widget

        def _apply_group(self, operation: str, checked: bool) -> None:
            group = self.group_choice.currentData()
            color = tuple(spin.value() for spin in self.group_color.findChildren(_QtWidgets.QDoubleSpinBox))
            for entry in self.state.lights:
                if entry.lightgroup != group:
                    continue
                if operation == "values":
                    self.state.set_exposure(entry.prim_path, self.group_exposure.value())
                    self.state.set_color(entry.prim_path, color)
                elif operation == "mute":
                    entry.muted = checked
                else:
                    entry.soloed = checked
            self._rebuild_table()
            self._live_apply()

        def _sync_group_controls(self, _index: int = 0) -> None:
            members = [entry for entry in self.state.lights if entry.lightgroup == self.group_choice.currentData()]
            for operation, attribute in (("mute", "muted"), ("solo", "soloed")):
                button = self.findChild(_QtWidgets.QPushButton, "cycles_mixer_group_" + operation)
                if button is not None:
                    button.setChecked(bool(members) and all(getattr(entry, attribute) for entry in members))

        def refresh_from_stage(self, stage: Any = None) -> list[LightEntry]:
            active_stage = stage if stage is not None else _get_active_usd_stage()
            lights = self.state.load_from_stage(active_stage)
            self._rebuild_table()
            self.status_label.setText(f"Discovered {len(lights)} light(s)")
            return lights

        def _rebuild_table(self) -> None:
            lights = self.state.lights
            selected = self.group_choice.currentData()
            self.group_choice.clear()
            for group in sorted({entry.lightgroup for entry in lights}):
                self.group_choice.addItem(group or "(Ungrouped)", group)
            index = self.group_choice.findData(selected)
            if index >= 0:
                self.group_choice.setCurrentIndex(index)
            self._sync_group_controls()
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
                self.table.setCellWidget(row, 7, self._color_controls(entry.color, entry.prim_path))

        def _update_effective_column(self) -> None:
            for row, entry in enumerate(self.state.lights):
                eff = self.state.effective_intensity(entry.prim_path)
                self.table.setItem(row, 6, _QtWidgets.QTableWidgetItem(f"{eff:.3f}"))

        def _on_intensity_changed(self, prim_path: str, value: float) -> None:
            self.state.set_intensity(prim_path, value)
            self._update_effective_column()
            self._live_apply()

        def _on_exposure_changed(self, prim_path: str, value: float) -> None:
            self.state.set_exposure(prim_path, value)
            self._update_effective_column()
            self._live_apply()

        def _on_mute_toggled(self, prim_path: str) -> None:
            self.state.toggle_mute(prim_path)
            self._update_effective_column()
            self._sync_group_controls()
            self._live_apply()

        def _on_solo_toggled(self, prim_path: str) -> None:
            self.state.toggle_solo(prim_path)
            self._update_effective_column()
            self._sync_group_controls()
            self._live_apply()

        def _on_color_changed(self, prim_path: str, axis: int, value: float) -> None:
            color = list(self.state.get(prim_path).color)
            color[axis] = value
            self.state.set_color(prim_path, tuple(color))
            self._live_apply()

        def _live_apply(self) -> None:
            if self.live_toggle.isChecked():
                self.apply_to_stage()

        def apply_to_stage(self) -> dict[str, Any]:
            try:
                node = apply_state_to_lop(self.state)
            except Exception as error:
                self.status_label.setText("Light Mixer failed: " + str(error))
                raise
            self.status_label.setText(f"Applied {len(self.state.lights)} light(s): {node.path()}")
            return {"status": "ok", "count": len(self.state.lights), "node": node.path()}

else:

    class CyclesLightMixerWidget:  # type: ignore[no-redef]
        """Placeholder raised cleanly when Qt bindings are unavailable."""

        def __init__(self, parent: Any = None, state: LightMixerState | None = None) -> None:
            raise RuntimeError("CyclesLightMixerWidget requires PySide2 or PySide6.")


def create_light_mixer_widget(parent: Any = None, state: LightMixerState | None = None) -> CyclesLightMixerWidget:
    """Factory entry point called by cycles_lightmixer.pypanel."""
    return CyclesLightMixerWidget(parent=parent, state=state)
