"""Build direct-only Cycles Object and MAT digital assets."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import math
import ntpath
import os
from pathlib import Path
import posixpath
import time
from typing import Any, Mapping, Sequence

from . import direct_product_graph


SETUP_HDA_TYPE = direct_product_graph.SETUP_TYPE
TARGET_HDA_TYPE = direct_product_graph.TARGET_TYPE
SETUP_HDA_LABEL = "Cycles Render Setup"
TARGET_HDA_LABEL = "Cycles Render Target"
SETUP_HDA_FILE_NAME = "cycles_direct_render_setup.hda"
TARGET_HDA_FILE_NAME = "cycles_direct_render_target.hda"
SETUP_CONTEXT = "/obj"
TARGET_CONTEXT = "/mat"

# Cryptomatte depth is not a parameter anywhere in the product. The renderer reads
# it off the enabled pass tokens -- Film carries one depth for every enabled type --
# so the HDA's job is to produce tokens that spell the depth the artist wants. This
# is that grammar, restated on this side because it is what the checklist emits:
#   * layer 0 is spelled bare, "cryptomatte_object";
#   * layers 1 upwards carry a two-digit suffix, "cryptomatte_object01";
#   * "cryptomatte_object00" is refused, so one layer answers to exactly one token.
# Eight layers is the ceiling, which is Blender's "levels 16": a layer holds two
# (id, coverage) ranks, so depth eight resolves a pixel's sixteen largest IDs.
MAX_CRYPTOMATTE_DEPTH = 8
CRYPTOMATTE_TYPES: tuple[str, ...] = ("object", "material", "asset")


def cryptomatte_aov_token(type_name: str, layer: int) -> str:
    """Return the pass token for one Cryptomatte type and layer."""
    return f"cryptomatte_{type_name}" + (f"{layer:02d}" if layer > 0 else "")


def parse_cryptomatte_aov(aov: str) -> tuple[str, int] | None:
    """Split a Cryptomatte token into (type, layer), or return None if it is not one."""
    prefix = "cryptomatte_"
    if not aov.startswith(prefix):
        return None
    name = aov[len(prefix) :]
    layer = 0
    suffix = name[-2:]
    if len(name) > 2 and suffix.isascii() and suffix.isdigit():
        layer = int(suffix)
        name = name[:-2]
        if layer == 0:
            return None
    if name not in CRYPTOMATTE_TYPES:
        return None
    return name, layer


def cryptomatte_aov_depth(aovs: Sequence[str]) -> int:
    """Return how many Cryptomatte layers a pass list enables, zero if none do."""
    depth = 0
    for aov in aovs:
        parsed = parse_cryptomatte_aov(aov)
        if parsed is not None:
            depth = max(depth, parsed[1] + 1)
    return depth


def _cryptomatte_preset(depth: int) -> tuple[str, ...]:
    """Beauty plus every type's layers, grouped by type the way Film lays them out."""
    return ("combined",) + tuple(
        cryptomatte_aov_token(type_name, layer)
        for type_name in CRYPTOMATTE_TYPES
        for layer in range(depth)
    )


DIRECT_AOV_PRESETS = {
    "beauty": ("combined",),
    "data": ("combined", "depth", "normal", "position", "object_id", "uv", "motion", "mist"),
    "lighting": (
        "combined",
        "diffuse_color",
        "diffuse_direct",
        "diffuse_indirect",
        "glossy_direct",
        "glossy_indirect",
        "transmission_direct",
        "transmission_indirect",
        "emission",
        "background",
        "volume_direct",
        "volume_indirect",
    ),
    "denoising": ("combined", "denoising_normal", "denoising_albedo", "denoising_depth"),
    # Two layers is what the product shipped and stays the default reach for ID
    # mattes. The deep preset is the other end of the renderer's range in one click,
    # because reaching it from the checklist is twenty-four ticks in the right order.
    # Anything between the two is the checklist: tick up from Cryptomatte, or untick
    # whole layers off the end of Cryptomatte Deep.
    "cryptomatte": _cryptomatte_preset(2),
    "cryptomatte_deep": _cryptomatte_preset(MAX_CRYPTOMATTE_DEPTH),
}
# Every preset needs one, and the menu build raises rather than silently mislabelling
# if a preset is ever added without one.
DIRECT_AOV_PRESET_LABELS = {
    "beauty": "Beauty",
    "data": "Data",
    "lighting": "Lighting",
    "denoising": "Denoising Data",
    "cryptomatte": "Cryptomatte (4 IDs)",
    "cryptomatte_deep": "Cryptomatte Deep (16 IDs)",
}
SUPPORTED_DIRECT_AOVS = frozenset(
    aov for preset in DIRECT_AOV_PRESETS.values() for aov in preset
) | {"sample_count"}
# The renderer's pass names are not guessable, so Enabled AOVs offers them as a
# checklist instead of asking an artist to type tokens into a free-text field.
# Ordered by preset group -- Beauty, Data, Lighting, Denoising -- so the menu reads
# the way the presets do, and then the whole Cryptomatte block by type and rising
# layer. The block is listed on its own because preset order would interleave the
# depth-two layers with the deeper ones, and layer order is the one thing an artist
# has to get right: a type's layers must run from the first without a gap. A test
# pins this equal to SUPPORTED_DIRECT_AOVS, so a pass the renderer accepts can never
# be missing from the only place an artist can discover it.
DIRECT_AOV_MENU_ORDER: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            *(
                aov
                for preset in DIRECT_AOV_PRESETS.values()
                for aov in preset
                if parse_cryptomatte_aov(aov) is None
            ),
            *(
                cryptomatte_aov_token(type_name, layer)
                for type_name in CRYPTOMATTE_TYPES
                for layer in range(MAX_CRYPTOMATTE_DEPTH)
            ),
            "sample_count",
        )
    )
)
# Only the tokens whose title-cased form reads wrong need an entry here.
DIRECT_AOV_LABELS = {
    "combined": "Beauty",
    "uv": "UV",
    "object_id": "Object ID",
}


def direct_aov_label(token: str) -> str:
    """Return the artist-facing name for a renderer pass token."""
    parsed = parse_cryptomatte_aov(token)
    if parsed is not None:
        type_name, layer = parsed
        # Ranks are sorted by coverage, so naming a layer by the IDs it resolves says
        # what a bare "01" does not: layers are ticked from the top down, and the
        # third-largest ID in a pixel has nowhere to go until layer 01 is on.
        return f"Cryptomatte {type_name.title()} (IDs {layer * 2 + 1}-{layer * 2 + 2})"
    return DIRECT_AOV_LABELS.get(token, token.replace("_", " ").title())


DIRECT_EXR_COMPRESSIONS = ("zip", "piz", "dwab", "none")
DIRECT_EXR_COMPRESSION_LABELS = ("ZIP", "PIZ", "DWAB", "None")
# A per-AOV row may decline to override, and "Inherit" is a real menu choice
# rather than a blank field: an artist can see that a row is deliberately taking
# the render-wide setting instead of guessing what an empty menu means. The
# renderer spells the same thing as an empty field, so the token is dropped when
# the record is composed.
DIRECT_AOV_OUTPUT_INHERIT = "inherit"
DIRECT_AOV_BIT_DEPTHS = (DIRECT_AOV_OUTPUT_INHERIT, "half", "float")
DIRECT_AOV_BIT_DEPTH_LABELS = ("Inherit (Float)", "Half (16-bit)", "Float (32-bit)")
DIRECT_AOV_OUTPUT_COMPRESSIONS = (DIRECT_AOV_OUTPUT_INHERIT, *DIRECT_EXR_COMPRESSIONS)
DIRECT_AOV_OUTPUT_COMPRESSION_LABELS = ("Inherit", *DIRECT_EXR_COMPRESSION_LABELS)
# The multiparm that holds the per-AOV EXR overrides, and the row parameters it
# instances. Houdini replaces the "#" with the one-based row number.
AOV_OUTPUT_MULTIPARM = "cycles_aov_outputs"
AOV_OUTPUT_ROW_PARMS = (
    "aovout_aov",
    "aovout_bit_depth",
    "aovout_compression",
    "aovout_separate",
    "aovout_path",
)

# Resolution presets multiplied by a scale, so changing render size is a menu
# pick rather than two typed numbers. "custom" leaves Resolution alone; every
# other entry writes it, which keeps Resolution the single value the renderer
# reads and keeps what the artist sees equal to what renders.
DIRECT_RESOLUTION_PRESETS: dict[str, tuple[int, ...]] = {
    "custom": (),
    "hd720": (1280, 720),
    "hd1080": (1920, 1080),
    "qhd1440": (2560, 1440),
    "uhd2160": (3840, 2160),
    "dci2k": (2048, 1080),
    "dci4k": (4096, 2160),
    "square1024": (1024, 1024),
}
DIRECT_RESOLUTION_PRESET_LABELS = (
    "Custom",
    "HD 720 (1280 x 720)",
    "HD 1080 (1920 x 1080)",
    "QHD 1440 (2560 x 1440)",
    "UHD 2160 (3840 x 2160)",
    "DCI 2K (2048 x 1080)",
    "DCI 4K (4096 x 2160)",
    "Square 1K (1024 x 1024)",
)
RESOLUTION_PRESET_PARM_NAMES = ("cycles_res_preset", "cycles_res_scale")

_IPR_STATUS_POLL_INTERVAL_SECONDS = 0.25
# A settled session (converged or paused) publishes nothing new, so its native
# refresh backs off by doubling up to this ceiling. Any change in the ROP's
# session, state or update/restart counters returns it to the base interval.
_IPR_STATUS_POLL_MAX_INTERVAL_SECONDS = 2.0
_IPR_STATUS_POLLERS: dict[str, Any] = {}
_IPR_STATUS_WATCH_INTERVAL_SECONDS = 1.0
_IPR_STATUS_WATCH_ATTR = "_cycles_direct_setup_ipr_status_watch"
# Setup path -> ROP session id whose status poll failed; the watch does not
# re-arm that poll until the ROP reports a different session or goes idle.
_IPR_STATUS_FAILED: dict[str, str] = {}
# Last viewport status reported per Setup, so the console logs changes only.
_IPR_STATUS_REPORTED: dict[str, str] = {}
_ACTIVE_IPR_STATES = frozenset({"starting", "running", "rendering", "paused"})


@dataclass(frozen=True)
class DirectParmSpec:
    name: str
    label: str
    kind: str
    default: Any


SETUP_PARM_SPECS = (
    DirectParmSpec("direct_rop_path", "Cycles ROP", "node", ""),
    DirectParmSpec("source_obj_paths", "Source Objects", "node_list", ""),
    DirectParmSpec("source_sop_paths", "Source SOPs", "node_list", ""),
    DirectParmSpec("camera_path", "Camera", "node", ""),
    DirectParmSpec("use_depth_of_field", "Depth of Field", "toggle", False),
    DirectParmSpec("camera_focal_length", "Focal Length (mm)", "float", 50.0),
    DirectParmSpec("camera_sensor_width", "Sensor Width (mm)", "float", 41.4214),
    DirectParmSpec("camera_focus_distance", "Focus Distance", "float", 5.0),
    DirectParmSpec("camera_fstop", "F-Stop", "float", 5.6),
    DirectParmSpec("light_paths", "Lights", "node_list", ""),
    DirectParmSpec("environment_path", "Environment", "node", ""),
    DirectParmSpec("material_target_path", "Render Target", "node", ""),
    DirectParmSpec("material_path", "Cycles Material", "node", ""),
    DirectParmSpec("requested_device_type", "Requested Device", "menu", "CUDA"),
    DirectParmSpec("requested_device_id", "GPU Device", "string", ""),
    DirectParmSpec("ipr_region_enable", "Enable Render Region", "toggle", False),
    DirectParmSpec("ipr_region_x", "Region X", "int", 0),
    DirectParmSpec("ipr_region_y", "Region Y", "int", 0),
    DirectParmSpec("ipr_region_width", "Region Width", "int", 640),
    DirectParmSpec("ipr_region_height", "Region Height", "int", 360),
    DirectParmSpec("ipr_session_id", "IPR Session ID", "string", ""),
    DirectParmSpec("ipr_state", "IPR State", "string", "idle"),
    DirectParmSpec("renderer_status", "Cycles Viewport Status", "string", "Cycles Viewport Off"),
    DirectParmSpec("renderer_progress_percent", "Renderer Progress (%)", "hidden_percent", 0.0),
    DirectParmSpec("cycles_viewport_hud", "Viewport HUD", "toggle", True),
    DirectParmSpec("ipr_update_policy", "IPR Update Policy", "menu", "incremental"),
    DirectParmSpec("ipr_last_update_kind", "Last IPR Update", "string", ""),
)

TARGET_PARM_SPECS = (
    DirectParmSpec("cycles_samples", "Samples", "int", 64),
    DirectParmSpec("cycles_time_limit", "Time Limit (seconds)", "float", 0.0),
    DirectParmSpec("cycles_use_adaptive_sampling", "Adaptive Sampling", "toggle", False),
    DirectParmSpec("cycles_adaptive_threshold", "Noise Threshold", "float", 0.01),
    DirectParmSpec("cycles_adaptive_min_samples", "Minimum Samples", "int", 0),
    DirectParmSpec("cycles_device", "Device", "menu", "CUDA"),
    DirectParmSpec("cycles_device_id", "Device ID", "string", ""),
    DirectParmSpec("cycles_use_denoise", "Denoise", "toggle", False),
    DirectParmSpec("cycles_max_bounce", "Max Bounces", "int", 8),
    DirectParmSpec("cycles_max_diffuse_bounce", "Diffuse Bounces", "int", 4),
    DirectParmSpec("cycles_max_glossy_bounce", "Glossy Bounces", "int", 4),
    DirectParmSpec("cycles_max_transmission_bounce", "Transmission Bounces", "int", 8),
    DirectParmSpec("cycles_max_volume_bounce", "Volume Bounces", "int", 2),
    DirectParmSpec("cycles_transparent_max_bounce", "Transparent Bounces", "int", 8),
    DirectParmSpec("cycles_motion_blur", "Motion Blur", "toggle", False),
    DirectParmSpec("cycles_shutter", "Shutter (frames)", "float", 0.5),
    DirectParmSpec("cycles_motion_samples", "Motion Samples", "menu", "3"),
    DirectParmSpec("cycles_sample_clamp_direct", "Clamp Direct (0 = off)", "float", 0.0),
    DirectParmSpec("cycles_sample_clamp_indirect", "Clamp Indirect (0 = off)", "float", 10.0),
    DirectParmSpec("cycles_pixel_filter", "Pixel Filter", "menu", "box"),
    DirectParmSpec("cycles_pixel_filter_width", "Pixel Filter Width (pixels)", "float", 1.0),
    DirectParmSpec("cycles_seed", "Sampling Seed", "int", 0),
    DirectParmSpec("cycles_use_light_tree", "Light Tree", "toggle", True),
    DirectParmSpec("cycles_volume_step_rate", "Volume Step Rate", "float", 1.0),
    DirectParmSpec("cycles_volume_max_steps", "Volume Max Steps", "int", 1024),
    DirectParmSpec("cycles_exposure", "Exposure (stops)", "float", 0.0),
    DirectParmSpec("cycles_transparent_background", "Transparent Background", "toggle", False),
    DirectParmSpec("cycles_aov_preset", "AOV Preset", "menu", "beauty"),
    DirectParmSpec("cycles_aovs", "Enabled AOVs", "string", "combined"),
    DirectParmSpec("cycles_display_aov", "IPR Display AOV", "string", "combined"),
    DirectParmSpec("cycles_mist_start", "Mist Start (units)", "float", 0.0),
    DirectParmSpec("cycles_mist_depth", "Mist Depth (units)", "float", 100.0),
    DirectParmSpec("cycles_mist_falloff", "Mist Falloff", "float", 1.0),
    DirectParmSpec("cycles_exr_compression", "EXR Compression", "menu", "zip"),
    DirectParmSpec("output_path", "Output EXR", "file", ""),
    DirectParmSpec("cycles_res_preset", "Resolution Preset", "menu", "custom"),
    DirectParmSpec("cycles_res_scale", "Resolution Scale", "float", 1.0),
    DirectParmSpec("resolution", "Resolution", "int2", (1280, 720)),
    DirectParmSpec("native_graph_authority", "Graph Authority", "string", "native_mat"),
    DirectParmSpec("native_shader_graph_path", "Native Shader Graph", "string", "./native_shader_graph"),
)

