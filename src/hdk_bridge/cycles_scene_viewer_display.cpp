/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/cycles_scene_viewer_display.h"

#include "houdini/direct_ipr_trace.h"
#include "houdini/scene_viewer_display_color.h"
#include "houdini/scene_viewer_frame_store.h"
#include "houdini/scene_viewer_hud.h"

#include <CH/CH_Manager.h>
#include <DM/DM_RenderTable.h>
#include <DM/DM_SceneHook.h>
#include <DM/DM_VPortAgent.h>
#include <GUI/GUI_DisplayOption.h>
#include <GUI/GUI_ViewParameter.h>
#include <GUI/GUI_ViewState.h>
#include <OP/OP_Node.h>
#include <OBJ/OBJ_Camera.h>
#include <OBJ/OBJ_Node.h>
#include <RE/RE_Font.h>
#include <RE/RE_Geometry.h>
#include <RE/RE_Render.h>
#include <RE/RE_Shader.h>
#include <RE/RE_Texture.h>
#include <PXL/PXL_OCIO.h>
#include <UT/UT_HoudiniExecutionContext.h>
#include <UT/UT_Matrix4.h>
#include <UT/UT_Rect.h>
#include <UT/UT_Vector2.h>
#include <UT/UT_VectorTypes.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <limits>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

namespace ccl::houdini {

namespace {

constexpr int kSceneViewerHookPriority = 100;
constexpr int kQuadPrimitiveGroup = 0;

/* RE_Texture creation, parameter and upload calls bind the texture on the active unit. Save and
 * restore that unit's binding so the Cycles image never stays bound for Houdini's native passes
 * (grid, floor and material shaders), which would otherwise sample it during navigation. */
class ScopedActiveTextureBinding {
 public:
  explicit ScopedActiveTextureBinding(RE_Render *render)
      : render_(render), nesting_(render->pushTextureState(render->getActiveTexture()))
  {
  }
  ~ScopedActiveTextureBinding()
  {
    render_->popTextureState(&nesting_);
  }
  ScopedActiveTextureBinding(const ScopedActiveTextureBinding &) = delete;
  ScopedActiveTextureBinding &operator=(const ScopedActiveTextureBinding &) = delete;

 private:
  RE_Render *render_;
  int nesting_;
};

std::string scene_viewer_fragment_shader(const SceneViewerDisplayColorProgram &program)
{
  std::string source =
      "#version 150\n"
      "in vec2 cycles_uv;\n"
      "out vec4 color;\n"
      "uniform sampler2D cycles_image;\n";
  if (program.applies_transform) {
    source += program.ocio_shader_text;
  }
  source += "void main() {\n"
            "  vec4 sample_value = texture(cycles_image, cycles_uv);\n";
  if (program.applies_transform) {
    source += "  color = cycles_ocio_display(sample_value);\n";
  }
  else {
    source += "  color = sample_value;\n";
  }
  if (program.applies_gamma) {
    source += "  color = vec4(pow(max(color.rgb, vec3(0.0)), vec3(1.0 / " +
              std::to_string(program.view_gamma) +
              ")), sample_value.a);\n";
  }
  source += "}\n";
  return source;
}

const char *kSceneViewerVertexShader =
    "#version 150\n"
    "in vec2 P;\n"
    "in vec2 uv;\n"
    "out vec2 cycles_uv;\n"
    "void main() {\n"
    "  gl_Position = vec4(P, 0.0, 1.0);\n"
    "  cycles_uv = uv;\n"
    "}\n";

SceneViewerDisplayColorSettings scene_viewer_display_color_settings(
    const DM_SceneHookData &hook_data, const SceneViewerFrameSnapshot &frame)
{
  SceneViewerDisplayColorSettings settings;
  settings.color_pass = scene_viewer_display_color_pass(frame.display_aov);
  if (!hook_data.disp_options) {
    return settings;
  }
  const GR_CommonDispOption &common = hook_data.disp_options->common();
  settings.use_ocio = common.useOCIO();
  settings.use_view_lut = common.useViewLUT();
  settings.view_gamma = common.getViewGamma();
  settings.ocio_serial = common.getOCIOSerial();
  // GR's input identifies Houdini's own display buffer (sRGB - Display), not
  // the scene-linear Cycles tile. Both renderers use the active OCIO config's
  // scene_linear role; treating the tile as display encoded makes this an identity.
  settings.input_colorspace = PXL_OCIO::getSceneLinearColorSpace().toStdString();
  settings.looks = common.getOCIOLooks() ? common.getOCIOLooks() : "";
  settings.display = common.getOCIODisplay() ? common.getOCIODisplay() : "";
  settings.view = common.getOCIOView() ? common.getOCIOView() : "";
  settings.view_lut = common.getViewLUT() ? common.getViewLUT() : "";
  settings.config_path = PXL_OCIO::configFilePath().toStdString();
  return settings;
}

class CyclesSceneViewerRenderHook;

std::mutex &hook_registry_mutex()
{
  static std::mutex mutex;
  return mutex;
}

std::vector<CyclesSceneViewerRenderHook *> &hook_registry()
{
  static std::vector<CyclesSceneViewerRenderHook *> hooks;
  return hooks;
}

std::atomic<bool> &redraw_event_pending()
{
  static std::atomic<bool> pending{false};
  return pending;
}

class CyclesSceneViewerRenderHook final : public DM_SceneRenderHook {
 public:
  explicit CyclesSceneViewerRenderHook(DM_VPortAgent &viewport, const DM_SceneHookType hook_type)
      : DM_SceneRenderHook(viewport, DM_VIEWPORT_ALL),
        hook_type_(hook_type),
        viewport_id_(viewport.getUniqueId())
  {
    std::lock_guard<std::mutex> lock(hook_registry_mutex());
    hook_registry().push_back(this);
  }

