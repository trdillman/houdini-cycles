// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <string>
#include <vector>

namespace houdini_cycles::bridge {

struct VolumeGridBinding {
  std::string grid_name;      // e.g. "density", "temperature", "flame", "vel"
  std::string file_path;      // Optional disk VDB path (Solaris) or empty for in-memory OpenVDB
  bool is_velocity = false;
  bool zero_copy_memory = false;
};

struct VolumeObjectSpec {
  std::string prim_path;
  std::vector<VolumeGridBinding> grids;
  float step_rate = 1.0f;
  float clipping = 0.001f;
  float velocity_scale = 1.0f;
  bool heterogeneous = true;
};

bool validate_volume_spec(const VolumeObjectSpec &spec, std::string *error = nullptr);
bool has_velocity_grid(const VolumeObjectSpec &spec);

}  // namespace houdini_cycles::bridge
