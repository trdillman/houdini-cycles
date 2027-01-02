/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace ccl::houdini {

/* Observe the validated value extracted from an actual OP_Node. The reserved
 * trace-set bit is not an additional physical set, so rendered hit/miss alone
 * cannot establish that all 32 authored bits reached the snapshot unchanged. */
inline void TraceParsedClassicUintSocket(const char *operator_name,
                                        const char *node_name,
                                        const char *parameter_name,
                                        const std::uint32_t value)
{
  const char *enabled = std::getenv("HDCYCLES_CLASSIC_SOCKET_DIAGNOSTICS");
  if (!enabled || std::strcmp(enabled, "1") != 0) {
    return;
  }
  std::fprintf(stderr,
               "HDCYCLES_CLASSIC_SOCKET operator=%s node=%s parameter=%s "
               "type=uint value=%lu hex=%08lX\n",
               operator_name,
               node_name,
               parameter_name,
               static_cast<unsigned long>(value),
               static_cast<unsigned long>(value));
  std::fflush(stderr);
}

}  // namespace ccl::houdini