  ~CyclesSceneViewerRenderHook() override
  {
    close_viewport();
  }

  bool render(RE_RenderContext context, const DM_SceneHookData &hook_data) override
  {
    if (viewport_closed_.load()) {
      return false;
    }
    if (hook_type_ == DM_HOOK_FULL_SCENE) {
      publish_viewport_camera_update(hook_data.view_width, hook_data.view_height);
      /* Camera observation must not replace native rendering. Returning false lets Houdini
       * complete its normal passes before the foreground Cycles quad covers guides and handles. */
      return false;
    }

    const uint64_t frame_copy_started = direct_ipr_monotonic_microseconds();
    const SceneViewerFrameSnapshot frame = global_scene_viewer_frame_store().snapshot();
    emit_direct_ipr_trace({0,
                           frame.camera_generation,
                           "display_frame_copy",
                           frame.active ? "active" : "inactive",
                           direct_ipr_monotonic_microseconds() - frame_copy_started});
    if (!frame.active || frame.width <= 0 || frame.height <= 0 || frame.rgba.empty()) {
      /* Final cancellation requests one last redraw while this render context is valid. Release
       * the context-owned texture/shader/geometry here instead of retaining them across a HIP
       * replacement, where Houdini may destroy material and viewport state before the hook. */
      if (texture_ || quad_ || shader_) {
        reset_gl_resources();
        emit_direct_ipr_trace(
            {0, 0, "display_resources_released", "inactive frame"});
      }
      return false;
    }

    const SceneViewerDisplayColorSettings display_settings =
        scene_viewer_display_color_settings(hook_data, frame);
    RE_Render *render = context;
    if (!render || !ensure_gl_resources(render, frame, display_settings)) {
      return false;
    }

    if (uploaded_version_ != frame.version) {
      const uint64_t upload_started = direct_ipr_monotonic_microseconds();
      {
        ScopedActiveTextureBinding binding(render);
        texture_->setTexture(render, frame.rgba.data());
      }
      uploaded_version_ = frame.version;
      emit_direct_ipr_trace({0,
                             frame.camera_generation,
                             "display_texture_upload",
                             "published",
                             direct_ipr_monotonic_microseconds() - upload_started});
    }

    const float view_aspect = hook_data.view_height > 0 ?
                                  static_cast<float>(hook_data.view_width) /
                                      static_cast<float>(hook_data.view_height) :
                                  1.0f;
    const float image_aspect = static_cast<float>(frame.width) /
                               static_cast<float>(frame.height);
    float scale_x = 1.0f;
    float scale_y = 1.0f;
    if (view_aspect > image_aspect) {
      scale_x = image_aspect / view_aspect;
    }
    else if (view_aspect < image_aspect) {
      scale_y = view_aspect / image_aspect;
    }

    UT_Vector2FArray positions(4, 4);
    positions(0).assign(-scale_x, -scale_y);
    positions(1).assign(-scale_x, scale_y);
    positions(2).assign(scale_x, -scale_y);
    positions(3).assign(scale_x, scale_y);
    quad_->getAttribute("P")->setArray(render, positions.array());

    /* Houdini's navigation pass can leave a temporary viewport/scissor and
     * depth/blend state active while this AFTER_NATIVE hook runs.  Isolate the
     * shared state before clearing or drawing the full-frame IPR quad; otherwise
     * navigation can expose only a clipped, repeated strip of the image. */
    const UT_DimRect previous_viewport = render->getViewport2DI();
    const bool previous_screen_mask = render->getScreenMask();
    const UT_DimRect previous_mask = previous_screen_mask ?
                                         render->getScreenMask2DI() :
                                         UT_DimRect(0, 0, 0, 0);
    int depth_state_nesting = render->pushDepthState();
    int blend_state_nesting = render->pushBlendState();
    render->disableDepthTest();
    render->disableDepthBufferWriting();
    render->blend(0);
    if (previous_screen_mask) {
      render->disableScreenMask();
    }
    const int presentation_width = hook_data.view_width > 0 ? hook_data.view_width :
                                       previous_viewport.width();
    const int presentation_height = hook_data.view_height > 0 ? hook_data.view_height :
                                        previous_viewport.height();
    render->viewport2DI(
        UT_DimRect(previous_viewport.x(), previous_viewport.y(), presentation_width, presentation_height));

    const uint64_t presentation_started = direct_ipr_monotonic_microseconds();
    float black[4] = {0.0f, 0.0f, 0.0f, 1.0f};
    render->clearC(black);
    const int texture_unit = shader_->getUniformTextureUnit("cycles_image");
    render->pushTextureState(texture_unit);
    render->bindTexture(texture_, texture_unit);
    std::vector<int> ocio_texture_units;
    ocio_texture_units.reserve(ocio_textures_.size());
    for (size_t i = 0; i < ocio_textures_.size(); i++) {
      const int ocio_texture_unit = shader_->getUniformTextureUnit(
          display_program_.textures[i].sampler_name.c_str());
      if (ocio_texture_unit < 0) {
        for (auto it = ocio_texture_units.rbegin(); it != ocio_texture_units.rend(); ++it) {
          render->popTextureState();
        }
        render->popTextureState();
        render->viewport2DI(previous_viewport);
        if (previous_screen_mask) {
          render->screenMask2DI(previous_mask);
        }
        render->popBlendState(&blend_state_nesting);
        render->popDepthState(&depth_state_nesting);
        return false;
      }
      render->pushTextureState(ocio_texture_unit);
      render->bindTexture(ocio_textures_[i], ocio_texture_unit);
      ocio_texture_units.push_back(ocio_texture_unit);
    }
    render->pushShader(shader_);
    quad_->draw(render, kQuadPrimitiveGroup);
    render->popShader();
    for (auto it = ocio_texture_units.rbegin(); it != ocio_texture_units.rend(); ++it) {
      render->popTextureState();
    }
    render->popTextureState();
    draw_hud(render, hook_data);
    render->viewport2DI(previous_viewport);
    if (previous_screen_mask) {
      render->screenMask2DI(previous_mask);
    }
    render->popBlendState(&blend_state_nesting);
    render->popDepthState(&depth_state_nesting);
    if (direct_ipr_trace_enabled()) {
      /* Presentation geometry and texture-binding state, so navigation evidence can tie any
       * artifact to a viewport, mask or texture-binding mismatch. */
      const bool image_left_bound = render->getBoundTexture() == texture_;
      const std::string detail =
          "foreground_quad view=" + std::to_string(hook_data.view_width) + "x" +
          std::to_string(hook_data.view_height) + " viewport=" +
          std::to_string(previous_viewport.x()) + "," + std::to_string(previous_viewport.y()) +
          "," + std::to_string(previous_viewport.width()) + "x" +
          std::to_string(previous_viewport.height()) + " mask=" +
          (previous_screen_mask ? std::to_string(previous_mask.x()) + "," +
                                      std::to_string(previous_mask.y()) + "," +
                                      std::to_string(previous_mask.width()) + "x" +
                                      std::to_string(previous_mask.height()) :
                                  std::string("off")) +
          " image=" + std::to_string(frame.width) + "x" + std::to_string(frame.height) +
          " image_left_bound=" + (image_left_bound ? "1" : "0");
      emit_direct_ipr_trace({0,
                             frame.camera_generation,
                             "display_presentation",
                             detail.c_str(),
                             direct_ipr_monotonic_microseconds() - presentation_started});
    }
    return true;
  }

