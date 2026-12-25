/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/material_graph_contract.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <unordered_set>

namespace ccl::houdini {

bool is_cycles_operator_type(const std::string &operator_type)
{
  return operator_type.rfind("cycles::", 0) == 0;
}

bool is_supported_principled_surface_node_type(const std::string &operator_type)
{
  return operator_type == SUPPORTED_PRINCIPLED_SURFACE_NODE_TYPE;
}

bool is_standard_environment_light_node_type(const std::string &operator_type)
{
  return operator_type == "envlight" || operator_type.rfind("envlight::", 0) == 0;
}

std::string resolve_direct_light_facade_child(const std::string &operator_type,
                                              const std::string &light_mode,
                                              const bool environment_role)
{
  if (operator_type != SUPPORTED_DIRECT_LIGHT_FACADE_TYPE) {
    return {};
  }

  static const std::unordered_set<std::string> supported_modes = {
      "point", "sphere", "area", "distant", "spot", "dome"};
  if (supported_modes.find(light_mode) == supported_modes.end()) {
    throw std::invalid_argument("Direct Cycles Light has invalid Light Type '" + light_mode + "'");
  }
  if (environment_role && light_mode != "dome") {
    throw std::invalid_argument(
        "Direct Cycles Environment requires a Cycles Light set to Dome");
  }
  if (!environment_role && light_mode == "dome") {
    throw std::invalid_argument(
        "Direct Cycles finite light list cannot contain a Cycles Light set to Dome");
  }
  return environment_role ? "cycles_environment_source" : "cycles_light_source";
}

MaterialSnapshot make_bounded_principled_material(const std::string &material_path,
                                                  const std::string &operator_type,
                                                  const bool has_connected_inputs,
                                                  const Float3 &base_color,
                                                  const float metallic,
                                                  const float roughness)
{
  if (!is_supported_principled_surface_node_type(operator_type)) {
    throw std::invalid_argument(
        "Direct Cycles TASK-222 requires one cycles::principled_surface::1.0 node in the "
        "selected /mat material");
  }
  if (has_connected_inputs) {
    throw std::invalid_argument(
        "Direct Cycles TASK-222 supports only unconnected Principled Surface values; "
        "connected /mat graph translation is TASK-223");
  }

  MaterialSnapshot material{material_path, "cycles_principled_bsdf"};
  material.base_color = base_color;
  material.metallic = metallic;
  material.roughness = roughness;
  return material;
}

MaterialSnapshot make_direct_default_material()
{
  return MaterialSnapshot{DIRECT_DEFAULT_MATERIAL_PATH, "cycles_principled_bsdf"};
}

std::string default_material_notice(const std::vector<std::string> &source_paths,
                                    const size_t max_listed)
{
  if (source_paths.empty()) {
    return {};
  }
  const size_t count = source_paths.size();
  std::string notice = "Default grey used for " + std::to_string(count) +
                       (count == 1 ? " non-Cycles material: " : " non-Cycles materials: ");
  const size_t listed = std::min(count, std::max<size_t>(max_listed, 1));
  for (size_t index = 0; index < listed; ++index) {
    if (index > 0) {
      notice += index + 1 == listed && listed == count ? " and " : ", ";
    }
    notice += source_paths[index];
  }
  if (listed < count) {
    notice += " and " + std::to_string(count - listed) + " more";
  }
  return notice;
}

std::string scene_material_notice(const std::vector<std::string> &default_sources,
                                  const std::vector<std::string> &volume_field_notices,
                                  const size_t max_listed)
{
  std::string notice = default_material_notice(default_sources, max_listed);
  const size_t count = volume_field_notices.size();
  const size_t listed = std::min(count, std::max<size_t>(max_listed, 1));
  for (size_t index = 0; index < listed; ++index) {
    if (!notice.empty()) {
      notice += " | ";
    }
    notice += volume_field_notices[index];
  }
  if (listed < count) {
    notice += " | " + std::to_string(count - listed) + " more missing volume fields";
  }
  return notice;
}

EnvironmentSnapshot make_environment_from_obj_light(const std::string &light_path,
                                                    const Float3 &color,
                                                    const float intensity,
                                                    const float exposure)
{
  if (!std::isfinite(intensity) || !std::isfinite(exposure)) {
    throw std::invalid_argument("Direct Cycles environment intensity and exposure must be finite");
  }
  EnvironmentSnapshot environment{light_path};
  environment.color = color;
  environment.strength = intensity * std::exp2(exposure);
  return environment;
}

}  // namespace ccl::houdini