SETUP_RENDER_PARM_NAMES = (
    "cycles_samples",
    "cycles_time_limit",
    "cycles_use_adaptive_sampling",
    "cycles_adaptive_threshold",
    "cycles_adaptive_min_samples",
    "cycles_use_denoise",
    "cycles_max_bounce",
    "cycles_max_diffuse_bounce",
    "cycles_max_glossy_bounce",
    "cycles_max_transmission_bounce",
    "cycles_max_volume_bounce",
    "cycles_transparent_max_bounce",
    "cycles_motion_blur",
    "cycles_shutter",
    "cycles_motion_samples",
    "cycles_sample_clamp_direct",
    "cycles_sample_clamp_indirect",
    "cycles_pixel_filter",
    "cycles_pixel_filter_width",
    "cycles_seed",
    "cycles_use_light_tree",
    "cycles_volume_step_rate",
    "cycles_volume_max_steps",
    "cycles_exposure",
    "cycles_transparent_background",
    "cycles_aov_preset",
    "cycles_aovs",
    "cycles_display_aov",
    "cycles_mist_start",
    "cycles_mist_depth",
    "cycles_mist_falloff",
    "cycles_exr_compression",
    AOV_OUTPUT_MULTIPARM,
    "output_path",
    *RESOLUTION_PRESET_PARM_NAMES,
    "resolution",
)

# The render region is an IPR framing control, not a Render Target setting: the
# ROP owns it and the Setup mirrors it, so it is applied through its own callback
# rather than through the Target copy that SETUP_RENDER_PARM_NAMES drives.
SETUP_REGION_PARM_NAMES = (
    "ipr_region_enable",
    "ipr_region_x",
    "ipr_region_y",
    "ipr_region_width",
    "ipr_region_height",
)

# The native extractor accepts a shutter centred on the frame, up to one frame
# either side, sampled at an odd step count from 3 to 9.
MOTION_PARM_NAMES = ("cycles_motion_blur", "cycles_shutter", "cycles_motion_samples")
MOTION_SAMPLE_COUNTS = ("3", "5", "7", "9")
MAX_SHUTTER_FRAMES = 2.0

# Sampling-quality controls the native snapshot validates: clamps are
# non-negative (0 disables), the filter is one Cycles supports, and its width is
# the native [0.01, 10] pixel range.
SAMPLING_PARM_NAMES = (
    "cycles_sample_clamp_direct",
    "cycles_sample_clamp_indirect",
    "cycles_pixel_filter",
    "cycles_pixel_filter_width",
    "cycles_seed",
    "cycles_use_light_tree",
)
# Shown with Advanced Sampling, tracked apart so a Target that predates them is recognised.
VOLUME_QUALITY_PARM_NAMES = ("cycles_volume_step_rate", "cycles_volume_max_steps")
PIXEL_FILTERS = ("box", "gaussian", "blackman_harris")
PIXEL_FILTER_LABELS = ("Box", "Gaussian", "Blackman-Harris")
PIXEL_FILTER_WIDTH_RANGE = (0.01, 10.0)
# Cycles' volume ray marching: a higher step rate takes fewer, longer steps (faster, noisier);
# max steps caps the steps along one ray. The ranges are Blender's and the native snapshot's.
VOLUME_STEP_RATE_RANGE = (0.01, 100.0)
VOLUME_MAX_STEPS_RANGE = (2, 65536)

# The Mist pass ramps from mist_start over mist_depth scene units, shaped by
# mist_falloff. The renderer only validates and applies the range when "mist" is
# an enabled AOV, so these sit with the AOV controls rather than with Image.
MIST_PARM_NAMES = ("cycles_mist_start", "cycles_mist_depth", "cycles_mist_falloff")

# The operand of the one conditional in this module that matches a substring
# rather than compares a value. It is shared because two rules depend on it and
# they must stay exact inverses: the mist controls hide when it does not match,
# and the label explaining their absence hides when it does. Written out twice
# they would drift the first time the pattern was corrected. _mist_template
# records why this has to be a regular expression rather than a glob.
MIST_AOV_MATCH = '"(.* )?mist( .*)?"'
# Depth and falloff are held away from zero for the reason the native ROP holds
# them there: Film zeroes mist_inv_depth at depth 0 and a zero exponent makes the
# falloff branch constant, either of which renders a flat, depth-free mask.
# Every minimum here is strict, matching the native ROP's PRM_RANGE_RESTRICTED
# (cycles_rop_node.cpp:215-217). Start's floor is zero rather than above it, and
# a strict minimum in Houdini clamps AT the bound, so the 0.0 default stays
# enterable while the negative the snapshot rejects (scene_snapshot.cpp:922,
# "mist_start < 0.0f") no longer is.
MIST_PARM_RANGES = {
    "cycles_mist_start": (0.0, 100.0, True),
    "cycles_mist_depth": (0.001, 1000.0, True),
    "cycles_mist_falloff": (0.01, 4.0, True),
}

# Every generic numeric parm declares its own range here. Without this the
# float branch handed all of them min=-16/max=16 -- cycles_exposure's real
# range, which is the only parm on this table that is legitimately negative --
# so defaults above 16 (focal length 50, sensor width 41.4214) pegged their
# slider and left 0 sitting mid-track, inviting a negative that
# apply_setup_camera_setting then rejected after the fact.
#
# Each low end below mirrors a rule validate_direct_target_settings or
# validate_direct_setup_settings already enforces, so a strict low end refuses
# the value in the field instead of raising on apply. High ends stay soft
# (max_is_strict False) wherever the renderer accepts more than a usable slider
# should span, which is why the validator's 31536000-second time limit is not
# the slider's end. (low, high, strict_low, strict_high)
DIRECT_PARM_RANGES: dict[str, tuple[float, float, bool, bool]] = {
    # The native snapshot's (and Blender's) volume ray-marching bounds.
    "cycles_volume_step_rate": (*VOLUME_STEP_RATE_RANGE, True, True),
    "cycles_volume_max_steps": (*VOLUME_MAX_STEPS_RANGE, True, True),
    # focal, aperture, focus and fstop are divisors or multipliers in the
    # projection, and apply_setup_camera_setting raises at or below zero.
    "camera_focal_length": (1.0, 300.0, True, False),
    "camera_sensor_width": (1.0, 100.0, True, False),
    "camera_focus_distance": (0.001, 100.0, True, False),
    "camera_fstop": (0.1, 32.0, True, False),
    # 0 disables the limit; the validator's ceiling is a year of seconds.
    "cycles_time_limit": (0.0, 600.0, True, False),
    # A 0..1 error target, and the validator bounds both ends.
    "cycles_adaptive_threshold": (0.0, 1.0, True, True),
    # Stops, so this one is genuinely signed. Both ends are the validator's.
    "cycles_exposure": (-16.0, 16.0, True, True),
    # The region mirrors validate_direct_setup_settings: origin is zero or
    # greater, extent strictly greater than zero.
    "ipr_region_x": (0, 8192, True, False),
    "ipr_region_y": (0, 8192, True, False),
    "ipr_region_width": (1, 8192, True, False),
    "ipr_region_height": (1, 8192, True, False),
    "resolution": (1, 8192, True, False),
    # Multiplies a preset; the product is clamped back into Resolution's range.
    "cycles_res_scale": (0.05, 2.0, True, False),
    "cycles_samples": (1, 4096, True, False),
    "cycles_adaptive_min_samples": (0, 4096, True, False),
    "cycles_max_bounce": (0, 64, True, False),
    "cycles_max_diffuse_bounce": (0, 64, True, False),
    "cycles_max_glossy_bounce": (0, 64, True, False),
    "cycles_max_transmission_bounce": (0, 64, True, False),
    "cycles_max_volume_bounce": (0, 64, True, False),
    "cycles_transparent_max_bounce": (0, 64, True, False),
}

# Bounding a parm answered half of "appropriately scaled, incremented and
# soft+hard bounded": a slider can sit in the right band and still be unusable.
# camera_focus_distance spans 0.001 to 100, so on a linear track everything
# closer than one scene unit lives inside the first pixel of it, and
# cycles_samples reaches its useful low counts in the first percent. A
# logarithmic track gives each decade equal width, which is what Octane does for
# every equivalent control -- maxsamples and minAdaptiveSamples are intlog,
# focalDepth, noiseThreshold and rayepsilon are log.
#
# Membership is restricted to parms whose declared low is strictly above zero,
# because a logarithmic track has no position for zero. That deliberately leaves
# cycles_time_limit, cycles_adaptive_min_samples and cycles_adaptive_threshold
# linear: each treats zero as a real value rather than an empty floor, so
# raising a low end to suit the widget would change what the parm means.
# _apply_declared_look enforces the restriction rather than trusting this list.
DIRECT_PARM_LOG_SLIDERS = frozenset(
    {
        "camera_focus_distance",
        "cycles_samples",
        "cycles_volume_step_rate",
        "cycles_volume_max_steps",
    }
)

SETUP_CAMERA_PARM_MAP = {
    "camera_focal_length": "focal",
    "camera_sensor_width": "aperture",
    "camera_focus_distance": "focus",
    "camera_fstop": "fstop",
}


class DirectSetupIncomplete(ValueError, RuntimeError):
    """A Render Setup link that is not filled in yet, as opposed to a broken one.

    Starting the viewport or rendering fills these links in. A settings edit on
    an unfinished Setup stays quiet instead of reporting one, and the message is
    written for the artist because it reaches the Houdini UI as-is.
    """

    artist_facing = True


NO_GEOMETRY_MESSAGE = (
    "Cycles has no geometry to render. Add a Geometry Object to /obj, or turn on "
    "the display flag of a hidden one, then turn on the Cycles viewport or render again."
)


def missing_setup_link(label: str) -> DirectSetupIncomplete:
    return DirectSetupIncomplete(
        f"This Cycles Render Setup has no {label} linked yet. Turn on the Cycles "
        "viewport or render from the Setup and it links one for you."
    )


def run_for_artist(action: Any, *, hou_module: Any | None = None) -> Any:
    """Run one node button or parameter callback the way every menu action runs.

    Every Setup and Target callback goes through here; see artist_messages for
    what the artist sees for a refusal, a Houdini error and a bug.
    """
    from . import artist_messages

    return artist_messages.run_for_artist(action, hou_module=hou_module)


def _required_string(values: Mapping[str, Any], name: str) -> str:
    value = values.get(name, "")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Direct Cycles requires {name}")
    return value.strip()


def _required_link(values: Mapping[str, Any], name: str, label: str) -> str:
    value = values.get(name, "")
    if not isinstance(value, str) or not value.strip():
        raise missing_setup_link(label)
    return value.strip()


def _links(value: Any, *, label: str, context: str, optional: bool = False) -> tuple[str, ...]:
    if not isinstance(value, str):
        raise ValueError(f"Direct Cycles {label} must be a string")
    links = tuple(part for part in value.split() if part)
    if not links and not optional:
        raise DirectSetupIncomplete(NO_GEOMETRY_MESSAGE)
    for link in links:
        if not link.startswith(context):
            raise ValueError(f"Direct Cycles {label} must be below {context}: {link}")
    return links


@dataclass(frozen=True)
class DirectSetupLinks:
    direct_rop_path: str
    source_obj_paths: tuple[str, ...]
    source_sop_paths: tuple[str, ...]
    camera_path: str
    use_depth_of_field: bool
    light_paths: tuple[str, ...]
    environment_path: str
    material_target_path: str
    material_path: str
    device: direct_product_graph.DirectDeviceSelection
    ipr_region_enabled: bool
    ipr_region_x: int
    ipr_region_y: int
    ipr_region_width: int
    ipr_region_height: int
    ipr_session_id: str
    ipr_state: str
    ipr_update_policy: str
    ipr_last_update_kind: str

    def as_mapping(self) -> dict[str, Any]:
        return {
            "direct_rop_path": self.direct_rop_path,
            "source_obj_paths": " ".join(self.source_obj_paths),
            "source_sop_paths": " ".join(self.source_sop_paths),
            "camera_path": self.camera_path,
            "use_depth_of_field": self.use_depth_of_field,
            "light_paths": " ".join(self.light_paths),
            "environment_path": self.environment_path,
            "material_target_path": self.material_target_path,
            "material_path": self.material_path,
            "requested_device_type": self.device.backend,
            "requested_device_id": self.device.device_id,
            "ipr_region_enable": self.ipr_region_enabled,
            "ipr_region_x": self.ipr_region_x,
            "ipr_region_y": self.ipr_region_y,
            "ipr_region_width": self.ipr_region_width,
            "ipr_region_height": self.ipr_region_height,
            "ipr_session_id": self.ipr_session_id,
            "ipr_state": self.ipr_state,
            "ipr_update_policy": self.ipr_update_policy,
            "ipr_last_update_kind": self.ipr_last_update_kind,
        }


def validate_direct_setup_links(values: Mapping[str, Any]) -> DirectSetupLinks:
    """Validate the complete direct scene and IPR link state before use."""
    direct_rop_path = _required_link(values, "direct_rop_path", "Cycles ROP")
    if not direct_rop_path.startswith("/out/"):
        raise ValueError("Direct Cycles direct ROP must be below /out")
    source_obj_paths = _links(values.get("source_obj_paths"), label="source objects", context="/obj/")
    source_sop_paths = _links(values.get("source_sop_paths"), label="source SOPs", context="/obj/")
    camera_path = _required_link(values, "camera_path", "camera")
    if not camera_path.startswith("/obj/"):
        raise ValueError("Direct Cycles camera must be below /obj")
    light_paths = _links(values.get("light_paths"), label="lights", context="/obj/", optional=True)
    environment_links = _links(values.get("environment_path"), label="environment", context="/obj/", optional=True)
    material_target_path = _required_link(values, "material_target_path", "Render Target")
    if not material_target_path.startswith("/mat/"):
        raise ValueError("Direct Cycles render target must be below /mat")
    material_path = str(values.get("material_path", "")).strip()
    if material_path and not material_path.startswith("/mat/"):
        raise ValueError("Direct Cycles material must be below /mat")
    device = direct_product_graph.DirectDeviceSelection(
        values.get("requested_device_type", ""), values.get("requested_device_id", "")
    )
    try:
        region_x = int(values.get("ipr_region_x", 0))
        region_y = int(values.get("ipr_region_y", 0))
        region_width = int(values.get("ipr_region_width", 640))
        region_height = int(values.get("ipr_region_height", 360))
    except (TypeError, ValueError) as exc:
        raise ValueError("Direct Cycles IPR region values must be integers") from exc
    region_enabled = bool(values.get("ipr_region_enable", False))
    if region_enabled and (region_x < 0 or region_y < 0):
        raise ValueError("Direct Cycles IPR region x and y must be zero or greater")
    if region_enabled and (region_width <= 0 or region_height <= 0):
        raise ValueError("Direct Cycles IPR region width and height must be greater than zero")
    ipr_state = str(values.get("ipr_state", "")).strip().lower()
    if ipr_state not in {
        "idle",
        "empty",
        "starting",
        "running",
        "rendering",
        "paused",
        "cancelled",
        "failed",
    }:
        raise ValueError("Direct Cycles IPR state is invalid")
    ipr_update_policy = str(values.get("ipr_update_policy", "")).strip().lower()
    if ipr_update_policy not in {"incremental", "restart"}:
        raise ValueError("Direct Cycles IPR update policy is invalid")
    last_update_kind = str(values.get("ipr_last_update_kind", "")).strip().lower()
    native_update_kinds = {"camera", "object", "light", "material", "geometry", "passes", "device"}
    native_update_results = {
        "incremental",
        "session_preserving_rebuild",
        "restart_required",
        "unsupported",
    }
    last_update_parts = last_update_kind.split(":") if last_update_kind else []
    native_update = (
        len(last_update_parts) in {2, 3}
        and last_update_parts[0] in native_update_kinds
        and last_update_parts[1] in native_update_results
        and (
            len(last_update_parts) == 2
            or last_update_parts[2] in {"explicit_restart_required", "restarted"}
        )
    )
    if last_update_kind and last_update_kind not in {
        "start",
        "cancel",
        "incremental",
        "restart",
        "explicit_restart",
    } and not native_update:
        raise ValueError("Direct Cycles last IPR update kind is invalid")
    return DirectSetupLinks(
        direct_rop_path=direct_rop_path,
        source_obj_paths=source_obj_paths,
        source_sop_paths=source_sop_paths,
        camera_path=camera_path,
        use_depth_of_field=bool(values.get("use_depth_of_field", False)),
        light_paths=light_paths,
        environment_path=environment_links[0] if environment_links else "",
        material_target_path=material_target_path,
        material_path=material_path,
        device=device,
        ipr_region_enabled=region_enabled,
        ipr_region_x=region_x,
        ipr_region_y=region_y,
        ipr_region_width=region_width,
        ipr_region_height=region_height,
        ipr_session_id=str(values.get("ipr_session_id", "")).strip(),
        ipr_state=ipr_state,
        ipr_update_policy=ipr_update_policy,
        ipr_last_update_kind=last_update_kind,
    )


