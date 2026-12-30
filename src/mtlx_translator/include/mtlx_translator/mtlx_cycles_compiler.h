// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "cycles_bridge/shader_graph_builder.h"

#include <map>
#include <string>
#include <vector>

namespace houdini_cycles::mtlx {

// Shared by host translation and the live Hydra graph builder.
std::string map_node_type(const std::string &src_type, bool *supported);
std::string map_input_socket(const std::string &cycles_type, const std::string &src_param);

struct SourceShaderNode {
  std::string id;
  std::string node_type;  // e.g. UsdPreviewSurface, ND_open_pbr_surface_surfaceshader, kma_image, ND_geompropvalue_color3
  std::map<std::string, bridge::ParamValue> params;
};

struct SourceShaderLink {
  std::string from_node;
  std::string from_output;
  std::string to_node;
  std::string to_input;
};

struct SourceShaderNetwork {
  std::string name;
  std::vector<SourceShaderNode> nodes;
  std::vector<SourceShaderLink> links;
  std::string surface_terminal_node;
  std::string volume_terminal_node;
  std::string displacement_terminal_node;
};

struct TranslationResult {
  bool ok = false;
  bridge::ShaderGraphSpec graph;
  std::vector<std::string> warnings;
  std::vector<std::string> unsupported_nodes;  // Eligible for MaterialXGenOsl fallback
  std::string error;
};

// Compiles UsdPreviewSurface, MaterialX (standard_surface, open_pbr_surface, image, geompropvalue),
// and core Karma (kma_*) networks into a cycles_bridge::ShaderGraphSpec.
TranslationResult compile_network_to_cycles(const SourceShaderNetwork &network);

}  // namespace houdini_cycles::mtlx
