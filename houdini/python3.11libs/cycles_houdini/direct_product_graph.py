"""Direct Houdini product-graph contract with no Solaris or USD dependency."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any


SETUP_TYPE = "cycles::render_setup::3.0"
TARGET_TYPE = "cycles::render_target::2.0"
OUTPUT_TYPE = "cycles::rop::2.0"
BACKEND = "direct"
# Keep the first two menu positions compatible with saved Direct HIP files.
DIRECT_DEVICE_BACKENDS = ("CUDA", "OPTIX", "HIP", "HIPRT", "METAL", "ONEAPI", "CPU")
GPU_BACKEND_PREFERENCE = ("OPTIX", "CUDA", "HIPRT", "HIP", "METAL", "ONEAPI")
MIGRATION_ACTION = "Migrate to Direct Cycles"
LEGACY_SETUP_TYPE = "cycles::render_setup::2.0"

_TARGET_KEY = "cycles_direct_render_target"
_OUTPUT_KEY = "cycles_direct_render_output"
_BACKEND_KEY = "cycles_render_backend"
_MIGRATION_KEY = "cycles_direct_migration"
_LEGACY_TARGET_KEY = "cycles_product_render_target"
_LEGACY_OUTPUT_KEY = "cycles_product_render_output"


class DirectProductGraphError(RuntimeError):
    """A direct Cycles product graph is missing or has an incompatible type."""


def _validate_path(value: str, context: str) -> None:
    if not isinstance(value, str) or not value.startswith(f"/{context}/"):
        raise ValueError(
            f"Expected an absolute Houdini path below /{context}: {value!r}"
        )


@dataclass(frozen=True)
class DirectProductPaths:
    object_setup: str
    render_target: str
    render_output: str

    def __post_init__(self) -> None:
        for value, context in (
            (self.object_setup, "obj"),
            (self.render_target, "mat"),
            (self.render_output, "out"),
        ):
            _validate_path(value, context)


@dataclass(frozen=True)
class DirectDeviceSelection:
    backend: str
    device_id: str

    def __post_init__(self) -> None:
        normalized = str(self.backend).strip().upper()
        if normalized not in DIRECT_DEVICE_BACKENDS:
            raise ValueError(f"Unsupported Direct Cycles device backend: {self.backend!r}")
        if not isinstance(self.device_id, str) or not self.device_id.strip():
            raise ValueError("Direct Cycles rendering requires an explicit device id")
        object.__setattr__(self, "backend", normalized)
        object.__setattr__(self, "device_id", self.device_id.strip())


@dataclass(frozen=True)
class DirectProductGraphResult:
    paths: DirectProductPaths
    backend: str = BACKEND


@dataclass(frozen=True)
class DirectMigrationRequest:
    source_setup: str
    source_type: str
    target_paths: DirectProductPaths
    user_confirmed: bool
    undo_group: str
    device: DirectDeviceSelection | None = None

    def __post_init__(self) -> None:
        _validate_path(self.source_setup, "obj")
        if self.source_type != LEGACY_SETUP_TYPE:
            raise ValueError(
                f"Direct Cycles migration requires legacy source type {LEGACY_SETUP_TYPE}"
            )
        if not self.user_confirmed:
            raise ValueError("Direct Cycles migration requires explicit user confirmation")
        if not isinstance(self.undo_group, str) or not self.undo_group.strip():
            raise ValueError("Direct Cycles migration requires an undo group")
        if not isinstance(self.device, DirectDeviceSelection):
            raise TypeError(
                "Direct Cycles migration requires an explicit renderer-discovered device"
            )


@dataclass(frozen=True)
class DirectMigrationPlan:
    source_setup: str
    source_type: str
    target_paths: DirectProductPaths
    action_label: str
    undo_group: str
    device: DirectDeviceSelection


@dataclass(frozen=True)
class LegacyNodeSnapshot:
    """Stable, read-only evidence that legacy OBJ and /stage nodes were untouched."""

    path: str
    type_name: str
    user_data: tuple[tuple[str, str], ...]
    parms: tuple[tuple[str, str], ...]
    input_connections: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class LegacyGraphSnapshot:
    nodes: tuple[LegacyNodeSnapshot, ...]


@dataclass(frozen=True)
class DirectMigrationPreview:
    """Validated migration intent and the pre-apply legacy state."""

    plan: DirectMigrationPlan
    legacy_snapshot: LegacyGraphSnapshot


def plan_direct_migration(request: DirectMigrationRequest) -> DirectMigrationPlan:
    """Return an explicit undo transaction plan without mutating the scene."""
    return DirectMigrationPlan(
        source_setup=request.source_setup,
        source_type=request.source_type,
        target_paths=request.target_paths,
        action_label=MIGRATION_ACTION,
        undo_group=request.undo_group.strip(),
        device=request.device,
    )


def _node_type(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _require_node(hou_module: Any, path: str, type_name: str) -> Any:
    node = hou_module.node(path)
    if node is None:
        raise DirectProductGraphError(
            f"Required direct Cycles product node is missing: {path}"
        )
    actual = _node_type(node)
    if actual != type_name:
        raise DirectProductGraphError(
            f"Direct Cycles product node {path} has type {actual!r}; "
            f"expected {type_name!r}"
        )
    return node


def _value_text(value: Any) -> str:
    return repr(value)


def _parm_value(parm: Any) -> str:
    reader = getattr(parm, "unexpandedString", None)
    try:
        if callable(reader):
            try:
                value = reader()
            except Exception:
                # Houdini exposes unexpandedString() on every hou.Parm, but it
                # raises for numeric, toggle, and menu parameters. Those values
                # are still safe to snapshot through eval(); string parameters
                # retain their unexpanded text through the preferred path above.
                value = parm.eval()
        else:
            value = parm.eval()
    except Exception as error:
        raise DirectProductGraphError(
            f"Cannot safely snapshot legacy parameter {parm.name()!r}: {error}"
        ) from error
    return _value_text(value)


def _connection_snapshot(node: Any) -> tuple[tuple[str, str, str], ...]:
    reader = getattr(node, "inputConnections", None)
    if not callable(reader):
        return ()
    entries: list[tuple[str, str, str]] = []
    for connection in reader() or ():
        try:
            entries.append(
                (
                    str(connection.inputName()),
                    str(connection.outputNode().path()),
                    str(connection.outputName()),
                )
            )
        except Exception as error:
            raise DirectProductGraphError(
                f"Cannot safely snapshot legacy connection on {node.path()}: {error}"
            ) from error
    return tuple(sorted(entries))


def _node_snapshot(node: Any) -> LegacyNodeSnapshot:
    data_reader = getattr(node, "userDataDict", None)
    user_data = data_reader() if callable(data_reader) else {}
    parms_reader = getattr(node, "parms", None)
    parms = parms_reader() if callable(parms_reader) else ()
    parm_values: list[tuple[str, str]] = []
    for parm in parms or ():
        name_reader = getattr(parm, "name", None)
        name = str(name_reader() if callable(name_reader) else "<unnamed>")
        parm_values.append((name, _parm_value(parm)))
    return LegacyNodeSnapshot(
        path=str(node.path()),
        type_name=_node_type(node),
        user_data=tuple(sorted((str(key), _value_text(value)) for key, value in (user_data or {}).items())),
        parms=tuple(sorted(parm_values)),
        input_connections=_connection_snapshot(node),
    )


def _descendants(node: Any) -> tuple[Any, ...]:
    reader = getattr(node, "allSubChildren", None)
    return tuple(reader() or ()) if callable(reader) else ()


def snapshot_legacy_graph(hou_module: Any, source_setup: str) -> LegacyGraphSnapshot:
    """Capture the legacy OBJ/MAT/OUT graph and every /stage node without mutation."""
    source = _require_node(hou_module, source_setup, LEGACY_SETUP_TYPE)
    nodes = [source, *_descendants(source)]
    for key in (_LEGACY_TARGET_KEY, _LEGACY_OUTPUT_KEY):
        linked_path = source.userData(key)
        linked = hou_module.node(linked_path) if linked_path else None
        if linked is not None:
            nodes.extend((linked, *_descendants(linked)))
    stage = hou_module.node("/stage")
    if stage is not None:
        nodes.extend((stage, *_descendants(stage)))
    by_path = {str(node.path()): node for node in nodes}
    return LegacyGraphSnapshot(
        tuple(_node_snapshot(by_path[path]) for path in sorted(by_path))
    )


def _parent_and_name(hou_module: Any, path: str) -> tuple[Any, str]:
    parent_path, name = path.rsplit("/", 1)
    parent = hou_module.node(parent_path or "/")
    if parent is None:
        raise DirectProductGraphError(
            f"Direct Cycles destination context is unavailable: {parent_path}"
        )
    if not name or parent.node(name) is not None:
        raise DirectProductGraphError(
            f"Direct Cycles destination already exists: {path}"
        )
    return parent, name


def _validate_direct_destinations(hou_module: Any, paths: DirectProductPaths) -> None:
    for path in (paths.object_setup, paths.render_target, paths.render_output):
        _parent_and_name(hou_module, path)


def preview_direct_migration(
    hou_module: Any, request: DirectMigrationRequest
) -> DirectMigrationPreview:
    """Validate opt-in migration fully before creating any direct node."""
    plan = plan_direct_migration(request)
    _require_node(hou_module, plan.source_setup, plan.source_type)
    _validate_direct_destinations(hou_module, plan.target_paths)
    return DirectMigrationPreview(
        plan=plan,
        legacy_snapshot=snapshot_legacy_graph(hou_module, plan.source_setup),
    )


def _set_parm(node: Any, name: str, value: str) -> None:
    parm = node.parm(name)
    if parm is not None:
        parm.set(value)


def _undo_labels(undos: Any) -> tuple[Any, ...]:
    reader = getattr(undos, "undoLabels", None)
    return tuple(reader() or ()) if callable(reader) else ()


def _assert_legacy_snapshot(
    hou_module: Any, source_setup: str, expected: LegacyGraphSnapshot
) -> None:
    if snapshot_legacy_graph(hou_module, source_setup) != expected:
        raise DirectProductGraphError(
            "Direct Cycles migration changed legacy nodes or /stage state"
        )


def apply_direct_migration(
    hou_module: Any, preview: DirectMigrationPreview
) -> DirectProductGraphResult:
    """Create a separate direct graph in one undo transaction after preview validation."""
    plan = preview.plan
    _require_node(hou_module, plan.source_setup, plan.source_type)
    _assert_legacy_snapshot(hou_module, plan.source_setup, preview.legacy_snapshot)
    _validate_direct_destinations(hou_module, plan.target_paths)
    undos = getattr(hou_module, "undos", None)
    group = getattr(undos, "group", None)
    perform_undo = getattr(undos, "performUndo", None)
    if not callable(group) or not callable(perform_undo):
        raise DirectProductGraphError("Direct Cycles migration requires Houdini undo support")
    undo_label = f"{plan.undo_group} [{uuid.uuid4().hex}]"
    labels_before = _undo_labels(undos)
    mutation_started = False
    try:
        with group(undo_label):
            mutation_started = True
            setup_parent, setup_name = _parent_and_name(hou_module, plan.target_paths.object_setup)
            target_parent, target_name = _parent_and_name(hou_module, plan.target_paths.render_target)
            output_parent, output_name = _parent_and_name(hou_module, plan.target_paths.render_output)
            setup = setup_parent.createNode(SETUP_TYPE, setup_name)
            target = target_parent.createNode(TARGET_TYPE, target_name)
            output_parent.createNode(OUTPUT_TYPE, output_name)
            _set_parm(setup, "requested_device_type", plan.device.backend)
            _set_parm(setup, "requested_device_id", plan.device.device_id)
            _set_parm(target, "cycles_device", plan.device.backend)
            _set_parm(target, "cycles_device_id", plan.device.device_id)
            result = ensure_direct_product_graph(hou_module, plan.target_paths)
            _assert_legacy_snapshot(hou_module, plan.source_setup, preview.legacy_snapshot)
            return result
    except Exception:
        labels = _undo_labels(undos)
        if mutation_started:
            if labels == labels_before or not labels or labels[0] != undo_label:
                raise DirectProductGraphError(
                    "Direct Cycles migration failed and its undo entry is not authoritative"
                )
            perform_undo()
        _assert_legacy_snapshot(hou_module, plan.source_setup, preview.legacy_snapshot)
        raise


def ensure_direct_product_graph(
    hou_module: Any, paths: DirectProductPaths
) -> DirectProductGraphResult:
    """Validate and link direct OBJ/MAT/OUT nodes without creating /stage state."""
    setup = _require_node(hou_module, paths.object_setup, SETUP_TYPE)
    _require_node(hou_module, paths.render_target, TARGET_TYPE)
    _require_node(hou_module, paths.render_output, OUTPUT_TYPE)
    if setup.userData(_MIGRATION_KEY) is not None:
        raise DirectProductGraphError(
            "Direct product setup must not contain an implicit migration marker"
        )

    for name, value in (
        (_TARGET_KEY, paths.render_target),
        (_OUTPUT_KEY, paths.render_output),
        (_BACKEND_KEY, BACKEND),
    ):
        setup.setUserData(name, value)
    return DirectProductGraphResult(paths=paths)
