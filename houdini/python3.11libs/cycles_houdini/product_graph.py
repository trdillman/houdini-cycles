"""One-way authority and compilation contract for the Cycles product graph."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any

from . import render_settings_bridge, render_target_graph


SETUP_TYPE = "cycles::render_setup::2.0"
TARGET_TYPE = "cycles::render_target::1.0"
OUTPUT_TYPE = "cycles::rop::1.0"
BRIDGE_TYPE = "cycles::render_setup::1.0"
BRIDGE_SETTINGS_NAME = "cycles_render_settings"
BRIDGE_ROP_NAME = "cycles_usd_render"

_TARGET_KEY = "cycles_product_render_target"
_OUTPUT_KEY = "cycles_product_render_output"
_BRIDGE_KEY = "cycles_product_stage_bridge"
_ATTACHED_KEY = "cycles_product_attached"
_REVISION_KEY = "cycles_product_revision"
_SOURCE_SETUP_KEY = "cycles_product_source_setup"


class ProductGraphError(RuntimeError):
    """A linked product graph is missing, inconsistent, or unsafe to compile."""


def _validate_path(value: str, context: str) -> None:
    if not isinstance(value, str) or not value.startswith(f"/{context}/"):
        raise ValueError(
            f"Expected an absolute Houdini path below /{context}: {value!r}"
        )


@dataclass(frozen=True)
class ProductPaths:
    object_setup: str
    render_target: str
    render_output: str
    stage_bridge: str

    def __post_init__(self) -> None:
        for value, context in (
            (self.object_setup, "obj"),
            (self.render_target, "mat"),
            (self.render_output, "out"),
            (self.stage_bridge, "stage"),
        ):
            _validate_path(value, context)


@dataclass(frozen=True)
class ProductGraphStatus:
    paths: ProductPaths
    attached: bool
    revision: str | None
    expected_revision: str | None
    missing: tuple[str, ...] = ()

    @property
    def stale(self) -> bool:
        return bool(self.missing) or self.revision != self.expected_revision


@dataclass(frozen=True)
class ProductGraphResult:
    paths: ProductPaths
    attached: bool


@dataclass(frozen=True)
class CompileResult:
    paths: ProductPaths
    revision: str
    settings: render_settings_bridge.RenderSettings
    bridge_result: render_settings_bridge.ArtistRenderSettingsResult


@dataclass(frozen=True)
class AdoptionResult:
    source_path: str
    revision: str
    settings: render_settings_bridge.RenderSettings


@dataclass(frozen=True)
class DetachResult:
    paths: ProductPaths
    revision: str


def _node_type(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


def _require_node(hou_module: Any, path: str, type_name: str) -> Any:
    node = hou_module.node(path)
    if node is None:
        raise ProductGraphError(f"Required Cycles product node is missing: {path}")
    actual = _node_type(node)
    if actual != type_name:
        raise ProductGraphError(
            f"Cycles product node {path} has type {actual!r}; expected {type_name!r}"
        )
    return node


def _user_data(node: Any, name: str) -> str | None:
    try:
        value = node.userData(name)
    except Exception:
        return None
    return None if value is None else str(value)


def _paths_from_setup(setup: Any) -> ProductPaths:
    values = (
        setup.path(),
        _user_data(setup, _TARGET_KEY),
        _user_data(setup, _OUTPUT_KEY),
        _user_data(setup, _BRIDGE_KEY),
    )
    if any(value is None for value in values):
        raise ProductGraphError(
            f"Cycles Render Setup {setup.path()} is not linked; run Create/Repair first"
        )
    return ProductPaths(*values)  # type: ignore[arg-type]


def _resolve(hou_module: Any, paths: ProductPaths) -> tuple[Any, Any, Any, Any]:
    return (
        _require_node(hou_module, paths.object_setup, SETUP_TYPE),
        _require_node(hou_module, paths.render_target, TARGET_TYPE),
        _require_node(hou_module, paths.render_output, OUTPUT_TYPE),
        _require_node(hou_module, paths.stage_bridge, BRIDGE_TYPE),
    )


def _bridge_nodes(bridge: Any) -> tuple[Any, Any]:
    settings = bridge.node(BRIDGE_SETTINGS_NAME)
    rop = bridge.node(BRIDGE_ROP_NAME)
    if settings is None or rop is None:
        missing = [
            name
            for name, node in ((BRIDGE_SETTINGS_NAME, settings), (BRIDGE_ROP_NAME, rop))
            if node is None
        ]
        raise ProductGraphError(
            f"Generated Solaris bridge {bridge.path()} is missing: {', '.join(missing)}"
        )
    return settings, rop


def _settings(target: Any, output: Any) -> render_settings_bridge.RenderSettings:
    if hasattr(target, "inputNames"):
        # Keep Houdini variables such as $HIP and $F4 authored until the USD
        # Render ROP evaluates each requested frame. Expanding here would make
        # a range render overwrite one current-frame path.
        return render_target_graph.read_render_target_settings(
            target, preserve_tokens=True
        )
    return render_settings_bridge.read_render_settings(output, target).validate()


def _revision(
    paths: ProductPaths,
    settings: render_settings_bridge.RenderSettings,
    target: Any | None = None,
) -> str:
    revision_settings = (
        render_target_graph.read_render_target_settings(target, preserve_tokens=True)
        if target is not None and hasattr(target, "inputNames")
        else settings
    )
    payload = {
        "paths": asdict(paths),
        "settings": revision_settings.to_mapping(include_unset=True),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def ensure_product_graph(hou_module: Any, paths: ProductPaths) -> ProductGraphResult:
    """Validate and link already-created typed nodes without copying settings."""
    setup, _target, _output, bridge = _resolve(hou_module, paths)
    _bridge_nodes(bridge)
    for name, value in (
        (_TARGET_KEY, paths.render_target),
        (_OUTPUT_KEY, paths.render_output),
        (_BRIDGE_KEY, paths.stage_bridge),
        (_ATTACHED_KEY, "1"),
    ):
        setup.setUserData(name, value)
    bridge.setUserData(_SOURCE_SETUP_KEY, paths.object_setup)
    return ProductGraphResult(paths=paths, attached=True)


def inspect_product_graph(hou_module: Any, setup_path: str) -> ProductGraphStatus:
    _validate_path(setup_path, "obj")
    setup = _require_node(hou_module, setup_path, SETUP_TYPE)
    paths = _paths_from_setup(setup)
    attached = _user_data(setup, _ATTACHED_KEY) != "0"
    revision = None
    expected = None
    missing: list[str] = []
    try:
        _setup, target, output, bridge = _resolve(hou_module, paths)
        _bridge_nodes(bridge)
        revision = _user_data(bridge, _REVISION_KEY)
        expected = _revision(paths, _settings(target, output), target)
    except ProductGraphError as exc:
        missing.append(str(exc))
    return ProductGraphStatus(
        paths=paths,
        attached=attached,
        revision=revision,
        expected_revision=expected,
        missing=tuple(missing),
    )


def compile_product_graph(
    hou_module: Any, setup_path: str, strict: bool = True
) -> CompileResult:
    """Compile the authoritative MAT/OUT state into the generated USD bridge."""
    _validate_path(setup_path, "obj")
    setup = _require_node(hou_module, setup_path, SETUP_TYPE)
    paths = _paths_from_setup(setup)
    if _user_data(setup, _ATTACHED_KEY) == "0":
        raise ProductGraphError(
            f"Cycles product graph {setup_path} is detached; adopt or repair before compiling"
        )
    _setup, target, output, bridge = _resolve(hou_module, paths)
    bridge_settings, bridge_rop = _bridge_nodes(bridge)
    settings = _settings(target, output)
    if hasattr(target, "inputNames"):
        render_target_graph.apply_bridge_controls(bridge, settings)
        cook = getattr(bridge, "cook", None)
        if callable(cook):
            cook(force=True)
        applied = render_settings_bridge.ArtistRenderSettingsResult(
            applied=[
                render_settings_bridge.ArtistRenderSettingsEntry(
                    control="connected_render_target",
                    target=bridge.path(),
                    value="compiled through public bridge controls",
                )
            ]
        )
    else:
        applied = render_settings_bridge.apply_render_settings(
            bridge_rop,
            settings,
            render_settings_node=bridge_settings,
            stage_node=bridge,
        )
    if strict and (applied.missing or applied.unsupported):
        reasons = [entry.reason or entry.control for entry in applied.missing]
        reasons.extend(entry.reason or entry.control for entry in applied.unsupported)
        raise ProductGraphError("Could not compile Cycles product graph: " + "; ".join(reasons))
    revision = _revision(paths, settings, target)
    for node in (setup, bridge):
        node.setUserData(_REVISION_KEY, revision)
    bridge.setUserData(_SOURCE_SETUP_KEY, paths.object_setup)
    return CompileResult(paths, revision, settings, applied)


def _legacy_nodes(hou_module: Any, path: str) -> tuple[Any, Any]:
    source = hou_module.node(path)
    if source is None:
        raise ProductGraphError(f"Legacy Solaris setup is missing: {path}")
    settings = source.node(BRIDGE_SETTINGS_NAME) if hasattr(source, "node") else None
    rop = source.node(BRIDGE_ROP_NAME) if hasattr(source, "node") else None
    if settings is None and _node_type(source).split("::", 1)[0] == "rendersettings":
        settings = source
        parent = source.parent()
        rop = parent.node(BRIDGE_ROP_NAME) if parent is not None else None
    if settings is None or rop is None:
        raise ProductGraphError(
            f"Legacy Solaris setup {path} has no Cycles Render Settings/USD Render pair"
        )
    return settings, rop


def _legacy_public_settings(
    source: Any,
    settings: render_settings_bridge.RenderSettings,
) -> render_settings_bridge.RenderSettings:
    """Prefer a legacy Render Setup HDA's public values, preserving tokens."""
    values = settings.to_mapping(include_unset=True)
    fields = {
        "sample_count": "cycles_samples",
        "time_limit": "cycles_time_limit",
        "sample_offset": "cycles_sample_offset",
        "max_bounces": "cycles_max_bounce",
        "max_diffuse_bounces": "cycles_max_diffuse_bounce",
        "max_glossy_bounces": "cycles_max_glossy_bounce",
        "max_transmission_bounces": "cycles_max_transmission_bounce",
        "max_volume_bounces": "cycles_max_volume_bounce",
        "transparent_max_bounces": "cycles_transparent_max_bounce",
        "use_direct_light": "cycles_use_direct_light",
        "denoise": "cycles_use_denoise",
        "denoise_start_sample": "cycles_denoise_start_sample",
        "adaptive_sampling": "cycles_use_adaptive_sampling",
        "deterministic_gpu": "cycles_use_deterministic_gpu",
        "adaptive_threshold": "cycles_adaptive_threshold",
        "adaptive_min_samples": "cycles_adaptive_min_samples",
        "denoising_history_id": "cycles_denoising_history_id",
        "denoise_aovs": "cycles_denoise_aovs",
        "denoising_temporal": "cycles_denoising_temporal",
        "guiding_training_samples": "cycles_guiding_training_samples",
        "use_guiding": "cycles_use_guiding",
        "use_gsplat_peeling": "cycles_use_gsplat_peeling",
        "gsplat_peel_transmittance_min": "cycles_gsplat_peel_transmittance_min",
        "device": "cycles_device",
        "device_id": "cycles_device_id",
        "camera_prim_path": "camera_prim_path",
        "use_environment_override": "use_environment_override",
        "environment_prim_path": "environment_prim_path",
        "environment_texture": "environment_texture",
        "environment_intensity": "environment_intensity",
        "environment_exposure": "environment_exposure",
        "film_exposure": "cycles_film_exposure",
        "film_mist_start": "cycles_film_mist_start",
        "film_mist_depth": "cycles_film_mist_depth",
        "film_mist_falloff": "cycles_film_mist_falloff",
        "enabled_aovs": "enabled_aovs",
        "aov_prim_paths": "aov_prim_paths",
        "ipr_display_aov": "ipr_display_aov",
        "output_path": "output_path",
        "frame_increment": "frame_increment",
    }
    token_fields = {
        "device_id",
        "denoise_aovs",
        "camera_prim_path",
        "environment_prim_path",
        "environment_texture",
        "enabled_aovs",
        "aov_prim_paths",
        "ipr_display_aov",
        "output_path",
    }
    toggle_fields = {
        "use_direct_light",
        "denoise",
        "adaptive_sampling",
        "deterministic_gpu",
        "denoising_temporal",
        "use_guiding",
        "use_gsplat_peeling",
        "use_environment_override",
    }
    for field, parm_name in fields.items():
        parm = source.parm(parm_name) if source is not None else None
        if parm is None:
            continue
        if field in token_fields:
            reader = getattr(parm, "unexpandedString", None)
            value = reader() if callable(reader) else parm.eval()
        else:
            value = parm.eval()
        if field in toggle_fields and value in (0, 1):
            value = bool(value)
        values[field] = value
    for field, parm_name in (
        ("environment_color", "environment_color"),
        ("resolution", "resolution"),
        ("frame_range", "frame_range"),
    ):
        tuple_reader = getattr(source, "parmTuple", None)
        parm_tuple = tuple_reader(parm_name) if callable(tuple_reader) else None
        if parm_tuple is not None:
            values[field] = tuple(parm.eval() for parm in parm_tuple)
    return render_settings_bridge.RenderSettings.from_mapping(values).validate()


