// SPDX-License-Identifier: Apache-2.0
#include "viewport_hud.h"
#include <algorithm>
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
bool Has(const std::vector<std::string> &lines, const std::string &text)
{
  return std::any_of(lines.begin(), lines.end(), [&](const auto &line) {
    return line.find(text) != std::string::npos;
  });
}
}

int main()
{
  try {
    HdCycles::ViewportHudState state;
    state.backend = "OptiX";
    state.active_aov = "LPE: diffuse";
    state.memory_bytes = 8192 * 1024 * 1024ULL;
    auto lines = HdCycles::FormatViewportHudLines(state, 1200);
    Require(Has(lines, "PROCESS GPU RESIDENT UNAVAILABLE"), "Missing provider must not show zero residency");
    Require(!Has(lines, "OUT-OF-CORE MAPPED HOST 0.0"), "Missing backend must not show zero spill");
    state.device_allocations_available = true;
    state.device_allocation_bytes = 1024 * 1024 * 1024ULL;
    state.mapped_host_available = true;
    state.mapped_host_bytes = 256 * 1024 * 1024ULL;
    state.resident_memory_available = true;
    state.process_resident_bytes = 2048 * 1024 * 1024ULL;
    lines = HdCycles::FormatViewportHudLines(state, 1200);
    Require(Has(lines, "CYCLES GPU ALLOCATION 1024.0"), "Managed GPU allocation must have its own scope");
    Require(Has(lines, "OUT-OF-CORE MAPPED HOST 256.0"), "Mapped-host spill must remain separate");
    Require(Has(lines, "PROCESS GPU RESIDENT 2048.0"), "Process residency must not use allocator total");
    Require(Has(lines, "LPE: DIFFUSE"), "Active LPE badge must remain visible");
    state.mapped_host_available = false;
    lines = HdCycles::FormatViewportHudLines(state, 1200);
    Require(Has(lines, "OUT-OF-CORE MAPPED HOST UNAVAILABLE"), "Uncounted shared mappings need an explicit label");
    int width, height;
    std::vector<uint8_t> pixels;
    HdCycles::RasterizeViewportHudRgba8(lines, 50, width, height, pixels);
    Require(width > 0 && height > 0 && pixels.size() == size_t(width) * height * 4,
            "Extra telemetry rows must rasterize to a complete RGBA overlay");
    HdCycles::RasterizeViewportHudRgba8({"LPE_DIRECT"}, 0, width, height, pixels);
    for (int column = 0; column < 5; ++column) {
      const size_t offset = (size_t(12 + 6 * 2 + 1) * width +
                             12 + 3 * 12 + column * 2 + 1) * 4;
      Require(pixels[offset] == 240 && pixels[offset + 1] == 244 &&
                  pixels[offset + 2] == 250 && pixels[offset + 3] == 255,
              "LPE output names must draw the actual underscore glyph");
    }
    std::cout << "viewport_hud_tests: scoped GPU, host fallback, unavailable and LPE labels passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
