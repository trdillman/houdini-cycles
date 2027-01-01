// SPDX-License-Identifier: Apache-2.0
#include "lpe_output.h"

#include <cmath>
#include <iostream>

int main()
{
  int failures = 0;
  const auto check = [&](float actual, float expected)
  {
    if (std::abs(actual - expected) > 1.0e-6f)
    {
      ++failures;
      std::cerr << "Expected " << expected << ", got " << actual << '\n';
    }
  };
  check(hdcycles::LpeShadowChannel(0.0f, 0.0f), 0.0f);
  check(hdcycles::LpeShadowChannel(0.0f, 4.0f), 1.0f);
  check(hdcycles::LpeShadowChannel(3.0f, 4.0f), 0.25f);
  check(hdcycles::LpeShadowChannel(5.0f, 4.0f), -0.25f);
  check(hdcycles::LpeShadowChannel(-1.0f, 4.0f), 1.25f);
  check(hdcycles::LpeShadowChannel(1.0f, -4.0f), 1.25f);
  check(hdcycles::LpeOutputChannel(0.2f, 0.0f, false, true), 0.8f);
  check(hdcycles::LpeOutputChannel(3.0f, 4.0f, true, true), 0.75f);
  check(hdcycles::LpeOutputChannel(2.0f, 0.0f, false, false), 2.0f);
  const float light[] = {3.0f, 5.0f, -1.0f, 0.9f, 0.0f, 2.0f, 4.0f, 0.7f};
  const float incident[] = {4.0f, 4.0f, 4.0f, 100.0f, 0.0f, 4.0f, 4.0f, 100.0f};
  const float coverage[] = {0.3f, 0.6f, 0.9f, 0.0f, 0.3f, 0.6f};
  float rgba[8] = {};
  hdcycles::TransformLpePixels(light, incident, coverage, 2, 4, 4, true, rgba);
  check(rgba[0], 0.75f);
  check(rgba[1], 1.25f);
  check(rgba[2], -0.25f);
  check(rgba[3], 0.4f);
  check(rgba[4], 1.0f);
  check(rgba[5], 0.5f);
  check(rgba[6], 1.0f);
  check(rgba[7], 0.7f);
  hdcycles::TransformLpePixels(light, incident, nullptr, 2, 4, 4, false, rgba);
  check(rgba[3], 0.9f);
  check(rgba[7], 0.7f);
  float rg[4] = {};
  hdcycles::TransformLpePixels(light, nullptr, nullptr, 2, 4, 2, false, rg);
  check(rg[0], 3.0f);
  check(rg[1], 5.0f);
  check(rg[2], 0.0f);
  check(rg[3], 2.0f);
  return failures == 0 ? 0 : 1;
}
