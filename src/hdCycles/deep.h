/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <string>

namespace HdCycles {
/* Authored deep render product. A zero slot count disables capture entirely. */
struct DeepOutput {
  std::string path;
  int slots = 0;
  float zTolerance = 1e-3f;
  float zBias = 0.0f;
  float worldDepth = 3.0f;
  bool excludeHoldouts = false;
  bool colorOpacity = false;
  std::string sourceColorSpace;
  std::string outputColorSpace;
};
}  // namespace HdCycles