  void viewportClosed() override
  {
    close_viewport();
  }

  void request_redraw()
  {
    if (viewport_closed_.load()) {
      return;
    }
    const uint64_t redraw_started = direct_ipr_monotonic_microseconds();
    viewport().requestDraw();
    emit_direct_ipr_trace({0,
                           0,
                           "display_redraw_request",
                           "requestDraw",
                           direct_ipr_monotonic_microseconds() - redraw_started});
  }

 private:
  void close_viewport()
  {
    if (viewport_closed_.exchange(true)) {
      return;
    }
    {
      std::lock_guard<std::mutex> lock(hook_registry_mutex());
      auto &hooks = hook_registry();
      hooks.erase(std::remove(hooks.begin(), hooks.end(), this), hooks.end());
    }
    if (hook_type_ == DM_HOOK_FULL_SCENE) {
      global_scene_viewer_frame_store().release_camera_viewport(viewport_id_);
    }
    reset_gl_resources();
  }

  void publish_viewport_camera_update(const int image_width, const int image_height)
  {
    const uint64_t callback_started = direct_ipr_monotonic_microseconds();
    const auto trace_callback = [callback_started](const char *detail) {
      emit_direct_ipr_trace({0,
                             0,
                             "camera_callback_duration",
                             detail,
                             direct_ipr_monotonic_microseconds() - callback_started});
    };
    /* A Scene Viewer hook outlives an IPR run and remains callable while Houdini replaces the
     * current HIP. Do not touch viewport or OP camera objects once final cancellation has
     * released the renderer callback; those host objects may already be in scene teardown. */
    SceneViewerFrameStore &frame_store = global_scene_viewer_frame_store();
    const uint64_t listener_generation = frame_store.camera_update_listener_generation();
    if (listener_generation == 0) {
      trace_callback("inactive");
      return;
    }
    GUI_ViewParameter &view = viewport().getViewStateRef().getViewParameterRef();
    const int view_version = view.getView3DVersion();
    const int projection = view.getOrthoFlag() ? 1 : 0;

    std::array<double, 16> camera_to_world{};
    const UT_Matrix4D &matrix = view.getItransformMatrix();
    for (size_t row = 0; row < 4; ++row) {
      for (size_t column = 0; column < 4; ++column) {
        camera_to_world[row * 4 + column] = matrix(row, column);
      }
    }
    const double horizontal_projection_scale = std::abs(view.getProjectionMatrix()(0, 0));
    std::string source_path = "/obj/__cycles_scene_viewer_camera__";
    OP_Node *camera_node = viewport().currentCamera();
    if (camera_node) {
      const std::string candidate = camera_node->getFullPath().toStdString();
      if (candidate.rfind("/obj/", 0) == 0) {
        source_path = candidate;
      }
    }

    try {
      CameraSnapshot camera = make_scene_viewer_camera(
          camera_to_world,
          projection == 1 ? CameraProjection::Orthographic : CameraProjection::Perspective,
          horizontal_projection_scale,
          std::move(source_path));
      if (camera_node) {
        OBJ_Node *camera_object = camera_node->castToOBJNode();
        OBJ_Camera *obj_camera = camera_object ? camera_object->castToOBJCamera() : nullptr;
        if (obj_camera) {
          const fpreal time = CHgetEvalTime();
          camera.near_clip = static_cast<float>(obj_camera->getNEAR(time));
          camera.far_clip = static_cast<float>(obj_camera->getFAR(time));
          camera.focal_distance = static_cast<float>(obj_camera->FOCUS(time));
          camera.aperture_size = camera_aperture_size_meters(obj_camera->FOCAL(time),
                                                             obj_camera->FSTOP(time));
        }
      }
      const std::array<float, 4> lens = {
          camera.near_clip, camera.far_clip, camera.focal_distance, camera.aperture_size};
      if (listener_generation == published_listener_generation_ &&
          view_version == published_view_version_ && projection == published_projection_ &&
          camera.source_path == published_camera_path_ && lens == published_camera_lens_ &&
          image_width == published_image_width_ && image_height == published_image_height_)
      {
        trace_callback("unchanged");
        return;
      }
      if (frame_store.publish_camera_update(
              viewport_id_, camera, std::max(image_width, 1), std::max(image_height, 1)))
      {
        published_listener_generation_ = listener_generation;
        published_view_version_ = view_version;
        published_projection_ = projection;
        published_camera_path_ = camera.source_path;
        published_camera_lens_ = lens;
        published_image_width_ = image_width;
        published_image_height_ = image_height;
        trace_callback("queued");
      }
      else {
        published_view_version_ = std::numeric_limits<int>::min();
        trace_callback("not_owned");
      }
    }
    catch (const std::exception &error) {
      published_view_version_ = std::numeric_limits<int>::min();
      /* Viewport rendering must never propagate an IPR camera error into Houdini's draw loop.
       * Forward the error to the controller so the panel's status poll remains actionable. */
      try {
        global_scene_viewer_frame_store().publish_camera_error(viewport_id_, error.what());
      }
      catch (...) {
      }
      trace_callback("error");
    }
    catch (...) {
      published_view_version_ = std::numeric_limits<int>::min();
      try {
        global_scene_viewer_frame_store().publish_camera_error(
            viewport_id_, "Unknown Direct Cycles Scene Viewer camera update failure");
      }
      catch (...) {
      }
      trace_callback("unknown_error");
    }
  }

