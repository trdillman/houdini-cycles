// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstddef>

namespace hdcycles
{
// Karma shadow expressions read the occluded fraction of the matching light.
// A channel with no incident light has no shadow coverage.
inline float LpeShadowChannel(float light, float unoccluded)
{
  return unoccluded != 0.0f ? 1.0f - light / unoccluded : 0.0f;
}

inline float LpeOutputChannel(float light, float unoccluded, bool shadow, bool negated)
{
  const float value = shadow ? LpeShadowChannel(light, unoccluded) : light;
  return negated ? 1.0f - value : value;
}

// Shadow transforms RGB only. Holdout coverage replaces alpha before complement,
// which applies to every requested channel, including alpha, without clamping.
inline void TransformLpePixels(const float *light,
                               const float *unoccluded,
                               const float *coverage,
                               std::size_t count,
                               std::size_t readChannels,
                               std::size_t channels,
                               bool negated,
                               float *pixels)
{
  for (std::size_t i = 0; i < count; ++i)
  {
    for (std::size_t c = 0; c < channels; ++c)
    {
      float value = light[i * readChannels + c];
      if (c < 3 && unoccluded)
      {
        value = LpeShadowChannel(value, unoccluded[i * readChannels + c]);
      }
      if (c == 3 && coverage)
      {
        value = (coverage[i * 3] + coverage[i * 3 + 1] + coverage[i * 3 + 2]) / 3.0f;
      }
      pixels[i * channels + c] = negated ? 1.0f - value : value;
    }
  }
}
} // namespace hdcycles
