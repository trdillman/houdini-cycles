// SPDX-License-Identifier: Apache-2.0
#include "device_selection_util.h"

#include <iostream>
#include <limits>
#include <string>

int main()
{
  int failures = 0;
  for (const std::string text : {"0", "0001", "2147483647"}) {
    int value = -1;
    if (!cycles_houdini::ParseDeviceIndex(text, value) || value < 0) {
      std::cerr << "Rejected valid device index: " << text << '\n';
      ++failures;
    }
  }
  for (const std::string text : {"", "-1", "+1", "1.0", " 1", "1 ", "2147483648",
                                  "999999999999999999999999999999999999"}) {
    int value = 17;
    if (cycles_houdini::ParseDeviceIndex(text, value) || value != 17) {
      std::cerr << "Accepted invalid index or changed output: " << text << '\n';
      ++failures;
    }
  }
  int value = -1;
  if (!cycles_houdini::ParseDeviceIndex("2147483647", value) ||
      value != std::numeric_limits<int>::max()) {
    ++failures;
  }
  return failures == 0 ? 0 : 1;
}