def _eval_string(node: Any, name: str) -> str:
    parm = node.parm(name)
    if parm is None:
        return ""
    reader = getattr(parm, "evalAsString", None)
    return str(reader() if callable(reader) else parm.eval()).strip()


def _set_parm(node: Any, name: str, value: Any) -> None:
    parm = node.parm(name)
    if parm is None:
        raise RuntimeError(f"{node.path()} is missing required parameter {name}")
    reader = getattr(parm, "eval", None)
    if callable(reader) and reader() == value:
        return
    parm.set(value)


def _set_node_value(node: Any, name: str, value: Any) -> None:
    if isinstance(value, tuple):
        tuple_reader = getattr(node, "parmTuple", None)
        tuple_parm = tuple_reader(name) if callable(tuple_reader) else None
        if tuple_parm is not None:
            reader = getattr(tuple_parm, "eval", None)
            current = reader() if callable(reader) else None
            if current is not None and tuple(current) == value:
                return
            tuple_parm.set(value)
            return
    _set_parm(node, name, value)


def _setup_values(node: Any) -> dict[str, Any]:
    return {
        spec.name: (
            node.parm(spec.name).eval()
            if spec.kind not in {"string", "node", "node_list", "file", "menu"}
            else _eval_string(node, spec.name)
        )
        for spec in SETUP_PARM_SPECS
        if node.parm(spec.name) is not None
    }


def _target_values(node: Any) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for spec in TARGET_PARM_SPECS:
        if spec.kind == "int2":
            tuple_reader = getattr(node, "parmTuple", None)
            tuple_parm = tuple_reader(spec.name) if callable(tuple_reader) else None
            parm = tuple_parm if tuple_parm is not None else node.parm(spec.name)
            if parm is not None:
                values[spec.name] = tuple(parm.eval())
            continue
        parm = node.parm(spec.name)
        if parm is None:
            continue
        values[spec.name] = (
            _eval_string(node, spec.name)
            if spec.kind in {"string", "file", "menu"}
            else parm.eval()
        )
    return values


def _node_type_name(node: Any) -> str:
    try:
        return str(node.type().name())
    except Exception:
        return ""


@dataclass(frozen=True)
class DirectAovOutput:
    """One AOV's EXR overrides, as the artist authored them on a multiparm row."""

    aov: str
    bit_depth: str = DIRECT_AOV_OUTPUT_INHERIT
    compression: str = DIRECT_AOV_OUTPUT_INHERIT
    separate_file: bool = False
    output_path: str = ""


def read_direct_aov_outputs(node: Any) -> tuple[DirectAovOutput, ...]:
    """Read the per-AOV output multiparm rows, newest authored values first."""
    parm = node.parm(AOV_OUTPUT_MULTIPARM)
    if parm is None:
        # A Setup or Target built before this control simply has no overrides,
        # which is the same file the renderer has always written.
        return ()
    rows: list[DirectAovOutput] = []
    for index in range(1, int(parm.eval()) + 1):
        toggle = node.parm(f"aovout_separate{index}")
        rows.append(
            DirectAovOutput(
                aov=_eval_string(node, f"aovout_aov{index}").lower(),
                bit_depth=_eval_string(node, f"aovout_bit_depth{index}").lower()
                or DIRECT_AOV_OUTPUT_INHERIT,
                compression=_eval_string(node, f"aovout_compression{index}").lower()
                or DIRECT_AOV_OUTPUT_INHERIT,
                separate_file=bool(toggle.eval()) if toggle is not None else False,
                output_path=_eval_string(node, f"aovout_path{index}"),
            )
        )
    return tuple(rows)


def _comparable_output_path(path: str) -> str:
    """Compare host paths without touching files or changing authored spelling.

    Houdini expands parameter variables before this boundary. On Windows,
    abspath uses Win32 full-path rules, including drive-relative paths and
    trailing dots in ordinary directory components. Namespace paths have
    different parsing rules and are deliberately unsupported here. Links and
    filesystem-specific identities (including short names) are not resolved.
    """
    if os.name == "nt":
        if path.replace("/", "\\").startswith(("\\\\?\\", "\\\\.\\")):
            raise ValueError("Direct Cycles output paths cannot use a Windows namespace prefix")
        return ntpath.abspath(path)
    return posixpath.abspath(path)


def _output_paths_equal(left: str, right: str) -> bool:
    if os.name != "nt":
        return left == right
    # Python lower/casefold can merge names Windows keeps distinct (e.g. K
    # and Kelvin sign). Use the OS ordinal comparison, not Unicode folding.
    import ctypes

    compare = ctypes.windll.kernel32.CompareStringOrdinal
    compare.argtypes = (ctypes.c_wchar_p, ctypes.c_int, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_bool)
    result = compare(left, -1, right, -1, True)
    if result == 0:
        raise ctypes.WinError()
    return result == 2  # CSTR_EQUAL


def validate_direct_aov_outputs(
    rows: Sequence[DirectAovOutput], *, aovs: Sequence[str], output_path: str
) -> tuple[DirectAovOutput, ...]:
    """Refuse per-AOV overrides the renderer would reject, with the artist present.

    These are the renderer's own rules restated. Restating them is worth the
    duplication because the renderer can only complain once the render has
    started and the scene has been extracted, whereas a Target rejects the edit
    while the artist is still looking at the row that caused it.
    """
    enabled = set(aovs)
    seen_aovs: set[str] = set()
    seen_paths: list[str] = []
    main_path = _comparable_output_path(output_path) if output_path else ""
    for row in rows:
        if row.aov not in enabled:
            raise ValueError(
                f"Direct Cycles per-AOV output names a pass that is not enabled: {row.aov or '(none)'}"
            )
        if row.aov in seen_aovs:
            raise ValueError(f"Direct Cycles per-AOV output is duplicated: {row.aov}")
        seen_aovs.add(row.aov)
        if row.bit_depth not in DIRECT_AOV_BIT_DEPTHS:
            raise ValueError(f"Direct Cycles per-AOV bit depth is unsupported: {row.bit_depth}")
        if row.compression not in DIRECT_AOV_OUTPUT_COMPRESSIONS:
            raise ValueError(
                f"Direct Cycles per-AOV EXR compression is unsupported: {row.compression}"
            )
        if row.output_path and not row.separate_file:
            raise ValueError(
                f"Direct Cycles per-AOV output path for {row.aov} needs its separate layer enabled"
            )
        # The record is one line of pipe-separated fields, so a path carrying
        # either separator would be read back as a different set of fields.
        if "|" in row.output_path or "\n" in row.output_path:
            raise ValueError(
                f"Direct Cycles per-AOV output path for {row.aov} cannot contain a '|' or a newline"
            )
        if not row.separate_file:
            continue
        if not row.output_path:
            raise ValueError(f"Direct Cycles separate layer for {row.aov} needs an output path")
        if not row.output_path.lower().endswith(".exr"):
            raise ValueError(f"Direct Cycles separate layer for {row.aov} must be written as .exr")
        path = _comparable_output_path(row.output_path)
        if main_path and _output_paths_equal(path, main_path):
            raise ValueError(
                f"Direct Cycles separate layer for {row.aov} would overwrite the main output"
            )
        if any(_output_paths_equal(path, previous) for previous in seen_paths):
            raise ValueError(f"Direct Cycles separate layers share one output path: {row.output_path}")
        seen_paths.append(path)
    return tuple(rows)


def format_direct_aov_outputs(rows: Sequence[DirectAovOutput]) -> str:
    """Compose the ROP's per-AOV record: one row per line, five '|' fields."""
    return "\n".join(
        "|".join(
            (
                row.aov,
                "" if row.bit_depth == DIRECT_AOV_OUTPUT_INHERIT else row.bit_depth,
                "" if row.compression == DIRECT_AOV_OUTPUT_INHERIT else row.compression,
                "1" if row.separate_file else "0",
                row.output_path,
            )
        )
        for row in rows
    )


def _copy_direct_aov_outputs(source: Any, destination: Any) -> None:
    """Mirror the per-AOV multiparm rows onto the paired node.

    A multiparm cannot ride the flat name-by-name copy the other render settings
    use, so the row count is matched first and then each row is copied by its
    instanced parameter name.
    """
    destination_parm = destination.parm(AOV_OUTPUT_MULTIPARM)
    source_parm = source.parm(AOV_OUTPUT_MULTIPARM)
    if destination_parm is None or source_parm is None:
        return
    count = int(source_parm.eval())
    _set_parm(destination, AOV_OUTPUT_MULTIPARM, count)
    for index in range(1, count + 1):
        for prefix in AOV_OUTPUT_ROW_PARMS:
            name = f"{prefix}{index}"
            parm = source.parm(name)
            if parm is None or destination.parm(name) is None:
                continue
            _set_parm(destination, name, parm.eval())


def apply_target_settings_to_rop(
    target: Any, rop: Any, *, include_output: bool = True
) -> DirectTargetSettings:
    """Author the supported Render Target settings to the native ROP."""
    if _node_type_name(target) != TARGET_HDA_TYPE:
        raise RuntimeError(f"Expected {TARGET_HDA_TYPE}, got {_node_type_name(target) or 'unknown'}")
    if _node_type_name(rop) != direct_product_graph.OUTPUT_TYPE:
        raise RuntimeError(
            f"Expected {direct_product_graph.OUTPUT_TYPE}, got {_node_type_name(rop) or 'unknown'}"
        )
    # A Target edited directly has no callback to keep the pair consistent, so the
    # read that feeds the renderer is where a dropped display pass gets repaired
    # and where a resolution preset picked on the Target itself is resolved.
    reconcile_display_aov(target)
    effective_resolution = resolve_render_resolution(target)
    settings = validate_direct_target_settings(_target_values(target))
    for name, value in (
        ("samples", settings.samples),
        ("time_limit", settings.time_limit),
        ("use_adaptive_sampling", settings.use_adaptive_sampling),
        ("adaptive_threshold", settings.adaptive_threshold),
        ("adaptive_min_samples", settings.adaptive_min_samples),
        ("max_bounces", settings.max_bounce),
        ("max_diffuse_bounces", settings.max_diffuse_bounce),
        ("max_glossy_bounces", settings.max_glossy_bounce),
        ("max_transmission_bounces", settings.max_transmission_bounce),
        ("max_volume_bounces", settings.max_volume_bounce),
        ("transparent_max_bounces", settings.transparent_max_bounce),
        ("use_denoise", settings.use_denoise),
        ("resolution", effective_resolution or settings.resolution),
        ("exposure", settings.exposure_stops),
        ("transparent_background", settings.transparent_background),
        ("aovs", " ".join(settings.aovs)),
        ("ipr_display_aov", settings.display_aov),
        ("exr_compression", settings.exr_compression),
    ):
        _set_node_value(rop, name, value)
    # A Target built before it had motion controls leaves the ROP's own Motion tab in charge.
    if target.parm("cycles_motion_blur") is not None:
        half_shutter = settings.shutter / 2.0
        for name, value in (
            ("motion_blur", settings.motion_blur),
            ("shutter_open", -half_shutter),
            ("shutter_close", half_shutter),
            ("motion_samples", settings.motion_samples),
        ):
            _set_node_value(rop, name, value)
    # Likewise a Target built before it had sampling controls leaves the ROP's own values alone.
    if target.parm("cycles_seed") is not None:
        for name, value in (
            ("sample_clamp_direct", settings.sample_clamp_direct),
            ("sample_clamp_indirect", settings.sample_clamp_indirect),
            ("pixel_filter", settings.pixel_filter),
            ("pixel_filter_width", settings.pixel_filter_width),
            ("seed", settings.seed),
            ("use_light_tree", settings.use_light_tree),
        ):
            _set_node_value(rop, name, value)
    # A Target built before it had volume quality controls leaves the ROP's own values alone.
    if target.parm("cycles_volume_step_rate") is not None:
        _set_node_value(rop, "volume_step_rate", settings.volume_step_rate)
        _set_node_value(rop, "volume_max_steps", settings.volume_max_steps)
    # And a Target built before it had mist controls leaves the ROP's own range
    # alone rather than stamping Film's defaults over an artist's tuning.
    if target.parm("cycles_mist_depth") is not None:
        for name, value in (
            ("mist_start", settings.mist_start),
            ("mist_depth", settings.mist_depth),
            ("mist_falloff", settings.mist_falloff),
        ):
            _set_node_value(rop, name, value)
    output_path = _eval_string(target, "output_path").strip()
    # Setup renders keep the native ROP's output authority. Validate against
    # the path that will actually be written, including an empty Target path.
    effective_output = output_path if include_output and output_path else _eval_string(rop, "output").strip()
    # A Target built before it had per-AOV output controls leaves the ROP's own
    # record alone rather than clearing overrides it cannot see.
    if target.parm(AOV_OUTPUT_MULTIPARM) is not None:
        _set_node_value(
            rop,
            "aov_outputs",
            format_direct_aov_outputs(
                validate_direct_aov_outputs(
                    read_direct_aov_outputs(target),
                    aovs=settings.aovs,
                    output_path=effective_output,
                )
            ),
        )
    if include_output and output_path:
        _set_node_value(rop, "output", output_path)
    return settings


def apply_target_aov_preset(node: Any) -> tuple[str, ...]:
    """Apply the selected artist-facing AOV preset to the Render Target."""
    preset = _eval_string(node, "cycles_aov_preset").strip().lower()
    try:
        aovs = DIRECT_AOV_PRESETS[preset]
    except KeyError as error:
        raise ValueError(f"Direct Cycles AOV preset is unsupported: {preset}") from error
    _set_node_value(node, "cycles_aovs", " ".join(aovs))
    _set_node_value(node, "cycles_display_aov", "combined")
    return aovs


def _eval_int2(node: Any, name: str) -> tuple[int, int] | None:
    """Read an int2 parm through the same tuple reader the values path uses."""
    tuple_reader = getattr(node, "parmTuple", None)
    parm = tuple_reader(name) if callable(tuple_reader) else None
    if parm is None:
        parm = node.parm(name)
    if parm is None:
        return None
    values = tuple(int(value) for value in parm.eval())
    if len(values) != 2:
        return None
    return (values[0], values[1])


def resolve_render_resolution(node: Any) -> tuple[int, int] | None:
    """Return the resolution a render should use: the base times the scale.

    Resolution is always the *base*. A named preset writes its own dimensions
    there so the artist can see what the preset chose; Custom leaves whatever
    they typed. The scaled product is never written back, which is what lets the
    multiplier act on a typed resolution as readily as on a preset: the ROP write
    path resolves this on every render, and a product that wrote itself back
    would compound once per call.

    Returns None for a node built before these controls existed.
    """
    if node.parm("cycles_res_preset") is None:
        return None
    preset = _eval_string(node, "cycles_res_preset").strip().lower()
    try:
        preset_base = DIRECT_RESOLUTION_PRESETS[preset]
    except KeyError as error:
        raise ValueError(f"Direct Cycles resolution preset is unsupported: {preset}") from error
    if preset_base:
        base = (int(preset_base[0]), int(preset_base[1]))
        _set_node_value(node, "resolution", base)
    else:
        base = _eval_int2(node, "resolution")
        if base is None:
            return None
    scale_parm = node.parm("cycles_res_scale")
    scale = float(scale_parm.eval()) if scale_parm is not None else 1.0
    low, high, _strict_low, _strict_high = DIRECT_PARM_RANGES["resolution"]
    resolved = tuple(
        max(int(low), min(int(high), int(round(value * scale)))) for value in base
    )
    return (resolved[0], resolved[1])


