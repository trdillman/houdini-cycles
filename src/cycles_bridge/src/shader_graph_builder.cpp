// SPDX-License-Identifier: Apache-2.0
#include "cycles_bridge/shader_graph_builder.h"

#include <unordered_set>

namespace houdini_cycles::bridge {

ShaderGraphBuilder::ShaderGraphBuilder(std::string graph_name) {
  spec_.name = std::move(graph_name);
}

ShaderNodeSpec &ShaderGraphBuilder::add_node(const std::string &id,
                                             const std::string &cycles_type) {
  for (auto &n : spec_.nodes) {
    if (n.id == id) {
      n.cycles_type = cycles_type;
      return n;
    }
  }
  spec_.nodes.push_back(ShaderNodeSpec{id, cycles_type, {}});
  return spec_.nodes.back();
}

void ShaderGraphBuilder::set_param(const std::string &node_id,
                                   const std::string &param_name,
                                   ParamValue value) {
  for (auto &n : spec_.nodes) {
    if (n.id == node_id) {
      n.params[param_name] = std::move(value);
      return;
    }
  }
}

void ShaderGraphBuilder::connect(const std::string &from_node,
                                 const std::string &from_socket,
                                 const std::string &to_node,
                                 const std::string &to_socket) {
  spec_.links.push_back(ShaderLinkSpec{from_node, from_socket, to_node, to_socket});
}

void ShaderGraphBuilder::set_surface_output(const std::string &node_id,
                                            const std::string &socket) {
  spec_.surface_node = node_id;
  spec_.surface_socket = socket;
}

void ShaderGraphBuilder::set_volume_output(const std::string &node_id,
                                           const std::string &socket) {
  spec_.volume_node = node_id;
  spec_.volume_socket = socket;
}

void ShaderGraphBuilder::set_displacement_output(const std::string &node_id,
                                                 const std::string &socket) {
  spec_.displacement_node = node_id;
  spec_.displacement_socket = socket;
}

bool ShaderGraphBuilder::validate(std::string *error) const {
  std::unordered_set<std::string> ids;
  for (const auto &n : spec_.nodes) {
    if (n.id.empty() || n.cycles_type.empty()) {
      if (error) *error = "ShaderNodeSpec has empty id or cycles_type.";
      return false;
    }
    ids.insert(n.id);
  }
  for (const auto &l : spec_.links) {
    if (ids.find(l.from_node) == ids.end() || ids.find(l.to_node) == ids.end()) {
      if (error) *error = "Shader link references unknown node: " + l.from_node + " -> " + l.to_node;
      return false;
    }
  }
  if (!spec_.surface_node.empty() && ids.find(spec_.surface_node) == ids.end()) {
    if (error) *error = "Surface output references unknown node: " + spec_.surface_node;
    return false;
  }
  if (!spec_.volume_node.empty() && ids.find(spec_.volume_node) == ids.end()) {
    if (error) *error = "Volume output references unknown node: " + spec_.volume_node;
    return false;
  }
  if (!spec_.displacement_node.empty() && ids.find(spec_.displacement_node) == ids.end()) {
    if (error) *error = "Displacement output references unknown node: " + spec_.displacement_node;
    return false;
  }
  return true;
}

}  // namespace houdini_cycles::bridge
