// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace cycles_houdini {

struct ProcessGpuResidentMemory {
  bool available = false;
  uint64_t bytes = 0;
  std::string source;
};

// All adapters in this process, including allocations from other Houdini
// delegates. This is separate from Cycles' managed allocation statistics.
ProcessGpuResidentMemory QueryProcessGpuResidentMemory();

// /proc/self/fdinfo records. Only resident VRAM counters qualify; allocated
// drm-memory-vram is deliberately not relabelled as resident memory.
ProcessGpuResidentMemory SumDrmResidentMemory(const std::vector<std::string> &records);

}  // namespace cycles_houdini