def reconcile_display_aov(node: Any) -> str:
    """Keep the IPR Display AOV of a Setup or a Render Target inside its pass set.

    Dropping the pass an artist happens to be displaying is an ordinary edit, and
    the renderer requires the display pass to be allocated
    (``scene_snapshot`` rejects a display AOV that is not in the AOV set). Without
    a fallback the edit raises, and because every later Setup edit re-validates the
    same pair, one dropped pass wedges the whole render-settings surface until the
    artist notices and repairs the display pass by hand. Falling back to Beauty
    matches what the preset path already does.

    The Render Target carries the same pair but is deliberately a callback-free
    data node, so a Target edited directly stays inconsistent until its values are
    read for a render. Reconciling at those reads keeps the Target's design intact
    and still refuses to turn a dropped pass into a render-time failure.
    """
    aovs = _eval_string(node, "cycles_aovs").split()
    display = _eval_string(node, "cycles_display_aov").strip()
    if display in aovs:
        return display
    _set_node_value(node, "cycles_display_aov", "combined")
    return "combined"


def copy_setup_render_settings_to_target(
    setup: Any, target: Any, *, changed_name: str = ""
) -> DirectTargetSettings:
    """Write the Setup's visible renderer controls to its linked Render Target."""
    if changed_name and changed_name not in SETUP_RENDER_PARM_NAMES:
        raise ValueError(f"Unsupported Cycles Setup render setting: {changed_name}")
    if changed_name == "cycles_aov_preset":
        apply_target_aov_preset(setup)
    if changed_name in RESOLUTION_PRESET_PARM_NAMES:
        resolve_render_resolution(setup)
    reconcile_display_aov(setup)
    values = _target_values(setup)
    for name in SETUP_RENDER_PARM_NAMES:
        if name in values:
            _set_node_value(target, name, values[name])
    _copy_direct_aov_outputs(setup, target)
    return validate_direct_target_settings(_target_values(target))


def copy_target_render_settings_to_setup(target: Any, setup: Any) -> None:
    """Populate the visible Setup surface from an existing Render Target."""
    values = _target_values(target)
    for name in SETUP_RENDER_PARM_NAMES:
        if name in values:
            _set_node_value(setup, name, values[name])
    _copy_direct_aov_outputs(target, setup)


def apply_setup_render_setting(
    node: Any, changed_name: str, *, hou_module: Any | None = None
) -> DirectTargetSettings | None:
    """Apply one visible Setup edit through the authoritative Target and ROP.

    An unfinished Setup keeps the edit on itself and returns None. Starting the
    viewport or rendering links the missing nodes and carries the settings over,
    so a settings edit never creates nodes and never reports a missing link.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    target_path = _eval_string(node, "material_target_path")
    target = hou.node(target_path) if target_path else None
    if target is None:
        return None
    if _node_type_name(target) != TARGET_HDA_TYPE:
        raise RuntimeError(
            f"Cycles Render Setup links an invalid Render Target: {target_path}"
        )
    try:
        _ensure_setup_device(node, hou_module=hou)
    except DirectSetupIncomplete:
        return None
    settings = copy_setup_render_settings_to_target(
        node, target, changed_name=changed_name
    )
    try:
        links = apply_setup_to_rop(node, hou_module=hou, include_target_output=True)
    except DirectSetupIncomplete:
        return settings
    _update_active_ipr(node, links, 5, hou_module=hou)
    return settings


def apply_setup_render_region(
    node: Any, changed_name: str, *, hou_module: Any | None = None
) -> Any | None:
    """Apply one visible Render Region edit to the ROP and any running IPR.

    The region changes the Session's buffer layout, so the renderer answers the
    passes update with a restart it performs itself. Without this callback the
    visible region controls only reached the ROP the next time some other Setup
    edit happened to push the whole setup across.
    """
    if changed_name not in SETUP_REGION_PARM_NAMES:
        raise ValueError(f"Unsupported Cycles Setup render region setting: {changed_name}")
    try:
        return apply_setup_ipr_update(node, "passes", hou_module=hou_module)
    except DirectSetupIncomplete:
        return None


def sync_setup_camera_from_bound(node: Any, *, hou_module: Any | None = None) -> Any:
    """Read the standard OBJ camera into the visible Cycles camera controls."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    from . import direct_camera

    camera = direct_camera.resolve_camera(node, hou_module=hou)
    for setup_name, camera_name in SETUP_CAMERA_PARM_MAP.items():
        parm = camera.parm(camera_name)
        if parm is None:
            raise RuntimeError(f"{camera.path()} is missing required camera parameter {camera_name}")
        reader = getattr(parm, "eval", None)
        value = reader() if callable(reader) else parm.evalAsString()
        _set_node_value(node, setup_name, float(value))
    return camera


def apply_setup_camera_setting(
    node: Any, changed_name: str, *, hou_module: Any | None = None
) -> Any:
    """Apply one Cycles camera-tab edit to the bound OBJ camera and live IPR.

    Returns None while the Setup is unfinished, like the other settings edits.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    if changed_name not in SETUP_CAMERA_PARM_MAP and changed_name not in {
        "camera_path",
        "use_depth_of_field",
    }:
        raise ValueError(f"Unsupported Cycles Setup camera setting: {changed_name}")
    try:
        if changed_name == "camera_path":
            sync_setup_camera_from_bound(node, hou_module=hou)
        elif changed_name in SETUP_CAMERA_PARM_MAP:
            from . import direct_camera

            camera = direct_camera.resolve_camera(node, hou_module=hou)
            value = float(node.parm(changed_name).eval())
            if value <= 0.0:
                label = next(spec.label for spec in SETUP_PARM_SPECS if spec.name == changed_name)
                raise ValueError(f"{label} must be greater than zero")
            _set_node_value(camera, SETUP_CAMERA_PARM_MAP[changed_name], value)
        return apply_setup_ipr_update(node, "camera", hou_module=hou)
    except DirectSetupIncomplete:
        return None


def _refresh_source_sops(node: Any, *, hou_module: Any) -> None:
    """Derive Source SOPs from Source Objects' render SOPs, so the two never disagree.

    Source SOPs is not an artist setting: it records which SOP each linked object
    renders. It is refreshed whenever every linked object resolves; an
    unresolved object is left for link validation to report.
    """
    object_paths = _eval_string(node, "source_obj_paths").split()
    render_paths = []
    for path in object_paths:
        source = hou_module.node(path)
        render_reader = getattr(source, "renderNode", None)
        render_node = render_reader() if callable(render_reader) else None
        if render_node is None:
            return
        render_paths.append(render_node.path())
    joined = " ".join(render_paths)
    if render_paths and _eval_string(node, "source_sop_paths") != joined:
        with _without_undo(hou_module):
            _set_parm(node, "source_sop_paths", joined)


def apply_setup_to_rop(
    node: Any,
    *,
    hou_module: Any | None = None,
    include_target_output: bool = False,
) -> DirectSetupLinks:
    """Apply the graph-visible facade to the one authoritative direct ROP."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    from . import direct_light, direct_ipr

    _ensure_setup_device(node, hou_module=hou)
    _refresh_source_sops(node, hou_module=hou)
    links = validate_direct_setup_links(_setup_values(node))
    rop = hou.node(links.direct_rop_path)
    if rop is None:
        raise missing_setup_link("Cycles ROP")
    if rop.type().name() != direct_product_graph.OUTPUT_TYPE:
        raise RuntimeError(
            f"Direct Render Setup links an invalid Cycles ROP: {links.direct_rop_path}"
        )
    backend_index = direct_ipr.device_backend_index(rop, links.device.backend)

    linked_target = hou.node(links.material_target_path)
    target_settings: DirectTargetSettings | None = None
    material_path = links.material_path
    if linked_target is not None and _node_type_name(linked_target) == TARGET_HDA_TYPE:
        # Validate first. Applying the facade is transactional: an invalid
        # material or light link must not leave a partially modified ROP.
        reconcile_display_aov(linked_target)
        target_settings = validate_direct_target_settings(_target_values(linked_target))
    elif not material_path and linked_target is not None:
        # TASK-239 temporarily stored the actual material in material_target_path.
        # Preserve those scenes while new graphs use separate target/material links.
        material_path = links.material_target_path
    elif linked_target is None:
        raise missing_setup_link("Render Target")
    else:
        raise RuntimeError(
            f"Direct Render Setup links an invalid Render Target: {links.material_target_path}"
        )
    material = hou.node(material_path) if material_path else None
    if material is None:
        raise missing_setup_link("material")
    if _node_type_name(material) == TARGET_HDA_TYPE:
        raise RuntimeError(
            "Direct Render Setup requires a native Cycles material in Material"
        )

    resolved_lights: list[str] = []
    environment_path = ""
    # Keep artist facades as observer roots. The renderer resolves their children;
    # watching only a hidden child misses parameter and visibility edits on its HDA.
    for path in links.light_paths:
        reference = direct_light.resolve_path(path, hou_module=hou)
        if reference.role == "environment":
            if environment_path:
                raise ValueError("Direct Cycles accepts one environment light; remove the duplicate dome")
            environment_path = reference.facade_path
        else:
            resolved_lights.append(reference.facade_path)
    if links.environment_path:
        reference = direct_light.resolve_path(links.environment_path, hou_module=hou)
        if reference.role != "environment":
            raise ValueError("Environment must reference a dome Cycles Light or standard envlight")
        if environment_path and environment_path != reference.facade_path:
            raise ValueError("Direct Cycles accepts one environment light; remove the duplicate dome")
        environment_path = reference.facade_path

    if not links.light_paths:
        raise missing_setup_link("light")
    if not resolved_lights:
        raise DirectSetupIncomplete(
            "Cycles needs at least one light that is not a dome or environment light. "
            "Add a Cycles Light and link it in the Setup's Lights, then try again."
        )
    if linked_target is not None and target_settings is not None:
        apply_target_settings_to_rop(
            linked_target, rop, include_output=include_target_output
        )
    values = [
        ("source_objs", " ".join(links.source_obj_paths)),
        ("source_obj", links.source_obj_paths[0]),
        ("camera", links.camera_path),
        ("use_dof", bool(links.use_depth_of_field)),
        ("lights", " ".join(resolved_lights)),
        ("light", resolved_lights[0]),
        ("environment", environment_path),
        ("material", material_path),
        ("device_type", backend_index),
        ("device_id", links.device.device_id),
        ("ipr_region_enable", links.ipr_region_enabled),
        ("ipr_region_x", links.ipr_region_x),
        ("ipr_region_y", links.ipr_region_y),
        ("ipr_region_width", links.ipr_region_width),
        ("ipr_region_height", links.ipr_region_height),
    ]
    # A Setup authored before the overlay existed has no toggle to read, and a ROP
    # built before it has no parm to write; neither is a reason to fail an apply.
    hud = node.parm("cycles_viewport_hud")
    if hud is not None and rop.parm("ipr_hud") is not None:
        values.append(("ipr_hud", bool(hud.eval())))
    for name, value in values:
        _set_node_value(rop, name, value)
    return links


def apply_target_to_linked_rop(node: Any, *, hou_module: Any | None = None) -> DirectSetupLinks:
    """Apply one Render Target and refresh an active IPR without replacing its Session."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    obj = hou.node("/obj")
    setups = tuple(
        child
        for child in (obj.children() if obj is not None else ())
        if _node_type_name(child) == SETUP_HDA_TYPE
        and _eval_string(child, "material_target_path") == str(node.path())
    )
    if len(setups) != 1:
        raise RuntimeError(
            f"Cycles Direct Render Target must link to exactly one Direct Render Setup; found {len(setups)}"
        )
    setup = setups[0]
    links = apply_setup_to_rop(setup, hou_module=hou, include_target_output=True)
    # The Setup keeps a hidden mirror of these settings for scenes and scripts
    # that read it. Refresh it so a later Setup-side copy can never push stale
    # values back over the Target, which is the only place artists edit them.
    copy_target_render_settings_to_setup(node, setup)
    _update_active_ipr(setup, links, 5, hou_module=hou)
    return links


def apply_target_render_setting(
    node: Any, changed_name: str, *, hou_module: Any | None = None
) -> DirectSetupLinks | None:
    """Apply one Render Target edit to the ROP and any running viewport.

    The Target owns every render setting. A Target that no Setup links yet keeps
    the edit on itself; linking it later carries the value over.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    if changed_name not in SETUP_RENDER_PARM_NAMES:
        raise ValueError(f"Unsupported Cycles Render Target setting: {changed_name}")
    if changed_name == "cycles_aov_preset":
        apply_target_aov_preset(node)
    if changed_name in RESOLUTION_PRESET_PARM_NAMES:
        resolve_render_resolution(node)
    reconcile_display_aov(node)
    obj = hou.node("/obj")
    linked = any(
        _node_type_name(child) == SETUP_HDA_TYPE
        and _eval_string(child, "material_target_path") == str(node.path())
        for child in (obj.children() if obj is not None else ())
    )
    if not linked:
        return None
    try:
        return apply_target_to_linked_rop(node, hou_module=hou)
    except DirectSetupIncomplete:
        return None


