/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "device_policy.h"

#include <stdexcept>

namespace ccl::houdini {

const char *direct_device_type_name(const DirectDeviceType type)
{
  switch (type) {
    case DirectDeviceType::CUDA:
      return "CUDA";
    case DirectDeviceType::OPTIX: return "OPTIX";
    case DirectDeviceType::HIP: return "HIP";
    case DirectDeviceType::HIPRT: return "HIPRT";
    case DirectDeviceType::METAL: return "METAL";
    case DirectDeviceType::ONEAPI: return "ONEAPI";
    case DirectDeviceType::CPU: return "CPU";
  }
  throw std::invalid_argument("Unsupported direct Cycles device type");
}

DirectDeviceType direct_device_type_from_menu_index(const int index)
{
  switch (index) {
    case 0: return DirectDeviceType::CUDA;
    case 1: return DirectDeviceType::OPTIX;
    case 2: return DirectDeviceType::HIP;
    case 3: return DirectDeviceType::HIPRT;
    case 4: return DirectDeviceType::METAL;
    case 5: return DirectDeviceType::ONEAPI;
    case 6: return DirectDeviceType::CPU;
    default: throw std::invalid_argument("Unsupported direct Cycles device menu index");
  }
}

AvailableDevice select_exact_device(const DirectDeviceSelection &requested,
                                    const std::vector<AvailableDevice> &available)
{
  if (requested.id.empty()) {
    throw std::invalid_argument("Direct Cycles requires an explicit device id");
  }

  for (const AvailableDevice &device : available) {
    if (device.type == requested.type && device.id == requested.id) {
      return device;
    }
  }

  throw std::invalid_argument(std::string("Requested direct Cycles ") +
                              direct_device_type_name(requested.type) + " device '" +
                              requested.id + "' is unavailable");
}

}  // namespace ccl::houdini
