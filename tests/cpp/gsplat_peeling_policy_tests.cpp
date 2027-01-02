// SPDX-License-Identifier: Apache-2.0
#include "gsplat_peeling_policy.h"

#include <iostream>

int main()
{
  std::string error;
  ccl::DeviceInfo device;
  for (const auto type : {ccl::DEVICE_CPU, ccl::DEVICE_OPTIX}) {
    device.type = type;
    if (!hdcycles::ValidateGsplatPeelingDevice(device, true, error)) return 1;
  }
  for (const auto type : {ccl::DEVICE_CUDA, ccl::DEVICE_HIP,
                          ccl::DEVICE_METAL, ccl::DEVICE_ONEAPI}) {
    for (const bool hardware : {false, true}) {
      device.type = type;
      device.use_hardware_raytracing = hardware;
      if (hdcycles::ValidateGsplatPeelingDevice(device, true, error) ||
          error.find("HDCYCLES_GSPLAT_PEEL_UNSUPPORTED") != 0) return 2;
    }
  }
  ccl::DeviceInfo cpu, optix;
  optix.type = ccl::DEVICE_OPTIX;
  device.type = ccl::DEVICE_MULTI;
  device.multi_devices = {cpu, optix};
  if (!hdcycles::ValidateGsplatPeelingDevice(device, true, error)) return 3;
  if (hdcycles::ValidateGsplatPeelingDevice(device, false, error)) return 6;
  ccl::DeviceInfo nested = device;
  nested.multi_devices[1].type = ccl::DEVICE_METAL;
  device.multi_devices.push_back(nested);
  if (hdcycles::ValidateGsplatPeelingDevice(device, true, error)) return 4;
  // Device::create selects MultiDevice from the children, including homogeneous
  // containers whose type is still CPU or OPTIX rather than DEVICE_MULTI.
  device.type = ccl::DEVICE_CPU;
  if (hdcycles::ValidateGsplatPeelingDevice(device, true, error)) return 7;
  device.type = ccl::DEVICE_OPTIX;
  device.multi_devices[2].type = ccl::DEVICE_CPU;
  if (hdcycles::ValidateGsplatPeelingDevice(device, true, error)) return 8;
  device.type = ccl::DEVICE_MULTI;
  device.multi_devices.clear();
  if (hdcycles::ValidateGsplatPeelingDevice(device, true, error)) return 5;
  device.type = ccl::DEVICE_CUDA;
  if (!hdcycles::ValidateGsplatPeelingDevice(device, false, error, true)) return 9;
  device.type = ccl::DEVICE_HIP;
  device.use_hardware_raytracing = false;
  if (!hdcycles::ValidateGsplatPeelingDevice(device, false, error, true)) return 10;
  device.use_hardware_raytracing = true;
  if (hdcycles::ValidateGsplatPeelingDevice(device, false, error, true)) return 11;
  device.type = ccl::DEVICE_CPU;
  if (!hdcycles::ValidateGsplatPeelingDevice(device, false, error, true)) return 12;
  for (const auto type : {ccl::DEVICE_METAL, ccl::DEVICE_ONEAPI}) {
    device.type = type;
    if (hdcycles::ValidateGsplatPeelingDevice(device, false, error, true)) return 13;
  }
  std::cout << "active device traversal policy passed\n";
}