def adopt_solaris_setup(
    hou_module: Any,
    render_settings_path: str,
    *,
    setup_path: str = "/obj/cycles_render_setup",
) -> AdoptionResult:
    """Import supported legacy Solaris values once, then make the product authoritative."""
    setup = _require_node(hou_module, setup_path, SETUP_TYPE)
    paths = _paths_from_setup(setup)
    _setup, target, output, _bridge = _resolve(hou_module, paths)
    source = hou_module.node(render_settings_path)
    legacy_settings, legacy_rop = _legacy_nodes(hou_module, render_settings_path)
    settings = render_settings_bridge.read_render_settings(legacy_rop, legacy_settings).validate()
    settings = _legacy_public_settings(source, settings)
    if hasattr(target, "inputNames"):
        render_target_graph.apply_render_target_settings(target, settings)
    else:
        imported = render_settings_bridge.apply_render_settings(
            output, settings, render_settings_node=target
        )
        if imported.missing or imported.unsupported:
            reasons = [entry.reason or entry.control for entry in imported.missing]
            reasons.extend(entry.reason or entry.control for entry in imported.unsupported)
            raise ProductGraphError("Could not adopt Solaris setup: " + "; ".join(reasons))
    setup.setUserData(_ATTACHED_KEY, "1")
    setup.setUserData("cycles_product_adopted_from", render_settings_path)
    compiled = compile_product_graph(hou_module, setup_path)
    return AdoptionResult(render_settings_path, compiled.revision, compiled.settings)


def detach_product_graph(hou_module: Any, setup_path: str) -> DetachResult:
    """Leave current generated USD intact and stop future product synchronization."""
    status = inspect_product_graph(hou_module, setup_path)
    if status.stale:
        compiled = compile_product_graph(hou_module, setup_path)
        revision = compiled.revision
    else:
        revision = status.revision
    if revision is None:
        raise ProductGraphError(f"Cycles product graph {setup_path} has never compiled")
    setup = _require_node(hou_module, setup_path, SETUP_TYPE)
    setup.setUserData(_ATTACHED_KEY, "0")
    return DetachResult(status.paths, revision)
