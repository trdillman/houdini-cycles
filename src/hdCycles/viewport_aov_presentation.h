// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cmath>
#include <cstddef>
#include <vector>

namespace HdCycles {

// The source reader accesses a snapshot of native AOV storage. Only this
// independent RGBA display copy receives visualization transforms or HUD ink.
template<typename ReadComponent>
bool MakeViewportInspectionRgba(const size_t pixels,
                                const size_t components,
                                const bool normal,
                                ReadComponent read,
                                std::vector<float> &rgba)
{
  if (components < 1 || components > 4 || pixels > rgba.max_size() / 4) {
    return false;
  }
  rgba.resize(pixels * 4);
  for (size_t pixel = 0; pixel < pixels; ++pixel) {
    for (size_t channel = 0; channel < 4; ++channel) {
      float value = channel == 3 ? 1.0f : 0.0f;
      if (channel < components || (components == 1 && channel < 3)) {
        value = read(pixel * components + (components == 1 ? 0 : channel));
        if (normal && channel < 3) value = value * 0.5f + 0.5f;
      }
      rgba[pixel * 4 + channel] = std::isfinite(value) ? value : (channel == 3 ? 1.0f : 0.0f);
    }
  }
  return true;
}

}  // namespace HdCycles
