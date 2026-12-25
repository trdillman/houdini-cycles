/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <OpenColorIO/OpenColorIO.h>

#include <cstdint>
#include <string>
#include <vector>

namespace ccl::houdini {

/* Snapshot the viewer-owned settings while DM_SceneHookData is valid.  Nothing in this
 * structure borrows a Houdini option string or LUT pointer after the render callback returns. */
struct SceneViewerDisplayColorSettings {
  bool color_pass = false;
  bool use_ocio = false;
  bool use_view_lut = false;
  float view_gamma = 1.0f;
  int64_t ocio_serial = 0;
  std::string config_path;
  std::string input_colorspace;
  std::string looks;
  std::string display;
  std::string view;
  std::string view_lut;
};

struct SceneViewerDisplayColorTexture {
  std::string sampler_name;
  unsigned width = 0;
  unsigned height = 0;
  unsigned depth = 1;
  int channels = 0;
  bool is_1d = false;
  bool is_3d = false;
  bool linear_filter = true;
  std::vector<float> values;
};

struct SceneViewerDisplayColorProgram {
  bool applies_transform = false;
  bool applies_gamma = false;
  float view_gamma = 1.0f;
  std::string signature;
  std::string ocio_shader_text;
  std::string error;
  std::vector<SceneViewerDisplayColorTexture> textures;
  OCIO_NAMESPACE::ConstCPUProcessorRcPtr cpu_processor;
};

std::string scene_viewer_display_color_signature(const SceneViewerDisplayColorSettings &settings);

/* Keep data/vector/ID passes raw. This shared policy is deliberately explicit so unknown AOVs
 * never acquire a beauty display transform merely because they happen to have RGB channels. */
bool scene_viewer_display_color_pass(const std::string &display_aov);

/* Build a fully-owned OCIO GPU descriptor. The caller uploads `textures` to RE textures and
 * compiles `ocio_shader_text`; it never relies on opaque PXL/OpenGL texture IDs. */
SceneViewerDisplayColorProgram scene_viewer_display_color_program(
    const SceneViewerDisplayColorSettings &settings);

/* Exposed for a focused CPU-oracle test. The normal path calls the overload above, which opens
 * Houdini's current config file at a cache-key transition. */
SceneViewerDisplayColorProgram scene_viewer_display_color_program_from_config(
    const SceneViewerDisplayColorSettings &settings,
    const OCIO_NAMESPACE::ConstConfigRcPtr &config);

}  // namespace ccl::houdini
