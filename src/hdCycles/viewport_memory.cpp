// SPDX-License-Identifier: Apache-2.0
#include "viewport_hud.h"
#include "cycles_houdini/gpu_memory.h"
#include "device/device.h"

#include <chrono>
#include <future>
#include <mutex>

namespace HdCycles {

void PopulateViewportGpuMemory(ViewportHudState &state, ccl::Device *device)
{
  state.device_allocations_available = false;
  state.device_allocation_bytes = 0;
  state.mapped_host_available = false;
  state.mapped_host_bytes = 0;
  state.resident_memory_available = false;
  state.process_resident_bytes = 0;
  state.resident_memory_source.clear();
#ifdef CCL_DEVICE_MEMORY_STATISTICS_VERSION
  if (device) {
    const auto statistics = device->get_memory_statistics();
    state.device_allocations_available = statistics.available;
    state.device_allocation_bytes = statistics.device_allocation_bytes;
    state.mapped_host_available = statistics.mapped_host_available;
    state.mapped_host_bytes = statistics.mapped_host_bytes;
  }
#endif
  using Clock = std::chrono::steady_clock;
  static std::mutex mutex;
  static std::future<cycles_houdini::ProcessGpuResidentMemory> pending;
  static cycles_houdini::ProcessGpuResidentMemory resident;
  static auto refreshed = Clock::time_point::min();
  const std::lock_guard<std::mutex> lock(mutex);
  if (pending.valid() && pending.wait_for(std::chrono::seconds(0)) == std::future_status::ready) {
    try { resident = pending.get(); }
    catch (...) { resident = {}; }
    refreshed = Clock::now();
  }
  // Stale samples never appear as a fresh zero, including provider failures.
  if (refreshed != Clock::time_point::min() && Clock::now() - refreshed < std::chrono::seconds(2)) {
    state.resident_memory_available = resident.available;
    state.process_resident_bytes = resident.bytes;
    state.resident_memory_source = resident.source;
  }
  if (!pending.valid() && (refreshed == Clock::time_point::min() ||
                           Clock::now() - refreshed >= std::chrono::seconds(1))) {
    try {
      pending = std::async(std::launch::async, cycles_houdini::QueryProcessGpuResidentMemory);
    }
    catch (...) { refreshed = Clock::now(); resident = {}; }
  }
}

}  // namespace HdCycles
