/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <charconv>
#include <cstdint>
#include <stdexcept>
#include <string_view>

namespace hdcycles {
// Houdini integer parameters are signed 32-bit. Text preserves every unsigned mask
// bit, both in USD string inputs and in classic material snapshots.
inline std::uint32_t ParseUint32Socket(std::string_view text)
{
  int base = 10;
  if (text.size() > 2 && text[0] == '0' && (text[1] == 'x' || text[1] == 'X')) {
    text.remove_prefix(2);
    base = 16;
  }
  if (text.empty() || text.front() == '+' || text.front() == '-') {
    throw std::invalid_argument("Unsigned 32-bit socket requires decimal or 0x-prefixed value in 0..4294967295");
  }
  std::uint32_t result = 0;
  const auto parsed = std::from_chars(text.data(), text.data() + text.size(), result, base);
  if (parsed.ec != std::errc() || parsed.ptr != text.data() + text.size()) {
    throw std::invalid_argument("Unsigned 32-bit socket requires decimal or 0x-prefixed value in 0..4294967295");
  }
  return result;
}
}  // namespace hdcycles
