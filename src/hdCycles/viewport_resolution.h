// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>

namespace HdCycles {

struct ViewportUploadLayout {
  bool valid = false;
  int width = 0;
  int height = 0;
  int effective_width = 0;
  int effective_height = 0;
  size_t storage_bytes = 0;
  bool NeedsUpscale() const { return effective_width != width || effective_height != height; }
};

inline ViewportUploadLayout MakeViewportUploadLayout(int width, int height,
                                                      int effective_width, int effective_height)
{
  if (width <= 0 || height <= 0 || effective_width <= 0 || effective_height <= 0 ||
      effective_width > width || effective_height > height ||
      size_t(width) > size_t(std::numeric_limits<std::ptrdiff_t>::max()) / size_t(height) / 8) {
    return {};
  }
  return {true, width, height, effective_width, effective_height, size_t(width) * size_t(height) * 8};
}

struct NavigationView {
  std::array<double, 16> world_to_view{};
  std::array<double, 16> projection{};
  int width = 0;
  int height = 0;
  bool operator==(const NavigationView &) const = default;
};

// Driven by Hydra camera/framing changes, not by sample progress or render time.
// Keeping IsReduced() unconverged ensures an idle frame restores full resolution.
class NavigationResolutionState {
 public:
  int Update(const NavigationView &view, uint64_t now_ms, int base_pixel_size,
             int navigation_pixel_size, uint64_t settle_ms = 200)
  {
    const int base = std::clamp(base_pixel_size, 1, 8);
    const int navigation = std::clamp(navigation_pixel_size, 1, 8);
    const bool valid = view.width > 0 && view.height > 0 &&
        std::all_of(view.world_to_view.begin(), view.world_to_view.end(),
                    [](double value) { return std::isfinite(value); }) &&
        std::all_of(view.projection.begin(), view.projection.end(),
                    [](double value) { return std::isfinite(value); });
    if (!valid) {
      initialized_ = reduced_ = false;
      return base;
    }
    if (!initialized_) {
      view_ = view;
      initialized_ = true;
      reduced_ = false;
      return base;
    }
    if (!(view == view_)) {
      view_ = view;
      last_change_ms_ = now_ms;
      reduced_ = navigation > base;
    }
    if (navigation <= base) reduced_ = false;
    if (reduced_) {
      if (now_ms < last_change_ms_) last_change_ms_ = now_ms;
      if (now_ms - last_change_ms_ >= settle_ms) reduced_ = false;
    }
    return reduced_ ? navigation : base;
  }
  bool IsReduced() const { return reduced_; }

 private:
  NavigationView view_;
  uint64_t last_change_ms_ = 0;
  bool initialized_ = false;
  bool reduced_ = false;
};

}  // namespace HdCycles
