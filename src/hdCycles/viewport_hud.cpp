// SPDX-License-Identifier: Apache-2.0
#include "viewport_hud.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>

namespace HdCycles {

namespace {

constexpr int kTextScale = 2;
constexpr int kTextPadding = 12;
constexpr int kGlyphAdvance = 6 * kTextScale;
constexpr int kLineHeight = 18;

using Glyph = std::array<uint8_t, 7>;

constexpr Glyph kLetters[] = {
    {14, 17, 17, 31, 17, 17, 17}, {30, 17, 17, 30, 17, 17, 30}, // A B
    {14, 17, 16, 16, 16, 17, 14}, {30, 17, 17, 17, 17, 17, 30}, // C D
    {31, 16, 16, 30, 16, 16, 31}, {31, 16, 16, 30, 16, 16, 16}, // E F
    {14, 17, 16, 23, 17, 17, 15}, {17, 17, 17, 31, 17, 17, 17}, // G H
    {31, 4, 4, 4, 4, 4, 31},     {7, 2, 2, 2, 18, 18, 12},     // I J
    {17, 18, 20, 24, 20, 18, 17}, {16, 16, 16, 16, 16, 16, 31}, // K L
    {17, 27, 21, 21, 17, 17, 17}, {17, 25, 25, 21, 19, 19, 17}, // M N
    {14, 17, 17, 17, 17, 17, 14}, {30, 17, 17, 30, 16, 16, 16}, // O P
    {14, 17, 17, 17, 21, 18, 13}, {30, 17, 17, 30, 20, 18, 17}, // Q R
    {15, 16, 16, 14, 1, 1, 30},   {31, 4, 4, 4, 4, 4, 4},       // S T
    {17, 17, 17, 17, 17, 17, 14}, {17, 17, 17, 17, 17, 10, 4},  // U V
    {17, 17, 17, 21, 21, 21, 10}, {17, 17, 10, 4, 10, 17, 17},  // W X
    {17, 17, 10, 4, 4, 4, 4},     {31, 1, 2, 4, 8, 16, 31},     // Y Z
};

constexpr Glyph kDigits[] = {
    {14, 17, 19, 21, 25, 17, 14}, {4, 12, 4, 4, 4, 4, 14},    // 0 1
    {14, 17, 1, 2, 4, 8, 31},     {30, 1, 1, 14, 1, 1, 30},    // 2 3
    {2, 6, 10, 18, 31, 2, 2},     {31, 16, 16, 30, 1, 1, 30},  // 4 5
    {14, 16, 16, 30, 17, 17, 14}, {31, 1, 2, 4, 8, 8, 8},      // 6 7
    {14, 17, 17, 14, 17, 17, 14}, {14, 17, 17, 15, 1, 1, 14},  // 8 9
};

Glyph GetGlyph(const char value)
{
  if (value >= 'A' && value <= 'Z') {
    return kLetters[value - 'A'];
  }
  if (value >= '0' && value <= '9') {
    return kDigits[value - '0'];
  }
  switch (value) {
    case ' ': return {};
    case '.': return {0, 0, 0, 0, 0, 12, 12};
    case ':': return {0, 12, 12, 0, 12, 12, 0};
    case '/': return {1, 1, 2, 4, 8, 16, 16};
    case '-': return {0, 0, 0, 31, 0, 0, 0};
    case '_': return {0, 0, 0, 0, 0, 0, 31};
    case '%': return {17, 2, 4, 8, 17, 0, 0};
    case '|': return {4, 4, 4, 4, 4, 4, 4};
    case '(': return {2, 4, 8, 8, 8, 4, 2};
    case ')': return {8, 4, 2, 2, 2, 4, 8};
    default: return {14, 17, 1, 2, 4, 0, 4};
  }
}

}  // namespace

int GetViewportHudPercent(const ViewportHudState &state)
{
  return std::isfinite(state.progress) ?
             static_cast<int>(std::round(std::clamp(state.progress, 0.0, 1.0) * 100.0)) :
             0;
}

std::vector<std::string> FormatViewportHudLines(const ViewportHudState &state,
                                                 const int width_limit)
{
  std::vector<std::string> lines;
  const int maxChars = (width_limit - 2 * kTextPadding) / kGlyphAdvance;
  if (maxChars < 4) {
    return lines;
  }

  std::string header = "Cycles | " + state.backend;
  if (!state.active_aov.empty() && state.active_aov != "color") {
    header += " | AOV: " + state.active_aov;
  }
  lines.push_back(std::move(header));
  char buffer[128];
  std::snprintf(buffer, sizeof(buffer), "Sample %d/%d | %d%% | %.1fs",
                state.sample, state.max_samples, GetViewportHudPercent(state), state.elapsed_s);
  lines.emplace_back(buffer);
  if (!state.status_banner.empty()) {
    lines.push_back(state.status_banner);
  }
  std::snprintf(buffer, sizeof(buffer), "Cycles memory %.1f MiB",
                static_cast<double>(state.memory_bytes) / (1024 * 1024));
  lines.emplace_back(buffer);
  if (state.device_allocations_available) {
    std::snprintf(buffer, sizeof(buffer), "Cycles GPU allocation %.1f MiB",
                  static_cast<double>(state.device_allocation_bytes) / (1024 * 1024));
    lines.emplace_back(buffer);
  }
  if (state.mapped_host_available) {
    std::snprintf(buffer, sizeof(buffer), "Out-of-core mapped host %.1f MiB",
                  static_cast<double>(state.mapped_host_bytes) / (1024 * 1024));
    lines.emplace_back(buffer);
  }
  else if (state.device_allocations_available) {
    lines.emplace_back("Out-of-core mapped host unavailable");
  }
  if (state.resident_memory_available) {
    std::snprintf(buffer, sizeof(buffer), "Process GPU resident %.1f MiB",
                  static_cast<double>(state.process_resident_bytes) / (1024 * 1024));
    lines.emplace_back(buffer);
  }
  else {
    lines.emplace_back("Process GPU resident unavailable");
  }
  std::snprintf(buffer, sizeof(buffer), "Process TX cache %llu hit / %llu miss",
                static_cast<unsigned long long>(state.tx_cache_hits),
                static_cast<unsigned long long>(state.tx_cache_misses));
  lines.emplace_back(buffer);

  for (std::string &line : lines) {
    for (char &value : line) {
      if (value >= 'a' && value <= 'z') {
        value -= 'a' - 'A';
      }
    }
    if (line.size() > static_cast<size_t>(maxChars)) {
      line.resize(maxChars - 3);
      line += "...";
    }
  }
  return lines;
}

void RasterizeViewportHudRgba8(const std::vector<std::string> &lines,
                               const int progress_percent,
                               int &out_w,
                               int &out_h,
                               std::vector<uint8_t> &out_rgba)
{
  size_t maxChars = 0;
  for (const std::string &line : lines) {
    maxChars = std::max(maxChars, line.size());
  }
  out_w = 2 * kTextPadding + static_cast<int>(maxChars) * kGlyphAdvance;
  out_h = 2 * kTextPadding + static_cast<int>(lines.size()) * kLineHeight;
  out_rgba.resize(static_cast<size_t>(out_w) * out_h * 4);
  using Color = std::array<uint8_t, 4>;
  const auto pixel = [&](const int x, const int y, const Color &color) {
    const size_t offset = (static_cast<size_t>(y) * out_w + x) * 4;
    std::copy(color.begin(), color.end(), out_rgba.begin() + offset);
  };

  constexpr Color accent = {235, 100, 23, 240};
  constexpr Color background = {7, 8, 11, 223};
  constexpr Color text = {240, 244, 250, 255};
  for (int y = 0; y < out_h; ++y) {
    for (int x = 0; x < out_w; ++x) {
      pixel(x, y, x < 4 ? accent : background);
    }
  }

  const int barWidth = (out_w - 4) * std::clamp(progress_percent, 0, 100) / 100;
  for (int y = out_h - 4; y < out_h; ++y) {
    for (int x = 4; x < 4 + barWidth; ++x) {
      pixel(x, y, accent);
    }
  }
  for (size_t row = 0; row < lines.size(); ++row) {
    for (size_t column = 0; column < lines[row].size(); ++column) {
      const Glyph glyph = GetGlyph(lines[row][column]);
      const int x0 = kTextPadding + static_cast<int>(column) * kGlyphAdvance;
      const int y0 = kTextPadding + static_cast<int>(row) * kLineHeight;
      for (int y = 0; y < 7; ++y) {
        for (int x = 0; x < 5; ++x) {
          if (glyph[y] & (1 << (4 - x))) {
            for (int dy = 0; dy < kTextScale; ++dy) {
              for (int dx = 0; dx < kTextScale; ++dx) {
                pixel(x0 + x * kTextScale + dx, y0 + y * kTextScale + dy, text);
              }
            }
          }
        }
      }
    }
  }
}

}  // namespace HdCycles
