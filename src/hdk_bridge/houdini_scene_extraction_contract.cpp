/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/houdini_scene_extraction_contract.h"

#include <cmath>
#include <stdexcept>

namespace ccl::houdini {

unsigned int resolve_houdini_object_visibility(const bool native_visible,
                                              const std::string &authored_visibility)
{
  if (authored_visibility != "" && authored_visibility != "inherited" &&
      authored_visibility != "invisible")
  {
    throw std::invalid_argument(
        "Direct Cycles Render Visibility must be inherited or invisible");
  }
  return native_visible && authored_visibility != "invisible" ? ~0u : 0u;
}

float resolve_houdini_point_radius(const std::optional<float> pscale,
                                   const std::optional<float> width)
{
  if (pscale) {
    if (!std::isfinite(*pscale) || *pscale <= 0.0f) {
      throw std::invalid_argument("Direct Cycles point pscale must be finite and positive");
    }
    return *pscale;
  }
  if (width) {
    if (!std::isfinite(*width) || *width <= 0.0f) {
      throw std::invalid_argument("Direct Cycles point width must be finite and positive");
    }
    return *width * 0.5f;
  }
  return DEFAULT_HOUDINI_POINT_RADIUS;
}

void require_static_transform_motion_endpoint_properties(
    const unsigned int center_visibility,
    const unsigned int endpoint_visibility,
    const std::string &center_material_fallback,
    const std::string &endpoint_material_fallback)
{
  if (endpoint_visibility != center_visibility) {
    throw std::invalid_argument(
        "Direct Cycles transform motion rejects time-varying source OBJ renderability");
  }
  if (endpoint_material_fallback != center_material_fallback) {
    throw std::invalid_argument(
        "Direct Cycles transform motion rejects time-varying source OBJ material fallback");
  }
}

}  // namespace ccl::houdini
