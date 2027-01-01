/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/houdini_material_extractor.h"
#include "houdini/houdini_material_terminal_contract.h"

#include "../hdCycles/cycles_node_catalog_generated.h"
#include "../hdCycles/uint_socket_value.h"
#include "classic_socket_diagnostics.h"

#include <OP/OP_Node.h>
#include <OP/OP_Operator.h>
#include <PRM/PRM_Parm.h>
#include <PRM/PRM_RampUtils.h>
#include <UT/UT_Ramp.h>
#include <UT/UT_String.h>

#include <functional>
#include <stdexcept>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace ccl::houdini {
namespace {

constexpr std::string_view kMaterialOutputOperator = "cycles::material_output::1.0";

std::string node_operator_type(const OP_Node &node)
{
  if (!node.getOperator()) {
    throw std::invalid_argument("Direct Cycles material graph has a node without an operator");
  }
  return node.getOperator()->getName().toStdString();
}

std::string node_id(const OP_Node &node)
{
  return node.getName().toStdString();
}

std::string connector_name(const OP_Node &node,
                           const unsigned int index,
                           const bool input,
                           const std::string &role)
{
  UT_String name;
  if (input) {
    node.getInputName(name, int(index));
  }
  else {
    node.getOutputName(name, int(index));
  }
  if (name.length() == 0) {
    throw std::invalid_argument("Direct Cycles material " + role + " connector on node '" +
                                node_id(node) + "' has no authoring identity");
  }
  return name.toStdString();
}

enum class MaterialTerminalKind {
  Surface,
  Volume,
  Displacement,
};

bool terminal_socket_is_compatible(const MaterialCatalogSocket &socket,
                                   const MaterialTerminalKind expected_kind)
{
  if (expected_kind == MaterialTerminalKind::Displacement) {
    return socket.authorable && socket.value_type == MaterialValueType::Vector;
  }
  return socket.connection_only && socket.catalog_type == "closure";
}

std::string connector_label(const OP_Node &node, const unsigned int index)
{
  const char *label = node.inputLabel(index);
  return label ? std::string(label) : std::string();
}

HoudiniMaterialStructuralNode structural_node(const OP_Node &node, const double time_seconds)
{
  HoudiniMaterialStructuralNode result;
  result.node_id = node_id(node);
  result.operator_type = node_operator_type(node);
  for (unsigned int index = 0; index < node.nInputs(); ++index) {
    result.input_names.push_back(connector_name(node, index, true, "structural input"));
    result.input_labels.push_back(connector_label(node, index));
    const OP_Node *source = node.getInput(index);
    result.input_source_node_ids.push_back(source ? node_id(*source) : std::string());
  }
  if (result.operator_type == "subnetconnector") {
    if (!node.getParmPtr("connectorkind") || !node.getParmPtr("parmname")) {
      throw std::invalid_argument("Direct Cycles material subnetconnector '" + result.node_id +
                                  "' does not expose connectorkind and parmname");
    }
    result.connector_kind = int(node.evalInt("connectorkind", 0, time_seconds));
    UT_String parm_name;
    node.evalString(parm_name, "parmname", 0, time_seconds);
    result.parm_name = parm_name.toStdString();
  }
  return result;
}

MaterialValue evaluate_unconnected_value(const OP_Node &node,
                                         const MaterialCatalogSocket &socket,
                                         const double time_seconds)
{
  if (!socket.authorable) {
    throw std::invalid_argument("Direct Cycles material input '" + socket.label + "' on node '" +
                                node_id(node) + "' has catalog type '" + socket.catalog_type +
                                "' that cannot be represented in the material IR");
  }
  if (!node.getParmPtr(socket.authoring_name.c_str())) {
    throw std::invalid_argument("Direct Cycles material node '" + node_id(node) + "' cannot "
                                "resolve catalog authoring parameter '" + socket.authoring_name +
                                "' (" + socket.label + ")");
  }
  switch (socket.value_type) {
    case MaterialValueType::Boolean:
      return bool(node.evalInt(socket.authoring_name.c_str(), 0, time_seconds) != 0);
    case MaterialValueType::Integer:
      return int(node.evalInt(socket.authoring_name.c_str(), 0, time_seconds));
    case MaterialValueType::UnsignedInteger: {
      UT_String value;
      node.evalString(value, socket.authoring_name.c_str(), 0, time_seconds);
      const std::uint32_t parsed = hdcycles::ParseUint32Socket(value.toStdString());
      TraceParsedClassicUintSocket(node_operator_type(node).c_str(),
                                   node_id(node).c_str(),
                                   socket.authoring_name.c_str(),
                                   parsed);
      return parsed;
    }
    case MaterialValueType::IntegerArray: {
      const int count = int(node.evalInt(socket.authoring_name.c_str(), 0, time_seconds));
      if (count < 0) throw std::invalid_argument("Direct Cycles integer array has a negative length");
      std::vector<int> values;
      values.reserve(size_t(count));
      // Generated shader HDAs use a one-based multiparm named <socket>_item#.
      for (int index = 0; index < count; ++index) {
        const std::string item = socket.authoring_name + "_item" + std::to_string(index + 1);
        if (!node.getParmPtr(item.c_str())) {
          throw std::invalid_argument("Direct Cycles integer array item is missing: " + item);
        }
        values.push_back(int(node.evalInt(item.c_str(), 0, time_seconds)));
      }
      return values;
    }
    case MaterialValueType::Transform: {
      if (node.getParmPtr(socket.authoring_name.c_str())->getVectorSize() != 16) {
        throw std::invalid_argument("Direct Cycles material transform requires 16 row-major Houdini values");
      }
      TransformSnapshot value;
      for (int index = 0; index < 16; ++index) {
        value.matrix[size_t(index)] = float(node.evalFloat(socket.authoring_name.c_str(), index, time_seconds));
      }
      return value;
    }
    case MaterialValueType::Float:
      return float(node.evalFloat(socket.authoring_name.c_str(), 0, time_seconds));
    case MaterialValueType::Color:
    case MaterialValueType::Vector:
      return Float3{float(node.evalFloat(socket.authoring_name.c_str(), 0, time_seconds)),
                    float(node.evalFloat(socket.authoring_name.c_str(), 1, time_seconds)),
                    float(node.evalFloat(socket.authoring_name.c_str(), 2, time_seconds))};
    case MaterialValueType::String:
    case MaterialValueType::EnumToken: {
      UT_String value;
      node.evalString(value, socket.authoring_name.c_str(), 0, time_seconds);
      return value.toStdString();
    }
    case MaterialValueType::FloatArray:
    case MaterialValueType::ColorArray:
    case MaterialValueType::VectorArray: {
      const PRM_Parm *parm = node.getParmPtr(socket.authoring_name.c_str());
      if (!parm->isRampType()) {
        throw std::invalid_argument("Direct Cycles material input '" + socket.label +
                                    "' on node '" + node_id(node) + "' is not a ramp parameter");
      }
      /* Houdini evaluates its own interpolation (constant, linear, spline) at each sample, so
       * Cycles only interpolates linearly between table entries. */
      UT_Ramp ramp;
      PRM_RampUtils::updateRampFromMultiParm(time_seconds, *parm, &ramp);
      ramp.ensureRampIsBuilt();
      std::vector<float> scalars;
      std::vector<Float3> colors;
      for (size_t index = 0; index < MATERIAL_RAMP_SAMPLES; ++index) {
        float values[4] = {0.0f, 0.0f, 0.0f, 0.0f};
        ramp.rampLookup(fpreal(index) / fpreal(MATERIAL_RAMP_SAMPLES - 1), values);
        scalars.push_back(values[0]);
        colors.push_back({values[0], values[1], values[2]});
      }
      if (socket.value_type == MaterialValueType::FloatArray) {
        return scalars;
      }
      return colors;
    }
  }
  throw std::invalid_argument("Direct Cycles material catalog socket has no evaluation rule");
}

void validate_acyclic_graph(const MaterialGraphSnapshot &graph)
{
  std::unordered_map<std::string, std::vector<std::string>> adjacency;
  for (const MaterialEdgeSnapshot &edge : graph.edges) {
    adjacency[edge.source_node_id].push_back(edge.target_node_id);
  }
  std::unordered_set<std::string> visiting;
  std::unordered_set<std::string> visited;
  std::function<void(const std::string &)> visit = [&](const std::string &node) {
    if (visiting.count(node)) {
      throw std::invalid_argument("Direct Cycles material graph contains a cycle at node '" + node +
                                  "'");
    }
    if (!visited.insert(node).second) {
      return;
    }
    visiting.insert(node);
    for (const std::string &target : adjacency[node]) {
      visit(target);
    }
    visiting.erase(node);
  };
  for (const MaterialNodeSnapshot &node : graph.nodes) {
    visit(node.node_id);
  }
}

}  // namespace

