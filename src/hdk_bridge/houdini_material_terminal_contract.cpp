/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/houdini_material_terminal_contract.h"

#include <stdexcept>

namespace ccl::houdini {
namespace {

bool has_connected_input(const HoudiniMaterialStructuralNode &node)
{
  for (const std::string &source : node.input_source_node_ids) {
    if (!source.empty()) {
      return true;
    }
  }
  return false;
}

const std::string &required_input_source(const HoudiniMaterialStructuralNode &node)
{
  if (node.input_source_node_ids.empty() || node.input_source_node_ids.front().empty()) {
    throw std::invalid_argument("Direct Cycles material structural terminal '" + node.node_id +
                                "' has no source on input 0");
  }
  for (size_t index = 1; index < node.input_source_node_ids.size(); ++index) {
    if (!node.input_source_node_ids[index].empty()) {
      throw std::invalid_argument("Direct Cycles material structural terminal '" + node.node_id +
                                  "' has unsupported additional input connections");
    }
  }
  return node.input_source_node_ids.front();
}

void require_unique(std::string *destination, const std::string &source, const char *terminal_name)
{
  if (!destination->empty()) {
    throw std::invalid_argument("Direct Cycles material has duplicate " +
                                std::string(terminal_name) + " structural terminals");
  }
  *destination = source;
}

}  // namespace

HoudiniMaterialTerminalContract resolve_houdini_material_terminal_contract(
    const std::vector<HoudiniMaterialStructuralNode> &nodes)
{
  HoudiniMaterialTerminalContract result;
  for (const HoudiniMaterialStructuralNode &node : nodes) {
    if (node.operator_type == "suboutput") {
      if (!has_connected_input(node)) {
        continue;
      }
      if (node.input_names.empty() || node.input_names.front() != "Closure" ||
          node.input_labels.empty() || node.input_labels.front() != "Surface")
      {
        throw std::invalid_argument("Direct Cycles material has an unsupported connected suboutput '" +
                                    node.node_id + "'");
      }
      const std::string &source = required_input_source(node);
      bool is_material_output = false;
      for (const HoudiniMaterialStructuralNode &candidate : nodes) {
        if (candidate.node_id == source &&
            candidate.operator_type == "cycles::material_output::1.0")
        {
          is_material_output = true;
          break;
        }
      }
      if (!is_material_output) {
        throw std::invalid_argument("Direct Cycles material Surface suboutput '" + node.node_id +
                                    "' is not connected from cycles::material_output::1.0");
      }
      require_unique(&result.surface_material_output_node_id, source, "surface");
      continue;
    }

    if (node.operator_type != "subnetconnector") {
      continue;
    }
    if (!has_connected_input(node)) {
      if (node.connector_kind == 1 &&
          (node.parm_name == "volume" || node.parm_name == "displacement"))
      {
        throw std::invalid_argument("Direct Cycles material declared " + node.parm_name +
                                    " subnetconnector terminal '" + node.node_id +
                                    "' has no source on input 0");
      }
      continue;
    }
    if (node.connector_kind != 1) {
      throw std::invalid_argument("Direct Cycles material connected subnetconnector '" + node.node_id +
                                  "' is not an output terminal");
    }
    const std::string &source = required_input_source(node);
    if (node.parm_name == "volume") {
      require_unique(&result.volume_terminal_node_id, node.node_id, "volume");
      require_unique(&result.volume_source_node_id, source, "volume");
    }
    else if (node.parm_name == "displacement") {
      require_unique(&result.displacement_terminal_node_id, node.node_id, "displacement");
      require_unique(&result.displacement_source_node_id, source, "displacement");
    }
    else {
      throw std::invalid_argument("Direct Cycles material connected subnetconnector '" + node.node_id +
                                  "' has unsupported terminal parameter '" + node.parm_name + "'");
    }
  }
  if (result.surface_material_output_node_id.empty() && result.volume_source_node_id.empty() &&
      result.displacement_source_node_id.empty())
  {
    throw std::invalid_argument("Direct Cycles material requires a connected Surface, Volume, or "
                                "Displacement structural terminal");
  }
  return result;
}

}  // namespace ccl::houdini
