/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/scene_snapshot.h"

#include <cstddef>
#include <string>
#include <vector>

namespace ccl::houdini {

constexpr const char *SUPPORTED_PRINCIPLED_SURFACE_NODE_TYPE = "cycles::principled_surface::1.0";
constexpr const char *SUPPORTED_DIRECT_LIGHT_FACADE_TYPE = "cycles::light::1.0";
/* The one material that every non-Cycles or missing material assignment renders with, as
 * Mantra, Karma, Redshift and Octane substitute their own default. A Houdini node name cannot
 * hold '<' or a space, so this path never names a real /mat node. */
constexpr const char *DIRECT_DEFAULT_MATERIAL_PATH = "/mat/<cycles default grey>";

bool is_cycles_operator_type(const std::string &operator_type);
bool is_supported_principled_surface_node_type(const std::string &operator_type);
bool is_standard_environment_light_node_type(const std::string &operator_type);
std::string resolve_direct_light_facade_child(const std::string &operator_type,
                                              const std::string &light_mode,
                                              bool environment_role);

MaterialSnapshot make_bounded_principled_material(const std::string &material_path,
                                                  const std::string &operator_type,
                                                  bool has_connected_inputs,
                                                  const Float3 &base_color,
                                                  float metallic,
                                                  float roughness);

/* The neutral grey the default material renders: the MaterialSnapshot defaults. */
MaterialSnapshot make_direct_default_material();

/* One line naming the materials that rendered with the default grey, or "" when none did.
 * `max_listed` caps the names for the viewport status; the node warning lists them all. */
std::string default_material_notice(const std::vector<std::string> &source_paths,
                                    size_t max_listed);

/* The default-material notice followed by each missing volume field notice, " | " separated,
 * or "" when there is neither. `max_listed` caps each list. */
std::string scene_material_notice(const std::vector<std::string> &default_sources,
                                  const std::vector<std::string> &volume_field_notices,
                                  size_t max_listed);

EnvironmentSnapshot make_environment_from_obj_light(const std::string &light_path,
                                                    const Float3 &color,
                                                    float intensity,
                                                    float exposure);

}  // namespace ccl::houdini
