// SPDX-License-Identifier: Apache-2.0
#include "viewport_aov_presentation.h"
#include <algorithm>
#include <array>
#include <iostream>
#include <limits>
#include <stdexcept>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
}

int main()
{
  try {
    using HdCycles::MakeViewportInspectionRgba;
    std::vector<float> rgba;
    const std::array<float, 3> depth = {0.125f, 700.0f, std::numeric_limits<float>::infinity()};
    Require(MakeViewportInspectionRgba(3, 1, false, [&](size_t i) { return depth[i]; }, rgba), "Scalar depth must display");
    Require(rgba == std::vector<float>({.125f,.125f,.125f,1,700,700,700,1,0,0,0,1}), "Depth must replicate to RGB without normal mapping");
    Require(depth[1] == 700 && std::isinf(depth[2]), "Scientific depth must retain HDR/infinity in source storage");
    const std::array<float, 6> normal = {-1,0,1,.5f,-.5f,0};
    Require(MakeViewportInspectionRgba(2, 3, true, [&](size_t i) { return normal[i]; }, rgba), "Signed normals must display");
    Require(rgba == std::vector<float>({0,.5f,1,1,.75f,.25f,.5f,1}), "Only display normals receive signed-vector mapping");
    Require(normal[0] == -1 && normal[4] == -.5f, "Normal inspection must preserve raw signed channels");
    Require(MakeViewportInspectionRgba(2, 3, false, [&](size_t i) { return normal[i]; }, rgba), "General vector AOV must display");
    Require(rgba[0] == -1 && rgba[1] == 0 && rgba[2] == 1, "General vector AOV must not receive normal visualization");
    const std::array<float, 4> color = {4,-2,.25f,.3f};
    Require(MakeViewportInspectionRgba(1, 4, false, [&](size_t i) { return color[i]; }, rgba), "LPE RGBA must display");
    Require(std::equal(rgba.begin(),rgba.end(),color.begin()), "HDR color and alpha must survive presentation conversion");
    Require(!MakeViewportInspectionRgba(1,0,false,[](size_t) { return 0.f; },rgba), "Missing channels must fail closed");
    Require(!MakeViewportInspectionRgba(1,5,false,[](size_t) { return 0.f; },rgba), "Unsupported channel counts must fail closed");
    std::cout << "PASS scalar depth, raw signed normals, independent vector/LPE RGBA, invalid inputs\n";
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
