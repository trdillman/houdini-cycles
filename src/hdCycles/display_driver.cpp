/* SPDX-FileCopyrightText: 2022 NVIDIA Corporation
 * SPDX-FileCopyrightText: 2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#ifdef _WIN32
// Include first to avoid "NOGDI" definition set in Cycles headers
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  include <Windows.h>
#endif

#include "display_driver.h"
#include "session/session.h"
#include "render_buffer.h"
#include "session.h"
#include "viewport_hud.h"
#include "viewport_resolution.h"
#include "viewport_aov_presentation.h"
#include "util/half.h"

#include <epoxy/gl.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/imaging/hgiGL/texture.h>

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <limits>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

namespace {

void DisplayDriverDiag(const char *event, const char *details = nullptr)
{
  const char *diagFile = std::getenv("HDCYCLES_IPR_DISPLAY_DIAG_FILE");
  if (std::getenv("HDCYCLES_IPR_DISPLAY_DIAG") == nullptr && !diagFile) {
    return;
  }

  std::fprintf(stderr,
               "HDCYCLES_IPR_DISPLAY_DIAG event=%s%s%s\n",
               event,
               details ? " " : "",
               details ? details : "");
  std::fflush(stderr);

  if (diagFile) {
    if (FILE *file = std::fopen(diagFile, "a")) {
      std::fprintf(file,
                   "HDCYCLES_IPR_DISPLAY_DIAG event=%s%s%s\n",
                   event,
                   details ? " " : "",
                   details ? details : "");
      std::fclose(file);
    }
  }
}

bool SkipDisplayTextureDestroy()
{
  const char *value = std::getenv("HDCYCLES_IPR_SKIP_DISPLAY_TEXTURE_DESTROY");
  return value && std::strcmp(value, "1") == 0;
}

bool UpscaleDisplayTexture(GLuint source, GLuint destination, const ViewportUploadLayout &layout)
{
  GLint previousRead = 0, previousDraw = 0;
  glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &previousRead);
  glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &previousDraw);
  const GLboolean scissor = glIsEnabledi(GL_SCISSOR_TEST, 0);
  glDisablei(GL_SCISSOR_TEST, 0);
  GLuint framebuffers[2] = {};
  glGenFramebuffers(2, framebuffers);
  glBindFramebuffer(GL_READ_FRAMEBUFFER, framebuffers[0]);
  glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, source, 0);
  glReadBuffer(GL_COLOR_ATTACHMENT0);
  glBindFramebuffer(GL_DRAW_FRAMEBUFFER, framebuffers[1]);
  glFramebufferTexture2D(GL_DRAW_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, destination, 0);
  glDrawBuffer(GL_COLOR_ATTACHMENT0);
  const bool complete = glCheckFramebufferStatus(GL_READ_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE &&
                        glCheckFramebufferStatus(GL_DRAW_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
  if (complete) {
    glBlitFramebuffer(0, 0, layout.effective_width, layout.effective_height,
                      0, 0, layout.width, layout.height, GL_COLOR_BUFFER_BIT, GL_NEAREST);
  }
  glBindFramebuffer(GL_READ_FRAMEBUFFER, previousRead);
  glBindFramebuffer(GL_DRAW_FRAMEBUFFER, previousDraw);
  glDeleteFramebuffers(2, framebuffers);
  if (scissor) glEnablei(GL_SCISSOR_TEST, 0);
  return complete;
}

bool IsViewportHudAllowed()
{
#ifdef _WIN32
  char value[8] = {};
  const DWORD length = GetEnvironmentVariableA("HDCYCLES_HUD_ENABLED", value, sizeof(value));
  return !length || length >= sizeof(value) || std::strcmp(value, "0") != 0;
#else
  const char *value = std::getenv("HDCYCLES_HUD_ENABLED");
  return !value || std::strcmp(value, "0") != 0;
#endif
}

GLuint CompileHudShader(const GLenum type, const char *source)
{
  const GLuint shader = glCreateShader(type);
  glShaderSource(shader, 1, &source, nullptr);
  glCompileShader(shader);
  GLint compiled = GL_FALSE;
  glGetShaderiv(shader, GL_COMPILE_STATUS, &compiled);
  if (!compiled) {
    char error[512] = {};
    glGetShaderInfoLog(shader, sizeof(error), nullptr, error);
    DisplayDriverDiag("viewport_hud_shader_failed", error);
    glDeleteShader(shader);
    return 0;
  }
  return shader;
}

GLuint CreateHudProgram()
{
  const char *vertex = R"GLSL(
#version 330 core
out vec2 uv;
void main()
{
  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  uv = vec2(p.x, 1.0 - p.y);
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
)GLSL";
  const char *fragment = R"GLSL(
#version 330 core
in vec2 uv;
out vec4 color;
uniform sampler2D hud;
void main()
{
  color = texture(hud, uv);
}
)GLSL";
  const GLuint vs = CompileHudShader(GL_VERTEX_SHADER, vertex);
  const GLuint fs = CompileHudShader(GL_FRAGMENT_SHADER, fragment);
  GLuint program = 0;
  if (vs && fs) {
    program = glCreateProgram();
    glAttachShader(program, vs);
    glAttachShader(program, fs);
    glLinkProgram(program);
    GLint linked = GL_FALSE;
    glGetProgramiv(program, GL_LINK_STATUS, &linked);
    if (!linked) {
      char error[512] = {};
      glGetProgramInfoLog(program, sizeof(error), nullptr, error);
      DisplayDriverDiag("viewport_hud_link_failed", error);
      glDeleteProgram(program);
      program = 0;
    }
  }
  if (vs) {
    glDeleteShader(vs);
  }
  if (fs) {
    glDeleteShader(fs);
  }
  return program;
}

}  // namespace

HdCyclesDisplayDriver::HdCyclesDisplayDriver(HdCyclesSession *renderParam, Hgi *hgi,
                                             std::shared_ptr<ViewportWireframeStore> wireframe)
    : _renderParam(renderParam), _hgi(hgi), wireframe_(std::move(wireframe))
{
  DisplayDriverDiag("display_driver_ctor");
#ifdef _WIN32
  // The Cycles session may request its first display update before the render
  // pass executes. Create the shared context while Hydra's Houdini GL context
  // is current so that first update can use GPU interop immediately.
  gl_context_create();
  DisplayDriverDiag(gl_context_ && gl_pbo_id_ ? "display_driver_ctor_context_ready" :
                                               "display_driver_ctor_context_deferred");
#endif
}

HdCyclesDisplayDriver::~HdCyclesDisplayDriver()
{
  DisplayDriverDiag("display_driver_dtor");
  const bool hasGlResources = bool(texture_) || bool(low_resolution_texture_) || gl_pbo_id_ || gl_render_sync_ || gl_upload_sync_ ||
                              hud_program_ || hud_texture_ || wire_gl_.program || wire_gl_.buffer;
  const bool glContextEnabled = hasGlResources && gl_context_enable();

  if (texture_) {
    if (SkipDisplayTextureDestroy()) {
      DisplayDriverDiag("display_driver_dtor_skip_texture_destroy");
    }
    else {
      DisplayDriverDiag("display_driver_dtor_destroy_texture_enter");
      _hgi->DestroyTexture(&texture_);
      DisplayDriverDiag("display_driver_dtor_destroy_texture_return");
    }
  }

  if (low_resolution_texture_ && !SkipDisplayTextureDestroy()) {
    _hgi->DestroyTexture(&low_resolution_texture_);
  }

  if (gl_pbo_id_ || gl_render_sync_ || gl_upload_sync_) {
    if (glContextEnabled) {
      if (gl_upload_sync_) {
        DisplayDriverDiag("display_driver_dtor_delete_upload_sync_enter");
        glDeleteSync((GLsync)gl_upload_sync_);
        gl_upload_sync_ = nullptr;
        DisplayDriverDiag("display_driver_dtor_delete_upload_sync_return");
      }
      if (gl_render_sync_) {
        DisplayDriverDiag("display_driver_dtor_delete_render_sync_enter");
        glDeleteSync((GLsync)gl_render_sync_);
        gl_render_sync_ = nullptr;
        DisplayDriverDiag("display_driver_dtor_delete_render_sync_return");
      }
      if (gl_pbo_id_) {
        DisplayDriverDiag("display_driver_dtor_delete_pbo_enter");
        glDeleteBuffers(1, &gl_pbo_id_);
        gl_pbo_id_ = 0;
        graphics_interop_buffer_.clear();
        DisplayDriverDiag("display_driver_dtor_delete_pbo_return");
      }
    }
    else {
      DisplayDriverDiag("display_driver_dtor_skip_gl_cleanup_no_context");
    }
  }

  if (glContextEnabled) {
    glDeleteTextures(1, &hud_texture_);
    glDeleteProgram(hud_program_);
    DestroyViewportWireframeGl(wire_gl_);
    gl_context_disable();
  }

  DisplayDriverDiag("display_driver_dtor_context_dispose_enter");
  gl_context_dispose();
  DisplayDriverDiag("display_driver_dtor_context_dispose_return");
}

bool HdCyclesDisplayDriver::gl_context_create(const bool waitForLock)
{
  thread_scoped_lock lock(mutex_, std::defer_lock);
  if (!waitForLock && !lock.try_lock()) {
    DisplayDriverDiag("display_driver_context_create_return_update_busy");
    return false;
  }
  if (waitForLock) {
    lock.lock();
  }

#ifdef _WIN32
  if (!gl_context_) {
    HDC current_dc = wglGetCurrentDC();
    HGLRC current_context = wglGetCurrentContext();
    if (!current_dc || !current_context) {
      return false;
    }

    HWND hwnd = CreateWindowA("STATIC",
                              "HdCycles",
                              WS_OVERLAPPEDWINDOW | WS_CLIPSIBLINGS | WS_CLIPCHILDREN,
                              0,
                              0,
                              64,
                              64,
                              nullptr,
                              nullptr,
                              GetModuleHandle(nullptr),
                              nullptr);
    if (!hwnd) {
      return false;
    }

    HDC hidden_dc = GetDC(hwnd);
    if (!hidden_dc) {
      DestroyWindow(hwnd);
      return false;
    }

    int pixelFormat = GetPixelFormat(current_dc);
    if (pixelFormat <= 0) {
      ReleaseDC(hwnd, hidden_dc);
      DestroyWindow(hwnd);
      return false;
    }
    PIXELFORMATDESCRIPTOR pfd = {sizeof(pfd)};
    if (!DescribePixelFormat(current_dc, pixelFormat, sizeof(pfd), &pfd) ||
        !SetPixelFormat(hidden_dc, pixelFormat, &pfd))
    {
      ReleaseDC(hwnd, hidden_dc);
      DestroyWindow(hwnd);
      return false;
    }

    hdc_ = hidden_dc;
    hwnd_ = hwnd;

    gl_context_ = wglCreateContext((HDC)hdc_);
    if (!TF_VERIFY(gl_context_) || !TF_VERIFY(wglShareLists(current_context, (HGLRC)gl_context_)))
    {
      if (gl_context_) {
        TF_VERIFY(wglDeleteContext((HGLRC)gl_context_));
        gl_context_ = nullptr;
      }
      ReleaseDC((HWND)hwnd_, (HDC)hdc_);
      DestroyWindow((HWND)hwnd_);
      hdc_ = nullptr;
      hwnd_ = nullptr;
      return false;
    }
  }
  if (!gl_context_) {
    return false;
  }
  if (!wglGetCurrentContext()) {
    return false;
  }
#endif

  gl_pbo_create();
  return gl_pbo_id_ != 0;
}

void HdCyclesDisplayDriver::gl_pbo_create()
{
  if (!gl_pbo_id_) {
    glGenBuffers(1, &gl_pbo_id_);
    graphics_interop_buffer_.clear();
  }
}

bool HdCyclesDisplayDriver::gl_context_enable()
{
#ifdef _WIN32
  if (!hdc_ || !gl_context_) {
    return false;
  }

  mutex_.lock();

  // Do not change context if this is called in the main thread
  if (wglGetCurrentContext() == nullptr) {
    if (!TF_VERIFY(wglMakeCurrent((HDC)hdc_, (HGLRC)gl_context_))) {
      mutex_.unlock();
      return false;
    }
  }

  return true;
#else
  return false;
#endif
}

void HdCyclesDisplayDriver::gl_context_disable()
{
#ifdef _WIN32
  if (wglGetCurrentContext() == gl_context_) {
    TF_VERIFY(wglMakeCurrent(nullptr, nullptr));
  }

  mutex_.unlock();
#endif
}

void HdCyclesDisplayDriver::gl_context_dispose()
{
#ifdef _WIN32
  if (gl_context_) {
    TF_VERIFY(wglDeleteContext((HGLRC)gl_context_));
    gl_context_ = nullptr;
  }
  if (hwnd_ && hdc_) {
    ReleaseDC((HWND)hwnd_, (HDC)hdc_);
    hdc_ = nullptr;
  }
  if (hwnd_) {
    DestroyWindow((HWND)hwnd_);
    hwnd_ = nullptr;
  }
#endif
}

void HdCyclesDisplayDriver::next_tile_begin() {}

bool HdCyclesDisplayDriver::update_begin(const Params &params,
                                         int texture_width,
                                         int texture_height)
{
  DisplayDriverDiag("display_driver_update_begin_enter");
#ifdef _WIN32
  gl_context_create();
#endif

  if (!gl_context_enable()) {
    if (!warned_context_failure_.exchange(true)) {
      TF_WARN("HdCycles display update skipped because the shared WGL context is not current.");
    }
    update_active_ = false;
    DisplayDriverDiag("display_driver_update_begin_return_no_context");
    return true;
  }

  const ViewportUploadLayout layout = MakeViewportUploadLayout(
      params.size.x, params.size.y, texture_width, texture_height);
  if (!layout.valid) {
    update_active_ = false;
    gl_context_disable();
    DisplayDriverDiag("display_driver_update_invalid_effective_dimensions");
    return true;
  }
  gl_pbo_create();
  if (!gl_pbo_id_) {
    if (!warned_unready_update_.exchange(true)) {
      TF_WARN(
          "HdCycles display update skipped until Houdini Hydra draw initializes the shared "
          "OpenGL context and display buffer resource.");
    }
    gl_context_disable();
    update_active_ = false;
    DisplayDriverDiag("display_driver_update_begin_return_no_pbo");
    return true;
  }

  if (gl_render_sync_) {
    glWaitSync((GLsync)gl_render_sync_, 0, GL_TIMEOUT_IGNORED);
    glDeleteSync((GLsync)gl_render_sync_);
    gl_render_sync_ = nullptr;
  }

  if (pbo_size_.x != params.size.x || pbo_size_.y != params.size.y) {
    glBindBuffer(GL_PIXEL_UNPACK_BUFFER, gl_pbo_id_);
    glBufferData(GL_PIXEL_UNPACK_BUFFER,
                 static_cast<GLsizeiptr>(layout.storage_bytes),
                 nullptr,
                 GL_DYNAMIC_DRAW);
    glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);

    pbo_size_ = params.size;
    beauty_pixels_ready_ = false;
    graphics_interop_buffer_.clear();
  }

  effective_size_ = make_int2(texture_width, texture_height);
  need_update_ = true;
  update_active_ = true;

  DisplayDriverDiag("display_driver_update_begin_return");
  return true;
}

void HdCyclesDisplayDriver::update_end()
{
  DisplayDriverDiag("display_driver_update_end_enter");
  if (!update_active_) {
    DisplayDriverDiag("display_driver_update_end_return_inactive");
    return;
  }

  if (gl_upload_sync_) {
    glDeleteSync((GLsync)gl_upload_sync_);
    gl_upload_sync_ = nullptr;
  }
  gl_upload_sync_ = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
  glFlush();

  beauty_pixels_ready_ = true;
  gl_context_disable();
  update_active_ = false;

  // The Cycles render thread has completed the GPU display update, but the
  // Hgi texture is published by draw() on Hydra's GL thread. Keep the display
  // AOV unconverged until that draw occurs so Houdini schedules the handoff.
  {
    const thread_scoped_lock lock = _renderParam->LockDisplayAovBinding();
    auto *const renderBuffer = static_cast<HdCyclesRenderBuffer *>(
        _renderParam->GetDisplayAovBindingLocked().renderBuffer);
    if (renderBuffer && renderBuffer->IsResourceUsed()) {
      renderBuffer->SetConverged(false);
      DisplayDriverDiag("display_driver_gpu_upload_pending");
    }
  }
  DisplayDriverDiag("display_driver_update_end_return");
}

void HdCyclesDisplayDriver::flush()
{
  DisplayDriverDiag("display_driver_flush_enter");
  if (!gl_context_enable()) {
    DisplayDriverDiag("display_driver_flush_return_no_context");
    return;
  }

  if (gl_upload_sync_) {
    glWaitSync((GLsync)gl_upload_sync_, 0, GL_TIMEOUT_IGNORED);
  }

  if (gl_render_sync_) {
    glWaitSync((GLsync)gl_render_sync_, 0, GL_TIMEOUT_IGNORED);
  }

  gl_context_disable();
  DisplayDriverDiag("display_driver_flush_return");
}

half4 *HdCyclesDisplayDriver::map_texture_buffer()
{
  if (!update_active_ || !gl_pbo_id_) {
    DisplayDriverDiag("display_driver_map_texture_buffer_return_inactive");
    return nullptr;
  }

  glBindBuffer(GL_PIXEL_UNPACK_BUFFER, gl_pbo_id_);

  auto *const mapped_rgba_pixels = static_cast<half4 *>(
      glMapBuffer(GL_PIXEL_UNPACK_BUFFER, GL_WRITE_ONLY));

  if (need_zero_ && mapped_rgba_pixels) {
    memset(mapped_rgba_pixels, 0, sizeof(half4) * pbo_size_.x * pbo_size_.y);
    need_zero_ = false;
  }

  return mapped_rgba_pixels;
}

void HdCyclesDisplayDriver::unmap_texture_buffer()
{
  if (!update_active_) {
    DisplayDriverDiag("display_driver_unmap_texture_buffer_return_inactive");
    return;
  }

  glUnmapBuffer(GL_PIXEL_UNPACK_BUFFER);

  glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
}

GraphicsInteropDevice HdCyclesDisplayDriver::graphics_interop_get_device()
{
  GraphicsInteropDevice interop_device;
  interop_device.type = GraphicsInteropDevice::OPENGL;
  return interop_device;
}

void HdCyclesDisplayDriver::graphics_interop_update_buffer()
{
  if (!update_active_ || !gl_pbo_id_) {
    graphics_interop_buffer_.clear();
    DisplayDriverDiag("display_driver_interop_update_return_inactive");
    return;
  }

  if (graphics_interop_buffer_.is_empty()) {
    graphics_interop_buffer_.assign(
        GraphicsInteropDevice::OPENGL, gl_pbo_id_, pbo_size_.x * pbo_size_.y * sizeof(half4));
  }

  if (need_zero_) {
    graphics_interop_buffer_.zero();
    need_zero_ = false;
  }
}

void HdCyclesDisplayDriver::graphics_interop_activate()
{
  interop_active_ = gl_context_enable();
  if (!interop_active_) {
    graphics_interop_buffer_.clear();
    DisplayDriverDiag("display_driver_interop_activate_return_no_context");
  }
}

void HdCyclesDisplayDriver::graphics_interop_deactivate()
{
  if (interop_active_) {
    gl_context_disable();
    interop_active_ = false;
  }
}

void HdCyclesDisplayDriver::zero()
{
  need_zero_ = true;
}

bool HdCyclesDisplayDriver::composite_hud(const GLuint beauty_texture,
                                          const ViewportHudState &state,
                                          const std::vector<std::string> &lines,
                                          const int percent)
{
  if (!hud_program_) {
    hud_program_ = CreateHudProgram();
    if (!hud_program_) {
      hud_program_failed_ = true;
      return false;
    }
    glGenTextures(1, &hud_texture_);
  }

  // Framebuffers and vertex arrays belong to the current Houdini GL context.
  // The program and upload texture can be reused across its shared contexts.
  GLint previousFbo = 0;
  glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &previousFbo);
  GLuint framebuffer = 0;
  glGenFramebuffers(1, &framebuffer);
  glBindFramebuffer(GL_DRAW_FRAMEBUFFER, framebuffer);
  glFramebufferTexture2D(
      GL_DRAW_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, beauty_texture, 0);
  if (glCheckFramebufferStatus(GL_DRAW_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, previousFbo);
    glDeleteFramebuffers(1, &framebuffer);
    DisplayDriverDiag("viewport_hud_framebuffer_incomplete");
    return false;
  }

  GLint previousProgram, previousVao, previousActiveTexture, previousTexture, previousSampler;
  GLint previousViewport[4], previousPolygonMode[2];
  GLint previousBlendEquationRgb, previousBlendEquationAlpha;
  GLint previousBlendSrcRgb, previousBlendDstRgb, previousBlendSrcAlpha, previousBlendDstAlpha;
  GLboolean previousColorMask[4];
  glGetIntegerv(GL_CURRENT_PROGRAM, &previousProgram);
  glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &previousVao);
  glGetIntegerv(GL_VIEWPORT, previousViewport);
  glGetIntegerv(GL_POLYGON_MODE, previousPolygonMode);
  glGetIntegeri_v(GL_BLEND_EQUATION_RGB, 0, &previousBlendEquationRgb);
  glGetIntegeri_v(GL_BLEND_EQUATION_ALPHA, 0, &previousBlendEquationAlpha);
  glGetIntegeri_v(GL_BLEND_SRC_RGB, 0, &previousBlendSrcRgb);
  glGetIntegeri_v(GL_BLEND_DST_RGB, 0, &previousBlendDstRgb);
  glGetIntegeri_v(GL_BLEND_SRC_ALPHA, 0, &previousBlendSrcAlpha);
  glGetIntegeri_v(GL_BLEND_DST_ALPHA, 0, &previousBlendDstAlpha);
  glGetBooleani_v(GL_COLOR_WRITEMASK, 0, previousColorMask);
  const GLboolean blendWasEnabled = glIsEnabledi(GL_BLEND, 0);
  constexpr GLenum disabledCapabilities[] = {
      GL_CULL_FACE, GL_DEPTH_TEST, GL_STENCIL_TEST, GL_RASTERIZER_DISCARD, GL_COLOR_LOGIC_OP};
  GLboolean previousCapabilities[sizeof(disabledCapabilities) / sizeof(GLenum)];
  for (size_t i = 0; i < std::size(disabledCapabilities); ++i) {
    previousCapabilities[i] = glIsEnabled(disabledCapabilities[i]);
    glDisable(disabledCapabilities[i]);
  }
  const GLboolean scissorWasEnabled = glIsEnabledi(GL_SCISSOR_TEST, 0);
  glDisablei(GL_SCISSOR_TEST, 0);

  glGetIntegerv(GL_ACTIVE_TEXTURE, &previousActiveTexture);
  glActiveTexture(GL_TEXTURE0);
  glGetIntegerv(GL_TEXTURE_BINDING_2D, &previousTexture);
  glGetIntegeri_v(GL_SAMPLER_BINDING, 0, &previousSampler);
  glBindTexture(GL_TEXTURE_2D, hud_texture_);
  glBindSampler(0, 0);
  const bool telemetryChanged = lines != hud_lines_ || percent != hud_percent_;
  if (telemetryChanged) {
    std::vector<uint8_t> pixels;
    RasterizeViewportHudRgba8(lines, percent, hud_width_, hud_height_, pixels);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, hud_width_, hud_height_, 0,
                 GL_RGBA, GL_UNSIGNED_BYTE, pixels.data());
    hud_lines_ = lines;
    hud_percent_ = percent;
  }

  GLuint vao = 0;
  glGenVertexArrays(1, &vao);
  glBindVertexArray(vao);
  glUseProgram(hud_program_);
  glViewport(kViewportHudInset, pbo_size_.y - 52 - hud_height_,
             hud_width_, hud_height_);
  glPolygonMode(GL_FRONT_AND_BACK, GL_FILL);
  glColorMaski(0, GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
  glEnablei(GL_BLEND, 0);
  glBlendEquationSeparatei(0, GL_FUNC_ADD, GL_FUNC_ADD);
  // The HUD is straight alpha. Blending yields premultiplied beauty + HUD.
  glBlendFuncSeparatei(0, GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA);
  glDrawArrays(GL_TRIANGLES, 0, 3);

  glBlendFuncSeparatei(
      0, previousBlendSrcRgb, previousBlendDstRgb, previousBlendSrcAlpha, previousBlendDstAlpha);
  glBlendEquationSeparatei(0, previousBlendEquationRgb, previousBlendEquationAlpha);
  if (!blendWasEnabled) {
    glDisablei(GL_BLEND, 0);
  }
  glColorMaski(0, previousColorMask[0], previousColorMask[1],
               previousColorMask[2], previousColorMask[3]);
  glPolygonMode(GL_FRONT_AND_BACK, previousPolygonMode[0]);
  glViewport(previousViewport[0], previousViewport[1], previousViewport[2], previousViewport[3]);
  glUseProgram(previousProgram);
  glBindVertexArray(previousVao);
  glDeleteVertexArrays(1, &vao);
  glBindSampler(0, previousSampler);
  glBindTexture(GL_TEXTURE_2D, previousTexture);
  glActiveTexture(previousActiveTexture);
  if (scissorWasEnabled) {
    glEnablei(GL_SCISSOR_TEST, 0);
  }
  for (size_t i = 0; i < std::size(disabledCapabilities); ++i) {
    if (previousCapabilities[i]) {
      glEnable(disabledCapabilities[i]);
    }
  }
  glBindFramebuffer(GL_DRAW_FRAMEBUFFER, previousFbo);
  glDeleteFramebuffers(1, &framebuffer);

  if (telemetryChanged || !hud_visible_) {
    char details[512];
    std::snprintf(details, sizeof(details),
                  "backend=%s sample=%d target=%d percent=%d elapsed_s=%.3f memory_bytes=%llu "
                  "tx_hits=%llu tx_misses=%llu width=%d height=%d status=%s",
                  state.backend.c_str(), state.sample, state.max_samples, percent, state.elapsed_s,
                  static_cast<unsigned long long>(state.memory_bytes),
                  static_cast<unsigned long long>(state.tx_cache_hits),
                  static_cast<unsigned long long>(state.tx_cache_misses),
                  hud_width_, hud_height_, state.status_banner.c_str());
    DisplayDriverDiag("viewport_hud_composited", details);
    // Record the actual source values and rasterized text only after successful
    // compositing. Acceptance can correlate these with displayed numeric glyphs;
    // availability is explicit so absent OS telemetry never becomes a fake zero.
    char sources[1024];
    std::snprintf(sources, sizeof(sources),
                  "active_aov=%s resident_available=%d resident_bytes=%llu resident_source=%s "
                  "allocation_available=%d allocation_bytes=%llu mapped_available=%d mapped_bytes=%llu",
                  state.active_aov.c_str(), int(state.resident_memory_available),
                  static_cast<unsigned long long>(state.process_resident_bytes),
                  state.resident_memory_source.c_str(), int(state.device_allocations_available),
                  static_cast<unsigned long long>(state.device_allocation_bytes),
                  int(state.mapped_host_available), static_cast<unsigned long long>(state.mapped_host_bytes));
    DisplayDriverDiag("viewport_hud_sources", sources);
    for (size_t index = 0; index < lines.size(); ++index) {
      // Hex keeps spaces/status punctuation unambiguous in the line-oriented
      // diagnostic stream. This is the exact text passed to the HUD rasterizer.
      const char hex[] = "0123456789abcdef";
      std::string text = "line=" + std::to_string(index) + " text_hex=";
      for (const unsigned char value : lines[index]) {
        text += hex[value >> 4];
        text += hex[value & 15];
      }
      DisplayDriverDiag("viewport_hud_text", text.c_str());
    }
  }
  return true;
}

void HdCyclesDisplayDriver::draw(const Params &params)
{
  DisplayDriverDiag("display_driver_draw_enter");
  HdCyclesRenderBuffer *displayRenderBuffer = nullptr;
  uint64_t displayResourceRequestSerial = 0;
  HdFormat renderBufferFormat = HdFormatInvalid;
  bool wasConverged = false;
  bool isBeauty = false;
  bool isNormal = false;
  {
    const thread_scoped_lock displayAovBindingLock = _renderParam->LockDisplayAovBinding();
    const HdRenderPassAovBinding &displayAovBinding =
        _renderParam->GetDisplayAovBindingLocked();
    auto *const renderBuffer =
        static_cast<HdCyclesRenderBuffer *>(displayAovBinding.renderBuffer);
    if (!renderBuffer) {
      DisplayDriverDiag("display_driver_draw_return_no_matching_buffer");
      DisplayDriverDiag("display_driver_draw_return_no_display_aov_buffer");
      return;
    }
    if (renderBuffer->GetWidth() != params.size.x ||
        renderBuffer->GetHeight() != params.size.y)
    {
      char dimensions[160];
      std::snprintf(dimensions,
                    sizeof(dimensions),
                    "buffer_width=%u buffer_height=%u tile_width=%d tile_height=%d",
                    renderBuffer->GetWidth(),
                    renderBuffer->GetHeight(),
                    params.size.x,
                    params.size.y);
      DisplayDriverDiag("display_driver_draw_return_no_matching_buffer");
      DisplayDriverDiag("display_driver_draw_return_size_mismatch", dimensions);
      return;
    }

    isBeauty = displayAovBinding.aovName == HdAovTokens->color;
    isNormal = displayAovBinding.aovName == HdAovTokens->normal;
    bool presentationResourceUsed = renderBuffer->IsResourceUsed();
    if (!isBeauty && !presentationResourceUsed) {
      // Scalar scientific buffers remain CPU-readable. Houdini presents the
      // independent RGBA inspection copy through its requested color buffer.
      for (const HdRenderPassAovBinding &binding : _renderParam->GetAovBindings()) {
        if (binding.aovName == HdAovTokens->color && binding.renderBuffer) {
          presentationResourceUsed = static_cast<HdCyclesRenderBuffer *>(binding.renderBuffer)->IsResourceUsed();
          break;
        }
      }
    }
    if (!presentationResourceUsed) {
      DisplayDriverDiag("display_driver_draw_return_resource_unused");
      return;
    }

    wasConverged = renderBuffer->IsConverged();
    displayRenderBuffer = renderBuffer;
    displayResourceRequestSerial = renderBuffer->GetResourceRequestSerial();
    renderBufferFormat = renderBuffer->GetFormat();
  }
  DisplayDriverDiag("display_driver_draw_binding_snapshot_released");

  if (!gl_context_create(false) || !gl_pbo_id_) {
    if (!warned_context_failure_.exchange(true)) {
      TF_WARN("HdCycles display driver could not initialize the shared OpenGL context for draw.");
    }
    DisplayDriverDiag("display_driver_draw_return_no_context");
    return;
  }

  const HdFormat componentFormat = HdGetComponentFormat(renderBufferFormat);
  const bool isFloat16 = componentFormat == HdFormatFloat16;
  const bool isFloat32 = componentFormat == HdFormatFloat32;
  const size_t sourceComponents = HdGetComponentCount(renderBufferFormat);
  const bool hasThreeChannels = renderBufferFormat == HdFormatFloat16Vec3 ||
                                renderBufferFormat == HdFormatFloat32Vec3;
  if (!isFloat16 && !isFloat32) {
    TF_WARN("HdCycles display driver does not support render buffer format %d.",
            int(renderBufferFormat));
    return;
  }

  thread_scoped_lock lock(mutex_, std::try_to_lock);
  if (!lock.owns_lock()) {
    DisplayDriverDiag("display_driver_draw_return_update_busy");
    return;
  }

  const GfVec3i dimensions(params.size.x, params.size.y, 1);
  const HgiFormat textureFormat = !isBeauty ? HgiFormatFloat32Vec4 : isFloat32 ?
                                             (hasThreeChannels ? HgiFormatFloat32Vec3 :
                                                                 HgiFormatFloat32Vec4) :
                                             (hasThreeChannels ? HgiFormatFloat16Vec3 :
                                                                 HgiFormatFloat16Vec4);
  const bool newTextureNeeded = !texture_ || texture_->GetDescriptor().dimensions != dimensions ||
                                texture_->GetDescriptor().format != textureFormat;
  if (pbo_size_.x != params.size.x || pbo_size_.y != params.size.y ||
      (isBeauty && !beauty_pixels_ready_)) {
    DisplayDriverDiag("display_driver_draw_return_not_ready");
    return;
  }

  ViewportHudState hudState;
  std::vector<std::string> hudLines;
  int hudPercent = 0;
  const int hudWidthLimit = std::min(pbo_size_.x - 2 * kViewportHudInset, kViewportHudMaxWidth);
  if (!hud_program_failed_ && _renderParam->IsViewportHudEnabled() &&
      IsViewportHudAllowed() && hudWidthLimit >= kViewportHudMinWidth &&
      pbo_size_.y >= 180)  // Leave space for the Solaris View menu.
  {
    hudState = _renderParam->GetViewportHudState();
    hudLines = FormatViewportHudLines(hudState, hudWidthLimit);
    hudPercent = GetViewportHudPercent(hudState);
  }
  const bool drawHud = !hudLines.empty();
  const bool hudChanged = drawHud != hud_visible_ ||
                          (drawHud && (hudLines != hud_lines_ || hudPercent != hud_percent_));
  const auto wireframe = wireframe_ ? wireframe_->Get() : nullptr;
  const bool wireChanged = wireframe && wireframe->revision != wire_revision_;
  // Hydra stops polling after convergence. An intermediate GPU upload is
  // displayable, but the final sample and HUD still need a draw.
  const bool finished = _renderParam->session->progress.get_progress() >= 1.0 ||
                        _renderParam->session->progress.get_cancel();
  if (isBeauty && !need_update_ && !newTextureNeeded && !hudChanged && !wireChanged &&
      (!finished || wasConverged)) {
    DisplayDriverDiag("display_driver_draw_return_not_ready");
    return;
  }

  if (newTextureNeeded) {
    if (texture_) {
      _hgi->DestroyTexture(&texture_);
    }

    HgiTextureDesc texDesc;
    texDesc.usage = HgiTextureUsageBitsColorTarget | HgiTextureUsageBitsShaderRead;
    texDesc.format = textureFormat;
    texDesc.type = HgiTextureType2D;
    texDesc.dimensions = dimensions;
    texDesc.sampleCount = HgiSampleCount1;

    texture_ = _hgi->CreateTexture(texDesc);
  }

  HgiGLTexture *const texture = dynamic_cast<HgiGLTexture *>(texture_.Get());
  if (!texture) {
    DisplayDriverDiag("display_driver_upload_failure_non_gl_texture");
    return;
  }
  const ViewportUploadLayout uploadLayout = MakeViewportUploadLayout(
      pbo_size_.x, pbo_size_.y, isBeauty ? effective_size_.x : pbo_size_.x,
      isBeauty ? effective_size_.y : pbo_size_.y);
  if (!uploadLayout.valid) {
    DisplayDriverDiag("display_driver_draw_invalid_effective_dimensions");
    return;
  }
  HgiGLTexture *uploadTexture = texture;
  if (isBeauty && uploadLayout.NeedsUpscale()) {
    if (!low_resolution_texture_ || low_resolution_texture_->GetDescriptor().dimensions != dimensions ||
        low_resolution_texture_->GetDescriptor().format != textureFormat) {
      if (low_resolution_texture_) _hgi->DestroyTexture(&low_resolution_texture_);
      HgiTextureDesc desc = texture_->GetDescriptor();
      low_resolution_texture_ = _hgi->CreateTexture(desc);
    }
    uploadTexture = dynamic_cast<HgiGLTexture *>(low_resolution_texture_.Get());
    if (!uploadTexture) {
      DisplayDriverDiag("display_driver_upload_failure_non_gl_scaling_texture");
      return;
    }
  }
  if (gl_upload_sync_) {
    glWaitSync((GLsync)gl_upload_sync_, 0, GL_TIMEOUT_IGNORED);
    glDeleteSync((GLsync)gl_upload_sync_);
    gl_upload_sync_ = nullptr;
  }

  const GLenum pixelFormat = !isBeauty ? GL_RGBA : hasThreeChannels ? GL_RGB : GL_RGBA;
  const GLenum pixelType = !isBeauty || isFloat32 ? GL_FLOAT : GL_HALF_FLOAT;
  const void *uploadPixels = nullptr;
  std::vector<uint8_t> selectedAovPixels;
  std::vector<float> inspectionRgba;
  HgiTextureHandle nativeAovResource;

  if (!isBeauty) {
    const thread_scoped_lock selectedAovBindingLock =
        _renderParam->LockDisplayAovBinding();
    auto *const renderBuffer = static_cast<HdCyclesRenderBuffer *>(
        _renderParam->GetDisplayAovBindingLocked().renderBuffer);
    if (renderBuffer != displayRenderBuffer ||
        renderBuffer->GetResourceRequestSerial() != displayResourceRequestSerial)
    {
      DisplayDriverDiag("display_driver_draw_binding_replaced_before_aov_copy");
      return;
    }
    selectedAovPixels = renderBuffer->CopyPixels();
    const size_t expectedSize = size_t(pbo_size_.x) * size_t(pbo_size_.y) *
                                HdDataSizeOfFormat(renderBufferFormat);
    if (selectedAovPixels.size() < expectedSize) {
      DisplayDriverDiag("display_driver_upload_failure_selected_aov_pixels_incomplete");
      return;
    }
    nativeAovResource = renderBuffer->GetNativeTextureResource();
    const auto read = [&](const size_t component) {
      if (isFloat16) {
        CCL_NS::half value;
        std::memcpy(&value, selectedAovPixels.data() + component * sizeof(value), sizeof(value));
        return CCL_NS::half_to_float(value);
      }
      float value;
      std::memcpy(&value, selectedAovPixels.data() + component * sizeof(value), sizeof(value));
      return value;
    };
    if (!MakeViewportInspectionRgba(size_t(pbo_size_.x) * size_t(pbo_size_.y),
                                    sourceComponents, isNormal, read, inspectionRgba)) {
      DisplayDriverDiag("display_driver_invalid_inspection_components");
      return;
    }
    uploadPixels = inspectionRgba.data();
    DisplayDriverDiag("display_driver_upload_selected_aov_pixels");
  }

  auto *const rawTexture = nativeAovResource ? dynamic_cast<HgiGLTexture *>(nativeAovResource.Get()) : nullptr;
  if (nativeAovResource && (!rawTexture || rawTexture->GetTextureId() == texture->GetTextureId())) {
    DisplayDriverDiag("display_driver_inspection_raw_resource_alias");
    return;
  }
  GLint previousTexture, previousPbo, previousAlignment, previousRowLength;
  GLint previousSkipPixels, previousSkipRows, previousSwapBytes;
  glGetIntegerv(GL_TEXTURE_BINDING_2D, &previousTexture);
  glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING, &previousPbo);
  glGetIntegerv(GL_UNPACK_ALIGNMENT, &previousAlignment);
  glGetIntegerv(GL_UNPACK_ROW_LENGTH, &previousRowLength);
  glGetIntegerv(GL_UNPACK_SKIP_PIXELS, &previousSkipPixels);
  glGetIntegerv(GL_UNPACK_SKIP_ROWS, &previousSkipRows);
  glGetIntegerv(GL_UNPACK_SWAP_BYTES, &previousSwapBytes);
  glBindTexture(GL_TEXTURE_2D, uploadTexture->GetTextureId());
  glBindBuffer(GL_PIXEL_UNPACK_BUFFER, isBeauty ? gl_pbo_id_ : 0);
  if (isBeauty) {
    // The Cycles display PBO is always RGBA16F. OpenGL performs the
    // component/type conversion directly into the Hgi texture's RGB(A)
    // 16/32-bit internal format, avoiding a GPU-to-CPU readback.
    uploadPixels = nullptr;
  }

  glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
  glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
  glPixelStorei(GL_UNPACK_SKIP_PIXELS, 0);
  glPixelStorei(GL_UNPACK_SKIP_ROWS, 0);
  glPixelStorei(GL_UNPACK_SWAP_BYTES, GL_FALSE);
  if (!isBeauty && nativeAovResource) {
    const GLenum sourceFormat = sourceComponents == 1 ? GL_RED :
                                sourceComponents == 2 ? GL_RG :
                                sourceComponents == 3 ? GL_RGB : GL_RGBA;
    glBindTexture(GL_TEXTURE_2D, rawTexture->GetTextureId());
    glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
    glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, pbo_size_.x, pbo_size_.y,
                    sourceFormat, isFloat32 ? GL_FLOAT : GL_HALF_FLOAT, selectedAovPixels.data());
    DisplayDriverDiag("display_driver_inspection_native_resource_uploaded");
  }
  glBindTexture(GL_TEXTURE_2D, uploadTexture->GetTextureId());
  glBindBuffer(GL_PIXEL_UNPACK_BUFFER, isBeauty ? gl_pbo_id_ : 0);
  const GLenum uploadPixelFormat = isBeauty ? GL_RGBA : pixelFormat;
  const GLenum uploadPixelType = isBeauty ? GL_HALF_FLOAT : pixelType;
  glTexSubImage2D(GL_TEXTURE_2D,
                  0,
                  0,
                  0,
                  uploadLayout.effective_width,
                  uploadLayout.effective_height,
                  uploadPixelFormat,
                  uploadPixelType,
                  uploadPixels);
  glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
  const bool displayReady = !uploadLayout.NeedsUpscale() ||
      UpscaleDisplayTexture(uploadTexture->GetTextureId(), texture->GetTextureId(), uploadLayout);
  if (uploadLayout.NeedsUpscale() && displayReady) {
    char info[160];
    std::snprintf(info, sizeof(info), "source_width=%d source_height=%d display_width=%d display_height=%d",
                  uploadLayout.effective_width, uploadLayout.effective_height,
                  uploadLayout.width, uploadLayout.height);
    DisplayDriverDiag("display_driver_progressive_upscale", info);
  }
  const bool wasHudVisible = hud_visible_;
  if (isBeauty && wireframe) {
    if (wireframe->enabled && !wire_gl_.failed) {
      CompositeViewportWireframe(texture->GetTextureId(), pbo_size_.x, pbo_size_.y,
                                 *wireframe, wire_gl_, DisplayDriverDiag);
    }
    wire_revision_ = wireframe->revision;
  }
  hud_visible_ = displayReady && drawHud && composite_hud(texture->GetTextureId(), hudState, hudLines, hudPercent);
  if (!isBeauty && finished && std::getenv("HDCYCLES_IPR_VERIFY_RAW_AOV")) {
    // Qualification-only native readback AFTER HUD drawing; ordinary IPR
    // never pays this synchronization or extra allocation.
    const auto sourceValue = [&](const size_t component) {
      if (isFloat16) {
        CCL_NS::half value;
        std::memcpy(&value, selectedAovPixels.data() + component * sizeof(value), sizeof(value));
        return CCL_NS::half_to_float(value);
      }
      float value;
      std::memcpy(&value, selectedAovPixels.data() + component * sizeof(value), sizeof(value));
      return value;
    };
    bool gpuUnchanged = false;
    if (rawTexture) {
      GLint packBuffer, boundTexture;
      glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &packBuffer);
      glGetIntegerv(GL_TEXTURE_BINDING_2D, &boundTexture);
      const GLenum packing[] = {GL_PACK_ALIGNMENT, GL_PACK_ROW_LENGTH, GL_PACK_SKIP_PIXELS,
                                GL_PACK_SKIP_ROWS, GL_PACK_SWAP_BYTES};
      GLint previousPacking[5];
      for (size_t index = 0; index < 5; ++index) {
        glGetIntegerv(packing[index], &previousPacking[index]);
        glPixelStorei(packing[index], index == 0 ? 1 : 0);
      }
      glBindBuffer(GL_PIXEL_PACK_BUFFER, 0);
      glBindTexture(GL_TEXTURE_2D, rawTexture->GetTextureId());
      std::vector<float> nativePixels(size_t(pbo_size_.x) * size_t(pbo_size_.y) * sourceComponents);
      const GLenum sourceFormat = sourceComponents == 1 ? GL_RED :
                                  sourceComponents == 2 ? GL_RG :
                                  sourceComponents == 3 ? GL_RGB : GL_RGBA;
      glGetTexImage(GL_TEXTURE_2D, 0, sourceFormat, GL_FLOAT, nativePixels.data());
      gpuUnchanged = true;
      for (size_t index = 0; index < nativePixels.size(); ++index) {
        const float expected = sourceValue(index), actual = nativePixels[index];
        if (!(actual == expected || (std::isnan(actual) && std::isnan(expected)) ||
              (std::isfinite(actual) && std::isfinite(expected) &&
               std::abs(actual - expected) <= 1e-6f * std::max(1.0f, std::abs(expected))))) {
          gpuUnchanged = false;
          break;
        }
      }
      glBindTexture(GL_TEXTURE_2D, boundTexture);
      glBindBuffer(GL_PIXEL_PACK_BUFFER, packBuffer);
      for (size_t index = 0; index < 5; ++index) glPixelStorei(packing[index], previousPacking[index]);
    }
    bool cpuUnchanged = false;
    {
      const thread_scoped_lock bindingLock = _renderParam->LockDisplayAovBinding();
      auto *const buffer = static_cast<HdCyclesRenderBuffer *>(_renderParam->GetDisplayAovBindingLocked().renderBuffer);
      cpuUnchanged = buffer == displayRenderBuffer && buffer->CopyPixels() == selectedAovPixels;
    }
    char rawDetails[256];
    std::snprintf(rawDetails, sizeof(rawDetails),
                  "source_unchanged=%d native_gpu_available=%d native_gpu_unchanged=%d "
                  "raw_texture=%u presentation_texture=%u components=%zu",
                  int(cpuUnchanged), int(rawTexture != nullptr), int(gpuUnchanged),
                  rawTexture ? rawTexture->GetTextureId() : 0, texture->GetTextureId(), sourceComponents);
    DisplayDriverDiag("display_driver_inspection_raw_verified", rawDetails);
  }
  if (wasHudVisible && !hud_visible_) {
    DisplayDriverDiag("viewport_hud_hidden");
  }
  glPixelStorei(GL_UNPACK_SWAP_BYTES, previousSwapBytes);
  glPixelStorei(GL_UNPACK_SKIP_ROWS, previousSkipRows);
  glPixelStorei(GL_UNPACK_SKIP_PIXELS, previousSkipPixels);
  glPixelStorei(GL_UNPACK_ROW_LENGTH, previousRowLength);
  glPixelStorei(GL_UNPACK_ALIGNMENT, previousAlignment);
  glBindBuffer(GL_PIXEL_UNPACK_BUFFER, previousPbo);
  glBindTexture(GL_TEXTURE_2D, previousTexture);
  if (!displayReady) {
    DisplayDriverDiag("display_driver_progressive_upscale_failed");
    return;
  }

  if (gl_render_sync_) {
    glDeleteSync((GLsync)gl_render_sync_);
  }
  gl_render_sync_ = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
  glFlush();

  if (isBeauty) {
    need_update_ = false;
  }
  {
    const thread_scoped_lock publishBindingLock = _renderParam->LockDisplayAovBinding();
    auto *const renderBuffer = static_cast<HdCyclesRenderBuffer *>(
        _renderParam->GetDisplayAovBindingLocked().renderBuffer);
    if (renderBuffer != displayRenderBuffer ||
        renderBuffer->GetResourceRequestSerial() != displayResourceRequestSerial)
    {
      DisplayDriverDiag("display_driver_draw_binding_replaced_before_publish");
      return;
    }
    HdCyclesRenderBuffer *presentationBuffer = renderBuffer;
    if (!isBeauty) {
      // Houdini's Scene Viewer compositor presents Hydra's color AOV. Keep
      // inspection data in its native RenderVar, but publish the selected
      // texture through color so the user can actually see it.
      for (const HdRenderPassAovBinding &binding : _renderParam->GetAovBindings()) {
        if (binding.aovName == HdAovTokens->color && binding.renderBuffer) {
          presentationBuffer = static_cast<HdCyclesRenderBuffer *>(binding.renderBuffer);
          break;
        }
      }
    }
    if (isBeauty) {
      renderBuffer->SetResource(VtValue(texture_));
    }
    else if (nativeAovResource) {
      // Preserve native signed normal/HDR data in its own buffer resource.
      // HUD and visualization affect only the color presentation texture.
      renderBuffer->SetResource(VtValue(nativeAovResource));
    }
    if (presentationBuffer != renderBuffer) {
      presentationBuffer->SetResource(VtValue(texture_));
    }
    presentationBuffer->SetConverged(finished);
    renderBuffer->SetConverged(finished);
  }
  char publishedLayout[192];
  std::snprintf(publishedLayout, sizeof(publishedLayout),
                "source_width=%d source_height=%d display_width=%d display_height=%d beauty=%d converged=%d",
                uploadLayout.effective_width, uploadLayout.effective_height,
                uploadLayout.width, uploadLayout.height, int(isBeauty), int(finished));
  DisplayDriverDiag("display_driver_upload_success_resource_published", publishedLayout);
  DisplayDriverDiag("display_driver_draw_return_uploaded");
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