  /* The overlay. Drawn after the quad and inside the hook's own isolated depth/blend state,
   * so it never disturbs Houdini's passes and is never disturbed by them. */
  void draw_hud(RE_Render *render, const DM_SceneHookData &hook_data)
  {
    const std::vector<std::string> lines = format_scene_viewer_hud_lines(
        global_scene_viewer_hud_store().snapshot());
    if (lines.empty() || hook_data.view_width <= 0 || hook_data.view_height <= 0) {
      return;
    }
    RE_Font &font = RE_Render::getViewportFont();
    const float line_height = font.getHeight();
    if (!(line_height > 0.0f)) {
      return;
    }
    float widest = 0.0f;
    for (const std::string &line : lines) {
      widest = std::max(widest, font.getStringWidth(line.c_str()));
    }

    constexpr float kMargin = 12.0f;
    constexpr float kPadding = 6.0f;
    const float top = static_cast<float>(hook_data.view_height) - kMargin;
    const float block_height = line_height * static_cast<float>(lines.size()) + kPadding * 2.0f;

    render->blendAlpha(1);
    /* A dark plate, because the overlay sits on top of the render itself and a bright beauty
     * frame would otherwise swallow the text entirely. */
    render->pushColor(0.0f, 0.0f, 0.0f, 0.6f);
    render->rectf2DW(
        kMargin, top - block_height, kMargin + widest + kPadding * 2.0f, top);
    render->popColor();

    render->setFont(font);
    for (size_t i = 0; i < lines.size(); i++) {
      const bool is_failure = lines[i].compare(0, 6, "ERROR ") == 0 ||
                              lines[i].compare(0, 6, "COLOR ") == 0;
      if (is_failure) {
        render->pushColor(1.0f, 0.42f, 0.35f, 1.0f);
      }
      else {
        render->pushColor(0.92f, 0.92f, 0.92f, 1.0f);
      }
      render->textMoveW(kMargin + kPadding,
                        top - kPadding - line_height * static_cast<float>(i + 1));
      render->putString(lines[i].c_str());
      render->popColor();
    }
    render->blend(0);
  }

