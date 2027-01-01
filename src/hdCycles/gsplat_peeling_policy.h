// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "device/device.h"

#include <string>

namespace hdcycles {

// Check the actual session device, including every selected multi-device leaf.
// A token selected in an HDA does not establish which traversal the device uses.
inline bool ValidateGsplatPeelingDevice(const ccl::DeviceInfo &device,
                                       bool cpuEmbree, std::string &error)
{
  if (device.type == ccl::DEVICE_MULTI) {
    if (!device.multi_devices.empty()) {
      for (const auto &child : device.multi_devices) {
        if (!ValidateGsplatPeelingDevice(child, cpuEmbree, error)) return false;
      }
      return true;
    }
  }
  else if ((device.type == ccl::DEVICE_CPU && cpuEmbree) || device.type == ccl::DEVICE_OPTIX) {
    return true;
  }
  error = "HDCYCLES_GSPLAT_PEEL_UNSUPPORTED: depth peeling has no verified traversal for " +
          device.description + " (" + device.id + "). Select a supported device or disable depth peeling.";
  return false;
}

}  // namespace hdcycles
