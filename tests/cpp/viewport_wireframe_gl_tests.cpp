/* SPDX-License-Identifier: Apache-2.0 */
#define WIN32_LEAN_AND_MEAN
#include <Windows.h>
#include <epoxy/gl.h>
#include "viewport_wireframe_gl.h"
#include <array>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
struct Context {
  HWND window = nullptr;
  HDC dc = nullptr;
  HGLRC context = nullptr;
  Context()
  {
    WNDCLASSA klass{};
    klass.style = CS_OWNDC;
    klass.lpfnWndProc = DefWindowProcA;
    klass.hInstance = GetModuleHandleA(nullptr);
    klass.lpszClassName = "HdCyclesWireframeNativeTest";
    Require(RegisterClassA(&klass) != 0, "register hidden GL test window");
    window = CreateWindowA(klass.lpszClassName, "", WS_POPUP, 0, 0, 64, 64,
                            nullptr, nullptr, klass.hInstance, nullptr);
    Require(window != nullptr, "create hidden GL test window");
    dc = GetDC(window);
    PIXELFORMATDESCRIPTOR format{};
    format.nSize = sizeof(format);
    format.nVersion = 1;
    format.dwFlags = PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL;
    format.iPixelType = PFD_TYPE_RGBA;
    format.cColorBits = 32;
    const int selected = ChoosePixelFormat(dc, &format);
    Require(selected != 0 && SetPixelFormat(dc, selected, &format), "set native GL pixel format");
    context = wglCreateContext(dc);
    Require(context != nullptr && wglMakeCurrent(dc, context), "make native GL context current");
    Require(epoxy_gl_version() >= 33, "OpenGL 3.3 required for actual production shader");
    Require(epoxy_gl_version() >= 40 || epoxy_has_gl_extension("GL_ARB_draw_buffers_blend"),
            "indexed blend operations required by production viewport compositor");
  }
  ~Context()
  {
    wglMakeCurrent(nullptr, nullptr);
    if (context) wglDeleteContext(context);
    if (dc) ReleaseDC(window, dc);
    if (window) DestroyWindow(window);
    UnregisterClassA("HdCyclesWireframeNativeTest", GetModuleHandleA(nullptr));
  }
};
std::vector<unsigned char> Read(GLuint fbo)
{
  glBindFramebuffer(GL_READ_FRAMEBUFFER, fbo);
  glReadBuffer(GL_COLOR_ATTACHMENT0);
  std::vector<unsigned char> image(64 * 64 * 4);
  glReadPixels(0, 0, 64, 64, GL_RGBA, GL_UNSIGNED_BYTE, image.data());
  return image;
}
void Run()
{
  Context context;
  std::cout << "GL renderer: " << glGetString(GL_RENDERER) << "\nGL version: " << glGetString(GL_VERSION) << '\n';
  GLuint texture = 0, framebuffer = 0;
  glGenTextures(1, &texture);
  glBindTexture(GL_TEXTURE_2D, texture);
  std::vector<unsigned char> beauty(64 * 64 * 4, 0);
  for (size_t i = 3; i < beauty.size(); i += 4) beauty[i] = 255;
  glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, 64, 64, 0, GL_RGBA, GL_UNSIGNED_BYTE, beauty.data());
  glGenFramebuffers(1, &framebuffer);
  glBindFramebuffer(GL_FRAMEBUFFER, framebuffer);
  glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, texture, 0);
  Require(glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE, "test FBO complete");
  const auto baseline = Read(framebuffer);
  Require(baseline == beauty, "baseline pixels exact");

  HdCycles::ViewportWireframeSnapshot snapshot;
  snapshot.enabled = true;
  snapshot.revision = 1;
  snapshot.vertices = {{-.5f,-.5f,0,1},{.5f,-.5f,0,1},
                        {.5f,-.5f,0,1},{.5f,.5f,0,1},
                        {.5f,.5f,0,1},{-.5f,.5f,0,1},
                        {-.5f,.5f,0,1},{-.5f,-.5f,0,1}};
  HdCycles::ViewportWireframeGlState state;
  glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);
  glViewport(2, 3, 5, 7);
  glEnable(GL_DEPTH_TEST);
  glEnable(GL_CULL_FACE);
  glEnable(GL_CLIP_DISTANCE0);
  glEnablei(GL_SCISSOR_TEST, 0);
  glScissor(0, 0, 1, 1);
  glDisablei(GL_BLEND, 0);
  GLuint hostVao = 0, hostBuffer = 0;
  glGenVertexArrays(1, &hostVao);
  glBindVertexArray(hostVao);
  glGenBuffers(1, &hostBuffer);
  glBindBuffer(GL_ARRAY_BUFFER, hostBuffer);
  Require(HdCycles::CompositeViewportWireframe(texture, 64, 64, snapshot, state), "production compositor succeeds");
  GLint viewport[4], fbo = -1;
  glGetIntegerv(GL_VIEWPORT, viewport);
  glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &fbo);
  Require(viewport[0] == 2 && viewport[1] == 3 && viewport[2] == 5 && viewport[3] == 7 && fbo == 0,
          "viewport/framebuffer restored");
  Require(glIsEnabled(GL_DEPTH_TEST) && glIsEnabled(GL_CULL_FACE) && glIsEnabled(GL_CLIP_DISTANCE0) &&
            glIsEnabledi(GL_SCISSOR_TEST, 0) && !glIsEnabledi(GL_BLEND, 0), "host GL capabilities restored");
  GLint vao = 0, buffer = 0;
  glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &vao);
  glGetIntegerv(GL_ARRAY_BUFFER_BINDING, &buffer);
  Require(GLuint(vao) == hostVao && GLuint(buffer) == hostBuffer, "host VAO and array buffer restored");
  const auto overlay = Read(framebuffer);
  Require(overlay != baseline, "ON changes actual pixels");
  // Rasterization may choose either adjacent pixel for a boundary at integer coordinates.
  const auto lit = [&](int x, int y) { return overlay[(y * 64 + x) * 4] > 100; };
  Require((lit(15,32) || lit(16,32)) && (lit(47,32) || lit(48,32)) &&
            (lit(32,15) || lit(32,16)) && (lit(32,47) || lit(32,48)), "all four actual cage boundaries visible");
  Require(!lit(32,32) && !lit(2,2), "no tessellation diagonal or outside-edge pixels");

  // Production display uploads pristine beauty before recompositing each frame.
  glBindTexture(GL_TEXTURE_2D, texture);
  glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, 64, 64, GL_RGBA, GL_UNSIGNED_BYTE, beauty.data());
  snapshot.enabled = false;
  snapshot.revision = 2;
  Require(HdCycles::CompositeViewportWireframe(texture, 64, 64, snapshot, state), "OFF compositor succeeds");
  Require(Read(framebuffer) == baseline, "OFF restores exact beauty pixels");
  Require(glGetError() == GL_NO_ERROR, "production compositor produces no GL errors");
  HdCycles::DestroyViewportWireframeGl(state);
  glDeleteBuffers(1, &hostBuffer);
  glDeleteVertexArrays(1, &hostVao);
  glDeleteFramebuffers(1, &framebuffer);
  glDeleteTextures(1, &texture);
  std::cout << "Native production GL cage ON/OFF pixels and state restoration passed\n";
}
}
int main()
{
  try { Run(); return 0; }
  catch (const std::exception &error) { std::cerr << error.what() << '\n'; return 1; }
}