  bool ensure_gl_resources(RE_Render *render,
                           const SceneViewerFrameSnapshot &frame,
                           const SceneViewerDisplayColorSettings &display_settings)
  {
    if (texture_ && (texture_->getWidth() != frame.width || texture_->getHeight() != frame.height))
    {
      delete texture_;
      texture_ = nullptr;
      uploaded_version_ = 0;
    }

    const std::string display_signature = scene_viewer_display_color_signature(display_settings);
    if (display_program_.signature != display_signature) {
      delete shader_;
      shader_ = nullptr;
      for (RE_Texture *texture : ocio_textures_) {
        delete texture;
      }
      ocio_textures_.clear();
      display_program_ = scene_viewer_display_color_program(display_settings);
      const std::string trace_detail = display_signature + "\ntransform=" +
          std::to_string(display_program_.applies_transform) + "\ngamma=" +
          std::to_string(display_program_.applies_gamma);
      emit_direct_ipr_trace({0, 0, "display_color_program", trace_detail.c_str(), 0});
      if (!display_program_.error.empty()) {
        emit_direct_ipr_trace({0, 0, "display_color_error", display_program_.error.c_str(), 0});
      }
    }

    /* The trace channel above is off by default and is not a surface anyone reads while
     * looking at the viewport, which is why a refused OCIO transform was indistinguishable
     * from a colour path that does nothing. Say what happened, in the viewport -- and say it
     * on every frame rather than once per signature change. The signature only moves when the
     * viewer's colour settings do, so a single publish left the verdict at the mercy of
     * whatever cleared the store afterwards. Rebuilding the sentence is what costs; the
     * publish is a mutex and two string copies. */
    const std::string color_key = display_signature + "\n" + frame.display_aov;
    if (color_key != published_color_key_) {
      published_color_key_ = color_key;
      published_color_status_ = describe_scene_viewer_color_state(
          display_settings.color_pass,
          display_program_.applies_transform,
          display_program_.applies_gamma,
          display_program_.view_gamma,
          display_settings.display,
          display_settings.view,
          frame.display_aov);
    }
    global_scene_viewer_hud_store().publish_color(published_color_status_,
                                                  display_program_.error);

    if (!shader_) {
      shader_ = RE_Shader::create("Direct Cycles Scene Viewer");
      shader_->addShader(
          render, RE_SHADER_VERTEX, kSceneViewerVertexShader, "cycles_scene_viewer_vert", 0);
      const std::string fragment_shader = scene_viewer_fragment_shader(display_program_);
      shader_->addShader(render,
                         RE_SHADER_FRAGMENT,
                         fragment_shader.c_str(),
                         "cycles_scene_viewer_frag",
                         0);
      if (!shader_->linkShaders(render)) {
        delete shader_;
        shader_ = nullptr;
        return false;
      }
    }

    if (ocio_textures_.empty() && display_program_.applies_transform) {
      ScopedActiveTextureBinding binding(render);
      for (const SceneViewerDisplayColorTexture &source_texture : display_program_.textures) {
        const RE_TextureDimension texture_dimension = source_texture.is_3d ? RE_TEXTURE_3D :
                                                    source_texture.is_1d ? RE_TEXTURE_1D :
                                                                           RE_TEXTURE_2D;
        RE_Texture *ocio_texture = RE_Texture::newTexture(texture_dimension);
        ocio_texture->setResolution(source_texture.width,
                                    source_texture.height,
                                    source_texture.depth);
        ocio_texture->setFormat(RE_GPU_FLOAT32, source_texture.channels);
        const RE_TexFiltType filter = source_texture.linear_filter ? RE_FILT_LINEAR :
                                                                      RE_FILT_NEAREST;
        ocio_texture->setMinFilter(render, filter);
        ocio_texture->setMagFilter(render, filter);
        ocio_texture->setTextureWrap(
            render, RE_CLAMP_EDGE, RE_CLAMP_EDGE, RE_CLAMP_EDGE);
        ocio_texture->setTexture(render, source_texture.values.data());
        ocio_textures_.push_back(ocio_texture);
      }
    }

    if (!texture_) {
      ScopedActiveTextureBinding binding(render);
      texture_ = RE_Texture::newTexture(RE_TEXTURE_2D);
      texture_->setResolution(frame.width, frame.height);
      texture_->setFormat(RE_GPU_FLOAT32, 4);
      texture_->setMinFilter(render, RE_FILT_LINEAR);
      texture_->setMagFilter(render, RE_FILT_LINEAR);
      texture_->setTextureWrap(render, RE_CLAMP_EDGE, RE_CLAMP_EDGE);
      texture_->setTexture(render, frame.rgba.data());
      uploaded_version_ = frame.version;
    }

    if (!quad_) {
      const fpreal32 positions[8] = {-1.0f, -1.0f, -1.0f, 1.0f,
                                      1.0f, -1.0f, 1.0f, 1.0f};
      const fpreal32 texture_coordinates[8] = {0.0f, 0.0f, 0.0f, 1.0f,
                                               1.0f, 0.0f, 1.0f, 1.0f};
      quad_ = new RE_Geometry(4);
      quad_->createAttribute(render, "P", RE_GPU_FLOAT32, 2, positions);
      quad_->createAttribute(render, "uv", RE_GPU_FLOAT32, 2, texture_coordinates);
      quad_->connectAllPrims(render, kQuadPrimitiveGroup, RE_PRIM_TRIANGLE_STRIP);
    }
    return true;
  }

