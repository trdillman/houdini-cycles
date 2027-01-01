/* SPDX-License-Identifier: Apache-2.0 */
#include "viewport_wireframe_gl.h"
#include <epoxy/gl.h>
#include <cstdio>
#include <iterator>
#include <limits>

namespace HdCycles {
namespace {
GLuint CompileShader(GLenum type, const char *source)
{
  const GLuint shader = glCreateShader(type);
  glShaderSource(shader, 1, &source, nullptr);
  glCompileShader(shader);
  GLint compiled = GL_FALSE;
  glGetShaderiv(shader, GL_COMPILE_STATUS, &compiled);
  if (!compiled) { glDeleteShader(shader); return 0; }
  return shader;
}
}
bool CompositeViewportWireframe(const unsigned int beauty_texture, int width, int height,
                                  const ViewportWireframeSnapshot &snapshot,
                                  ViewportWireframeGlState &state,
                                  WireframeDiagnostic diagnostic)
{
  if (!diagnostic) diagnostic = [](const char *, const char *) {};
  const uint64_t previousRevision = state.buffer_revision;
  if (!snapshot.enabled || snapshot.vertices.empty()) return true;
  if (width <= 0 || height <= 0 || snapshot.vertices.size() % 2 != 0) {
    diagnostic("viewport_wireframe_invalid_layout", nullptr);
    return false;
  }
  if (snapshot.vertices.size() > size_t(std::numeric_limits<GLsizei>::max()) ||
      snapshot.vertices.size() > size_t(std::numeric_limits<GLsizeiptr>::max()) / sizeof(snapshot.vertices[0])) {
    diagnostic("viewport_wireframe_too_large", nullptr);
    return false;
  }
  if (!state.program) {
    const GLuint vs = CompileShader(GL_VERTEX_SHADER, R"GLSL(
#version 330 core
layout(location=0) in vec4 position;
void main() { gl_Position = position; }
)GLSL");
    const GLuint fs = CompileShader(GL_FRAGMENT_SHADER, R"GLSL(
#version 330 core
out vec4 color;
void main() { color = vec4(1.0, 0.72, 0.08, 0.85); }
)GLSL");
    if (vs && fs) {
      state.program = glCreateProgram();
      glAttachShader(state.program, vs);
      glAttachShader(state.program, fs);
      glLinkProgram(state.program);
      GLint linked = GL_FALSE;
      glGetProgramiv(state.program, GL_LINK_STATUS, &linked);
      if (!linked) {
        glDeleteProgram(state.program);
        state.program = 0;
      }
    }
    if (vs) glDeleteShader(vs);
    if (fs) glDeleteShader(fs);
    if (!state.program) {
      state.failed = true;
      diagnostic("viewport_wireframe_shader_failed", nullptr);
      return false;
    }
    glGenBuffers(1, &state.buffer);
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
    diagnostic("viewport_wireframe_framebuffer_incomplete", nullptr);
    return false;
  }

  GLint previousProgram, previousVao, previousArrayBuffer;
  GLfloat previousLineWidth;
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
  GLint clipDistanceCount = 0;
  glGetIntegerv(GL_MAX_CLIP_DISTANCES, &clipDistanceCount);
  std::vector<GLboolean> clipDistances(size_t(clipDistanceCount), GL_FALSE);
  for (int i = 0; i < clipDistanceCount; ++i) {
    clipDistances[i] = glIsEnabled(GL_CLIP_DISTANCE0 + i);
    glDisable(GL_CLIP_DISTANCE0 + i);
  }
  const GLboolean scissorWasEnabled = glIsEnabledi(GL_SCISSOR_TEST, 0);
  glDisablei(GL_SCISSOR_TEST, 0);

  glGetIntegerv(GL_ARRAY_BUFFER_BINDING, &previousArrayBuffer);
  glGetFloatv(GL_LINE_WIDTH, &previousLineWidth);
  glBindBuffer(GL_ARRAY_BUFFER, state.buffer);
  if (snapshot.revision != state.buffer_revision) {
    glBufferData(GL_ARRAY_BUFFER, GLsizeiptr(snapshot.vertices.size() * sizeof(snapshot.vertices[0])),
                 snapshot.vertices.data(), GL_DYNAMIC_DRAW);
    state.buffer_revision = snapshot.revision;
  }

  GLuint vao = 0;
  glGenVertexArrays(1, &vao);
  glBindVertexArray(vao);
  glEnableVertexAttribArray(0);
  glVertexAttribPointer(0, 4, GL_FLOAT, GL_FALSE, sizeof(snapshot.vertices[0]), nullptr);
  glUseProgram(state.program);
  glViewport(0, 0, width, height);
  glLineWidth(1.0f);
  glPolygonMode(GL_FRONT_AND_BACK, GL_FILL);
  glColorMaski(0, GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
  glEnablei(GL_BLEND, 0);
  glBlendEquationSeparatei(0, GL_FUNC_ADD, GL_FUNC_ADD);
  // X-Ray cage: no scene depth attachment or occlusion is claimed.
  glBlendFuncSeparatei(0, GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA);
  glDrawArrays(GL_LINES, 0, GLsizei(snapshot.vertices.size()));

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
  glBindBuffer(GL_ARRAY_BUFFER, previousArrayBuffer);
  glLineWidth(previousLineWidth);
  if (scissorWasEnabled) {
    glEnablei(GL_SCISSOR_TEST, 0);
  }
  for (size_t i = 0; i < std::size(disabledCapabilities); ++i) {
    if (previousCapabilities[i]) {
      glEnable(disabledCapabilities[i]);
    }
  }
  for (int i = 0; i < clipDistanceCount; ++i) {
    if (clipDistances[i]) glEnable(GL_CLIP_DISTANCE0 + i);
  }
  glBindFramebuffer(GL_DRAW_FRAMEBUFFER, previousFbo);
  glDeleteFramebuffers(1, &framebuffer);

  if (snapshot.revision != previousRevision) {
    char details[128];
    std::snprintf(details, sizeof(details), "revision=%llu edges=%llu xray=1",
                  static_cast<unsigned long long>(snapshot.revision),
                  static_cast<unsigned long long>(snapshot.vertices.size() / 2));
    diagnostic("viewport_wireframe_composited", details);
  }
  return true;
}

void DestroyViewportWireframeGl(ViewportWireframeGlState &state)
{
  glDeleteProgram(state.program);
  glDeleteBuffers(1, &state.buffer);
  state = {};
}
}  // namespace HdCycles
