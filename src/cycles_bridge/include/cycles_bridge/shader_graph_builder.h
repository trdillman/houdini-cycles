// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <array>
#include <map>
#include <string>
#include <variant>
#include <vector>

namespace houdini_cycles::bridge {

using ParamValue = std::variant<
    bool,
    int,
    float,
    std::array<float, 2>,
    std::array<float, 3>,
    std::array<float, 4>,
    std::string>;

struct ShaderNodeSpec {
  std::string id;          // Unique node path / identifier inside the graph
  std::string cycles_type; // e.g. "principled_bsdf", "image_texture", "attribute", "osl_script"
  std::map<std::string, ParamValue> params;
};

struct ShaderLinkSpec {
  std::string from_node;
  std::string from_socket;
  std::string to_node;
  std::string to_socket;
};

struct ShaderGraphSpec {
  std::string name;
  std::vector<ShaderNodeSpec> nodes;
  std::vector<ShaderLinkSpec> links;
  std::string surface_node;
  std::string surface_socket = "BSDF";
  std::string volume_node;
  std::string volume_socket = "Volume";
  std::string displacement_node;
  std::string displacement_socket = "Displacement";
};

class ShaderGraphBuilder {
 public:
  explicit ShaderGraphBuilder(std::string graph_name);

  ShaderNodeSpec &add_node(const std::string &id, const std::string &cycles_type);
  void set_param(const std::string &node_id, const std::string &param_name, ParamValue value);
  void connect(const std::string &from_node,
               const std::string &from_socket,
               const std::string &to_node,
               const std::string &to_socket);
  void set_surface_output(const std::string &node_id, const std::string &socket = "BSDF");
  void set_volume_output(const std::string &node_id, const std::string &socket = "Volume");
  void set_displacement_output(const std::string &node_id, const std::string &socket = "Displacement");

  const ShaderGraphSpec &spec() const { return spec_; }
  bool validate(std::string *error = nullptr) const;

 private:
  ShaderGraphSpec spec_;
};

}  // namespace houdini_cycles::bridge