  void reset_gl_resources()
  {
    delete texture_;
    texture_ = nullptr;
    delete quad_;
    quad_ = nullptr;
    delete shader_;
    shader_ = nullptr;
    for (RE_Texture *texture : ocio_textures_) {
      delete texture;
    }
    ocio_textures_.clear();
    display_program_ = {};
    published_color_key_.clear();
    published_color_status_.clear();
    uploaded_version_ = 0;
  }

  RE_Texture *texture_ = nullptr;
  RE_Geometry *quad_ = nullptr;
  RE_Shader *shader_ = nullptr;
  std::vector<RE_Texture *> ocio_textures_;
  SceneViewerDisplayColorProgram display_program_;
  /* Keyed on the colour signature and the displayed pass, the only two inputs the sentence
   * is built from, so the per-frame republish never rebuilds it. */
  std::string published_color_key_;
  std::string published_color_status_;
  uint64_t uploaded_version_ = 0;
  int published_view_version_ = std::numeric_limits<int>::min();
  int published_projection_ = -1;
  std::string published_camera_path_;
  std::array<float, 4> published_camera_lens_ = {
      std::numeric_limits<float>::quiet_NaN(),
      std::numeric_limits<float>::quiet_NaN(),
      std::numeric_limits<float>::quiet_NaN(),
      std::numeric_limits<float>::quiet_NaN()};
  int published_image_width_ = 0;
  int published_image_height_ = 0;
  uint64_t published_listener_generation_ = 0;
  const DM_SceneHookType hook_type_;
  const int viewport_id_;
  std::atomic<bool> viewport_closed_{false};
};

class CyclesSceneViewerHook final : public DM_SceneHook {
 public:
  explicit CyclesSceneViewerHook(const char *name)
      : DM_SceneHook(name, kSceneViewerHookPriority, DM_HOOK_OBJSOPDOP_VIEW)
  {
  }

