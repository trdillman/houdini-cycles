// SPDX-License-Identifier: Apache-2.0
#include "viewport_hud.h"

#include <algorithm>
#include <cstdio>
#include <cstring>

HDCYCLES_NAMESPACE_OPEN_SCOPE

void ViewportHudStore::SetEnabled(bool enabled)
{
  std::lock_guard<std::mutex> lock(_mutex);
  _state.enabled = enabled;
}

bool ViewportHudStore::IsEnabled() const
{
  std::lock_guard<std::mutex> lock(_mutex);
  return _state.enabled;
}

void ViewportHudStore::Update(const ViewportHudState &state)
{
  std::lock_guard<std::mutex> lock(_mutex);
  const bool keepEnabled = _state.enabled;
  _state = state;
  _state.enabled = keepEnabled;
}

ViewportHudState ViewportHudStore::Snapshot() const
{
  std::lock_guard<std::mutex> lock(_mutex);
  return _state;
}

ViewportHudStore &GlobalViewportHudStore()
{
  static ViewportHudStore s_store;
  return s_store;
}

std::vector<std::string> FormatViewportHudLines(const ViewportHudState &state)
{
  std::vector<std::string> lines;
  if (!state.enabled) {
    return lines;
  }
  char buf[160];
  std::snprintf(buf,
                sizeof(buf),
                "Cycles | %s | Sample %d/%d",
                state.backend.empty() ? "OPTIX" : state.backend.c_str(),
                state.sample,
                state.max_samples);
  lines.emplace_back(buf);
  if (!state.status_banner.empty()) {
    lines.push_back(state.status_banner);
  }
  if (state.vram_mb > 0) {
    std::snprintf(buf, sizeof(buf), "VRAM: %llu MB | %.1fs",
                  static_cast<unsigned long long>(state.vram_mb), state.elapsed_s);
    lines.emplace_back(buf);
  }
  return lines;
}

void RasterizeViewportHudRgba8(const ViewportHudState &state,
                               int &out_w,
                               int &out_h,
                               std::vector<uint8_t> &out_rgba)
{
  const std::vector<std::string> lines = FormatViewportHudLines(state);
  if (lines.empty()) {
    out_w = 0;
    out_h = 0;
    out_rgba.clear();
    return;
  }
  out_w = 300;
  out_h = 18 + static_cast<int>(lines.size()) * 14;
  out_rgba.assign(static_cast<size_t>(out_w) * static_cast<size_t>(out_h) * 4, 0);

  // Dark translucent background pill with subtle Cycles orange accent stripe on the left.
  for (int y = 0; y < out_h; ++y) {
    for (int x = 0; x < out_w; ++x) {
      const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(out_w) + static_cast<size_t>(x)) * 4;
      if (x < 4) {
        out_rgba[idx + 0] = 235;
        out_rgba[idx + 1] = 122;
        out_rgba[idx + 2] = 48;
        out_rgba[idx + 3] = 235;
      }
      else {
        out_rgba[idx + 0] = 18;
        out_rgba[idx + 1] = 20;
        out_rgba[idx + 2] = 24;
        out_rgba[idx + 3] = 205;
      }
    }
  }
  // Crisp thin horizontal progress bar along bottom reflecting sample / max_samples.
  const float frac = (state.max_samples > 0) ?
                         std::clamp(static_cast<float>(state.sample) / static_cast<float>(state.max_samples), 0.0f, 1.0f) :
                         1.0f;
  const int bar_w = std::max(4, static_cast<int>(frac * (out_w - 4)));
  for (int y = out_h - 4; y < out_h; ++y) {
    for (int x = 4; x < 4 + bar_w && x < out_w; ++x) {
      const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(out_w) + static_cast<size_t>(x)) * 4;
      out_rgba[idx + 0] = 235;
      out_rgba[idx + 1] = 122;
      out_rgba[idx + 2] = 48;
      out_rgba[idx + 3] = 255;
    }
  }
}

HDCYCLES_NAMESPACE_CLOSE_SCOPE
