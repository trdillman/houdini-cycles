/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/scene_viewer_display_color.h"

#include <OpenColorIO/OpenColorAppHelpers.h>

#include <cmath>
#include <algorithm>
#include <array>
#include <string_view>
#include <iomanip>
#include <sstream>
#include <utility>

namespace ccl::houdini {

namespace {

namespace OCIO = OCIO_NAMESPACE;

std::string make_display_color_signature(const SceneViewerDisplayColorSettings &settings)
{
  std::ostringstream out;
  out << settings.color_pass << '\n' << settings.use_ocio << '\n' << settings.use_view_lut << '\n'
      << std::setprecision(9) << settings.view_gamma << '\n' << settings.ocio_serial << '\n'
      << settings.config_path << '\n' << settings.input_colorspace << '\n' << settings.looks << '\n'
      << settings.display << '\n' << settings.view << '\n' << settings.view_lut;
  return out.str();
}

void set_error(SceneViewerDisplayColorProgram &program, const char *message)
{
  program.error = message;
  program.applies_transform = false;
  program.applies_gamma = false;
  program.ocio_shader_text.clear();
  program.textures.clear();
  program.cpu_processor.reset();
}

bool copy_gpu_textures(const OCIO::GpuShaderDescRcPtr &shader_desc,
                       SceneViewerDisplayColorProgram &program)
{
  for (unsigned i = 0; i < shader_desc->getNumTextures(); i++) {
    const char *texture_name = nullptr;
    const char *sampler_name = nullptr;
    unsigned width = 0;
    unsigned height = 0;
    OCIO::GpuShaderDesc::TextureType channel = OCIO::GpuShaderDesc::TEXTURE_RED_CHANNEL;
    OCIO::GpuShaderDesc::TextureDimensions dimensions = OCIO::GpuShaderDesc::TEXTURE_1D;
    OCIO::Interpolation interpolation = OCIO::INTERP_DEFAULT;
    shader_desc->getTexture(
        i, texture_name, sampler_name, width, height, channel, dimensions, interpolation);
    const float *values = nullptr;
    shader_desc->getTextureValues(i, values);
    if (!sampler_name || !values || width == 0 || height == 0 ||
        (dimensions != OCIO::GpuShaderDesc::TEXTURE_1D &&
         dimensions != OCIO::GpuShaderDesc::TEXTURE_2D))
    {
      return false;
    }
    const int channels = channel == OCIO::GpuShaderDesc::TEXTURE_RED_CHANNEL ? 1 : 3;
    SceneViewerDisplayColorTexture texture;
    texture.sampler_name = sampler_name;
    texture.width = width;
    texture.height = height;
    texture.channels = channels;
    texture.is_1d = dimensions == OCIO::GpuShaderDesc::TEXTURE_1D;
    texture.linear_filter = interpolation != OCIO::INTERP_NEAREST;
    texture.values.assign(values, values + size_t(width) * height * channels);
    program.textures.push_back(std::move(texture));
  }

  for (unsigned i = 0; i < shader_desc->getNum3DTextures(); i++) {
    const char *texture_name = nullptr;
    const char *sampler_name = nullptr;
    unsigned edge = 0;
    OCIO::Interpolation interpolation = OCIO::INTERP_DEFAULT;
    shader_desc->get3DTexture(i, texture_name, sampler_name, edge, interpolation);
    const float *values = nullptr;
    shader_desc->get3DTextureValues(i, values);
    if (!sampler_name || !values || edge == 0) {
      return false;
    }
    SceneViewerDisplayColorTexture texture;
    texture.sampler_name = sampler_name;
    texture.width = edge;
    texture.height = edge;
    texture.depth = edge;
    texture.channels = 3;
    texture.is_3d = true;
    /* OCIO's generated tetrahedral shader performs its own sampling math where needed;
     * every non-nearest descriptor request uses linear hardware lookup. */
    texture.linear_filter = interpolation != OCIO::INTERP_NEAREST;
    texture.values.assign(values, values + size_t(edge) * edge * edge * texture.channels);
    program.textures.push_back(std::move(texture));
  }
  return true;
}

}  // namespace

std::string scene_viewer_display_color_signature(const SceneViewerDisplayColorSettings &settings)
{
  return make_display_color_signature(settings);
}

bool scene_viewer_display_color_pass(const std::string &display_aov)
{
  using namespace std::literals;
  static constexpr std::array<std::string_view, 12> color_aovs = {
      "combined"sv,
      "diffuse_color"sv,
      "diffuse_direct"sv,
      "diffuse_indirect"sv,
      "glossy_direct"sv,
      "glossy_indirect"sv,
      "transmission_direct"sv,
      "transmission_indirect"sv,
      "emission"sv,
      "background"sv,
      "volume_direct"sv,
      "volume_indirect"sv,
  };
  return std::find(color_aovs.begin(), color_aovs.end(), display_aov) != color_aovs.end() ||
         display_aov == "denoising_albedo";
}

SceneViewerDisplayColorProgram scene_viewer_display_color_program_from_config(
    const SceneViewerDisplayColorSettings &settings, const OCIO::ConstConfigRcPtr &config)
{
  SceneViewerDisplayColorProgram program;
  program.signature = make_display_color_signature(settings);
  if (!settings.color_pass) {
    return program;
  }
  if (!std::isfinite(settings.view_gamma) || settings.view_gamma <= 0.0f) {
    set_error(program, "Houdini Scene Viewer supplied an invalid view gamma");
    return program;
  }
  if (settings.use_view_lut) {
    set_error(program,
              "Houdini file view LUT is not yet representable by the direct OCIO display path");
    return program;
  }
  if (!settings.use_ocio) {
    program.view_gamma = settings.view_gamma;
    program.applies_gamma = std::abs(settings.view_gamma - 1.0f) > 1e-6f;
    return program;
  }
  if (!config || settings.input_colorspace.empty() || settings.display.empty() || settings.view.empty()) {
    set_error(program, "Houdini OCIO display settings are incomplete");
    return program;
  }

  try {
    OCIO::DisplayViewTransformRcPtr display_view = OCIO::DisplayViewTransform::Create();
    display_view->setSrc(settings.input_colorspace.c_str());
    display_view->setDisplay(settings.display.c_str());
    display_view->setView(settings.view.c_str());
    display_view->setDirection(OCIO::TRANSFORM_DIR_FORWARD);

    OCIO::LegacyViewingPipelineRcPtr pipeline = OCIO::LegacyViewingPipeline::Create();
    pipeline->setDisplayViewTransform(display_view);
    if (!settings.looks.empty()) {
      pipeline->setLooksOverrideEnabled(true);
      pipeline->setLooksOverride(settings.looks.c_str());
    }
    const OCIO::ConstProcessorRcPtr processor = pipeline->getProcessor(config);
    const OCIO::ConstGPUProcessorRcPtr gpu_processor = processor->getDefaultGPUProcessor();
    OCIO::GpuShaderDescRcPtr shader_desc = OCIO::GpuShaderDesc::CreateShaderDesc();
    shader_desc->setLanguage(OCIO::GPU_LANGUAGE_GLSL_1_2);
    shader_desc->setFunctionName("cycles_ocio_display");
    gpu_processor->extractGpuShaderInfo(shader_desc);
    if (shader_desc->getNumUniforms() != 0) {
      set_error(program,
                "OCIO display requires dynamic uniforms that this direct Scene Viewer hook cannot bind");
      return program;
    }
    if (!copy_gpu_textures(shader_desc, program)) {
      set_error(program, "OCIO GPU descriptor returned an unsupported texture description");
      return program;
    }
    program.ocio_shader_text = shader_desc->getShaderText();
    if (program.ocio_shader_text.empty()) {
      set_error(program, "OCIO GPU descriptor did not produce fragment shader text");
      return program;
    }
    program.cpu_processor = processor->getDefaultCPUProcessor();
    program.applies_transform = true;
    // The OCIO display transform includes its output encoding. Scene View's
    // legacy gamma is only the non-OCIO path, not another output encoding.
  }
  catch (const std::exception &error) {
    set_error(program, error.what());
  }
  return program;
}

SceneViewerDisplayColorProgram scene_viewer_display_color_program(
    const SceneViewerDisplayColorSettings &settings)
{
  if (!settings.color_pass || !settings.use_ocio) {
    return scene_viewer_display_color_program_from_config(settings, OCIO::ConstConfigRcPtr());
  }
  if (settings.config_path.empty()) {
    SceneViewerDisplayColorProgram program;
    program.signature = make_display_color_signature(settings);
    set_error(program, "Houdini OCIO is enabled but did not provide a config path");
    return program;
  }
  try {
    return scene_viewer_display_color_program_from_config(settings,
                                                          OCIO::Config::CreateFromFile(
                                                              settings.config_path.c_str()));
  }
  catch (const std::exception &error) {
    SceneViewerDisplayColorProgram program;
    program.signature = make_display_color_signature(settings);
    set_error(program, error.what());
    return program;
  }
}

}  // namespace ccl::houdini
