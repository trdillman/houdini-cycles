// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <algorithm>

namespace hdcycles
{
// Karma shadow expressions read the occluded fraction of the matching light.
// A channel with no incident light has no shadow coverage.
inline float LpeShadowChannel(float light, float unoccluded)
{
  return unoccluded > 0.0f ? std::clamp(1.0f - light / unoccluded, 0.0f, 1.0f) : 0.0f;
}

inline float LpeOutputChannel(float light, float unoccluded, bool shadow, bool negated)
{
  const float value = shadow ? LpeShadowChannel(light, unoccluded) : light;
  return negated ? 1.0f - value : value;
}
} // namespace hdcycles
