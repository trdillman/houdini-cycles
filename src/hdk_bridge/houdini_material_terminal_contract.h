/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include <string>
#include <vector>

namespace ccl::houdini {

struct HoudiniMaterialStructuralNode {
  std::string node_id;
  std::string operator_type;
  std::vector<std::string> input_names;
  std::vector<std::string> input_labels;
  std::vector<std::string> input_source_node_ids;
  int connector_kind = -1;
  std::string parm_name;
};

struct HoudiniMaterialTerminalContract {
  std::string surface_material_output_node_id;
  std::string volume_terminal_node_id;
  std::string volume_source_node_id;
  std::string displacement_terminal_node_id;
  std::string displacement_source_node_id;
};

/** Validates the H20.5 structural terminal nodes without requiring a Houdini process. */
HoudiniMaterialTerminalContract resolve_houdini_material_terminal_contract(
    const std::vector<HoudiniMaterialStructuralNode> &nodes);

}  // namespace ccl::houdini