def show_linked_render_target(node: Any, *, hou_module: Any | None = None) -> Any:
    """Select the Setup's Render Target so its settings open in the Parameter pane."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    path = _eval_string(node, "material_target_path")
    target = hou.node(path) if path else None
    if target is None:
        raise DirectSetupIncomplete(
            "This Cycles Render Setup has no Render Target yet. Turn the Cycles "
            "Viewport on once and it creates one in /mat."
        )
    target.setSelected(True, clear_all_selected=True)
    target.setCurrent(True, clear_all_selected=True)
    return target


def _without_undo(hou_module: Any) -> contextlib.AbstractContextManager[Any]:
    """Keep renderer readback off the artist's undo stack.

    The Setup mirrors native IPR status several times a second. Those writes are
    display state, not edits: recorded as undo entries they bury the artist's
    last real change, so Ctrl+Z reverts a status string instead of a delete.
    """
    disabler = getattr(getattr(hou_module, "undos", None), "disabler", None)
    return disabler() if callable(disabler) else contextlib.nullcontext()


def _report_viewport_status(setup: Any, summary: str, *, hou_module: Any, failed: bool = False) -> None:
    """Show the Cycles viewport status where Houdini reports status: its status bar and console.

    The Scene Viewer HUD carries the live renderer, device and progress. The
    Setup has no editable status field; a status an artist can type into is not
    a status.
    """
    setup_path = str(setup.path())
    if _IPR_STATUS_REPORTED.get(setup_path) == summary:
        return
    _IPR_STATUS_REPORTED[setup_path] = summary
    print(f"[Cycles] {setup_path}: {summary}", flush=True)
    ui = getattr(hou_module, "ui", None)
    set_status = getattr(ui, "setStatusMessage", None)
    if not callable(set_status):
        return
    severity_type = getattr(hou_module, "severityType", None)
    severity = getattr(severity_type, "Error" if failed else "Message", None)
    try:
        if severity is None:
            set_status(f"Cycles: {summary}")
        else:
            set_status(f"Cycles: {summary}", severity=severity)
    except Exception:  # noqa: BLE001 - status display must never fail the viewport
        pass


def _publish_ipr_state(setup: Any, state: Any, *, hou_module: Any) -> None:
    progress_fraction = getattr(state, "progress_fraction", None)
    if (
        isinstance(progress_fraction, (int, float))
        and not isinstance(progress_fraction, bool)
        and math.isfinite(float(progress_fraction))
        and 0.0 <= float(progress_fraction) <= 1.0
    ):
        progress_percent = float(progress_fraction) * 100.0
    else:
        progress_percent = 0.0
    # A failed Start/Restart cancels the session, so readback is inactive while the
    # ROP still carries the actionable error; the error must win over "Off". The
    # next action (Stop included) clears it.
    if getattr(state, "error", ""):
        summary = f"Cycles Viewport Failed | {state.error}"
    elif state.state in {"empty", "ready", "cancelled"}:
        summary = "Cycles Viewport Off"
    else:
        device = (
            getattr(state, "active_device_description", "")
            or getattr(state, "active_device_id", "")
            or "device pending"
        )
        progress = getattr(state, "status", "") or state.state
        summary = f"Cycles {getattr(state, 'active_device_type', '') or 'GPU'} | {progress} | {device}"
    with _without_undo(hou_module):
        for name, value in (
            ("ipr_session_id", state.session_id),
            ("ipr_state", state.state),
            ("ipr_last_update_kind", state.last_update_kind),
            ("renderer_progress_percent", progress_percent),
            # Hidden readback record; artists see the HUD, status bar and console.
            ("renderer_status", summary),
        ):
            _set_parm(setup, name, value)
    _report_viewport_status(
        setup, summary, hou_module=hou_module, failed=bool(getattr(state, "error", ""))
    )


def _stop_setup_ipr_status_poll(setup_path: str, *, hou_module: Any) -> None:
    callback = _IPR_STATUS_POLLERS.pop(setup_path, None)
    remove_callback = getattr(getattr(hou_module, "ui", None), "removeEventLoopCallback", None)
    if callback is not None and callable(remove_callback):
        remove_callback(callback)


def _ensure_setup_ipr_status_poll(setup: Any, *, hou_module: Any) -> bool:
    """Keep the visible Setup status sourced from native renderer readback."""
    ui = getattr(hou_module, "ui", None)
    add_callback = getattr(ui, "addEventLoopCallback", None)
    remove_callback = getattr(ui, "removeEventLoopCallback", None)
    if not callable(add_callback) or not callable(remove_callback):
        return False
    setup_path = str(setup.path())
    if setup_path in _IPR_STATUS_POLLERS:
        return True
    next_poll = [0.0]
    interval = [_IPR_STATUS_POLL_INTERVAL_SECONDS]
    # [ROP marker read without pressing anything, last published native state]
    seen: list[Any] = [None, None]

    def poll() -> None:
        current = hou_module.node(setup_path)
        if current is None:
            _stop_setup_ipr_status_poll(setup_path, hou_module=hou_module)
            return
        marker = _rop_ipr_marker(hou_module, current)
        if marker != seen[0]:
            seen[0] = marker
            interval[0] = _IPR_STATUS_POLL_INTERVAL_SECONDS
            next_poll[0] = 0.0
        now = time.monotonic()
        if now < next_poll[0]:
            return
        try:
            from . import direct_ipr

            binding = direct_ipr.resolve_direct_ipr_rop(
                hou_module, _eval_string(current, "direct_rop_path")
            )
            state = direct_ipr.refresh_ipr_state(
                binding,
                requested_device_type=_eval_string(current, "requested_device_type"),
                requested_device_id=_eval_string(current, "requested_device_id"),
            )
            _publish_ipr_state(current, state, hou_module=hou_module)
            if state.state not in _ACTIVE_IPR_STATES:
                _stop_setup_ipr_status_poll(setup_path, hou_module=hou_module)
                return
            published = (
                state.session_id,
                state.state,
                state.status,
                state.progress_fraction,
                state.last_update_kind,
            )
            if published == seen[1]:
                interval[0] = min(interval[0] * 2.0, _IPR_STATUS_POLL_MAX_INTERVAL_SECONDS)
            else:
                interval[0] = _IPR_STATUS_POLL_INTERVAL_SECONDS
            seen[1] = published
            # The refresh itself republishes ROP status; do not read that as an edit.
            seen[0] = _rop_ipr_marker(hou_module, current)
            next_poll[0] = now + interval[0]
        except Exception as error:
            failure = f"Cycles Viewport Failed | {error}"
            with _without_undo(hou_module):
                _set_parm(current, "renderer_status", failure)
            _report_viewport_status(current, failure, hou_module=hou_module, failed=True)
            _IPR_STATUS_FAILED[setup_path] = _linked_rop_ipr(hou_module, current)[1]
            _stop_setup_ipr_status_poll(setup_path, hou_module=hou_module)

    _IPR_STATUS_FAILED.pop(setup_path, None)
    _IPR_STATUS_POLLERS[setup_path] = poll
    add_callback(poll)
    return True


def _linked_rop_ipr(hou_module: Any, setup: Any) -> tuple[str, str]:
    """Read the linked ROP's published IPR state and session without pressing anything."""
    rop_path = _eval_string(setup, "direct_rop_path")
    rop = hou_module.node(rop_path) if rop_path else None
    if rop is None:
        return "", ""
    return _eval_string(rop, "ipr_state").lower(), _eval_string(rop, "ipr_session_id")


def _rop_ipr_marker(hou_module: Any, setup: Any) -> tuple[str, ...]:
    """Cheap per-tick read of what moves when the ROP's session changes shape."""
    rop_path = _eval_string(setup, "direct_rop_path")
    rop = hou_module.node(rop_path) if rop_path else None
    if rop is None:
        return ()
    return tuple(
        _eval_string(rop, name)
        for name in ("ipr_state", "ipr_session_id", "ipr_update_count", "ipr_restart_count")
    )


def sync_setup_ipr_status(hou_module: Any) -> tuple[str, ...]:
    """Arm the native status poll for Setups whose visible status disagrees with IPR.

    IPR can start or stop from the ROP buttons, hotkeys or scene lifecycle
    without passing through the Setup, and the Setup status is saved with the
    scene. A Setup is armed when its ROP reports an active session or its own
    saved state claims one; the poll then republishes native state and stops
    itself once the session is inactive.
    """
    obj = hou_module.node(SETUP_CONTEXT)
    armed: list[str] = []
    for setup in obj.children() if obj is not None else ():
        if _node_type_name(setup) != SETUP_HDA_TYPE:
            continue
        setup_path = str(setup.path())
        if setup_path in _IPR_STATUS_POLLERS:
            continue
        rop_state, session_id = _linked_rop_ipr(hou_module, setup)
        setup_state = _eval_string(setup, "ipr_state").lower()
        if rop_state not in _ACTIVE_IPR_STATES and setup_state not in _ACTIVE_IPR_STATES:
            _IPR_STATUS_FAILED.pop(setup_path, None)
            continue
        if _IPR_STATUS_FAILED.get(setup_path) == session_id:
            continue
        if _ensure_setup_ipr_status_poll(setup, hou_module=hou_module):
            armed.append(setup_path)
    return tuple(armed)


def install_setup_ipr_status_watch(hou_module: Any) -> bool:
    """Install one idempotent GUI watch keeping Render Setup status coherent."""
    ui_available = getattr(hou_module, "isUIAvailable", None)
    if callable(ui_available) and not ui_available():
        return False
    ui = getattr(hou_module, "ui", None)
    add_callback = getattr(ui, "addEventLoopCallback", None)
    remove_callback = getattr(ui, "removeEventLoopCallback", None)
    if not callable(add_callback) or not callable(remove_callback):
        return False
    session = getattr(hou_module, "session", None)
    previous = getattr(session, _IPR_STATUS_WATCH_ATTR, None)
    if previous is not None:
        try:
            remove_callback(previous)
        except Exception:
            pass
    next_watch = [0.0]

    def watch() -> None:
        now = time.monotonic()
        if now < next_watch[0]:
            return
        next_watch[0] = now + _IPR_STATUS_WATCH_INTERVAL_SECONDS
        try:
            sync_setup_ipr_status(hou_module)
        except Exception:
            # Nodes can vanish mid-tick during scene replacement; the next tick
            # rereads the scene, and armed polls report their own failures.
            pass

    add_callback(watch)
    if session is not None:
        setattr(session, _IPR_STATUS_WATCH_ATTR, watch)
    return True


def _update_active_ipr(
    setup: Any, links: DirectSetupLinks, update_kind: int, *, hou_module: Any
) -> Any | None:
    """Apply one native update kind only when renderer readback says IPR is active."""
    from . import direct_ipr

    binding = direct_ipr.resolve_direct_ipr_rop(hou_module, links.direct_rop_path)
    if _eval_string(binding.node, "ipr_state") not in {"rendering", "paused"}:
        return None
    _set_node_value(binding.node, "ipr_update_kind", update_kind)
    direct_ipr.run_ipr_action(binding, "update")
    state = direct_ipr.read_ipr_state(
        binding,
        requested_device_type=links.device.backend,
        requested_device_id=links.device.device_id,
    )
    _publish_ipr_state(setup, state, hou_module=hou_module)
    return state


def apply_setup_ipr_update(
    node: Any, update_kind: str, *, hou_module: Any | None = None
) -> Any | None:
    """Apply the visible setup, then update the matching native IPR subsystem."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    kinds = {"camera": 0, "object": 1, "light": 2, "material": 3, "geometry": 4, "passes": 5}
    try:
        kind = kinds[str(update_kind).strip().lower()]
    except KeyError as error:
        raise ValueError(f"Unsupported direct IPR update kind: {update_kind!r}") from error
    links = apply_setup_to_rop(node, hou_module=hou)
    return _update_active_ipr(node, links, kind, hou_module=hou)


def _ensure_setup_device(node: Any, *, hou_module: Any) -> None:
    """Resolve first-use GPU selection without replacing an explicit artist choice."""
    from . import direct_ipr
    backend = _eval_string(node, "requested_device_type").upper()
    rop_path = _eval_string(node, "direct_rop_path")
    rop = hou_module.node(rop_path) if rop_path else None
    if rop is not None and _node_type_name(rop) == direct_product_graph.OUTPUT_TYPE and backend:
        # Validate before mirroring any selection into the Target. An older
        # native DSO must never reinterpret a new backend as its OptiX entry.
        direct_ipr.device_backend_index(rop, backend)
    if not _eval_string(node, "requested_device_id"):
        select_best_gpu(
            node, backend=_eval_string(node, "requested_device_type"), hou_module=hou_module
        )
    # The Setup's GPU menu has no callback, and the ROP device already comes from
    # the Setup. Mirror it so a menu pick never leaves the Target empty or stale.
    target_path = _eval_string(node, "material_target_path")
    target = hou_module.node(target_path) if target_path else None
    if target is None or _node_type_name(target) != TARGET_HDA_TYPE:
        return
    backend = _eval_string(node, "requested_device_type").upper()
    if backend in direct_product_graph.DIRECT_DEVICE_BACKENDS and _eval_string(target, "cycles_device").upper() != backend:
        _set_parm(target, "cycles_device", direct_ipr.device_backend_index(target, backend, "cycles_device"))
    device_id = _eval_string(node, "requested_device_id")
    if _eval_string(target, "cycles_device_id") != device_id:
        _set_parm(target, "cycles_device_id", device_id)


def run_setup_ipr_action(
    node: Any, action: str, *, hou_module: Any | None = None
) -> Any:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    from . import direct_ipr, product_shell

    normalized_action = str(action).strip().lower()
    if normalized_action == "cancel":
        # Stopping a native session must not require surviving authoring links.
        rop_path = _eval_string(node, "direct_rop_path")
        if not rop_path:
            raise direct_ipr.DirectIprError("This Render Setup has no linked Cycles ROP to stop")
        binding = direct_ipr.resolve_direct_ipr_rop(hou, rop_path)
        direct_ipr.run_ipr_action(binding, "cancel")
        state = direct_ipr.read_ipr_state(binding)
        _publish_ipr_state(node, state, hou_module=hou)
        _stop_setup_ipr_status_poll(str(node.path()), hou_module=hou)
        return state
    if normalized_action in {"start", "restart"}:
        product_shell.complete_direct_setup(node, hou_module=hou)
        _ensure_setup_device(node, hou_module=hou)
    links = apply_setup_to_rop(node, hou_module=hou)
    binding = direct_ipr.resolve_direct_ipr_rop(hou, links.direct_rop_path)
    direct_ipr.run_ipr_action(binding, normalized_action)
    state = direct_ipr.read_ipr_state(
        binding,
        requested_device_type=links.device.backend,
        requested_device_id=links.device.device_id,
    )
    _publish_ipr_state(node, state, hou_module=hou)
    if state.state in _ACTIVE_IPR_STATES:
        _ensure_setup_ipr_status_poll(node, hou_module=hou)
    else:
        _stop_setup_ipr_status_poll(str(node.path()), hou_module=hou)
    return state


def toggle_setup_ipr(node: Any, *, hou_module: Any | None = None) -> Any:
    """Toggle the one artist-facing Cycles viewport action from renderer readback state."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    rop_path = _eval_string(node, "direct_rop_path")
    rop = hou.node(rop_path) if rop_path else None
    state = _eval_string(rop, "ipr_state").strip().lower() if rop is not None else "idle"
    action = "cancel" if state in {"rendering", "paused"} else "start"
    return run_setup_ipr_action(node, action, hou_module=hou)


def apply_setup_viewport_hud(node: Any, *, hou_module: Any | None = None) -> bool:
    """Push the viewport HUD toggle straight to the linked ROP.

    The overlay is a viewing preference, so it must take effect on the flip rather
    than on the next Apply. Returns False when the Setup has no ROP to tell yet,
    which is a state the artist can legitimately be in and not an error.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    parm = node.parm("cycles_viewport_hud")
    if parm is None:
        return False
    rop_path = _eval_string(node, "direct_rop_path")
    rop = hou.node(rop_path) if rop_path else None
    if rop is None or rop.parm("ipr_hud") is None:
        return False
    _set_node_value(rop, "ipr_hud", bool(parm.eval()))
    return True


def show_viewport_color_controls(*, hou_module: Any | None = None) -> None:
    """Reveal Houdini's display/view controls without owning a second OCIO state."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    ui = getattr(hou, "ui", None)
    viewer = ui.paneTabOfType(hou.paneTabType.SceneViewer) if ui is not None else None
    if viewer is None:
        raise RuntimeError("Open the Cycles Scene Viewer before adjusting color management.")
    viewer.setIncludeColorCorrectionBar(True)
    viewer.showColorCorrectionBar(True)


def render_setup_current_frame(node: Any, *, hou_module: Any | None = None) -> None:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    from . import direct_ipr, product_shell

    product_shell.complete_direct_setup(node, hou_module=hou)
    links = apply_setup_to_rop(node, hou_module=hou)
    direct_ipr.render_current_frame(hou_module=hou, rop_path=links.direct_rop_path)


def render_setup_frame_range(node: Any, *, hou_module: Any | None = None) -> None:
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    from . import product_shell

    product_shell.complete_direct_setup(node, hou_module=hou)
    links = apply_setup_to_rop(node, hou_module=hou)
    rop = hou.node(links.direct_rop_path)
    renderer = getattr(rop, "render", None)
    if not callable(renderer):
        raise RuntimeError(f"Direct ROP {links.direct_rop_path} cannot render its frame range")
    renderer(verbose=True)


