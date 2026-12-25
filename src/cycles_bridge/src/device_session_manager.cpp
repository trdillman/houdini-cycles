// SPDX-License-Identifier: Apache-2.0
#include "cycles_bridge/device_session_manager.h"

#include <algorithm>
#include <cctype>

namespace houdini_cycles::bridge {

namespace {
std::string to_lower(std::string s) {
  std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return s;
}
}  // namespace

std::string device_backend_name(DeviceBackend backend) {
  switch (backend) {
    case DeviceBackend::OptiX: return "OPTIX";
    case DeviceBackend::CUDA: return "CUDA";
    case DeviceBackend::HIP: return "HIP";
    case DeviceBackend::Metal: return "METAL";
    case DeviceBackend::CPU: return "CPU";
  }
  return "UNKNOWN";
}

DeviceBackend parse_device_backend(const std::string &token, bool *ok) {
  const std::string lower = to_lower(token);
  if (ok) *ok = true;
  if (lower == "optix") return DeviceBackend::OptiX;
  if (lower == "cuda") return DeviceBackend::CUDA;
  if (lower == "hip") return DeviceBackend::HIP;
  if (lower == "metal") return DeviceBackend::Metal;
  if (lower == "cpu") return DeviceBackend::CPU;
  if (ok) *ok = false;
  return DeviceBackend::OptiX;
}

DeviceValidationResult validate_device_request(
    const DeviceRequest &request,
    const std::vector<DeviceBackend> &available_backends) {
  const bool found = std::find(available_backends.begin(),
                               available_backends.end(),
                               request.backend) != available_backends.end();
  if (found) {
    return {true, ""};
  }
  if (request.backend != DeviceBackend::CPU && request.allow_cpu_fallback) {
    const bool has_cpu = std::find(available_backends.begin(),
                                   available_backends.end(),
                                   DeviceBackend::CPU) != available_backends.end();
    if (has_cpu) {
      return {true, ""};
    }
  }
  return {
      false,
      "Requested Cycles device backend '" + device_backend_name(request.backend) +
          "' is unavailable; silent CPU fallback is disabled."};
}

}  // namespace houdini_cycles::bridge
