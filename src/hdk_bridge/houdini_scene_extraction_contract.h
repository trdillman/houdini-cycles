/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <optional>
#include <string>

namespace ccl::houdini {

inline constexpr float DEFAULT_HOUDINI_POINT_RADIUS = 0.01f;

/**
 * Convert standard Houdini point sizing to the native renderer radius.
 *
 * pscale is already a radius and wins when authored. Otherwise width is a
 * diameter and is halved. With neither attribute the explicit small default
 * keeps point-only details visible without inventing a mesh interpretation.
 */
float resolve_houdini_point_radius(std::optional<float> pscale,
                                   std::optional<float> width);

/** Authored visibility may hide an OBJ, but never override native disabled flags. */
unsigned int resolve_houdini_object_visibility(bool native_visible,
                                              const std::string &authored_visibility);

void require_static_transform_motion_endpoint_properties(
    unsigned int center_visibility,
    unsigned int endpoint_visibility,
    const std::string &center_material_fallback,
    const std::string &endpoint_material_fallback);

}  // namespace ccl::houdini