@dataclass(frozen=True)
class DirectTargetSettings:
    samples: int
    time_limit: float
    use_adaptive_sampling: bool
    adaptive_threshold: float
    adaptive_min_samples: int
    device: direct_product_graph.DirectDeviceSelection
    use_denoise: bool
    max_bounce: int
    max_diffuse_bounce: int
    max_glossy_bounce: int
    max_transmission_bounce: int
    max_volume_bounce: int
    transparent_max_bounce: int
    exposure_stops: float
    transparent_background: bool
    aov_preset: str
    aovs: tuple[str, ...]
    display_aov: str
    exr_compression: str
    resolution: tuple[int, int]
    native_graph_authority: str
    native_shader_graph_path: str
    motion_blur: bool = False
    shutter: float = 0.5
    motion_samples: int = 3
    sample_clamp_direct: float = 0.0
    sample_clamp_indirect: float = 10.0
    pixel_filter: str = "box"
    pixel_filter_width: float = 1.0
    seed: int = 0
    use_light_tree: bool = True
    volume_step_rate: float = 1.0
    volume_max_steps: int = 1024
    # Film's own socket defaults, so a Target that predates these controls -- or
    # one that never enables the pass -- renders exactly as it did before.
    mist_start: float = 0.0
    mist_depth: float = 100.0
    mist_falloff: float = 1.0

    def as_mapping(self) -> dict[str, Any]:
        return {
            "cycles_samples": self.samples,
            "cycles_time_limit": self.time_limit,
            "cycles_use_adaptive_sampling": self.use_adaptive_sampling,
            "cycles_adaptive_threshold": self.adaptive_threshold,
            "cycles_adaptive_min_samples": self.adaptive_min_samples,
            "cycles_device": self.device.backend,
            "cycles_device_id": self.device.device_id,
            "cycles_use_denoise": self.use_denoise,
            "cycles_max_bounce": self.max_bounce,
            "cycles_max_diffuse_bounce": self.max_diffuse_bounce,
            "cycles_max_glossy_bounce": self.max_glossy_bounce,
            "cycles_max_transmission_bounce": self.max_transmission_bounce,
            "cycles_max_volume_bounce": self.max_volume_bounce,
            "cycles_transparent_max_bounce": self.transparent_max_bounce,
            "cycles_motion_blur": self.motion_blur,
            "cycles_shutter": self.shutter,
            "cycles_motion_samples": str(self.motion_samples),
            "cycles_sample_clamp_direct": self.sample_clamp_direct,
            "cycles_sample_clamp_indirect": self.sample_clamp_indirect,
            "cycles_pixel_filter": self.pixel_filter,
            "cycles_pixel_filter_width": self.pixel_filter_width,
            "cycles_seed": self.seed,
            "cycles_use_light_tree": self.use_light_tree,
            "cycles_volume_step_rate": self.volume_step_rate,
            "cycles_volume_max_steps": self.volume_max_steps,
            "cycles_exposure": self.exposure_stops,
            "cycles_transparent_background": self.transparent_background,
            "cycles_aov_preset": self.aov_preset,
            "cycles_aovs": " ".join(self.aovs),
            "cycles_display_aov": self.display_aov,
            "cycles_mist_start": self.mist_start,
            "cycles_mist_depth": self.mist_depth,
            "cycles_mist_falloff": self.mist_falloff,
            "cycles_exr_compression": self.exr_compression,
            "resolution": self.resolution,
            "native_graph_authority": self.native_graph_authority,
            "native_shader_graph_path": self.native_shader_graph_path,
        }


def validate_direct_target_settings(values: Mapping[str, Any]) -> DirectTargetSettings:
    """Validate renderer-owned direct settings without a scene intermediary."""
    samples = int(values.get("cycles_samples", 0))
    bounce_names = (
        "cycles_max_bounce",
        "cycles_max_diffuse_bounce",
        "cycles_max_glossy_bounce",
        "cycles_max_transmission_bounce",
        "cycles_max_volume_bounce",
        "cycles_transparent_max_bounce",
    )
    bounces = {name: int(values.get(name, 0)) for name in bounce_names}
    if samples < 1:
        raise ValueError("Direct Cycles samples must be positive")
    time_limit = float(values.get("cycles_time_limit", 0.0))
    use_adaptive_sampling = bool(values.get("cycles_use_adaptive_sampling", False))
    adaptive_threshold = float(values.get("cycles_adaptive_threshold", 0.01))
    adaptive_min_samples = int(values.get("cycles_adaptive_min_samples", 0))
    if not 0.0 <= time_limit <= 31536000.0:
        raise ValueError("Direct Cycles time limit must be between 0 and 31536000 seconds")
    if not 0.0 <= adaptive_threshold <= 1.0 or (
        use_adaptive_sampling and adaptive_threshold <= 0.0
    ):
        raise ValueError(
            "Direct Cycles noise threshold must be between 0 and 1 and positive when enabled"
        )
    if adaptive_min_samples < 0:
        raise ValueError("Direct Cycles adaptive minimum samples cannot be negative")
    if any(value < 0 for value in bounces.values()):
        raise ValueError("Direct Cycles bounce limits cannot be negative")
    shutter = float(values.get("cycles_shutter", 0.5))
    if not 0.0 < shutter <= MAX_SHUTTER_FRAMES:
        raise ValueError(
            "Direct Cycles shutter must be greater than 0 and at most "
            f"{MAX_SHUTTER_FRAMES:g} frames"
        )
    motion_samples = str(values.get("cycles_motion_samples", "3")).strip()
    if motion_samples not in MOTION_SAMPLE_COUNTS:
        raise ValueError("Direct Cycles motion samples must be 3, 5, 7, or 9")
    sample_clamp_direct = float(values.get("cycles_sample_clamp_direct", 0.0))
    sample_clamp_indirect = float(values.get("cycles_sample_clamp_indirect", 10.0))
    if not all(
        math.isfinite(clamp) and clamp >= 0.0
        for clamp in (sample_clamp_direct, sample_clamp_indirect)
    ):
        raise ValueError(
            "Direct Cycles sample clamps must be finite and non-negative (0 disables)"
        )
    pixel_filter = str(values.get("cycles_pixel_filter", "box")).strip().lower()
    if pixel_filter not in PIXEL_FILTERS:
        raise ValueError(f"Direct Cycles pixel filter is unsupported: {pixel_filter}")
    pixel_filter_width = float(values.get("cycles_pixel_filter_width", 1.0))
    if not (
        math.isfinite(pixel_filter_width)
        and PIXEL_FILTER_WIDTH_RANGE[0] <= pixel_filter_width <= PIXEL_FILTER_WIDTH_RANGE[1]
    ):
        raise ValueError("Direct Cycles pixel filter width must be in [0.01, 10] pixels")
    seed = int(values.get("cycles_seed", 0))
    if seed < 0:
        raise ValueError("Direct Cycles sampling seed cannot be negative")
    volume_step_rate = float(values.get("cycles_volume_step_rate", 1.0))
    if not (
        math.isfinite(volume_step_rate)
        and VOLUME_STEP_RATE_RANGE[0] <= volume_step_rate <= VOLUME_STEP_RATE_RANGE[1]
    ):
        raise ValueError("Direct Cycles volume step rate must be in [0.01, 100]")
    volume_max_steps = int(values.get("cycles_volume_max_steps", 1024))
    if not VOLUME_MAX_STEPS_RANGE[0] <= volume_max_steps <= VOLUME_MAX_STEPS_RANGE[1]:
        raise ValueError("Direct Cycles volume max steps must be in [2, 65536]")
    resolution = tuple(values.get("resolution", ()))
    if len(resolution) != 2 or any(int(value) < 1 for value in resolution):
        raise ValueError("Direct Cycles resolution must contain two positive values")
    authority = str(values.get("native_graph_authority", "")).strip()
    if authority != "native_mat":
        raise ValueError("Direct Cycles requires native graph authority")
    graph_path = _required_string(values, "native_shader_graph_path")
    if not graph_path.startswith("./"):
        raise ValueError("Direct Cycles native shader graph must be relative to its target")
    exposure_stops = float(values.get("cycles_exposure", 0.0))
    if not -16.0 <= exposure_stops <= 16.0:
        raise ValueError("Direct Cycles exposure must be between -16 and 16 stops")
    preset = str(values.get("cycles_aov_preset", "")).strip().lower()
    if preset not in DIRECT_AOV_PRESETS:
        raise ValueError(f"Direct Cycles AOV preset is unsupported: {preset}")
    aovs = tuple(str(values.get("cycles_aovs", "")).split())
    if not aovs or aovs[0] != "combined" or len(aovs) != len(set(aovs)):
        raise ValueError("Direct Cycles AOVs must begin with combined and contain no duplicates")
    # Checked before the supported-set test so a well-formed token that is merely too
    # deep says so, instead of arriving as an unrecognised pass name.
    for aov in aovs:
        parsed = parse_cryptomatte_aov(aov)
        if parsed is not None and parsed[1] >= MAX_CRYPTOMATTE_DEPTH:
            raise ValueError(
                "Direct Cycles Cryptomatte layer is past the maximum depth of "
                f"{MAX_CRYPTOMATTE_DEPTH}: {aov}"
            )
    unsupported = [aov for aov in aovs if aov not in SUPPORTED_DIRECT_AOVS]
    if unsupported:
        raise ValueError(f"Direct Cycles AOV is unsupported: {unsupported[0]}")
    # The rule this replaced required both layers of every enabled type. It existed to
    # stop the HDA asking for a depth the renderer had hardcoded to two; the renderer
    # now derives its depth from these very tokens, so that mismatch cannot happen and
    # one layer is a legal Cryptomatte. What is left is what Film's shape still
    # imposes: a type's layers are allocated contiguously from the first, and the depth
    # is one setting shared by every enabled type.
    enabled_layers: dict[str, set[int]] = {}
    for aov in aovs:
        parsed = parse_cryptomatte_aov(aov)
        if parsed is not None:
            enabled_layers.setdefault(parsed[0], set()).add(parsed[1])
    if enabled_layers:
        first_type = sorted(enabled_layers)[0]
        for type_name, layers in sorted(enabled_layers.items()):
            for layer in range(len(layers)):
                if layer not in layers:
                    raise ValueError(
                        "Direct Cycles Cryptomatte layers must run from "
                        f"'{cryptomatte_aov_token(type_name, 0)}' upwards without gaps, "
                        f"but '{cryptomatte_aov_token(type_name, layer)}' is missing"
                    )
            if len(layers) != len(enabled_layers[first_type]):
                raise ValueError(
                    "Direct Cycles Cryptomatte depth is one setting shared by every "
                    f"type, so '{cryptomatte_aov_token(type_name, 0)}' must enable as "
                    f"many layers as '{cryptomatte_aov_token(first_type, 0)}'"
                )
    display_aov = _required_string(values, "cycles_display_aov")
    if display_aov not in aovs:
        raise ValueError("Direct Cycles IPR Display AOV must be enabled")
    mist_start = float(values.get("cycles_mist_start", 0.0))
    mist_depth = float(values.get("cycles_mist_depth", 100.0))
    mist_falloff = float(values.get("cycles_mist_falloff", 1.0))
    # The renderer only validates and applies the range when the pass is on, so an
    # unauthored range on a scene that never renders mist is not an error here
    # either. A non-positive depth or falloff flattens the pass into a mask that
    # carries no depth, which is why they are rejected rather than clamped.
    if "mist" in aovs and not (
        all(math.isfinite(value) for value in (mist_start, mist_depth, mist_falloff))
        and mist_start >= 0.0
        and mist_depth > 0.0
        and mist_falloff > 0.0
    ):
        raise ValueError(
            "Direct Cycles mist range requires a finite start at or past zero with a "
            "positive depth and falloff"
        )
    exr_compression = str(values.get("cycles_exr_compression", "")).strip().lower()
    if exr_compression not in set(DIRECT_EXR_COMPRESSIONS):
        raise ValueError(f"Direct Cycles EXR compression is unsupported: {exr_compression}")
    return DirectTargetSettings(
        samples=samples,
        time_limit=time_limit,
        use_adaptive_sampling=use_adaptive_sampling,
        adaptive_threshold=adaptive_threshold,
        adaptive_min_samples=adaptive_min_samples,
        device=direct_product_graph.DirectDeviceSelection(
            values.get("cycles_device", ""), values.get("cycles_device_id", "")
        ),
        use_denoise=bool(values.get("cycles_use_denoise", False)),
        max_bounce=bounces["cycles_max_bounce"],
        max_diffuse_bounce=bounces["cycles_max_diffuse_bounce"],
        max_glossy_bounce=bounces["cycles_max_glossy_bounce"],
        max_transmission_bounce=bounces["cycles_max_transmission_bounce"],
        max_volume_bounce=bounces["cycles_max_volume_bounce"],
        transparent_max_bounce=bounces["cycles_transparent_max_bounce"],
        exposure_stops=exposure_stops,
        transparent_background=bool(values.get("cycles_transparent_background", False)),
        aov_preset=preset,
        aovs=aovs,
        display_aov=display_aov,
        exr_compression=exr_compression,
        resolution=(int(resolution[0]), int(resolution[1])),
        native_graph_authority=authority,
        native_shader_graph_path=graph_path,
        motion_blur=bool(values.get("cycles_motion_blur", False)),
        shutter=shutter,
        motion_samples=int(motion_samples),
        sample_clamp_direct=sample_clamp_direct,
        sample_clamp_indirect=sample_clamp_indirect,
        pixel_filter=pixel_filter,
        pixel_filter_width=pixel_filter_width,
        seed=seed,
        use_light_tree=bool(values.get("cycles_use_light_tree", True)),
        volume_step_rate=volume_step_rate,
        volume_max_steps=volume_max_steps,
        mist_start=mist_start,
        mist_depth=mist_depth,
        mist_falloff=mist_falloff,
    )


def _output_path(output_path: str | Path, expected_name: str) -> Path:
    output = Path(output_path)
    if output.name != expected_name:
        raise ValueError(f"Direct Cycles HDA output must be named {expected_name}")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    return output


def _string_template(hou: Any, spec: DirectParmSpec) -> Any:
    kwargs: dict[str, Any] = {"default_value": (str(spec.default),)}
    if spec.kind in {"node", "node_list"}:
        kwargs["string_type"] = hou.stringParmType.NodeReference
    if spec.kind == "file":
        kwargs["string_type"] = hou.stringParmType.FileReference
        kwargs["file_type"] = hou.fileType.Image
    if spec.name == "cycles_aovs":
        # StringToggle is the menu style whose value IS a space-separated token
        # list, ticking each token the field already holds. So the checklist is
        # purely a way to see and pick the valid names -- the ROP contract, the
        # presets, the display-pass reconcile and the mist conditional all keep
        # reading exactly the string they read before.
        kwargs["menu_items"] = DIRECT_AOV_MENU_ORDER
        kwargs["menu_labels"] = tuple(direct_aov_label(token) for token in DIRECT_AOV_MENU_ORDER)
        kwargs["menu_type"] = hou.menuType.StringToggle
    template = hou.StringParmTemplate(spec.name, spec.label, 1, **kwargs)
    if spec.name == "requested_device_id":
        script_setter = getattr(template, "setItemGeneratorScript", None)
        language_setter = getattr(template, "setItemGeneratorScriptLanguage", None)
        if callable(script_setter):
            script_setter(
                '__import__("cycles_houdini.direct_hdas", '
                'fromlist=("direct_device_menu_items",))'
                ".direct_device_menu_items(hou.pwd())"
            )
        if callable(language_setter):
            language_setter(hou.scriptLanguage.Python)
    if spec.name == "cycles_display_aov":
        template.setItemGeneratorScript(
            '__import__("cycles_houdini.direct_hdas", fromlist=("direct_aov_menu_items",))'
            '.direct_aov_menu_items(hou.pwd())'
        )
        template.setItemGeneratorScriptLanguage(hou.scriptLanguage.Python)
    return template


def direct_aov_menu_items(node: Any) -> tuple[str, ...]:
    """Offer enabled passes without changing saved tokens or scene settings."""
    enabled = tuple(dict.fromkeys(
        token for token in _eval_string(node, "cycles_aovs").split()
        if token in SUPPORTED_DIRECT_AOVS
    ))
    saved = _eval_string(node, "cycles_display_aov")
    items = [saved, f"Unavailable saved pass: {saved}"] if saved and saved not in enabled else []
    for token in enabled:
        items.extend((token, direct_aov_label(token)))
    return tuple(items)


def direct_aov_output_menu_items(node: Any) -> tuple[str, ...]:
    """Offer the enabled passes as the only AOVs a per-AOV output row can name."""
    items: list[str] = []
    for token in dict.fromkeys(
        token
        for token in _eval_string(node, "cycles_aovs").split()
        if token in SUPPORTED_DIRECT_AOVS
    ):
        items.extend((token, direct_aov_label(token)))
    return tuple(items)


