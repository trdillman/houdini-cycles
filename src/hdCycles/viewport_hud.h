// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "config.h"

#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

HDCYCLES_NAMESPACE_OPEN_SCOPE

struct ViewportHudState {
  bool enabled = true;
  std::string backend;
  int sample = 0;
  int max_samples = 0;
  double elapsed_s = 0.0;
  std::string status_banner;
  uint64_t vram_mb = 0;
};

class ViewportHudStore {
 public:
  void SetEnabled(bool enabled);
  bool IsEnabled() const;

  void Update(const ViewportHudState &state);
  ViewportHudState Snapshot() const;

 private:
  mutable std::mutex _mutex;
  ViewportHudState _state;
};

ViewportHudStore &GlobalViewportHudStore();

// Pure formatter returning corner status lines top-to-bottom.
std::vector<std::string> FormatViewportHudLines(const ViewportHudState &state);

// Rasterizes a lightweight alpha-blended RGBA8 corner HUD bar (top-left, 5x7 bitmap font).
// Out buffer size is out_w * out_h * 4 bytes.
void RasterizeViewportHudRgba8(const ViewportHudState &state,
                               int &out_w,
                               int &out_h,
                               std::vector<uint8_t> &out_rgba);

HDCYCLES_NAMESPACE_CLOSE_SCOPE
