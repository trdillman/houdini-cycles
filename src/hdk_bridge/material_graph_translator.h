/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/scene_snapshot.h"

#include <memory>

namespace ccl {
class ShaderGraph;
}

namespace ccl::houdini {

std::unique_ptr<ShaderGraph> build_native_material_graph(const MaterialSnapshot &material);

}  // namespace ccl::houdini
