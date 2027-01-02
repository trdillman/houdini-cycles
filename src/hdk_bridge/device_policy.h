/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <string>
#include <vector>

namespace ccl::houdini {

enum class DirectDeviceType {
  CUDA,
  OPTIX,
  HIP,
  HIPRT,
  METAL,
  ONEAPI,
  CPU,
};

struct DirectDeviceSelection {
  DirectDeviceType type;
  std::string id;
};

struct AvailableDevice {
  DirectDeviceType type;
  std::string id;
  std::string description;
};

const char *direct_device_type_name(DirectDeviceType type);
DirectDeviceType direct_device_type_from_menu_index(int index);
AvailableDevice select_exact_device(const DirectDeviceSelection &requested,
                                    const std::vector<AvailableDevice> &available);

}  // namespace ccl::houdini
