"""Compact VOP material HDA backed by the native Cycles shader graph."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cycles_houdini.package_paths import houdini_root
from typing import Any
import uuid

from cycles_houdini import shader_nodes


HDA_TYPE_NAME = "cycles::quick_material_shader::1.0"
HDA_LABEL = "Cycles Quick Material Shader (VOP)"
HDA_FILE_NAME = "cycles_vop_quick_material.hda"
HDA_ICON = "Cycles_Material.svg"
HDA_NODE_NAME = "cycles_quick_material"
LEGACY_HDA_TYPE_NAME = "cycles::quick_material::1.0"
LEGACY_HDA_LABEL = "Cycles Quick Material (Legacy VOP - Deprecated)"
LEGACY_MIGRATION_ACTION = "Migrate legacy VOP Quick Material"

PRINCIPLED_NODE_NAME = "cycles_principled_surface"
OUTPUT_NODE_NAME = "cycles_material_output"
REQUIRED_NATIVE_CHILD_TYPES = (
    "cycles::principled_surface::1.0",
    "cycles::material_output::1.0",
)

_SCALAR_LINKS = (
    "metallic",
    "roughness",
    "ior",
    "alpha",
    "transmission_weight",
    "emission_strength",
)
_COLOR_LINKS = ("base_color", "emission_color")
REQUIRED_PROMOTED_CONTROLS = _COLOR_LINKS + _SCALAR_LINKS


@dataclass(frozen=True)
class LegacyVopQuickMaterialMigrationRequest:
    """An explicitly approved, undo-labelled legacy VOP migration request."""

    source_path: str
    source_type: str
    user_confirmed: bool
    undo_group: str

    def __post_init__(self) -> None:
        if not isinstance(self.source_path, str) or not self.source_path.startswith("/mat/"):
            raise ValueError(
                f"Expected an absolute Houdini material path below /mat: {self.source_path!r}"
            )
        if self.source_type != LEGACY_HDA_TYPE_NAME:
            raise ValueError(
                f"Quick Material migration requires legacy VOP source type {LEGACY_HDA_TYPE_NAME}"
            )
        if not self.user_confirmed:
            raise ValueError("Quick Material migration requires explicit user confirmation")
        if not isinstance(self.undo_group, str) or not self.undo_group.strip():
            raise ValueError("Quick Material migration requires an undo group")


@dataclass(frozen=True)
class LegacyVopQuickMaterialMigrationPlan:
    source_path: str
    source_type: str
    target_type: str
    action_label: str
    undo_group: str


def plan_legacy_vop_quick_material_migration(
    request: LegacyVopQuickMaterialMigrationRequest,
) -> LegacyVopQuickMaterialMigrationPlan:
    """Return the opt-in migration transaction plan without changing a HIP."""
    return LegacyVopQuickMaterialMigrationPlan(
        source_path=request.source_path,
        source_type=request.source_type,
        target_type=HDA_TYPE_NAME,
        action_label=LEGACY_MIGRATION_ACTION,
        undo_group=request.undo_group.strip(),
    )


def _promoted_control_state(node: Any) -> dict[str, tuple[Any, tuple[Any, ...]]]:
    state: dict[str, tuple[Any, tuple[Any, ...]]] = {}
    for name in REQUIRED_PROMOTED_CONTROLS:
        parm = node.parm(name)
        if parm is not None:
            state[name] = (parm.eval(), tuple(parm.keyframes()))
    return state


def _connection_state(node: Any) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    inputs = tuple(
        sorted(
            (
                connection.inputIndex(),
                connection.inputName(),
                connection.outputNode().path(),
                connection.outputName(),
            )
            for connection in node.inputConnections()
        )
    )
    outputs = tuple(
        sorted(
            (
                connection.outputIndex(),
                connection.outputName(),
                connection.inputNode().path(),
                connection.inputName(),
            )
            for connection in node.outputConnections()
        )
    )
    return inputs, outputs


def migrate_legacy_vop_quick_material(
    hou_module: Any,
    request: LegacyVopQuickMaterialMigrationRequest,
) -> Any:
    """Explicitly migrate one legacy VOP in a single undoable transaction."""
    plan = plan_legacy_vop_quick_material_migration(request)
    source = hou_module.node(plan.source_path)
    if source is None:
        raise RuntimeError(f"Legacy Cycles Quick Material is missing: {plan.source_path}")
    if source.type().name() != plan.source_type:
        raise RuntimeError(
            f"Expected {plan.source_type} at {plan.source_path}, got {source.type().name()}"
        )

    original_name = source.name()
    original_path = source.path()
    original_parms = _promoted_control_state(source)
    original_connections = _connection_state(source)
    undo_label = f"{plan.undo_group} [{uuid.uuid4().hex}]"
    undos = hou_module.undos
    undo_labels_before = tuple(undos.undoLabels())
    migration_started = False
    changed = source
    try:
        with undos.group(undo_label):
            migration_started = True
            changed = source.changeNodeType(
                plan.target_type,
                keep_name=True,
                keep_parms=True,
                keep_network_contents=True,
            )
            if changed is None or changed.type().name() != plan.target_type:
                raise RuntimeError("Houdini did not create the canonical Quick Material VOP type")
            if changed.name() != original_name or changed.path() != original_path:
                raise RuntimeError("Quick Material migration changed the node identity")
            if _promoted_control_state(changed) != original_parms:
                raise RuntimeError("Quick Material migration changed promoted parameter state")
            if _connection_state(changed) != original_connections:
                raise RuntimeError("Quick Material migration changed graph connections")
    except Exception as error:
        if migration_started and changed.type().name() != plan.source_type:
            labels = tuple(undos.undoLabels())
            if labels == undo_labels_before or not labels or labels[0] != undo_label:
                raise RuntimeError(
                    "Quick Material migration failed and its undo entry is not authoritative"
                ) from error
            try:
                undos.performUndo()
            except Exception as undo_error:
                raise RuntimeError(
                    "Quick Material migration failed and Houdini could not undo it"
                ) from undo_error
            restored = hou_module.node(original_path)
            if restored is None or restored.type().name() != plan.source_type:
                raise RuntimeError(
                    "Quick Material migration undo did not restore the legacy node"
                ) from error
        raise error
    return changed


def package_hda_path() -> Path:
    return houdini_root() / "otls" / HDA_FILE_NAME


def _hou(hou_module: Any | None) -> Any:
    if hou_module is not None:
        return hou_module
    import hou  # type: ignore

    return hou


def hide_legacy_vop_quick_material_definition(hou_module: Any) -> None:
    """Keep the saved-HIP legacy VOP definition out of the creation menu."""
    categories = hou_module.nodeTypeCategories()
    category = categories.get("Vop")
    if category is None:
        raise RuntimeError("Houdini VOP node type category is unavailable")
    legacy_type = category.nodeTypes().get(LEGACY_HDA_TYPE_NAME)
    if legacy_type is None:
        raise RuntimeError(
            f"Legacy Cycles Quick Material VOP definition is missing: {LEGACY_HDA_TYPE_NAME}"
        )
    legacy_type.setHidden(True)


def _surface_folder(hou: Any) -> Any:
    return hou.FolderParmTemplate(
        "cycles_quick_surface",
        "Material Surface",
        (
            hou.LabelParmTemplate(
                "cycles_quick_intro",
                "Compact native Cycles surface. Dive inside for the full shader graph.",
            ),
            hou.FloatParmTemplate(
                "base_color",
                "Base Color",
                3,
                default_value=(0.8, 0.8, 0.8),
                look=hou.parmLook.ColorSquare,
                naming_scheme=hou.parmNamingScheme.RGBA,
            ),
            hou.FloatParmTemplate(
                "metallic", "Metallic", 1, default_value=(0.0,), min=0.0, max=1.0
            ),
            hou.FloatParmTemplate(
                "roughness", "Roughness", 1, default_value=(0.5,), min=0.0, max=1.0
            ),
            hou.FloatParmTemplate("ior", "IOR", 1, default_value=(1.5,), min=1.0),
            hou.FloatParmTemplate(
                "transmission_weight",
                "Transmission Weight",
                1,
                default_value=(0.0,),
                min=0.0,
                max=1.0,
            ),
            hou.FloatParmTemplate(
                "alpha", "Alpha", 1, default_value=(1.0,), min=0.0, max=1.0
            ),
        ),
    )


def _emission_folder(hou: Any) -> Any:
    return hou.FolderParmTemplate(
        "cycles_quick_emission",
        "Emission",
        (
            hou.FloatParmTemplate(
                "emission_color",
                "Emission Color",
                3,
                default_value=(1.0, 1.0, 1.0),
                look=hou.parmLook.ColorSquare,
                naming_scheme=hou.parmNamingScheme.RGBA,
            ),
            hou.FloatParmTemplate(
                "emission_strength",
                "Emission Strength",
                1,
                default_value=(0.0,),
                min=0.0,
            ),
        ),
    )


def _link_scalar(hou: Any, target: Any, source_name: str) -> None:
    target.setExpression(
        f'ch("../{source_name}")', language=hou.exprLanguage.Hscript
    )


def _link_color(hou: Any, target: Any, source_tuple: Any) -> None:
    target_tuple = target.parmTuple(source_tuple.name())
    if target_tuple is None:
        raise RuntimeError(
            f"{target.path()} has no native Cycles color input {source_tuple.name()}"
        )
    for target_parm, source_parm in zip(target_tuple, source_tuple):
        target_parm.setExpression(
            f'ch("../{source_parm.name()}")', language=hou.exprLanguage.Hscript
        )


def _install_interface_and_links(hou: Any, source: Any) -> None:
    group = source.parmTemplateGroup()
    group.append(_surface_folder(hou))
    group.append(_emission_folder(hou))
    source.setParmTemplateGroup(group)

    principled = source.node(PRINCIPLED_NODE_NAME)
    if principled is None or principled.type().name() != REQUIRED_NATIVE_CHILD_TYPES[0]:
        raise RuntimeError("Cycles Quick Material has no native Principled Surface")
    for name in _SCALAR_LINKS:
        parm = principled.parm(name)
        if parm is None:
            raise RuntimeError(f"Cycles Principled Surface has no {name} input")
        _link_scalar(hou, parm, name)
    for name in _COLOR_LINKS:
        source_tuple = source.parmTuple(name)
        if source_tuple is None:
            raise RuntimeError(f"Cycles Quick Material has no {name} control")
        _link_color(hou, principled, source_tuple)


def _create_quick_material_source(hou: Any, mat: Any, name: str) -> Any:
    source = shader_nodes.create_material_builder_source(hou, mat)
    source.setName(name, unique_name=False)
    _install_interface_and_links(hou, source)
    return source


def _create_vop_quick_material_definition(
    source: Any,
    *,
    output: Path,
    type_name: str,
    label: str,
) -> Any:
    interface = source.parmTemplateGroup()
    asset = source.createDigitalAsset(
        name=type_name,
        hda_file_name=str(output),
        description=label,
        min_num_inputs=0,
        max_num_inputs=0,
        ignore_external_references=True,
        create_backup=False,
    )
    definition = asset.type().definition()
    if definition is None:
        raise RuntimeError(f"Cycles Quick Material definition was not created: {type_name}")
    definition.setParmTemplateGroup(interface)
    definition.setIcon(HDA_ICON)
    definition.addSection(
        "OnCreated",
        "node = kwargs['node']\nnode.setMaterialFlag(True)\n",
    )
    definition.setExtraFileOption("OnCreated/IsPython", True)
    return asset


def _remove_owned_build_backups(output: Path) -> None:
    """Remove only backup files emitted while rebuilding this generated HDA."""
    backup_root = output.parent / "backup"
    if not backup_root.is_dir():
        return
    for backup in backup_root.glob(f"{output.stem}*_bak*.hda"):
        backup.unlink()


def audit_cycles_vop_quick_material(node: Any) -> dict[str, Any]:
    """Require the complete native graph and return its persisted identity."""
    if node.type().name() != HDA_TYPE_NAME:
        raise RuntimeError(f"Expected {HDA_TYPE_NAME}, got {node.type().name()}")
    principled = node.node(PRINCIPLED_NODE_NAME)
    output = node.node(OUTPUT_NODE_NAME)
    if principled is None or output is None:
        raise RuntimeError("Cycles Quick Material native graph is incomplete")
    actual = (principled.type().name(), output.type().name())
    if actual != REQUIRED_NATIVE_CHILD_TYPES:
        raise RuntimeError(
            f"Cycles Quick Material native graph types changed: {actual!r}"
        )
    closure_index = list(output.inputNames()).index("Closure1")
    # HOM may return distinct Python proxy objects for the same node, so use
    # Houdini node equality rather than Python object identity here.
    if output.input(closure_index) != principled:
        raise RuntimeError("Cycles Quick Material surface terminal is disconnected")
    missing_controls = [name for name in REQUIRED_PROMOTED_CONTROLS if node.parmTuple(name) is None]
    if missing_controls:
        raise RuntimeError(
            "Cycles Quick Material promoted controls are missing: "
            f"{missing_controls}"
        )
    definition = node.type().definition()
    return {
        "path": node.path(),
        "type": node.type().name(),
        "category": node.type().category().name(),
        "library": definition.libraryFilePath() if definition is not None else "",
        "native_children": actual,
        "material_flag": bool(node.isMaterialFlagSet()),
    }


def build_cycles_vop_quick_material_hda(
    output_path: str | Path,
    *,
    hou_module: Any | None = None,
) -> dict[str, Any]:
    """Build the dedicated VOP Quick Material from the native graph source."""
    hou = _hou(hou_module)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    shader_hda = shader_nodes.package_hda_path()
    if not shader_hda.is_file():
        raise RuntimeError(f"Cycles native shader HDA is missing: {shader_hda}")
    hou.hda.installFile(
        str(shader_hda), change_oplibraries_file=False, force_use_assets=True
    )
    mat = hou.node("/mat")
    if mat is None:
        raise RuntimeError("Houdini /mat context is unavailable")
    for source_name in (
        "cycles_vop_quick_material_source",
        "cycles_vop_quick_material_legacy_source",
    ):
        existing = mat.node(source_name)
        if existing is not None:
            existing.destroy()
    source = _create_quick_material_source(hou, mat, "cycles_vop_quick_material_source")
    asset = _create_vop_quick_material_definition(
        source,
        output=output,
        type_name=HDA_TYPE_NAME,
        label=HDA_LABEL,
    )
    legacy_source = _create_quick_material_source(
        hou, mat, "cycles_vop_quick_material_legacy_source"
    )
    # createDigitalAsset() replaces an existing library when a second asset is
    # created into the same file. Build the legacy identity separately, then
    # copy its definition into the final library so both saved-scene identities
    # remain available.
    legacy_output = output.with_name(f"{output.stem}.legacy-build{output.suffix}")
    if legacy_output.exists():
        legacy_output.unlink()
    legacy_asset = _create_vop_quick_material_definition(
        legacy_source,
        output=legacy_output,
        type_name=LEGACY_HDA_TYPE_NAME,
        label=LEGACY_HDA_LABEL,
    )
    legacy_definition = legacy_asset.type().definition()
    if legacy_definition is None:
        raise RuntimeError("Legacy Cycles Quick Material definition was not created")
    legacy_definition.copyToHDAFile(
        str(output),
        new_name=LEGACY_HDA_TYPE_NAME,
        new_menu_name=LEGACY_HDA_LABEL,
    )
    legacy_asset.destroy()
    hou.hda.uninstallFile(str(legacy_output))
    legacy_output.unlink()
    hou.hda.reloadFile(str(output))
    hide_legacy_vop_quick_material_definition(hou)
    result = audit_cycles_vop_quick_material(asset)
    _remove_owned_build_backups(output)
    return result


def create_cycles_vop_quick_material(kwargs: dict[str, Any]) -> Any:
    """Create the compact material in the active MAT/VOP network."""
    import voptoolutils

    node = voptoolutils.genericTool(
        kwargs,
        HDA_TYPE_NAME,
        node_name=HDA_NODE_NAME,
    )
    if node is None:
        raise RuntimeError("Houdini did not create the Cycles Quick Material")
    audit_cycles_vop_quick_material(node)
    return node
