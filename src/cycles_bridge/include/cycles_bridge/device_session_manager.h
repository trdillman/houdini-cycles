// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace houdini_cycles::bridge {

enum class DeviceBackend {
  OptiX,
  CUDA,
  HIP,
  Metal,
  CPU,
};

enum class DenoiserKind {
  None,
  OptiX,
  OIDN,
};

struct DeviceRequest {
  DeviceBackend backend = DeviceBackend::OptiX;
  std::string device_id;
  bool allow_cpu_fallback = false;
  uint64_t vram_ceiling_bytes = 0;  // 0 = unlimited / driver managed
  bool out_of_core_host_fallback = true;
};

struct SessionTelemetry {
  DeviceBackend active_backend = DeviceBackend::OptiX;
  std::string active_device_name;
  bool compiling_kernels = false;
  uint32_t current_samples = 0;
  uint32_t target_samples = 0;
  uint64_t vram_used_bytes = 0;
  uint64_t vram_peak_bytes = 0;
  std::string status_message;
};

struct DeviceValidationResult {
  bool ok = false;
  std::string error_message;
};

// Enforces strict GPU attribution (ported from upstream/cycles/src/houdini/device_policy.cpp):
// GPU requests never silently fall back to CPU unless allow_cpu_fallback is explicitly true.
DeviceValidationResult validate_device_request(
    const DeviceRequest &request,
    const std::vector<DeviceBackend> &available_backends);

std::string device_backend_name(DeviceBackend backend);
DeviceBackend parse_device_backend(const std::string &token, bool *ok = nullptr);

}  // namespace houdini_cycles::bridge
