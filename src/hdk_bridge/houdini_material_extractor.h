/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "houdini/houdini_material_catalog.h"

class OP_Node;

namespace ccl::houdini {

/** Whether a /mat network opts into the TASK-223 catalog-backed graph path. */
bool has_houdini_cycles_material_output(const OP_Node &material_network);

/** Extract an evaluated connected Cycles /mat VOP graph with no USD/Hydra dependency. */
MaterialSnapshot extract_houdini_material_graph(OP_Node &material_network,
                                                const std::string &material_path,
                                                double time_seconds);

}  // namespace ccl::houdini
