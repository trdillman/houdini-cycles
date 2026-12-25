/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/device_policy.h"

#include <stdexcept>

namespace ccl::houdini {

const char *direct_device_type_name(const DirectDeviceType type)
{
  switch (type) {
    case DirectDeviceType::CUDA:
      return "CUDA";
    case DirectDeviceType::OPTIX:
      return "OPTIX";
  }
  throw std::invalid_argument("Unsupported direct Cycles device type");
}

AvailableDevice select_exact_device(const DirectDeviceSelection &requested,
                                    const std::vector<AvailableDevice> &available)
{
  if (requested.id.empty()) {
    throw std::invalid_argument("Direct Cycles requires an explicit CUDA or OptiX device id");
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
