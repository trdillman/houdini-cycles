// SPDX-License-Identifier: Apache-2.0
#include "cycles_houdini/gpu_memory.h"
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
}

int main()
{
  try {
    using cycles_houdini::SumDrmResidentMemory;
    const std::string first = "drm-pdev: 0000:03:00.0\ndrm-client-id: 7\ndrm-resident-vram: 256 KiB\n";
    const std::string second = "drm-pdev: 0000:04:00.0\ndrm-client-id: 7\ndrm-resident-vram: 512 KiB\n";
    const auto deduplicated = SumDrmResidentMemory({first, first, second});
    Require(deduplicated.available && deduplicated.bytes == 768 * 1024,
            "DRM client IDs must be deduplicated per physical device");
    Require(!SumDrmResidentMemory({"drm-memory-vram: 999 KiB\n"}).available,
            "Allocated memory is not a resident-memory measurement");
    Require(!SumDrmResidentMemory({"drm-resident-vram: 256 KiB\n"}).available,
            "Unscoped client cannot be safely aggregated");
    Require(!SumDrmResidentMemory({first + "drm-resident-vram: -1 KiB\n"}).available,
            "Negative counters must fail closed");
    Require(!SumDrmResidentMemory({first + "drm-resident-vram: 18446744073709551615 MiB\n"}).available,
            "Counter overflow must fail closed");
    Require(!SumDrmResidentMemory({first + "drm-resident-vram: 1 widgets\n"}).available,
            "Unknown units must fail closed");
    const auto zero = SumDrmResidentMemory({"drm-pdev: 0000:03:00.0\ndrm-client-id: 7\ndrm-resident-vram: 0 B\n"});
    Require(zero.available && zero.bytes == 0, "Observed zero must remain distinct from unavailable");
    const auto live = cycles_houdini::QueryProcessGpuResidentMemory();
    Require(!live.available || !live.source.empty(), "Native measurements need a source");
    std::cout << "gpu_memory_tests: DRM scope/residency/overflow checks passed; native available="
              << live.available << " bytes=" << live.bytes << " source=" << live.source << '\n';
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
