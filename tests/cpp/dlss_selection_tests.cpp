/* SPDX-License-Identifier: Apache-2.0 */
#include "device/cpu/device.h"
#include "device/device.h"
#include "integrator/denoiser.h"
#include "session/display_driver.h"
#include "util/profiling.h"
#include "util/stats.h"

#include <iostream>
#include <stdexcept>

using namespace ccl;

static void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

int main()
{
  try {
    Stats stats;
    Profiler profiler;
    DeviceInfo info;
    info.type = DEVICE_CPU;
    info.id = "CPU";
    // Actual Cycles CPU devices only. No GPU enumeration, NGX or kernel execution.
    auto cpu = device_cpu_create(info, stats, profiler, true);
    auto fallback = device_cpu_create(info, stats, profiler, true);
    Require(!cpu->have_error(), "CPU device initialization failed");
    DenoiseParams requested;
    requested.use = true;
    requested.type = DENOISER_DLSS;
    requested.use_gpu = true;
    Device *selected = nullptr;
    const auto effective = get_effective_denoise_params(
        cpu.get(), fallback.get(), requested, GraphicsInteropDevice(), selected);
    Require(effective.type == DENOISER_DLSS, "Explicit DLSS silently became a different denoiser");
    Require(selected == cpu.get(), "CPU request acquired an unrequested device");
    Require(cpu->have_error() && cpu->error_message().find("Requested DLSS Ray Reconstruction is unsupported") != string::npos,
            "Unsupported DLSS did not report an ordinary native device error");
    auto create_cpu = device_cpu_create(info, stats, profiler, true);
    auto created = Denoiser::create(create_cpu.get(), fallback.get(), requested, GraphicsInteropDevice());
    Require(!created, "Unsupported DLSS created an OIDN or other substitute denoiser");
    Require(create_cpu->have_error(), "Direct factory rejection did not publish a device error");
    auto ordinary_cpu = device_cpu_create(info, stats, profiler, true);
    requested.type = DENOISER_OPTIX;
    const auto ordinary = get_effective_denoise_params(
        ordinary_cpu.get(), fallback.get(), requested, GraphicsInteropDevice(), selected);
    Require(ordinary.type == DENOISER_OPENIMAGEDENOISE && !ordinary.use_gpu && !ordinary_cpu->have_error(),
            "Existing spatial-denoiser CPU fallback changed");
    std::cout << "Explicit DLSS selection rejected on actual CPU without algorithm substitution\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
