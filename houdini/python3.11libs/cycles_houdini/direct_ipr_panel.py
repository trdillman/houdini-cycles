"""Native Python Panel for the direct Cycles ROP IPR contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cycles_houdini import direct_ipr


PANEL_INTERFACE_NAME = "cycles_houdini_ipr"
PANEL_LABEL = "Cycles IPR"

PANEL_OBJECT_NAME = "cycles_ipr_panel"


def ipr_toggle_action(state: str) -> str:
    """Return the action for the visible IPR Start/Stop toggle."""
    return "cancel" if str(state).strip().lower() in {
        "starting",
        "running",
        "rendering",
        "paused",
    } else "start"

# Stable Qt object names for the three lifecycle buttons, keyed by the action
# they carry.  A harness that has to reach these buttons through a real Qt
# event -- rather than by calling the handler -- needs a name it can find them
# by; matching on the visible label would break the moment the label changes
# state ("Start Cycles IPR"/"Stop", "Pause"/"Resume").
LIFECYCLE_BUTTON_OBJECT_NAMES = {
    "toggle": "cycles_ipr_toggle",
    "pause_resume": "cycles_ipr_pause_resume",
    "restart": "cycles_ipr_restart",
}


@dataclass(frozen=True)
class DirectIprMonitorSnapshot:
    setup_path: str
    target_path: str
    output_path: str
    camera_path: str
    requested_device: direct_ipr.DirectGpuDevice | None
    state: direct_ipr.DirectIprState
    samples: int
    time_limit: float
    use_adaptive_sampling: bool
    adaptive_threshold: float
    adaptive_min_samples: int
    max_bounces: int
    max_diffuse_bounces: int
    max_glossy_bounces: int
    max_transmission_bounces: int
    max_volume_bounces: int
    transparent_max_bounces: int
    use_denoise: bool
    exposure: float
    transparent_background: bool
    use_depth_of_field: bool
    focus_distance: float
    focal_length: float
    sensor_aperture: float
    fstop: float
    resolution: tuple[int, int]
    output_file: str
    exr_compression: str


def _qt_widgets() -> Any:
    try:
        from PySide2 import QtWidgets
    except ImportError:
        from PySide6 import QtWidgets
    return QtWidgets


def _qt_core() -> Any:
    try:
        from PySide2 import QtCore
    except ImportError:
        from PySide6 import QtCore
    return QtCore


def _hou(hou_module: Any | None) -> Any:
    if hou_module is not None:
        return hou_module
    import hou  # type: ignore

    return hou


def _focus_panel_tab(desktop: Any, tab: Any) -> None:
    set_current = getattr(tab, "setIsCurrentTab", None)
    if callable(set_current):
        set_current()
        return
    legacy_set_current = getattr(desktop, "setCurrentPaneTab", None)
    if callable(legacy_set_current):
        legacy_set_current(tab)


def _pane_has_usable_size(pane: Any) -> bool:
    current_reader = getattr(pane, "currentTab", None)
    current = current_reader() if callable(current_reader) else None
    size_reader = getattr(current, "size", None)
    if not callable(size_reader):
        return True
    try:
        width, height = size_reader()
        return int(width) > 0 and int(height) > 0
    except (TypeError, ValueError):
        return True


def open_direct_ipr_panel(*, hou_module: Any | None = None, docked: bool = True) -> Any:
    hou = _hou(hou_module)
    interface = hou.pypanel.interfaceByName(PANEL_INTERFACE_NAME)
    if interface is None:
        raise RuntimeError("Cycles IPR Python Panel interface is unavailable")
    desktop = hou.ui.curDesktop()
    desktop_tabs_reader = getattr(desktop, "paneTabs", None)
    visible_tabs = (
        tuple(desktop_tabs_reader())
        if callable(desktop_tabs_reader)
        else tuple(hou.ui.paneTabs())
    )
    for tab in visible_tabs:
        active_reader = getattr(tab, "activeInterface", None)
        pane_reader = getattr(tab, "pane", None)
        pane = pane_reader() if callable(pane_reader) else None
        if (
            callable(active_reader)
            and active_reader() is interface
            and _pane_has_usable_size(pane)
        ):
            _focus_panel_tab(desktop, tab)
            return tab
    tab = None
    if docked:
        for host_tab in visible_tabs:
            pane_reader = getattr(host_tab, "pane", None)
            pane = pane_reader() if callable(pane_reader) else None
            if not _pane_has_usable_size(pane):
                continue
            create_tab = getattr(pane, "createTab", None)
            if callable(create_tab):
                try:
                    tab = create_tab(hou.paneTabType.PythonPanel)
                    break
                except Exception:
                    continue
    if tab is None:
        tab = desktop.createFloatingPaneTab(hou.paneTabType.PythonPanel)
    tab.setActiveInterface(interface)
    tab.setLabel(PANEL_LABEL)
    window_reader = getattr(tab, "window", None)
    window = window_reader() if callable(window_reader) else None
    set_window_title = getattr(window, "setWindowTitle", None)
    if callable(set_window_title):
        set_window_title(PANEL_LABEL)
    _focus_panel_tab(desktop, tab)
    return tab


def format_device_status(
    requested: direct_ipr.DirectGpuDevice | None,
    state: direct_ipr.DirectIprState,
) -> str:
    """Present renderer identity without leaking the internal device token into artist UI."""
    requested_label = requested.label if requested is not None else "not selected"
    if not state.active_device_type or not state.active_device_description:
        return f"Requested: {requested_label} | Active: not started"
    matches = bool(
        requested is not None
        and state.active_device_type.strip().upper() == requested.backend.strip().upper()
        and state.active_device_id == requested.device_id
    )
    active_label = (
        f"{state.active_device_type.strip().upper()} | "
        f"{state.active_device_description.strip()}"
    )
    return (
        f"Requested: {requested_label} | Active: {active_label} | "
        f"{'MATCH' if matches else 'MISMATCH'}"
    )


def _node_type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _parm_string(node: Any, name: str) -> str:
    parm = node.parm(name) if node is not None else None
    if parm is None:
        return ""
    reader = getattr(parm, "evalAsString", None)
    if callable(reader):
        return str(reader()).strip()
    reader = getattr(parm, "eval", None)
    return str(reader()).strip() if callable(reader) else ""


def _parm_value(node: Any, name: str, default: Any) -> Any:
    parm = node.parm(name) if node is not None else None
    if parm is None and node is not None:
        tuple_reader = getattr(node, "parmTuple", None)
        parm = tuple_reader(name) if callable(tuple_reader) else None
    reader = getattr(parm, "eval", None)
    if not callable(reader):
        return default
    try:
        return reader()
    except Exception:
        return default


def _set_parm(node: Any, name: str, value: Any) -> None:
    parm = node.parm(name) if node is not None else None
    if parm is None and node is not None:
        tuple_reader = getattr(node, "parmTuple", None)
        parm = tuple_reader(name) if callable(tuple_reader) else None
    setter = getattr(parm, "set", None)
    if not callable(setter):
        raise direct_ipr.DirectIprError(f"Cycles control is unavailable: {name}")
    current = _parm_value(node, name, object())
    if current != value:
        setter(value)


def _setup_for_binding(hou: Any, binding: direct_ipr.DirectIprBinding) -> Any:
    obj = hou.node("/obj")
    children = tuple(obj.children()) if obj is not None else ()
    setups = tuple(
        child
        for child in children
        if _node_type_name(child) == direct_ipr.DIRECT_SETUP_TYPE
        and _parm_string(child, "direct_rop_path") == binding.path
    )
    if len(setups) != 1:
        raise direct_ipr.DirectIprError(
            f"Cycles IPR requires one Render Setup for {binding.path}; found {len(setups)}"
        )
    return setups[0]


def read_monitor_snapshot(
    *, hou_module: Any | None = None, refresh_renderer: bool = False,
    rop_path: str | None = None
) -> DirectIprMonitorSnapshot:
    """Read renderer-owned state; refresh only for an explicit artist request."""
    hou = _hou(hou_module)
    binding = direct_ipr.resolve_direct_ipr_rop(hou, rop_path)
    setup = _setup_for_binding(hou, binding)
    target_path = _parm_string(setup, "material_target_path")
    target = hou.node(target_path) if target_path else None
    if target is None or _node_type_name(target) != direct_ipr.DIRECT_TARGET_TYPE:
        raise direct_ipr.DirectIprError(
            f"Cycles Render Setup links an invalid Render Target: {target_path or 'not set'}"
        )
    camera_path = _parm_string(setup, "camera_path")
    camera = hou.node(camera_path) if camera_path else None
    if camera is None:
        raise direct_ipr.DirectIprError(
            f"Cycles Render Setup links an invalid camera: {camera_path or 'not set'}"
        )
    backend = _parm_string(setup, "requested_device_type").upper()
    device_id = _parm_string(setup, "requested_device_id")
    requested = (
        direct_ipr.DirectGpuDevice(backend, device_id, backend)
        if backend
        else None
    )
    reader = direct_ipr.refresh_ipr_state if refresh_renderer else direct_ipr.read_ipr_state
    state = reader(
        binding,
        requested_device_type=backend or None,
        requested_device_id=device_id or None,
    )
    return DirectIprMonitorSnapshot(
        setup_path=str(setup.path()),
        target_path=str(target.path()),
        output_path=binding.path,
        camera_path=str(camera.path()),
        requested_device=requested,
        state=state,
        samples=int(_parm_value(target, "cycles_samples", 1)),
        time_limit=float(_parm_value(target, "cycles_time_limit", 0.0)),
        use_adaptive_sampling=bool(
            _parm_value(target, "cycles_use_adaptive_sampling", False)
        ),
        adaptive_threshold=float(
            _parm_value(target, "cycles_adaptive_threshold", 0.01)
        ),
        adaptive_min_samples=int(
            _parm_value(target, "cycles_adaptive_min_samples", 0)
        ),
        max_bounces=int(_parm_value(target, "cycles_max_bounce", 8)),
        max_diffuse_bounces=int(_parm_value(target, "cycles_max_diffuse_bounce", 4)),
        max_glossy_bounces=int(_parm_value(target, "cycles_max_glossy_bounce", 4)),
        max_transmission_bounces=int(
            _parm_value(target, "cycles_max_transmission_bounce", 8)
        ),
        max_volume_bounces=int(_parm_value(target, "cycles_max_volume_bounce", 2)),
        transparent_max_bounces=int(
            _parm_value(target, "cycles_transparent_max_bounce", 8)
        ),
        use_denoise=bool(_parm_value(target, "cycles_use_denoise", False)),
        exposure=float(_parm_value(target, "cycles_exposure", 0.0)),
        transparent_background=bool(
            _parm_value(target, "cycles_transparent_background", False)
        ),
        use_depth_of_field=bool(_parm_value(setup, "use_depth_of_field", False)),
        focus_distance=float(_parm_value(camera, "focus", 1.0)),
        focal_length=float(_parm_value(camera, "focal", 50.0)),
        sensor_aperture=float(_parm_value(camera, "aperture", 41.4214)),
        fstop=float(_parm_value(camera, "fstop", 5.6)),
        resolution=tuple(int(value) for value in _parm_value(target, "resolution", (1280, 720))),
        output_file=_parm_string(hou.node(binding.path), "output"),
        exr_compression=_parm_string(target, "cycles_exr_compression") or "zip",
    )


def apply_live_quality(
    snapshot: DirectIprMonitorSnapshot,
    values: dict[str, Any],
    *,
    hou_module: Any | None = None,
) -> Any:
    """Write the authoritative Render Target and update the active native IPR once."""
    hou = _hou(hou_module)
    target = hou.node(snapshot.target_path)
    if target is None or _node_type_name(target) != direct_ipr.DIRECT_TARGET_TYPE:
        raise direct_ipr.DirectIprError("The linked Cycles Render Target is unavailable")
    for name, value in values.items():
        _set_parm(target, name, value)
    from . import direct_hdas

    return direct_hdas.apply_target_to_linked_rop(target, hou_module=hou)


def apply_camera_controls(
    snapshot: DirectIprMonitorSnapshot,
    *,
    use_depth_of_field: bool,
    focus_distance: float,
    focal_length: float,
    sensor_aperture: float,
    fstop: float,
    hou_module: Any | None = None,
) -> Any:
    """Write ordinary Houdini camera controls and update the active native IPR once."""
    if focus_distance <= 0.0:
        raise direct_ipr.DirectIprError("Focus distance must be greater than zero")
    if fstop <= 0.0:
        raise direct_ipr.DirectIprError("F-stop must be greater than zero")
    if focal_length <= 0.0 or sensor_aperture <= 0.0:
        raise direct_ipr.DirectIprError("Camera focal length and sensor width must be positive")
    hou = _hou(hou_module)
    setup = hou.node(snapshot.setup_path)
    camera = hou.node(snapshot.camera_path)
    if setup is None or camera is None:
        raise direct_ipr.DirectIprError("The linked Cycles setup or camera is unavailable")
    _set_parm(setup, "use_depth_of_field", bool(use_depth_of_field))
    _set_parm(camera, "focus", float(focus_distance))
    _set_parm(camera, "focal", float(focal_length))
    _set_parm(camera, "aperture", float(sensor_aperture))
    _set_parm(camera, "fstop", float(fstop))
    from . import direct_hdas

    return direct_hdas.apply_setup_ipr_update(setup, "camera", hou_module=hou)


def apply_output_controls(
    snapshot: DirectIprMonitorSnapshot,
    *,
    resolution: tuple[int, int],
    output_file: str,
    exr_compression: str,
    hou_module: Any | None = None,
) -> Any:
    if any(int(value) < 1 for value in resolution):
        raise direct_ipr.DirectIprError("Output resolution must contain two positive values")
    if not output_file.strip():
        raise direct_ipr.DirectIprError("Output EXR path cannot be blank")
    hou = _hou(hou_module)
    target = hou.node(snapshot.target_path)
    rop = hou.node(snapshot.output_path)
    if target is None or rop is None:
        raise direct_ipr.DirectIprError("The linked Cycles Render Target or Output is unavailable")
    _set_parm(target, "resolution", tuple(int(value) for value in resolution))
    _set_parm(target, "cycles_exr_compression", exr_compression.strip().lower())
    _set_parm(rop, "output", output_file.strip())
    from . import direct_hdas

    return direct_hdas.apply_target_to_linked_rop(target, hou_module=hou)


def create_direct_ipr_panel_widget() -> Any:
    QtCore = _qt_core()
    QtWidgets = _qt_widgets()

    class DirectIprPanel(QtWidgets.QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.setObjectName(PANEL_OBJECT_NAME)
            self._snapshot: DirectIprMonitorSnapshot | None = None
            self._binding: direct_ipr.DirectIprBinding | None = None
            self._binding_lost = False
            self._invalidated_selection: tuple[str, ...] | None = None
            self._watched_node = None
            self._node_delete_callback = None
            self._syncing = False
            self._status_badge = QtWidgets.QLabel("CYCLES VIEWPORT OFF")
            self._status_badge.setAlignment(QtCore.Qt.AlignCenter)
            self._device = QtWidgets.QLabel()
            self._device.setWordWrap(True)
            self._message = QtWidgets.QLabel()
            self._message.setWordWrap(True)
            outer = QtWidgets.QVBoxLayout(self)
            outer.setContentsMargins(8, 8, 8, 8)
            outer.setSpacing(6)
            self._status_badge.setFixedHeight(32)
            outer.addWidget(self._status_badge)

            lifecycle = QtWidgets.QHBoxLayout()
            self._toggle = QtWidgets.QPushButton("Start Cycles IPR")
            self._toggle.clicked.connect(lambda _checked=False: self._run_toggle())
            self._pause = QtWidgets.QPushButton("Pause")
            self._pause.clicked.connect(lambda _checked=False: self._run_pause_resume())
            self._restart = QtWidgets.QPushButton("Restart")
            self._restart.clicked.connect(lambda _checked=False: self._run_ipr("restart"))
            self._toggle.setObjectName(LIFECYCLE_BUTTON_OBJECT_NAMES["toggle"])
            self._pause.setObjectName(LIFECYCLE_BUTTON_OBJECT_NAMES["pause_resume"])
            self._restart.setObjectName(LIFECYCLE_BUTTON_OBJECT_NAMES["restart"])
            for button in (self._toggle, self._pause, self._restart):
                lifecycle.addWidget(button)
            outer.addLayout(lifecycle)

            self._tabs = QtWidgets.QTabWidget()
            outer.addWidget(self._tabs, 1)

            viewport_tab = QtWidgets.QWidget()
            viewport_layout = QtWidgets.QVBoxLayout(viewport_tab)

            device_group = QtWidgets.QGroupBox("Renderer")
            device_layout = QtWidgets.QFormLayout(device_group)
            self._backend = QtWidgets.QComboBox()
            self._backend.addItems(("OptiX", "CUDA"))
            use_gpu = QtWidgets.QPushButton("Apply GPU")
            use_gpu.clicked.connect(lambda _checked=False: self._apply_device())
            device_layout.addRow("GPU API", self._backend)
            device_layout.addRow(use_gpu)
            device_layout.addRow("Active", self._device)
            self._aov = QtWidgets.QComboBox()
            self._aov.addItems(direct_ipr.DIRECT_IPR_AOVS)
            self._aov.currentTextChanged.connect(self._apply_aov)
            device_layout.addRow("Viewport AOV", self._aov)
            viewport_layout.addWidget(device_group)

            quality_group = QtWidgets.QGroupBox("Live Quality")
            quality_layout = QtWidgets.QFormLayout(quality_group)
            self._quality: dict[str, Any] = {}
            samples = QtWidgets.QSpinBox()
            samples.setRange(1, 16384)
            samples.setMaximumWidth(96)
            self._quality["cycles_samples"] = samples
            quality_layout.addRow("Samples", samples)
            self._time_limit = QtWidgets.QDoubleSpinBox()
            self._time_limit.setRange(0.0, 31536000.0)
            self._time_limit.setDecimals(1)
            self._time_limit.setSuffix(" s")
            quality_layout.addRow("Time limit (0 = off)", self._time_limit)
            self._adaptive = QtWidgets.QCheckBox("Adaptive sampling")
            quality_layout.addRow(self._adaptive)
            self._adaptive_threshold = QtWidgets.QDoubleSpinBox()
            self._adaptive_threshold.setRange(0.0001, 1.0)
            self._adaptive_threshold.setDecimals(4)
            quality_layout.addRow("Noise threshold", self._adaptive_threshold)
            self._adaptive_min_samples = QtWidgets.QSpinBox()
            self._adaptive_min_samples.setRange(0, 16384)
            quality_layout.addRow("Minimum samples (0 = auto)", self._adaptive_min_samples)
            self._adaptive_threshold.setEnabled(False)
            self._adaptive_min_samples.setEnabled(False)
            self._adaptive.toggled.connect(self._adaptive_threshold.setEnabled)
            self._adaptive.toggled.connect(self._adaptive_min_samples.setEnabled)
            self._denoise = QtWidgets.QCheckBox("Denoise beauty (OptiX)")
            self._backend.currentTextChanged.connect(
                lambda value: self._denoise.setEnabled(value == "OptiX")
            )
            quality_layout.addRow(self._denoise)
            self._exposure = QtWidgets.QDoubleSpinBox()
            self._exposure.setRange(-16.0, 16.0)
            self._exposure.setDecimals(2)
            quality_layout.addRow("Exposure (stops)", self._exposure)
            self._transparent = QtWidgets.QCheckBox("Transparent background")
            quality_layout.addRow(self._transparent)
            apply_quality = QtWidgets.QPushButton("Apply Live")
            apply_quality.clicked.connect(lambda _checked=False: self._apply_quality())
            quality_layout.addRow(apply_quality)
            viewport_layout.addWidget(quality_group)
            viewport_layout.addStretch(1)
            self._tabs.addTab(viewport_tab, "Viewport")

            paths_tab = QtWidgets.QWidget()
            paths_layout = QtWidgets.QFormLayout(paths_tab)
            path_specs = (
                ("cycles_max_bounce", "Total", 0, 1024),
                ("cycles_max_diffuse_bounce", "Diffuse", 0, 1024),
                ("cycles_max_glossy_bounce", "Glossy", 0, 1024),
                ("cycles_max_transmission_bounce", "Transmission", 0, 1024),
                ("cycles_max_volume_bounce", "Volume", 0, 1024),
                ("cycles_transparent_max_bounce", "Transparent", 0, 1024),
            )
            for name, label, minimum, maximum in path_specs:
                field = QtWidgets.QSpinBox()
                field.setRange(minimum, maximum)
                field.setMaximumWidth(96)
                self._quality[name] = field
                paths_layout.addRow(label, field)
            apply_paths = QtWidgets.QPushButton("Apply Light Paths Live")
            apply_paths.clicked.connect(lambda _checked=False: self._apply_quality())
            paths_layout.addRow(apply_paths)
            self._tabs.addTab(paths_tab, "Light Paths")

            camera_tab = QtWidgets.QWidget()
            camera_layout = QtWidgets.QFormLayout(camera_tab)
            self._dof = QtWidgets.QCheckBox("Enable depth of field")
            camera_layout.addRow(self._dof)
            self._focus = QtWidgets.QDoubleSpinBox()
            self._focus.setRange(0.001, 1000000.0)
            self._focus.setDecimals(3)
            camera_layout.addRow("Focus distance", self._focus)
            self._focal = QtWidgets.QDoubleSpinBox()
            self._focal.setRange(1.0, 1000.0)
            self._focal.setDecimals(2)
            camera_layout.addRow("Focal length (mm)", self._focal)
            self._aperture = QtWidgets.QDoubleSpinBox()
            self._aperture.setRange(1.0, 200.0)
            self._aperture.setDecimals(3)
            camera_layout.addRow("Sensor width (mm)", self._aperture)
            self._fstop = QtWidgets.QDoubleSpinBox()
            self._fstop.setRange(0.01, 128.0)
            self._fstop.setDecimals(2)
            camera_layout.addRow("F-stop", self._fstop)
            apply_camera = QtWidgets.QPushButton("Apply Camera Live")
            apply_camera.clicked.connect(lambda _checked=False: self._apply_camera())
            camera_layout.addRow(apply_camera)
            self._tabs.addTab(camera_tab, "Camera")

            output_tab = QtWidgets.QWidget()
            output_layout = QtWidgets.QFormLayout(output_tab)
            self._resolution_x = QtWidgets.QSpinBox()
            self._resolution_y = QtWidgets.QSpinBox()
            for field in (self._resolution_x, self._resolution_y):
                field.setRange(1, 32768)
            resolution_row = QtWidgets.QHBoxLayout()
            resolution_row.addWidget(self._resolution_x)
            resolution_row.addWidget(self._resolution_y)
            output_layout.addRow("Resolution", resolution_row)
            self._output_file = QtWidgets.QLineEdit()
            output_layout.addRow("Output EXR", self._output_file)
            self._compression = QtWidgets.QComboBox()
            self._compression.addItems(("zip", "piz", "dwab", "none"))
            output_layout.addRow("Compression", self._compression)
            apply_output = QtWidgets.QPushButton("Apply Output")
            apply_output.clicked.connect(lambda _checked=False: self._apply_output())
            output_layout.addRow(apply_output)
            render_frame = QtWidgets.QPushButton("Render Current Frame")
            render_frame.clicked.connect(lambda _checked=False: self._render_frame())
            output_layout.addRow(render_frame)
            self._tabs.addTab(output_tab, "Output")

            navigation = QtWidgets.QHBoxLayout()
            select_setup = QtWidgets.QPushButton("Select Render Setup")
            select_setup.clicked.connect(
                lambda _checked=False: self._select_snapshot_path("setup")
            )
            select_target = QtWidgets.QPushButton("Select Render Target")
            select_target.clicked.connect(
                lambda _checked=False: self._select_snapshot_path("target")
            )
            select_output = QtWidgets.QPushButton("Select Output")
            select_output.clicked.connect(
                lambda _checked=False: self._select_snapshot_path("output")
            )
            navigation.addWidget(select_setup)
            navigation.addWidget(select_target)
            navigation.addWidget(select_output)
            outer.addLayout(navigation)
            outer.addWidget(self._message)
            self.refresh()
            self._status_timer = QtCore.QTimer(self)
            self._status_timer.setInterval(1000)
            self._status_timer.timeout.connect(self.refresh)
            self._status_timer.start()
            self.destroyed.connect(lambda *_args: self._detach_binding())

        def _select_snapshot_path(self, role: str) -> None:
            if self._snapshot is None:
                try:
                    if self._binding is None:
                        raise direct_ipr.DirectIprError("Select a Cycles Render Setup or ROP to bind this panel")
                    binding = direct_ipr.retain_direct_ipr_binding(_hou(None), self._binding)
                    setup = _setup_for_binding(_hou(None), binding)
                    path = {"setup": str(setup.path()), "output": binding.path,
                            "target": _parm_string(setup, "material_target_path")}[role]
                    node = _hou(None).node(path) if path else None
                    if node is None:
                        raise direct_ipr.DirectIprError("Render Target is missing; select the surviving Setup and repair its Target link")
                    node.setCurrent(True, clear_all_selected=True)
                except Exception as exc:
                    self._message.setText(str(exc))
                return
            path = {
                "setup": self._snapshot.setup_path,
                "target": self._snapshot.target_path,
                "output": self._snapshot.output_path,
            }[role]
            node = _hou(None).node(path)
            if node is None:
                self._message.setText(f"Cycles node is unavailable: {path}")
                return
            setter = getattr(node, "setCurrent", None)
            if callable(setter):
                setter(True, clear_all_selected=True)
            else:
                selector = getattr(node, "setSelected", None)
                if callable(selector):
                    selector(True, clear_all_selected=True)

        def _run_ipr(self, action: str) -> None:
            if action == "cancel" and self._binding is not None:
                try:
                    binding = direct_ipr.retain_direct_ipr_binding(_hou(None), self._binding)
                    direct_ipr.run_ipr_action(binding, "cancel")
                    self.refresh(force=True)
                except Exception as exc:
                    self._message.setText(str(exc))
                return
            if self._snapshot is None:
                # The button stays visible, so say why it did nothing.
                self._message.setText(
                    "No Cycles Render Setup to view yet. Choose Cycles > Open IPR, "
                    "or select a Cycles Render Setup."
                )
                return
            try:
                from . import direct_hdas

                setup = _hou(None).node(self._snapshot.setup_path)
                direct_hdas.run_setup_ipr_action(setup, action, hou_module=_hou(None))
                self.refresh(force=True)
            except Exception as exc:
                self._message.setText(str(exc))

        def _run_toggle(self) -> None:
            state = self._snapshot.state.state.lower() if self._snapshot else ""
            if self._snapshot is None and self._binding is not None:
                try:
                    binding = direct_ipr.retain_direct_ipr_binding(_hou(None), self._binding)
                    state = direct_ipr.read_ipr_state(binding).state.lower()
                except direct_ipr.DirectIprError as exc:
                    self._message.setText(str(exc))
                    return
            self._run_ipr(ipr_toggle_action(state))

        def _run_pause_resume(self) -> None:
            state = self._snapshot.state.state.lower() if self._snapshot else ""
            self._run_ipr("resume" if state == "paused" else "pause")

        def _apply_device(self) -> None:
            if self._snapshot is None:
                return
            try:
                from . import direct_hdas

                hou = _hou(None)
                setup = hou.node(self._snapshot.setup_path)
                if self._backend.currentText().upper() == "CUDA" and self._denoise.isChecked():
                    target = hou.node(self._snapshot.target_path)
                    _set_parm(target, "cycles_use_denoise", False)
                    self._denoise.setChecked(False)
                direct_hdas.select_best_gpu(
                    setup,
                    backend=self._backend.currentText(),
                    hou_module=hou,
                    link_output=True,
                )
                if self._snapshot.state.state.lower() in {"running", "rendering", "paused"}:
                    direct_hdas.run_setup_ipr_action(setup, "restart", hou_module=hou)
                self.refresh(force=True)
            except Exception as exc:
                self._message.setText(str(exc))

        def _apply_aov(self, value: str) -> None:
            if self._syncing or self._snapshot is None:
                return
            try:
                hou = _hou(None)
                binding = direct_ipr.resolve_direct_ipr_rop(hou, self._snapshot.output_path)
                direct_ipr.set_display_aov(binding, value, hou_module=hou)
                from . import direct_hdas

                setup = hou.node(self._snapshot.setup_path)
                direct_hdas.apply_setup_ipr_update(setup, "passes", hou_module=hou)
                self.refresh(force=True)
            except Exception as exc:
                self._message.setText(str(exc))

        def _apply_quality(self) -> None:
            if self._syncing or self._snapshot is None:
                return
            try:
                values = {name: field.value() for name, field in self._quality.items()}
                values.update(
                    cycles_time_limit=self._time_limit.value(),
                    cycles_use_adaptive_sampling=self._adaptive.isChecked(),
                    cycles_adaptive_threshold=self._adaptive_threshold.value(),
                    cycles_adaptive_min_samples=self._adaptive_min_samples.value(),
                    cycles_use_denoise=self._denoise.isChecked(),
                    cycles_exposure=self._exposure.value(),
                    cycles_transparent_background=self._transparent.isChecked(),
                )
                apply_live_quality(self._snapshot, values, hou_module=_hou(None))
                self.refresh(force=True)
            except Exception as exc:
                self._message.setText(str(exc))

        def _apply_camera(self) -> None:
            if self._snapshot is None:
                return
            try:
                apply_camera_controls(
                    self._snapshot,
                    use_depth_of_field=self._dof.isChecked(),
                    focus_distance=self._focus.value(),
                    focal_length=self._focal.value(),
                    sensor_aperture=self._aperture.value(),
                    fstop=self._fstop.value(),
                    hou_module=_hou(None),
                )
                self.refresh(force=True)
            except Exception as exc:
                self._message.setText(str(exc))

        def _apply_output(self) -> None:
            if self._snapshot is None:
                return
            try:
                apply_output_controls(
                    self._snapshot,
                    resolution=(self._resolution_x.value(), self._resolution_y.value()),
                    output_file=self._output_file.text(),
                    exr_compression=self._compression.currentText(),
                    hou_module=_hou(None),
                )
                self.refresh(force=True)
            except Exception as exc:
                self._message.setText(str(exc))

        def _render_frame(self) -> None:
            if self._snapshot is None:
                return
            try:
                from . import direct_hdas

                setup = _hou(None).node(self._snapshot.setup_path)
                direct_hdas.render_setup_current_frame(setup, hou_module=_hou(None))
                self.refresh(force=True)
            except Exception as exc:
                self._message.setText(str(exc))

        def _sync_controls(self, snapshot: DirectIprMonitorSnapshot) -> None:
            self._syncing = True
            try:
                backend = snapshot.requested_device.backend if snapshot.requested_device else "OPTIX"
                self._backend.setCurrentText("OptiX" if backend == "OPTIX" else "CUDA")
                values = {
                    "cycles_samples": snapshot.samples,
                    "cycles_max_bounce": snapshot.max_bounces,
                    "cycles_max_diffuse_bounce": snapshot.max_diffuse_bounces,
                    "cycles_max_glossy_bounce": snapshot.max_glossy_bounces,
                    "cycles_max_transmission_bounce": snapshot.max_transmission_bounces,
                    "cycles_max_volume_bounce": snapshot.max_volume_bounces,
                    "cycles_transparent_max_bounce": snapshot.transparent_max_bounces,
                }
                for name, value in values.items():
                    field = self._quality[name]
                    if not field.hasFocus():
                        field.setValue(value)
                if not self._time_limit.hasFocus():
                    self._time_limit.setValue(snapshot.time_limit)
                if not self._adaptive.hasFocus():
                    self._adaptive.setChecked(snapshot.use_adaptive_sampling)
                if not self._adaptive_threshold.hasFocus():
                    self._adaptive_threshold.setValue(snapshot.adaptive_threshold)
                if not self._adaptive_min_samples.hasFocus():
                    self._adaptive_min_samples.setValue(snapshot.adaptive_min_samples)
                if not self._dof.hasFocus():
                    self._dof.setChecked(snapshot.use_depth_of_field)
                if not self._focus.hasFocus():
                    self._focus.setValue(snapshot.focus_distance)
                if not self._focal.hasFocus():
                    self._focal.setValue(snapshot.focal_length)
                if not self._aperture.hasFocus():
                    self._aperture.setValue(snapshot.sensor_aperture)
                if not self._fstop.hasFocus():
                    self._fstop.setValue(snapshot.fstop)
                if not self._denoise.hasFocus():
                    self._denoise.setChecked(snapshot.use_denoise)
                self._denoise.setEnabled(backend == "OPTIX")
                if not self._exposure.hasFocus():
                    self._exposure.setValue(snapshot.exposure)
                if not self._transparent.hasFocus():
                    self._transparent.setChecked(snapshot.transparent_background)
                if not self._resolution_x.hasFocus():
                    self._resolution_x.setValue(snapshot.resolution[0])
                if not self._resolution_y.hasFocus():
                    self._resolution_y.setValue(snapshot.resolution[1])
                if not self._output_file.hasFocus():
                    self._output_file.setText(snapshot.output_file)
                self._compression.setCurrentText(snapshot.exr_compression)
                self._aov.setCurrentText(snapshot.state.display_aov)
            finally:
                self._syncing = False

        def _invalidate_binding(self) -> None:
            self._binding_lost = True
            self._invalidated_selection = tuple(n.path() for n in _hou(None).selectedNodes())
            self._binding = None
            self._snapshot = None

        def _watch_binding_lifetime(self, binding: direct_ipr.DirectIprBinding) -> None:
            if self._watched_node is binding.node:
                return
            hou = _hou(None)
            event = hou.nodeEventType.BeingDeleted
            if self._watched_node is not None and self._node_delete_callback is not None:
                try:
                    self._watched_node.removeEventCallback((event,), self._node_delete_callback)
                except Exception:
                    pass  # A previously deleted node is already detached.
            def deleted(*_args: Any, **_kwargs: Any) -> None:
                self._invalidate_binding()
                self._watched_node = None
                self._node_delete_callback = None
            binding.node.addEventCallback((event,), deleted)
            self._watched_node = binding.node
            self._node_delete_callback = deleted

        def _detach_binding(self) -> None:
            if self._binding is not None:
                self._invalidate_binding()
            if self._watched_node is not None and self._node_delete_callback is not None:
                try:
                    self._watched_node.removeEventCallback(
                        (_hou(None).nodeEventType.BeingDeleted,), self._node_delete_callback
                    )
                except Exception:
                    pass
            self._watched_node = None
            self._node_delete_callback = None
            self._binding = None
            self._snapshot = None

        def closeEvent(self, event: Any) -> None:
            self._status_timer.stop()
            self._detach_binding()
            super().closeEvent(event)

        def showEvent(self, event: Any) -> None:
            super().showEvent(event)
            self.refresh()
            if hasattr(self, "_status_timer"):
                self._status_timer.start()

        def refresh(self, force: bool = False) -> None:
            try:
                if self._binding is not None:
                    try:
                        self._binding = direct_ipr.retain_direct_ipr_binding(_hou(None), self._binding)
                    except direct_ipr.DirectIprError:
                        self._invalidate_binding()
                if self._invalidated_selection is not None:
                    current_selection = tuple(n.path() for n in _hou(None).selectedNodes())
                    if current_selection != self._invalidated_selection:
                        self._invalidated_selection = None
                binding = direct_ipr.resolve_direct_ipr_rop(
                    _hou(None), previous_rop_path=self._binding.path if self._binding else None,
                    allow_fallback=not self._binding_lost,
                    blocked_selection_paths=self._invalidated_selection,
                )
                self._watch_binding_lifetime(binding)
                self._binding_lost = False
                self._binding = binding
                self._snapshot = read_monitor_snapshot(
                    hou_module=_hou(None), refresh_renderer=bool(force), rop_path=binding.path
                )
                self._tabs.setEnabled(True)
                state = self._snapshot.state
                requested = self._snapshot.requested_device
                self._device.setText(format_device_status(requested, state))
                active = state.state.lower() in {"running", "rendering", "starting", "paused"}
                failed = bool(state.error)
                self._status_badge.setText(
                    "CYCLES VIEWPORT FAILED"
                    if failed
                    else ("CYCLES VIEWPORT ACTIVE" if active else "CYCLES VIEWPORT OFF")
                )
                color = "#a83434" if failed else ("#2b7d45" if active else "#555555")
                self._status_badge.setStyleSheet(
                    f"font-weight: 700; padding: 7px; color: white; background: {color};"
                )
                self._toggle.setText("Stop Cycles IPR" if active else "Start Cycles IPR")
                self._pause.setText("Resume" if state.state.lower() == "paused" else "Pause")
                self._pause.setEnabled(active)
                self._restart.setEnabled(active)
                self._sync_controls(self._snapshot)
                details = (
                    f"{state.status or state.state} | session {state.session_id or '-'} | "
                    f"updates {state.update_count} | restarts {state.restart_count}"
                )
                self._message.setText(state.error or details)
            except direct_ipr.DirectIprError as exc:
                self._snapshot = None
                self._tabs.setEnabled(False)
                self._pause.setEnabled(False)
                self._restart.setEnabled(False)
                if self._binding is not None:
                    try:
                        binding = direct_ipr.retain_direct_ipr_binding(_hou(None), self._binding)
                        state = direct_ipr.read_ipr_state(binding)
                        active = ipr_toggle_action(state.state) == "cancel"
                        self._toggle.setText("Stop Cycles IPR" if active else "Start Cycles IPR")
                        self._device.setText(format_device_status(None, state))
                        self._status_badge.setText("CYCLES IPR: AUTHORING LINKS UNAVAILABLE")
                        self._message.setText(str(exc) + "; repair links or stop the tracked session")
                        return
                    except direct_ipr.DirectIprError:
                        self._binding = None
                self._device.setText("No active renderer")
                self._status_badge.setText("CYCLES VIEWPORT UNAVAILABLE")
                self._status_badge.setStyleSheet(
                    "font-weight: 700; padding: 7px; color: white; background: #a83434;"
                )
                self._message.setText(str(exc))

    return DirectIprPanel()


def create_ipr_panel_widget() -> Any:
    """Keep the registered Python Panel factory stable while serving direct IPR."""
    return create_direct_ipr_panel_widget()
