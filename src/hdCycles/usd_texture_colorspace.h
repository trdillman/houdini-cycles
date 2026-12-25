/* SPDX-FileCopyrightText: 2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <string_view>

namespace HdCycles {

constexpr char UsdTextureAsciiLower(const char value)
{
  return value >= 'A' && value <= 'Z' ? char(value + ('a' - 'A')) : value;
}

constexpr bool UsdTextureTokenEquals(const std::string_view value,
                                     const std::string_view expected)
{
  if (value.size() != expected.size()) {
    return false;
  }
  for (size_t index = 0; index < value.size(); ++index) {
    if (UsdTextureAsciiLower(value[index]) != UsdTextureAsciiLower(expected[index])) {
      return false;
    }
  }
  return true;
}

constexpr std::string_view UsdTextureColorSpaceIdentifier(const std::string_view value)
{
  if (UsdTextureTokenEquals(value, "sRGB")) {
    return "__builtin_srgb";
  }
  if (UsdTextureTokenEquals(value, "raw")) {
    return "data";
  }
  if (UsdTextureTokenEquals(value, "auto")) {
    return "";
  }
  return value;
}

static_assert(UsdTextureColorSpaceIdentifier("sRGB") == "__builtin_srgb");
static_assert(UsdTextureColorSpaceIdentifier("SRGB") == "__builtin_srgb");
static_assert(UsdTextureColorSpaceIdentifier("raw") == "data");
static_assert(UsdTextureColorSpaceIdentifier("RAW") == "data");
static_assert(UsdTextureColorSpaceIdentifier("auto").empty());
static_assert(UsdTextureColorSpaceIdentifier("AUTO").empty());
static_assert(UsdTextureColorSpaceIdentifier("custom_scene_linear") == "custom_scene_linear");

}  // namespace HdCycles
