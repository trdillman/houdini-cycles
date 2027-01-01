// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace ccl { class Device; }
namespace HdCycles {

struct ViewportHudState {
  std::string backend;
  int sample = 0;
  int max_samples = 0;
  double progress = 0.0;
  double elapsed_s = 0.0;
  std::string status_banner;
  uint64_t memory_bytes = 0;
  bool resident_memory_available = false;
  uint64_t process_resident_bytes = 0;
  std::string resident_memory_source;
  bool device_allocations_available = false;
  uint64_t device_allocation_bytes = 0;
  bool mapped_host_available = false;
  uint64_t mapped_host_bytes = 0;
  uint64_t tx_cache_hits = 0;
  uint64_t tx_cache_misses = 0;
  std::string active_aov;
};

// Backend allocations and process residency have different scopes. OS queries
// run asynchronously, so provider enumeration never stalls the viewport thread.
void PopulateViewportGpuMemory(ViewportHudState &state, ccl::Device *device);

inline constexpr int kViewportHudInset = 12;
inline constexpr int kViewportHudMinWidth = 320;
inline constexpr int kViewportHudMaxWidth = 600;

int GetViewportHudPercent(const ViewportHudState &state);
std::vector<std::string> FormatViewportHudLines(const ViewportHudState &state, int width_limit);

// Rows run top-to-bottom. Colors have straight alpha for compositing over beauty.
void RasterizeViewportHudRgba8(const std::vector<std::string> &lines,
                               int progress_percent,
                               int &out_w,
                               int &out_h,
                               std::vector<uint8_t> &out_rgba);

}  // namespace HdCycles
