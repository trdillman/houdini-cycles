/* SPDX-FileCopyrightText: 2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <cstddef>
#include <string>

namespace hdcycles_catalog {

enum class NativeIdentifierStatus {
  NotNative,
  Valid,
  Invalid,
};

inline NativeIdentifierStatus ParseCyclesNodeIdentifier(const std::string &node_type_id,
                                                         std::string *runtime_type)
{
  constexpr std::size_t prefix_size = 7;
  if (node_type_id.rfind("cycles_", 0) != 0 && node_type_id.rfind("cycles:", 0) != 0) {
    return node_type_id.rfind("cycles", 0) == 0 ? NativeIdentifierStatus::Invalid :
                                                  NativeIdentifierStatus::NotNative;
  }
  if (node_type_id.size() <= prefix_size) {
    return NativeIdentifierStatus::Invalid;
  }
  *runtime_type = node_type_id.substr(prefix_size);
  return runtime_type->empty() ? NativeIdentifierStatus::Invalid : NativeIdentifierStatus::Valid;
}

inline int HexDigit(const char value)
{
  if (value >= '0' && value <= '9') {
    return value - '0';
  }
  if (value >= 'a' && value <= 'f') {
    return value - 'a' + 10;
  }
  if (value >= 'A' && value <= 'F') {
    return value - 'A' + 10;
  }
  return -1;
}

inline bool IsValidUtf8(const std::string &value)
{
  const auto *bytes = reinterpret_cast<const unsigned char *>(value.data());
  std::size_t index = 0;
  while (index < value.size()) {
    const unsigned char first = bytes[index];
    if (first <= 0x7f) {
      ++index;
      continue;
    }
    std::size_t continuation_count = 0;
    unsigned int code_point = 0;
    if ((first & 0xe0) == 0xc0) {
      continuation_count = 1;
      code_point = first & 0x1f;
    }
    else if ((first & 0xf0) == 0xe0) {
      continuation_count = 2;
      code_point = first & 0x0f;
    }
    else if ((first & 0xf8) == 0xf0) {
      continuation_count = 3;
      code_point = first & 0x07;
    }
    else {
      return false;
    }
    if (index + continuation_count >= value.size()) {
      return false;
    }
    for (std::size_t offset = 1; offset <= continuation_count; ++offset) {
      const unsigned char next = bytes[index + offset];
      if ((next & 0xc0) != 0x80) {
        return false;
      }
      code_point = (code_point << 6) | (next & 0x3f);
    }
    const unsigned int minimum = continuation_count == 1 ? 0x80 :
                                 continuation_count == 2 ? 0x800 : 0x10000;
    if (code_point < minimum || code_point > 0x10ffff ||
        (code_point >= 0xd800 && code_point <= 0xdfff))
    {
      return false;
    }
    index += continuation_count + 1;
  }
  return true;
}

inline bool DecodeCyclesAuthoringName(const std::string &authoring_name,
                                      std::string *runtime_name)
{
  static const std::string prefix = "_cyclesx_";
  if (authoring_name.rfind(prefix, 0) != 0) {
    *runtime_name = authoring_name;
    return true;
  }
  const std::string encoded = authoring_name.substr(prefix.size());
  if (encoded.empty() || encoded.size() % 2 != 0) {
    return false;
  }
  std::string decoded;
  decoded.reserve(encoded.size() / 2);
  for (std::size_t index = 0; index < encoded.size(); index += 2) {
    const int high = HexDigit(encoded[index]);
    const int low = HexDigit(encoded[index + 1]);
    if (high < 0 || low < 0) {
      return false;
    }
    decoded.push_back(static_cast<char>((high << 4) | low));
  }
  if (decoded.empty() || !IsValidUtf8(decoded)) {
    return false;
  }
  *runtime_name = std::move(decoded);
  return true;
}

}  // namespace hdcycles_catalog
