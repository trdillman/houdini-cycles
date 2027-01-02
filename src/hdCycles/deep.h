/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <string>
#include <array>

namespace HdCycles {
/* Authored deep render product. A zero slot count disables capture entirely. */
struct DeepOutput {
  std::string path;
  std::string cameraPath;
  std::array<int, 2> resolution = {0, 0};
  std::array<float, 4> dataWindow = {0, 0, 1, 1};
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