def direct_device_menu_items(
    node: Any, *, hou_module: Any | None = None
) -> tuple[str, ...]:
    """Return renderer-discovered device tokens and artist labels for Setup."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    from . import direct_ipr

    backend = _eval_string(node, "requested_device_type").upper()
    saved_id = _eval_string(node, "requested_device_id")
    rop_path = _eval_string(node, "direct_rop_path")
    devices: tuple[direct_ipr.DirectGpuDevice, ...] = ()
    if backend in direct_product_graph.DIRECT_DEVICE_BACKENDS and rop_path:
        try:
            binding = direct_ipr.resolve_direct_ipr_rop(hou, rop_path)
            devices = direct_ipr.list_available_devices(binding, backend)
        except direct_ipr.DirectIprError:
            devices = ()

    items: list[str] = []
    live_ids = {device.device_id for device in devices}
    if saved_id and saved_id not in live_ids:
        items.extend((saved_id, "Unavailable saved device"))
    for device in devices:
        items.extend((device.device_id, device.label))
    if not items:
        items.extend(("", "No compatible devices reported"))
    return tuple(items)


def select_best_gpu(
    node: Any,
    *,
    backend: str | None = None,
    hou_module: Any | None = None,
    link_output: bool = False,
) -> Any:
    """Select a discovered GPU, preferring OptiX unless a backend is requested.

    The renderer reports its GPUs through the Cycles ROP. ``link_output`` is for
    the artist's own GPU button, which creates and links a missing ROP; first-use
    selection during a settings edit leaves an unfinished Setup alone.
    """
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    from . import direct_ipr

    rop_path = _eval_string(node, "direct_rop_path")
    if link_output and (not rop_path or hou.node(rop_path) is None):
        from . import product_shell

        rop_path = product_shell.ensure_direct_setup_output(node, hou_module=hou).path()
    if not rop_path:
        raise missing_setup_link("Cycles ROP")
    binding = direct_ipr.resolve_direct_ipr_rop(hou, rop_path)
    requested_backend = str(backend or "").strip().upper()
    if requested_backend and requested_backend not in direct_product_graph.DIRECT_DEVICE_BACKENDS:
        raise direct_ipr.DirectIprError(
            f"Unsupported Cycles device backend: {backend!r}"
        )
    failures: list[str] = []
    for candidate_backend in (
        (requested_backend,) if requested_backend else direct_product_graph.GPU_BACKEND_PREFERENCE
    ):
        try:
            devices = direct_ipr.list_available_devices(binding, candidate_backend)
        except direct_ipr.DirectIprError as exc:
            failures.append(f"{candidate_backend}: {exc}")
            continue
        if devices:
            return direct_ipr.select_device(hou, binding, devices[0])
    detail = "; ".join(failures) or "the renderer returned no compatible devices"
    raise direct_ipr.DirectIprError(
        "Cycles could not select a device. Check the backend's driver and packaged "
        f"kernels. {detail}"
    )


def _motion_template(hou: Any, spec: DirectParmSpec) -> Any:
    if spec.name == "cycles_shutter":
        template = hou.FloatParmTemplate(
            spec.name,
            spec.label,
            1,
            default_value=(float(spec.default),),
            min=0.0,
            max=MAX_SHUTTER_FRAMES,
            min_is_strict=True,
            max_is_strict=True,
        )
    else:
        template = hou.MenuParmTemplate(
            spec.name, spec.label, MOTION_SAMPLE_COUNTS, default_value=0
        )
    template.setConditional(hou.parmCondType.DisableWhen, "{ cycles_motion_blur == 0 }")
    return template


def _sampling_template(hou: Any, spec: DirectParmSpec) -> Any:
    if spec.name == "cycles_pixel_filter":
        return hou.MenuParmTemplate(
            spec.name, spec.label, PIXEL_FILTERS, menu_labels=PIXEL_FILTER_LABELS, default_value=0
        )
    if spec.name == "cycles_pixel_filter_width":
        low, high = PIXEL_FILTER_WIDTH_RANGE
        return hou.FloatParmTemplate(
            spec.name,
            spec.label,
            1,
            default_value=(float(spec.default),),
            min=low,
            max=high,
            min_is_strict=True,
            max_is_strict=True,
        )
    if spec.kind == "float":
        return hou.FloatParmTemplate(
            spec.name,
            spec.label,
            1,
            default_value=(float(spec.default),),
            min=0.0,
            max=100.0,
            min_is_strict=True,
        )
    if spec.kind == "int":
        return hou.IntParmTemplate(
            spec.name, spec.label, 1, default_value=(int(spec.default),), min=0, max=100,
            min_is_strict=True,
        )
    return hou.ToggleParmTemplate(spec.name, spec.label, default_value=bool(spec.default))


def _mist_template(hou: Any, spec: DirectParmSpec) -> Any:
    low, high, strict_low = MIST_PARM_RANGES[spec.name]
    template = hou.FloatParmTemplate(
        spec.name,
        spec.label,
        1,
        default_value=(float(spec.default),),
        min=low,
        max=high,
        min_is_strict=strict_low,
    )
    # The renderer ignores the range unless the pass is enabled, so the controls
    # hide until it is. cycles_aovs is a space-separated list, so this is the
    # one conditional here that has to match a substring rather than compare a
    # value, and the operator for that is '!~' with a REGULAR EXPRESSION -- the
    # same '=~' Houdini's own IFDmantra.ds:110 uses. A glob does not work either
    # way round: GUI probes (artifacts/work/TASK-300-R105-mist-conditional,
    # gui-run-1 and gui-run-2) show '{ cycles_aovs != "*mist*" }' matching on
    # BOTH sides -- '!=' is a literal compare no list can equal -- and
    # '{ cycles_aovs !~ "*mist*" }' matching on neither, because '*mist*' is not
    # a valid expression. The match is whole-string, so the optional
    # ' '-delimited groups are what keep this to the mist pass itself rather than
    # any name containing it. Those probes were captured while this rule was a
    # DisableWhen, so they read as grey/lit; only the condition TYPE changed when
    # the controls moved to hiding, and the expression evidence carries over
    # unchanged. hou.Parm.isDisabled() was the second opinion under DisableWhen
    # -- R106's GUI check read True on all three mist parms with the Beauty
    # preset and False with Data -- but it was blind to the same conditional on
    # the probes' runtime-added parm templates, so it was never trustworthy on
    # its own; under HideWhen the readback of conditionals() is the proof.
    template.setConditional(
        hou.parmCondType.HideWhen, f"{{ cycles_aovs !~ {MIST_AOV_MATCH} }}"
    )
    return template


def _declared_range(spec: DirectParmSpec) -> tuple[float, float, bool, bool]:
    """Return the authored range for a numeric parm, refusing to guess one."""

    try:
        return DIRECT_PARM_RANGES[spec.name]
    except KeyError:
        raise ValueError(
            f"Direct HDA numeric parameter has no declared range: {spec.name}"
        ) from None


def _apply_declared_look(hou: Any, template: Any, spec: DirectParmSpec) -> Any:
    """Give a parm declared logarithmic its track, leaving every other one linear."""

    if spec.name not in DIRECT_PARM_LOG_SLIDERS:
        return template
    low = _declared_range(spec)[0]
    if low <= 0:
        # A logarithmic track cannot place zero, so Houdini would either clamp
        # the low end somewhere unauthored or hand back a track whose left half
        # does nothing. Refusing at build time keeps that out of the shipped HDA.
        raise ValueError(
            "Direct HDA logarithmic parameter needs a low end above zero: "
            f"{spec.name} declares {low}"
        )
    template.setLook(hou.parmLook.Logarithmic)
    return template


def _template(hou: Any, spec: DirectParmSpec) -> Any:
    if spec.name in {"cycles_shutter", "cycles_motion_samples"}:
        return _motion_template(hou, spec)
    if spec.name in SAMPLING_PARM_NAMES:
        return _sampling_template(hou, spec)
    if spec.name in MIST_PARM_NAMES:
        return _mist_template(hou, spec)
    if spec.kind in {"string", "node", "node_list", "file"}:
        return _string_template(hou, spec)
    if spec.kind in {"int", "int2"}:
        low, high, strict_low, strict_high = _declared_range(spec)
        return _apply_declared_look(
            hou,
            hou.IntParmTemplate(
                spec.name,
                spec.label,
                2 if spec.kind == "int2" else 1,
                default_value=tuple(spec.default) if spec.kind == "int2" else (int(spec.default),),
                min=int(low),
                max=int(high),
                min_is_strict=strict_low,
                max_is_strict=strict_high,
            ),
            spec,
        )
    if spec.name == "cycles_res_preset":
        return hou.MenuParmTemplate(
            spec.name,
            spec.label,
            tuple(DIRECT_RESOLUTION_PRESETS),
            menu_labels=DIRECT_RESOLUTION_PRESET_LABELS,
            default_value=0,
        )
    if spec.name == "cycles_res_scale":
        low, high, strict_low, strict_high = _declared_range(spec)
        template = hou.FloatParmTemplate(
            spec.name,
            spec.label,
            1,
            default_value=(float(spec.default),),
            min=float(low),
            max=float(high),
            min_is_strict=strict_low,
            max_is_strict=strict_high,
        )
        # No conditional: Resolution is the base under every preset, Custom
        # included, so the multiplier always has something to act on.
        return template
    if spec.kind == "float":
        low, high, strict_low, strict_high = _declared_range(spec)
        return _apply_declared_look(
            hou,
            hou.FloatParmTemplate(
                spec.name,
                spec.label,
                1,
                default_value=(float(spec.default),),
                min=float(low),
                max=float(high),
                min_is_strict=strict_low,
                max_is_strict=strict_high,
            ),
            spec,
        )
    if spec.kind == "hidden_percent":
        # Renderer readback, not a control. It was authored as a disabled 0-100 slider on
        # the Cycles tab, where a greyed-out handle sweeping left to right reads as an
        # interactive widget that refuses to be interacted with. Progress belongs in the
        # viewport overlay; this parm survives only so scripts and the status poll keep a
        # machine-readable number to write.
        template = hou.FloatParmTemplate(
            spec.name,
            spec.label,
            1,
            default_value=(float(spec.default),),
            min=0.0,
            max=100.0,
        )
        template.hide(True)
        return template
    if spec.kind == "toggle":
        return hou.ToggleParmTemplate(spec.name, spec.label, default_value=bool(spec.default))
    if spec.name in {"requested_device_type", "cycles_device"}:
        return hou.MenuParmTemplate(
            spec.name, spec.label, direct_product_graph.DIRECT_DEVICE_BACKENDS,
            menu_labels=("CUDA", "OptiX", "HIP", "HIP RT", "Metal", "oneAPI", "CPU"),
            default_value=0,
        )
    if spec.name == "ipr_update_policy":
        return hou.MenuParmTemplate(
            spec.name, spec.label, ("incremental", "restart"),
            menu_labels=("Incremental", "Restart"), default_value=0,
        )
    if spec.name == "cycles_aov_preset":
        return hou.MenuParmTemplate(
            spec.name,
            spec.label,
            tuple(DIRECT_AOV_PRESETS),
            menu_labels=tuple(DIRECT_AOV_PRESET_LABELS[name] for name in DIRECT_AOV_PRESETS),
            default_value=0,
        )
    if spec.name == "cycles_exr_compression":
        return hou.MenuParmTemplate(
            spec.name,
            spec.label,
            DIRECT_EXR_COMPRESSIONS,
            menu_labels=DIRECT_EXR_COMPRESSION_LABELS,
            default_value=0,
        )
    raise ValueError(f"Unsupported direct HDA parameter kind: {spec.kind}")


def _aov_output_multiparm(hou: Any) -> Any:
    """Build the per-AOV EXR override multiparm.

    One row per AOV that wants settings of its own. A row is what promotes the
    main EXR to multi-part, because a compression codec is a property of an
    image part rather than of a channel; with no rows the renderer writes the
    same flat file it always wrote.
    """
    aov = hou.StringParmTemplate(
        "aovout_aov#", "AOV", 1, default_value=("combined",)
    )
    aov.setItemGeneratorScript(
        '__import__("cycles_houdini.direct_hdas", fromlist=("direct_aov_output_menu_items",))'
        ".direct_aov_output_menu_items(hou.pwd())"
    )
    aov.setItemGeneratorScriptLanguage(hou.scriptLanguage.Python)
    path = hou.StringParmTemplate(
        "aovout_path#",
        "Layer Output EXR",
        1,
        default_value=("",),
        string_type=hou.stringParmType.FileReference,
        file_type=hou.fileType.Image,
    )
    # The path only means anything when the layer is actually being written, so
    # it is hidden rather than greyed -- the same rule the mist range follows.
    path.setConditional(hou.parmCondType.HideWhen, "{ aovout_separate# == 0 }")
    return hou.FolderParmTemplate(
        AOV_OUTPUT_MULTIPARM,
        "Per-AOV Output",
        (
            aov,
            hou.MenuParmTemplate(
                "aovout_bit_depth#",
                "Bit Depth",
                DIRECT_AOV_BIT_DEPTHS,
                menu_labels=DIRECT_AOV_BIT_DEPTH_LABELS,
                default_value=0,
            ),
            _depth_precision_note(hou),
            hou.MenuParmTemplate(
                "aovout_compression#",
                "Compression",
                DIRECT_AOV_OUTPUT_COMPRESSIONS,
                menu_labels=DIRECT_AOV_OUTPUT_COMPRESSION_LABELS,
                default_value=0,
            ),
            hou.ToggleParmTemplate(
                "aovout_separate#", "Also Export As Its Own Layer", default_value=False
            ),
            path,
        ),
        folder_type=hou.folderType.MultiparmBlock,
    )


def _depth_precision_note(hou: Any) -> Any:
    """Say on the row itself that Depth ignores a Half request.

    The renderer keeps Depth at float whatever the row asks: empty background
    carries a 1e10 no-hit distance that half cannot hold, so a half Depth would
    read back as infinity. The note shows only on the row where that happens,
    so the artist is not left wondering why the file says float.
    """

    return _status_label(
        hou,
        "aovout_depth_note#",
        "( Depth is always saved as Float: Half cannot hold the empty-background depth )",
        "{ aovout_aov# != depth } { aovout_bit_depth# != half }",
    )


def _setup_aov_output_multiparm(hou: Any) -> Any:
    """The Setup's copy, which pushes each edit through the Target to the ROP."""
    folder = _aov_output_multiparm(hou)
    callback = _artist_callback(
        f"direct_hdas.apply_setup_render_setting(hou.pwd(), {AOV_OUTPUT_MULTIPARM!r})"
    )
    templates = folder.parmTemplates()
    for template in templates:
        template.setScriptCallback(callback)
        template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    folder.setParmTemplates(templates)
    folder.setScriptCallback(callback)
    folder.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return folder


def _status_label(hou: Any, name: str, message: str, hide_when: str) -> Any:
    """Say why a folder is empty, in the place the missing controls would sit.

    A HideWhen is silent by construction. It removes the controls and leaves
    the artist looking at a gap with nothing to say what would fill it or how
    to get it back, which is the failure mode hiding trades for over greying.
    Octane answers it with a label parm holding the sentence and the inverse
    conditional of the controls it explains -- directLightAOVmsg reads
    "( AOVs disabled )" under hide={ enabled_AOV != 0 } -- so the folder shows
    either the setting or the reason it is absent, never neither.

    hide_when must be that inverse. Passing both expressions through one call
    site is deliberate: it is the only place the pair can be read together and
    so the only place the two can be kept from drifting.
    """

    template = hou.LabelParmTemplate(
        name, "Message", column_labels=(message,), is_label_hidden=True
    )
    template.setConditional(hou.parmCondType.HideWhen, hide_when)
    return template


def _mist_status_label(hou: Any) -> Any:
    """Explain the mist range's absence, in both the Setup and the Target."""

    return _status_label(
        hou,
        "cycles_mist_status",
        "( Mist range appears here once the mist AOV is enabled above )",
        f"{{ cycles_aovs =~ {MIST_AOV_MATCH} }}",
    )


def _aov_output_status_label(hou: Any) -> Any:
    """Name what an empty per-AOV multiparm means, which is not nothing."""

    return _status_label(
        hou,
        "cycles_aov_outputs_status",
        "( No per-AOV rows: one flat EXR part, every AOV on the settings above )",
        f"{{ {AOV_OUTPUT_MULTIPARM} > 0 }}",
    )


