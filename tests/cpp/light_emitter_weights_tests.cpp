/* SPDX-License-Identifier: Apache-2.0 */
#include "util/defines.h"
#include "kernel/light/multipliers.h"
#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
void Expect(const ccl::Spectrum actual, const ccl::Spectrum expected)
{
  if (std::fabs(actual.x - expected.x) > 1e-6f ||
      std::fabs(actual.y - expected.y) > 1e-6f ||
      std::fabs(actual.z - expected.z) > 1e-6f) {
    throw std::runtime_error("Native emitter lobe weighting changed energy");
  }
}
}

int main()
{
  using namespace ccl;
  try {
    Expect(light_lobe_multiplier(one_spectrum(), zero_spectrum(), .25f, 2), make_spectrum(.25f));
    Expect(light_lobe_multiplier(zero_spectrum(), one_spectrum(), .25f, 2), make_spectrum(2));
    Expect(light_lobe_multiplier(zero_spectrum(), zero_spectrum(), .25f, 2), one_spectrum());
    Expect(light_lobe_multiplier(make_spectrum(.25f), make_spectrum(.5f), .25f, 2),
           make_spectrum(1.3125f));
    Expect(light_lobe_multiplier(make_float3(.2f, .4f, .6f), make_float3(.3f, .2f, .1f), .25f, 2),
           make_float3(1.15f, .9f, .65f));
    Expect(light_lobe_multiplier(one_spectrum(), zero_spectrum(), 0, 0), zero_spectrum());
    Expect(light_lobe_multiplier(make_spectrum(.25f), make_spectrum(.5f), 0, 0), make_spectrum(.25f));
    Expect(light_lobe_multiplier(one_spectrum(), zero_spectrum(), .25f, 100), make_spectrum(.25f));
    Expect(light_lobe_multiplier(make_spectrum(1.0000001f), zero_spectrum(), 0, 1), zero_spectrum());
    std::cout << "Native emitter lobe contract PASS (9 checks)\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
