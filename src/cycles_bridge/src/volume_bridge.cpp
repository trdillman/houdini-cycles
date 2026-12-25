// SPDX-License-Identifier: Apache-2.0
#include "cycles_bridge/volume_bridge.h"

namespace houdini_cycles::bridge {

bool validate_volume_spec(const VolumeObjectSpec &spec, std::string *error) {
  if (spec.prim_path.empty()) {
    if (error) *error = "VolumeObjectSpec requires non-empty prim_path.";
    return false;
  }
  if (spec.grids.empty()) {
    if (error) *error = "VolumeObjectSpec has no bound VDB grids: " + spec.prim_path;
    return false;
  }
  if (spec.step_rate <= 0.0f) {
    if (error) *error = "Volume step_rate must be > 0.";
    return false;
  }
  for (const auto &g : spec.grids) {
    if (g.grid_name.empty()) {
      if (error) *error = "VolumeGridBinding has empty grid_name.";
      return false;
    }
    if (!g.zero_copy_memory && g.file_path.empty()) {
      if (error) *error = "Non-memory VolumeGridBinding requires file_path for grid: " + g.grid_name;
      return false;
    }
  }
  return true;
}

bool has_velocity_grid(const VolumeObjectSpec &spec) {
  for (const auto &g : spec.grids) {
    if (g.is_velocity || g.grid_name == "vel" || g.grid_name == "velocity") {
      return true;
    }
  }
  return false;
}

}  // namespace houdini_cycles::bridge