def _artist_callback(call: str, *, modules: str = "direct_hdas") -> str:
    """Build a node callback whose expected refusals reach the artist as a sentence."""
    return (
        f"from cycles_houdini import {modules}; "
        f"direct_hdas.run_for_artist(lambda: {call})"
    )


def _button(hou: Any, name: str, label: str, callback: str) -> Any:
    return hou.ButtonParmTemplate(
        name,
        label,
        script_callback=callback,
        script_callback_language=hou.scriptLanguage.Python,
    )


def _setup_render_template(hou: Any, spec: DirectParmSpec) -> Any:
    template = _template(hou, spec)
    template.setScriptCallback(
        _artist_callback(
            f"direct_hdas.apply_setup_render_setting(hou.pwd(), {spec.name!r})"
        )
    )
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def _target_render_template(hou: Any, spec: DirectParmSpec) -> Any:
    """A Render Target setting, applied to the ROP and viewport the moment it changes."""
    template = _template(hou, spec)
    template.setScriptCallback(
        _artist_callback(
            f"direct_hdas.apply_target_render_setting(hou.pwd(), {spec.name!r})"
        )
    )
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def _target_aov_output_multiparm(hou: Any) -> Any:
    """The Target's per-AOV rows, each edit applied like any other Target setting."""
    folder = _aov_output_multiparm(hou)
    callback = _artist_callback(
        f"direct_hdas.apply_target_render_setting(hou.pwd(), {AOV_OUTPUT_MULTIPARM!r})"
    )
    templates = folder.parmTemplates()
    for template in templates:
        template.setScriptCallback(callback)
        template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    folder.setParmTemplates(templates)
    folder.setScriptCallback(callback)
    folder.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return folder


def _setup_hud_template(hou: Any, spec: DirectParmSpec) -> Any:
    """Create the viewport HUD toggle, which acts the moment it is flipped."""
    template = _template(hou, spec)
    template.setScriptCallback(
        _artist_callback(
            "direct_hdas.apply_setup_viewport_hud(hou.pwd())"
        )
    )
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def _setup_region_template(hou: Any, spec: DirectParmSpec) -> Any:
    template = _template(hou, spec)
    template.setScriptCallback(
        _artist_callback(
            f"direct_hdas.apply_setup_render_region(hou.pwd(), {spec.name!r})"
        )
    )
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def _setup_camera_template(hou: Any, spec: DirectParmSpec) -> Any:
    template = _template(hou, spec)
    template.setScriptCallback(
        _artist_callback(
            f"direct_hdas.apply_setup_camera_setting(hou.pwd(), {spec.name!r})"
        )
    )
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    return template


def _ipr_button(hou: Any, name: str, label: str, action: str) -> Any:
    return _button(
        hou,
        name,
        label,
        _artist_callback(
            f"direct_hdas.run_setup_ipr_action(hou.pwd(), {action!r})"
        ),
    )


def _group(hou: Any, folder_name: str, folder_label: str, specs: tuple[DirectParmSpec, ...]) -> Any:
    return hou.ParmTemplateGroup(
        (hou.FolderParmTemplate(folder_name, folder_label, tuple(_template(hou, spec) for spec in specs)),)
    )


def _state_aware_ipr_button(
    hou: Any,
    name: str,
    label: str,
    action: str,
    *,
    enabled_states: tuple[str, ...],
) -> Any:
    """Create an IPR action visible only when renderer state permits it."""
    template = _ipr_button(hou, name, label, action)
    hide_when = "{ " + " ".join(
        f"ipr_state != {state}" for state in enabled_states
    ) + " }"
    template.setConditional(hou.parmCondType.HideWhen, hide_when)
    return template


def _collapsed_folder(
    hou: Any, name: str, label: str, templates: tuple[Any, ...]
) -> Any:
    folder_type = getattr(getattr(hou, "folderType", None), "Collapsible", None)
    if folder_type is None:
        folder = hou.FolderParmTemplate(name, label, templates)
    else:
        folder = hou.FolderParmTemplate(
            name, label, templates, folder_type=folder_type
        )
    default_setter = getattr(folder, "setDefaultValue", None)
    if callable(default_setter):
        default_setter(0)
    return folder


def _setup_parm_group(hou: Any) -> Any:
    """Group the direct controller's existing parameters into visible workflow tabs."""
    specs = {spec.name: spec for spec in SETUP_PARM_SPECS}
    render_specs = {spec.name: spec for spec in TARGET_PARM_SPECS}
    scene_specs = tuple(
        specs[name]
        for name in (
            "direct_rop_path",
            "source_obj_paths",
            "light_paths",
            "environment_path",
            "material_target_path",
            "material_path",
        )
    )
    camera_specs = tuple(
        specs[name]
        for name in (
            "camera_path",
            "use_depth_of_field",
            "camera_focal_length",
            "camera_sensor_width",
            "camera_focus_distance",
            "camera_fstop",
        )
    )
    device_specs = tuple(
        specs[name] for name in ("requested_device_type", "requested_device_id")
    )
    details_specs = (specs["ipr_update_policy"],)
    # Renderer readback the Setup keeps for its own logic (Pause/Resume visibility,
    # session tracking). Hidden, so nothing that only reports state can be typed into.
    readback_specs = tuple(
        specs[name]
        for name in ("ipr_state", "ipr_session_id", "ipr_last_update_kind", "renderer_status")
    )
    region_specs = tuple(specs[name] for name in SETUP_REGION_PARM_NAMES)
    # Source SOPs is derived from Source Objects on every apply.
    legacy_scene = hou.FolderParmTemplate(
        "cycles_direct_scene", "Compatibility Scene (hidden)", (_template(hou, specs["source_sop_paths"]),)
    )
    legacy_scene.hide(True)
    legacy_device_ipr = hou.FolderParmTemplate(
        "cycles_direct_device_ipr",
        "Compatibility Device and IPR (hidden)",
        (
            _button(
                hou,
                "apply_setup",
                "Apply Setup to Renderer",
                _artist_callback(
                    "direct_hdas.apply_setup_to_rop(hou.pwd())"
                ),
            ),
            _ipr_button(hou, "ipr_start", "Start IPR", "start"),
            _ipr_button(hou, "ipr_cancel", "Stop IPR", "cancel"),
            _ipr_button(hou, "ipr_refresh", "Refresh IPR", "refresh"),
            # Retired from the Cycles tab: the viewport and final render pick the
            # first GPU of the Requested Device type when GPU Device is empty.
            _button(
                hou,
                "use_best_gpu",
                "Use Best GPU",
                _artist_callback("direct_hdas.select_best_gpu(hou.pwd(), link_output=True)"),
            ),
        ),
    )
    legacy_device_ipr.hide(True)
    # Progress moved here from the Cycles tab when the viewport HUD took over reporting it.
    legacy_status = hou.FolderParmTemplate(
        "cycles_direct_status",
        "Compatibility Status (hidden)",
        (
            _template(hou, specs["renderer_progress_percent"]),
            *tuple(_template(hou, spec) for spec in readback_specs),
        ),
    )
    legacy_status.hide(True)
    # The Render Target owns every render setting. The Setup keeps its copies
    # hidden, mirrored from the Target, so older scenes and scripts still read them.
    legacy_render = hou.FolderParmTemplate(
        "cycles_direct_render_mirror",
        "Compatibility Render Settings (hidden)",
        tuple(
            _setup_render_template(hou, render_specs[name])
            for name in SETUP_RENDER_PARM_NAMES
            if name != AOV_OUTPUT_MULTIPARM
        )
        + (_setup_aov_output_multiparm(hou),),
    )
    legacy_render.hide(True)
    return hou.ParmTemplateGroup(
        (
            hou.FolderParmTemplate(
                "cycles_direct_render",
                "Cycles",
                (
                    *tuple(_template(hou, spec) for spec in device_specs),
                    _button(
                        hou,
                        "cycles_viewport_toggle",
                        "Cycles Viewport On / Off",
                        _artist_callback(
                            "direct_hdas.toggle_setup_ipr(hou.pwd())"
                        ),
                    ),
                    _state_aware_ipr_button(
                        hou, "ipr_pause", "Pause", "pause",
                        enabled_states=("rendering",),
                    ),
                    _state_aware_ipr_button(
                        hou, "ipr_resume", "Resume", "resume",
                        enabled_states=("paused",),
                    ),
                    _setup_hud_template(hou, specs["cycles_viewport_hud"]),
                    _template(hou, specs["material_target_path"]),
                    _button(
                        hou,
                        "edit_render_settings",
                        "Edit Render Settings and AOVs",
                        _artist_callback(
                            "direct_hdas.show_linked_render_target(hou.pwd())"
                        ),
                    ),
                    _button(
                        hou, "viewport_color_controls", "Viewport Color Management",
                        _artist_callback(
                            "direct_hdas.show_viewport_color_controls()"
                        ),
                    ),
                    _button(
                        hou,
                        "render_current_frame",
                        "Render Current Frame",
                        _artist_callback(
                            "direct_hdas.render_setup_current_frame(hou.pwd())"
                        ),
                    ),
                    _button(
                        hou,
                        "render_frame_range",
                        "Render Frame Range",
                        _artist_callback(
                            "direct_hdas.render_setup_frame_range(hou.pwd())"
                        ),
                    ),
                ),
            ),
            hou.FolderParmTemplate(
                "cycles_direct_camera",
                "Camera",
                (
                    *tuple(_setup_camera_template(hou, spec) for spec in camera_specs),
                    _button(
                        hou,
                        "camera_create_or_select",
                        "Create / Select Camera",
                        _artist_callback(
                            "direct_camera.create_or_select_camera(hou.pwd())",
                            modules="direct_hdas, direct_camera",
                        ),
                    ),
                    _button(
                        hou,
                        "camera_focus_picker",
                        "Pick Focus in Viewport",
                        _artist_callback(
                            "product_shell.activate_direct_focus_picker(node=hou.pwd())",
                            modules="direct_hdas, product_shell",
                        ),
                    ),
                ),
            ),
            _collapsed_folder(
                hou,
                "cycles_direct_advanced",
                "Advanced",
                (
                    *tuple(
                        _template(hou, spec)
                        for spec in scene_specs
                        if spec.name != "material_target_path"
                    ),
                    *tuple(_setup_region_template(hou, spec) for spec in region_specs),
                    *tuple(_template(hou, spec) for spec in details_specs),
                    _state_aware_ipr_button(
                        hou,
                        "ipr_restart",
                        "Restart IPR",
                        "restart",
                        enabled_states=("starting", "running", "rendering", "paused"),
                    ),
                ),
            ),
            legacy_render,
            legacy_scene,
            legacy_device_ipr,
            legacy_status,
        )
    )


def _target_parm_group(hou: Any) -> Any:
    """The one place artists edit render settings and AOVs, as in Octane's Render Target.

    Every setting applies to the ROP and any running viewport the moment it
    changes. The Render Setup and the ROP keep machine-written copies only.
    """
    specs = {spec.name: spec for spec in TARGET_PARM_SPECS}

    def live(*names: str) -> tuple[Any, ...]:
        return tuple(_target_render_template(hou, specs[name]) for name in names)

    legacy = hou.FolderParmTemplate(
        "cycles_direct_legacy_settings",
        "Compatibility (hidden)",
        (
            *tuple(
                _template(hou, specs[name])
                for name in (
                    "cycles_device",
                    "cycles_device_id",
                    "native_graph_authority",
                    "native_shader_graph_path",
                )
            ),
            # Edits apply live now; these stay for scripts that still press them.
            _button(
                hou,
                "apply_target",
                "Apply Render Settings",
                _artist_callback("direct_hdas.apply_target_to_linked_rop(hou.pwd())"),
            ),
            _button(
                hou,
                "apply_aov_preset",
                "Apply AOV Preset",
                _artist_callback("direct_hdas.apply_target_aov_preset(hou.pwd())"),
            ),
        ),
    )
    legacy.hide(True)
    return hou.ParmTemplateGroup(
        (
            hou.FolderParmTemplate(
                "cycles_direct_render_settings",
                "Quality",
                live(
                    "cycles_samples",
                    "cycles_use_denoise",
                    "cycles_time_limit",
                    "cycles_use_adaptive_sampling",
                    "cycles_adaptive_threshold",
                    "cycles_adaptive_min_samples",
                ),
            ),
            hou.FolderParmTemplate(
                "cycles_direct_light_paths",
                "Light Paths",
                live(
                    "cycles_max_bounce",
                    "cycles_max_diffuse_bounce",
                    "cycles_max_glossy_bounce",
                    "cycles_max_transmission_bounce",
                    "cycles_max_volume_bounce",
                    "cycles_transparent_max_bounce",
                ),
            ),
            hou.FolderParmTemplate(
                "cycles_direct_motion",
                "Motion Blur",
                live(*MOTION_PARM_NAMES),
            ),
            hou.FolderParmTemplate(
                "cycles_direct_sampling_quality",
                "Advanced Sampling",
                live(*SAMPLING_PARM_NAMES, *VOLUME_QUALITY_PARM_NAMES),
            ),
            hou.FolderParmTemplate(
                "cycles_direct_film_color",
                "Image",
                live(
                    *RESOLUTION_PRESET_PARM_NAMES,
                    "resolution",
                    "cycles_exposure",
                    "cycles_transparent_background",
                ),
            ),
            hou.FolderParmTemplate(
                "cycles_direct_aovs",
                "AOVs",
                live("cycles_aov_preset", "cycles_aovs", "cycles_display_aov")
                + (_mist_status_label(hou),)
                + live(*MIST_PARM_NAMES),
            ),
            hou.FolderParmTemplate(
                "cycles_direct_output",
                "Output",
                live("output_path", "cycles_exr_compression")
                + (_aov_output_status_label(hou), _target_aov_output_multiparm(hou)),
            ),
            legacy,
        )
    )


def _build_asset(
    hou: Any,
    *,
    context: str,
    source_name: str,
    type_name: str,
    label: str,
    output: Path,
    parm_group: Any,
    add_native_graph: bool,
) -> dict[str, str]:
    parent = hou.node(context)
    if parent is None:
        raise RuntimeError(f"Direct Cycles context is unavailable: {context}")
    source = parent.createNode("subnet", source_name)
    if add_native_graph:
        source.createNode("subnet", "native_shader_graph")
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
    definition.setParmTemplateGroup(parm_group)
    if context == SETUP_CONTEXT:
        definition_group = definition.parmTemplateGroup()
        for inherited_name in ("stdswitcher", "stdswitcher_1"):
            inherited = definition_group.find(inherited_name)
            if inherited is not None:
                inherited.hide(True)
                definition_group.replace(inherited_name, inherited)
        definition.setParmTemplateGroup(definition_group)
    hou.hda.reloadFile(str(output))
    return {"hda_path": str(output), "type_name": type_name}


def build_direct_render_setup_hda(output_path: str | Path, *, hou_module: Any | None = None) -> dict[str, str]:
    """Build the package-local Object controller definition."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    output = _output_path(output_path, SETUP_HDA_FILE_NAME)
    return _build_asset(
        hou,
        context=SETUP_CONTEXT,
        source_name="build_cycles_direct_render_setup",
        type_name=SETUP_HDA_TYPE,
        label=SETUP_HDA_LABEL,
        output=output,
        parm_group=_setup_parm_group(hou),
        add_native_graph=False,
    )


def build_direct_render_target_hda(output_path: str | Path, *, hou_module: Any | None = None) -> dict[str, str]:
    """Build the package-local MAT render target definition."""
    hou = hou_module
    if hou is None:
        import hou as hou  # type: ignore[no-redef]
    output = _output_path(output_path, TARGET_HDA_FILE_NAME)
    return _build_asset(
        hou,
        context=TARGET_CONTEXT,
        source_name="build_cycles_direct_render_target",
        type_name=TARGET_HDA_TYPE,
        label=TARGET_HDA_LABEL,
        output=output,
        parm_group=_target_parm_group(hou),
        add_native_graph=True,
    )
