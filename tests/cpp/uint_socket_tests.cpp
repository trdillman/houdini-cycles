/* SPDX-License-Identifier: Apache-2.0 */
#include "uint_socket_value.h"
#include <iostream>
#include <stdexcept>
#include <utility>

int main()
{
  try {
    for (const auto &[text, expected] : {
             std::pair{"0", 0u}, {"2147483648", 0x80000000u},
             {"4294967295", 0xffffffffu}, {"0x80000000", 0x80000000u},
             {"0xFFFFFFFF", 0xffffffffu}, {"0Xabcdef01", 0xabcdef01u}}) {
      if (hdcycles::ParseUint32Socket(text) != expected) {
        throw std::runtime_error("Unsigned32 socket lost bits");
      }
    }
    for (const char *text : {"", "-1", "+1", " 1", "1 ", "1.0", "0x", "0xGG", "4294967296", "0x100000000"}) {
      bool rejected = false;
      try { (void)hdcycles::ParseUint32Socket(text); }
      catch (const std::invalid_argument &) { rejected = true; }
      if (!rejected) throw std::runtime_error("Invalid unsigned32 socket was accepted");
    }
    std::cout << "Unsigned32 decimal/hex masks and strict rejection passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
