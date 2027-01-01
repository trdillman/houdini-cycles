/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include "viewport_wireframe.h"

namespace HdCycles {
struct ViewportWireframeGlState {
  unsigned int program = 0;
  unsigned int buffer = 0;
  uint64_t buffer_revision = 0;
  bool failed = false;
};
using WireframeDiagnostic = void (*)(const char *event, const char *details);
// Caller supplies a current GL context and the freshly uploaded beauty texture.
bool CompositeViewportWireframe(unsigned int texture, int width, int height,
                                  const ViewportWireframeSnapshot &snapshot,
                                  ViewportWireframeGlState &state,
                                  WireframeDiagnostic diagnostic = nullptr);
void DestroyViewportWireframeGl(ViewportWireframeGlState &state);
}  // namespace HdCycles
