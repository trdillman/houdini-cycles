/* SPDX-License-Identifier: Apache-2.0 */
#include "device/cpu/device.h"
#include "device/device.h"
#include "integrator/denoiser.h"
#include "session/display_driver.h"
#include "util/profiling.h"
#include "util/progress.h"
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
    Require(!cpu->have_error(), "Invalid DLSS selection permanently poisoned the healthy CPU device");
#ifdef CCL_DENOISER_SELECTION_RECOVERY_VERSION
    Progress progress;
    Require(report_denoiser_selection_error(selected, requested, &progress), "Unsupported DLSS was not rejected");
    Require(progress.get_error() && progress.get_cancel() &&
            progress.get_error_message().find("Requested DLSS Ray Reconstruction is unsupported") != string::npos,
            "Unsupported DLSS did not report the specific normal Progress failure");
    Require(!recover_denoiser_selection_progress(cpu.get(), cpu.get(), requested, progress),
            "An unchanged unsupported DLSS selection cleared its error");
    requested.type = DENOISER_OPENIMAGEDENOISE;
    Require(recover_denoiser_selection_progress(cpu.get(), cpu.get(), requested, progress),
            "Correcting DLSS to OIDN could not retire the owned error");
    Require(!progress.get_error() && !progress.get_cancel() && !cpu->have_error(),
            "Corrected OIDN retained a settings error or poisoned device");
    const auto corrected = get_effective_denoise_params(
        cpu.get(), fallback.get(), requested, GraphicsInteropDevice(), selected);
    Require(selected == cpu.get() && corrected.type == DENOISER_OPENIMAGEDENOISE,
            "OIDN recovery replaced the original CPU device or algorithm");
    auto oidn = Denoiser::create(cpu.get(), fallback.get(), requested, GraphicsInteropDevice());
    Require(oidn && oidn->get_denoiser_device() == cpu.get(),
            "Corrected OIDN factory could not reuse the original CPU device");

    requested.type = DENOISER_DLSS;
    auto create_cpu = device_cpu_create(info, stats, profiler, true);
    auto created = Denoiser::create(create_cpu.get(), fallback.get(), requested, GraphicsInteropDevice());
    Require(!created, "Unsupported DLSS created an OIDN or other substitute denoiser");
    Require(!create_cpu->have_error(), "Direct factory rejection poisoned a reusable device");

    DeviceInfo multi_info;
    multi_info.type = DEVICE_MULTI;
    multi_info.multi_devices = {info, info};
    auto multi = Device::create(multi_info, stats, profiler, true);
    Require(!multi->have_error(), "Actual CPU MultiDevice initialization failed");
    const auto multi_effective = get_effective_denoise_params(
        multi.get(), fallback.get(), requested, GraphicsInteropDevice(), selected);
    Require(multi_effective.type == DENOISER_DLSS, "CPU MultiDevice silently substituted a denoiser");
    Require(!Denoiser::create(multi.get(), fallback.get(), requested, GraphicsInteropDevice()),
            "CPU MultiDevice lost its DLSS rejection through parent error aggregation");
    Require(!multi->have_error(), "Invalid settings poisoned the CPU MultiDevice");

    progress.set_error("Checkpoint restore failed: independent mismatch");
    report_denoiser_selection_error(cpu.get(), requested, &progress);
    requested.type = DENOISER_OPENIMAGEDENOISE;
    Require(!recover_denoiser_selection_progress(cpu.get(), cpu.get(), requested, progress) &&
            progress.get_error_message() == "Checkpoint restore failed: independent mismatch",
            "Denoiser recovery erased an unrelated checkpoint error");
    progress.reset();
    requested.type = DENOISER_DLSS;
    report_denoiser_selection_error(selected, requested, &progress);
    requested.use = false;
    Require(recover_denoiser_selection_progress(multi.get(), multi.get(), requested, progress),
            "Disabling denoising did not recover the healthy CPU MultiDevice");
    requested.use = true;
    progress.reset();
    requested.type = DENOISER_DLSS;
    report_denoiser_selection_error(cpu.get(), requested, &progress);
    progress.set_cancel("artist cancelled");
    requested.type = DENOISER_OPENIMAGEDENOISE;
    Require(!recover_denoiser_selection_progress(cpu.get(), cpu.get(), requested, progress) &&
            progress.get_cancel_message() == "artist cancelled", "Denoiser recovery erased artist cancellation");
    progress.reset();
    requested.type = DENOISER_DLSS;
    report_denoiser_selection_error(cpu.get(), requested, &progress);
    create_cpu->set_error("independent hardware failure");
    requested.type = DENOISER_OPENIMAGEDENOISE;
    Require(!recover_denoiser_selection_progress(cpu.get(), create_cpu.get(), requested, progress) &&
            create_cpu->have_error(), "Denoiser recovery erased a real device failure");
    auto ordinary_cpu = device_cpu_create(info, stats, profiler, true);
    requested.type = DENOISER_OPTIX;
    const auto ordinary = get_effective_denoise_params(
        ordinary_cpu.get(), fallback.get(), requested, GraphicsInteropDevice(), selected);
    Require(ordinary.type == DENOISER_OPENIMAGEDENOISE && !ordinary.use_gpu && !ordinary_cpu->have_error(),
            "Existing spatial-denoiser CPU fallback changed");
    std::cout << "Explicit DLSS rejected and corrected OIDN recovered on the same CPU; MultiDevice, hardware, checkpoint and artist cancellation preserved\n";
#else
    throw std::runtime_error("Native engine lacks owned denoiser-selection recovery");
#endif
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