  DM_SceneRenderHook *newSceneRender(DM_VPortAgent &viewport,
                                     const DM_SceneHookType hook_type,
                                     DM_SceneHookPolicy) override
  {
    return new CyclesSceneViewerRenderHook(viewport, hook_type);
  }

  void retireSceneRender(DM_VPortAgent &, DM_SceneRenderHook *hook) override
  {
    delete hook;
  }
};

void request_registered_viewport_redraws()
{
  std::lock_guard<std::mutex> lock(hook_registry_mutex());
  for (CyclesSceneViewerRenderHook *hook : hook_registry()) {
    if (hook) {
      hook->request_redraw();
    }
  }
}

void post_scene_viewer_redraw()
{
  if (!UT_HoudiniExecutionContext::hasInstance()) {
    return;
  }
  bool expected = false;
  if (!redraw_event_pending().compare_exchange_strong(expected, true)) {
    return;
  }
  UT_HoudiniExecutionContext::instance()->post([] {
    redraw_event_pending().store(false);
    request_registered_viewport_redraws();
  });
}

}  // namespace

HoudiniSceneViewerTileSink::HoudiniSceneViewerTileSink(std::string owner_id)
    : publisher_(global_scene_viewer_frame_store(), owner_id)
{
}

HoudiniSceneViewerTileSink::~HoudiniSceneViewerTileSink()
{
  cancel();
}

uint64_t HoudiniSceneViewerTileSink::begin(const int image_width,
                                           const int image_height,
                                           const IprTileRect &region,
                                           const std::vector<std::string> &aovs)
{
  if (aovs.size() != 1) {
    throw std::invalid_argument("Direct Cycles Scene Viewer requires exactly one display AOV");
  }
  const std::string &display_aov = aovs.front();
  const uint64_t render_cycle_generation =
      publisher_.begin(image_width, image_height, region, display_aov);
  emit_direct_ipr_trace({0, 0, "display_begin", display_aov.c_str()});
  post_scene_viewer_redraw();
  return render_cycle_generation;
}

void HoudiniSceneViewerTileSink::update(const uint64_t render_cycle_generation,
                                         const uint64_t camera_generation,
                                         const std::string &aov,
                                         const IprTileRect &tile,
                                         const float *rgba,
                                         const size_t rgba_float_count)
{
  if (publisher_.update(
          render_cycle_generation, camera_generation, aov, tile, rgba, rgba_float_count))
  {
    emit_direct_ipr_trace({0, camera_generation, "display_redraw_requested", aov.c_str()});
    post_scene_viewer_redraw();
  }
}

bool HoudiniSceneViewerTileSink::invalidate_camera_generation(
    const uint64_t camera_generation)
{
  const bool retained = publisher_.invalidate_camera_generation(camera_generation);
  if (retained) {
    emit_direct_ipr_trace({0, camera_generation, "display_invalidate", "camera"});
    post_scene_viewer_redraw();
  }
  return retained;
}

uint64_t HoudiniSceneViewerTileSink::camera_generation() const
{
  return publisher_.camera_generation();
}

void HoudiniSceneViewerTileSink::end()
{
  publisher_.finish();
  emit_direct_ipr_trace({0, 0, "display_end", "tile sink"});
}

void HoudiniSceneViewerTileSink::cancel()
{
  if (publisher_.cancel()) {
    emit_direct_ipr_trace({0, 0, "display_cancel", "tile sink"});
    post_scene_viewer_redraw();
  }
}

uint64_t HoudiniSceneViewerTileSink::tile_update_count() const
{
  return publisher_.tile_update_count();
}

void HoudiniSceneViewerTileSink::set_camera_update_callback(
    SceneViewerFrameStore::CameraUpdateCallback callback)
{
  publisher_.set_camera_update_callback(std::move(callback));
}

void HoudiniSceneViewerTileSink::set_camera_error_callback(
    SceneViewerFrameStore::CameraErrorCallback callback)
{
  publisher_.set_camera_error_callback(std::move(callback));
}

}  // namespace ccl::houdini

extern "C" SYS_VISIBILITY_EXPORT void newRenderHook(DM_RenderTable *table)
{
  if (table) {
    table->registerSceneHook(new ccl::houdini::CyclesSceneViewerHook(
                                 "Direct Cycles Camera Observer"),
                             DM_HOOK_FULL_SCENE,
                             DM_HOOK_REPLACE_NATIVE);
    table->registerSceneHook(new ccl::houdini::CyclesSceneViewerHook(
                                 "Direct Cycles Scene Viewer"),
                             DM_HOOK_FOREGROUND,
                             DM_HOOK_AFTER_NATIVE);
  }
}