bool has_houdini_cycles_material_output(const OP_Node &material_network)
{
  for (int index = 0; index < material_network.getNchildren(); ++index) {
    const OP_Node *child = material_network.getChild(index);
    if (child && child->getOperator() && node_operator_type(*child) == kMaterialOutputOperator) {
      return true;
    }
  }
  return false;
}

MaterialSnapshot extract_houdini_material_graph(OP_Node &material_network,
                                                const std::string &material_path,
                                                const double time_seconds)
{
  if (material_path.empty() || material_path.rfind("/mat/", 0) != 0) {
    throw std::invalid_argument("Direct Cycles catalog material graph requires a /mat source path");
  }

  std::unordered_map<std::string, OP_Node *> children_by_id;
  std::vector<HoudiniMaterialStructuralNode> structural_nodes;
  for (int index = 0; index < material_network.getNchildren(); ++index) {
    OP_Node *child = material_network.getChild(index);
    if (!child) {
      continue;
    }
    if (!children_by_id.emplace(node_id(*child), child).second) {
      throw std::invalid_argument("Direct Cycles material has duplicate child node ID '" +
                                  node_id(*child) + "'");
    }
    structural_nodes.push_back(structural_node(*child, time_seconds));
  }
  const HoudiniMaterialTerminalContract terminals =
      resolve_houdini_material_terminal_contract(structural_nodes);

  MaterialGraphSnapshot graph;
  graph.source_path = material_path;
  graph.catalog_hash = hdcycles_catalog::kCatalogSha256;
  graph.renderer_identity = hdcycles_catalog::kCyclesCommit;
  std::unordered_map<const OP_Node *, const MaterialCatalogNode *> catalog_nodes;
  std::unordered_set<const OP_Node *> visiting;
  std::unordered_set<const OP_Node *> visited;
  std::function<void(OP_Node *)> visit = [&](OP_Node *node) {
    if (!node) {
      throw std::invalid_argument("Direct Cycles material graph has a null rendered input node");
    }
    if (visiting.count(node)) {
      throw std::invalid_argument("Direct Cycles material graph contains a cycle at node '" +
                                  node_id(*node) + "'");
    }
    if (!visited.insert(node).second) {
      return;
    }
    visiting.insert(node);
    const MaterialCatalogNode *catalog_node = nullptr;
    try {
      catalog_node = &require_cycles_material_catalog_node(node_operator_type(*node));
    }
    catch (const std::invalid_argument &error) {
      throw std::invalid_argument("Direct Cycles material '" + material_path +
                                  "' has helper or non-Cycles node '" + node_id(*node) +
                                  "' on a rendered input path: " + error.what());
    }
    catalog_nodes.emplace(node, catalog_node);
    MaterialNodeSnapshot snapshot_node;
    snapshot_node.node_id = node_id(*node);
    snapshot_node.operator_type = catalog_node->operator_type;
    snapshot_node.cycles_node_type = catalog_node->runtime_type;

    std::unordered_set<std::string> connector_inputs;
    for (unsigned int index = 0; index < node->nInputs(); ++index) {
      const std::string input_name = connector_name(*node, index, true, "input");
      const MaterialCatalogSocket &socket = require_cycles_material_catalog_socket(
          *catalog_node, input_name, MaterialCatalogSocketDirection::Input);
      if (!connector_inputs.insert(socket.authoring_name).second) {
        throw std::invalid_argument("Direct Cycles material node '" + node_id(*node) +
                                    "' has duplicate authoring connector '" + input_name + "'");
      }
      if (node->getInput(index)) {
        if (!socket.linkable) {
          throw std::invalid_argument("Direct Cycles material input '" + socket.label + "' on node '" +
                                      node_id(*node) + "' is not linkable in the generated catalog");
        }
        if (!socket.authorable && !socket.connection_only) {
          throw std::invalid_argument("Direct Cycles material input '" + socket.label + "' on node '" +
                                      node_id(*node) + "' has catalog type '" + socket.catalog_type +
                                      "' that cannot be represented in the material IR");
        }
        OP_Node *source = node->getInput(index);
        visit(source);
        const int output_index = source->whichOutputIs(node, int(index));
        if (output_index < 0) {
          throw std::invalid_argument("Direct Cycles material input '" + socket.label + "' on node '" +
                                      node_id(*node) + "' has an unresolved source output");
        }
        const MaterialCatalogSocket &source_socket = require_cycles_material_catalog_socket(
            *catalog_nodes.at(source),
            connector_name(*source, unsigned(output_index), false, "source output"),
            MaterialCatalogSocketDirection::Output);
        if (!source_socket.linkable) {
          throw std::invalid_argument("Direct Cycles material output '" + source_socket.label + "' on node '" +
                                      node_id(*source) + "' is not linkable in the generated catalog");
        }
        graph.edges.push_back(
            {node_id(*source), source_socket.label, node_id(*node), socket.label});
      }
      else if (socket.authorable) {
        snapshot_node.inputs.push_back(make_catalog_material_input(
            *catalog_node, socket.authoring_name, evaluate_unconnected_value(*node, socket, time_seconds)));
      }
    }
    for (const MaterialCatalogSocket &socket : catalog_node->sockets) {
      if (socket.direction == MaterialCatalogSocketDirection::Input && socket.authorable &&
          !connector_inputs.count(socket.authoring_name))
      {
        snapshot_node.inputs.push_back(make_catalog_material_input(
            *catalog_node, socket.authoring_name, evaluate_unconnected_value(*node, socket, time_seconds)));
      }
    }
    graph.nodes.push_back(std::move(snapshot_node));
    visiting.erase(node);
  };
  const auto child = [&](const std::string &node_name) -> OP_Node * {
    const auto found = children_by_id.find(node_name);
    if (found == children_by_id.end()) {
      throw std::invalid_argument("Direct Cycles material terminal references missing child node '" +
                                  node_name + "'");
    }
    return found->second;
  };
  const auto source_socket_for_connection = [&](OP_Node &source,
                                                OP_Node &target,
                                                const int target_input,
                                                const char *role) -> const MaterialCatalogSocket & {
    visit(&source);
    const int output_index = source.whichOutputIs(&target, target_input);
    if (output_index < 0) {
      throw std::invalid_argument("Direct Cycles material " + std::string(role) +
                                  " has an unresolved source output");
    }
    const MaterialCatalogSocket &socket = require_cycles_material_catalog_socket(
        *catalog_nodes.at(&source),
        connector_name(source, unsigned(output_index), false, role),
        MaterialCatalogSocketDirection::Output);
    if (!socket.linkable) {
      throw std::invalid_argument("Direct Cycles material " + std::string(role) + " output '" +
                                  socket.label + "' is not linkable in the generated catalog");
    }
    return socket;
  };

  if (!terminals.surface_material_output_node_id.empty()) {
    OP_Node *material_output = child(terminals.surface_material_output_node_id);
    if (node_operator_type(*material_output) != kMaterialOutputOperator) {
      throw std::invalid_argument("Direct Cycles material Surface terminal lost its "
                                  "cycles::material_output::1.0 source");
    }
    MaterialNodeSnapshot mix_node{node_id(*material_output),
                                  "cycles::mix_shader::1.0",
                                  "mix_closure"};
    bool has_closure = false;
    for (unsigned int index = 0; index < material_output->nInputs(); ++index) {
      const std::string input_name = connector_name(*material_output, index, true, "material output input");
      const char *target_socket = nullptr;
      if (input_name == "fac") {
        target_socket = "Fac";
      }
      else if (input_name == "Closure1") {
        target_socket = "Closure1";
      }
      else if (input_name == "Closure2") {
        target_socket = "Closure2";
      }
      else if (material_output->getInput(index)) {
        throw std::invalid_argument("Direct Cycles material output has a connection on unsupported "
                                    "HDA input '" + input_name + "'");
      }
      if (!target_socket) {
        continue;
      }
      OP_Node *source = material_output->getInput(index);
      if (source) {
        const MaterialCatalogSocket &source_socket = source_socket_for_connection(
            *source, *material_output, int(index), "material output");
        graph.edges.push_back(
            {node_id(*source), source_socket.label, mix_node.node_id, target_socket});
        has_closure = has_closure || input_name == "Closure1" || input_name == "Closure2";
      }
      else if (input_name == "fac") {
        if (!material_output->getParmPtr("fac")) {
          throw std::invalid_argument("Direct Cycles material output cannot evaluate its fac parameter");
        }
        mix_node.inputs.push_back(
            {"fac", MaterialValueType::Float, float(material_output->evalFloat("fac", 0, time_seconds))});
      }
    }
    if (!has_closure) {
      throw std::invalid_argument("Direct Cycles material output requires a Closure1 or Closure2 connection");
    }
    graph.nodes.push_back(std::move(mix_node));
    graph.surface = {node_id(*material_output), "Closure"};
  }

  const auto extract_structural_terminal = [&](const std::string &terminal_node_id,
                                               const MaterialTerminalKind expected_kind,
                                               const char *role) -> MaterialTerminalSnapshot {
    OP_Node *connector = child(terminal_node_id);
    if (!connector->getInput(0)) {
      throw std::invalid_argument("Direct Cycles material " + std::string(role) +
                                  " terminal has no source on input 0");
    }
    OP_Node *source = connector->getInput(0);
    const MaterialCatalogSocket &socket = source_socket_for_connection(
        *source, *connector, 0, role);
    if (!terminal_socket_is_compatible(socket, expected_kind)) {
      throw std::invalid_argument("Direct Cycles material " + std::string(role) +
                                  " terminal is connected from an incompatible source socket '" +
                                  socket.label + "'");
    }
    return {node_id(*source), socket.label};
  };
  if (!terminals.volume_terminal_node_id.empty()) {
    graph.volume = extract_structural_terminal(
        terminals.volume_terminal_node_id, MaterialTerminalKind::Volume, "Volume");
  }
  if (!terminals.displacement_terminal_node_id.empty()) {
    graph.displacement = extract_structural_terminal(
        terminals.displacement_terminal_node_id, MaterialTerminalKind::Displacement, "Displacement");
  }
  validate_acyclic_graph(graph);

  MaterialSnapshot material{material_path, "cycles_material_output"};
  material.graph = std::move(graph);
  return material;
}

}  // namespace ccl::houdini
