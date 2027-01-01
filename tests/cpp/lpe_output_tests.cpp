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
  check(hdcycles::LpeShadowChannel(5.0f, 4.0f), 0.0f);
  check(hdcycles::LpeShadowChannel(-1.0f, 4.0f), 1.0f);
  check(hdcycles::LpeOutputChannel(0.2f, 0.0f, false, true), 0.8f);
  check(hdcycles::LpeOutputChannel(3.0f, 4.0f, true, true), 0.75f);
  check(hdcycles::LpeOutputChannel(2.0f, 0.0f, false, false), 2.0f);
  return failures == 0 ? 0 : 1;
}
