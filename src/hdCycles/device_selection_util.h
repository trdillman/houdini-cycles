// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <limits>
#include <string>

namespace cycles_houdini {

// Device masks are artist input. Do not let an oversized index escape as a
// std::out_of_range exception from delegate creation or a live device edit.
inline bool ParseDeviceIndex(const std::string &text, int &index)
{
  if (text.empty()) {
    return false;
  }
  int value = 0;
  for (const unsigned char ch : text) {
    if (ch < '0' || ch > '9') {
      return false;
    }
    const int digit = ch - '0';
    if (value > (std::numeric_limits<int>::max() - digit) / 10) {
      return false;
    }
    value = value * 10 + digit;
  }
  index = value;
  return true;
}

}  // namespace cycles_houdini
