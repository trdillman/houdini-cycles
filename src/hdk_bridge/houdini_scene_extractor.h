/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/scene_snapshot.h"

#include <string>
#include <vector>

class UT_Interrupt;
class GU_Detail;

namespace ccl::houdini {

struct HoudiniSceneExtractionRequest {
  /** Ordered direct-OBJ sources. When empty, source_object_path retains TASK-222 behavior. */
  std::vector<std::string> source_object_paths;
  std::string source_object_path;
  std::string camera_path;
  /** Ordered direct-OBJ lights. When empty, light_path retains legacy behavior. */
  std::vector<std::string> light_paths;
  std::string light_path;
  std::string environment_path;
  std::string material_path;
  std::string output_path;
  std::string exr_compression = "zip";
  int width = 1920;
  int height = 1080;
  int samples = 64;
  double time_limit = 0.0;
  bool use_adaptive_sampling = false;
  float adaptive_threshold = 0.01f;
  int adaptive_min_samples = 0;
  int max_bounces = 8;
  int max_diffuse_bounces = 4;
  int max_glossy_bounces = 4;
  int max_transmission_bounces = 8;
  int max_volume_bounces = 2;
  int transparent_max_bounces = 8;
  float volume_step_rate = 1.0f;
  int volume_max_steps = 1024;
  bool use_denoise = false;
  float exposure = 1.0f;
  bool transparent_background = false;
  float sample_clamp_direct = 0.0f;
  float sample_clamp_indirect = 10.0f;
  std::string pixel_filter = "box";
  float pixel_filter_width = 1.0f;
  int seed = 0;
  bool use_light_tree = true;
  bool use_depth_of_field = false;
  std::vector<std::string> aovs = {"combined"};
  /** Optional per-AOV EXR overrides: bit depth, compression, and separate-layer export. */
  std::vector<AovOutputSnapshot> aov_outputs;
  /** Mist pass range, forwarded to Cycles' Film. Read only when "mist" is an enabled AOV.
   *  Defaults match the engine (`scene/film.cpp`) so an unset ROP renders as it did before. */
  float mist_start = 0.0f;
  float mist_depth = 100.0f;
  float mist_falloff = 1.0f;
  bool motion_blur = false;
  double shutter_open = -0.25;
  double shutter_close = 0.25;
  int motion_samples = 3;
  /** IPR refreshes may omit sources deleted or disconnected after a valid session started. */
  bool allow_missing_source_objects = false;
  bool respect_display_visibility = false;
};

/** Capture the bounded direct-OBJ render slice without USD or serialization. */
HoudiniSceneSnapshot extract_houdini_scene(const HoudiniSceneExtractionRequest &request,
                                           double time_seconds,
                                           UT_Interrupt *interrupt);

#if defined(CYCLES_HOUDINI_TESTING)
namespace testing {

/**
 * Test-only cooked-detail input for exercising the production packed discovery and
 * materialization path without an OP network or ROP parameter surface.
 */
struct PackedDetailExtractionRequest {
  const GU_Detail *detail = nullptr;
  std::string source_path;
  std::string display_sop_path;
  std::string render_sop_path;
  std::string material_fallback_path;
  TransformSnapshot parent_to_world = TransformSnapshot::identity();
  unsigned int visibility = ~0u;
};

#  if defined(_WIN32)
#    if defined(cycles_houdini_rop_EXPORTS)
#      define CYCLES_HOUDINI_PACKED_TEST_API __declspec(dllexport)
#    else
#      define CYCLES_HOUDINI_PACKED_TEST_API __declspec(dllimport)
#    endif
#  else
#    define CYCLES_HOUDINI_PACKED_TEST_API
#  endif

CYCLES_HOUDINI_PACKED_TEST_API HoudiniSceneSnapshot extract_packed_details_for_testing(
    const std::vector<PackedDetailExtractionRequest> &requests);

CYCLES_HOUDINI_PACKED_TEST_API std::vector<bool> packed_motion_identity_stability_for_testing(
    const PackedDetailExtractionRequest &request);

/* Test-only seam for the same fan extraction used by ordinary direct OBJ mesh sources. */
CYCLES_HOUDINI_PACKED_TEST_API MeshSnapshot extract_mesh_detail_for_testing(
    const GU_Detail *detail, const std::string &material_fallback_path);

/* Exercises native Houdini Volume conversion through the production extraction path. */
CYCLES_HOUDINI_PACKED_TEST_API VolumeSnapshot extract_volume_detail_for_testing(
    const GU_Detail *detail, const std::string &material_fallback_path);

CYCLES_HOUDINI_PACKED_TEST_API PointsSnapshot extract_point_detail_for_testing(
    const GU_Detail *detail, const std::string &material_fallback_path);

}  // namespace testing
#  undef CYCLES_HOUDINI_PACKED_TEST_API
#endif

}  // namespace ccl::houdini
