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
AvailableDevice select_exact_device(const DirectDeviceSelection &requested,
                                    const std::vector<AvailableDevice> &available);

}  // namespace ccl::houdini
