/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/material_graph_translator.h"

#include "graph/node_enum.h"
#include "graph/node_type.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "util/types.h"
#include "util/transform.h"
#include "util/unique_ptr.h"

#include <algorithm>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>

namespace ccl::houdini {
namespace {

float3 cycles_float3(const Float3 &value)
{
  return make_float3(value.x, value.y, value.z);
}

}  // namespace

std::unique_ptr<ShaderGraph> build_native_material_graph(const MaterialSnapshot &material)
{
  if (!material.graph) {
    if (material.output_node_type != "cycles_principled_bsdf") {
      throw std::invalid_argument(
          "Direct Cycles legacy material requires cycles_principled_bsdf output");
    }
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
    PrincipledBsdfNode *bsdf = graph->create_node<PrincipledBsdfNode>();
    bsdf->set_base_color(cycles_float3(material.base_color));
    bsdf->set_metallic(material.metallic);
    bsdf->set_roughness(material.roughness);
    graph->connect(bsdf->output("BSDF"), graph->output()->input("Surface"));
    return graph;
  }

  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  std::unordered_map<std::string, ShaderNode *> nodes;
  std::unordered_set<PrincipledVolumeNode *> density_attribute_nodes;
  for (const MaterialNodeSnapshot &source : material.graph->nodes) {
    const NodeType *node_type = NodeType::find(ustring(source.cycles_node_type));
    if (!node_type || node_type->type != NodeType::SHADER) {
      throw std::invalid_argument("Direct Cycles material node '" + source.node_id +
                                  "' has unknown runtime type '" +
                                  source.cycles_node_type + "'");
    }
    ShaderNode *node = graph->create_node(node_type);
    if (!nodes.emplace(source.node_id, node).second) {
      throw std::invalid_argument("Direct Cycles material node ID is duplicated: " +
                                  source.node_id);
    }
    for (const MaterialInputSnapshot &input : source.inputs) {
      const SocketType *socket = node_type->find_input(ustring(input.socket));
      if (!socket) {
        throw std::invalid_argument("Direct Cycles material node '" + source.node_id +
                                    "' has unknown input socket '" + input.socket + "'");
      }
      switch (input.type) {
        case MaterialValueType::Boolean:
          if (socket->type != SocketType::BOOLEAN) {
            throw std::invalid_argument("Direct Cycles material boolean socket type mismatch");
          }
          node->set(*socket, std::get<bool>(input.value));
          break;
        case MaterialValueType::Integer:
          if (socket->type != SocketType::INT) {
            throw std::invalid_argument("Direct Cycles material integer socket type mismatch");
          }
          node->set(*socket, std::get<int>(input.value));
          break;
        case MaterialValueType::UnsignedInteger:
          if (socket->type != SocketType::UINT) {
            throw std::invalid_argument("Direct Cycles material unsigned integer socket type mismatch");
          }
          node->set(*socket, std::get<std::uint32_t>(input.value));
          break;
        case MaterialValueType::IntegerArray: {
          if (socket->type != SocketType::INT_ARRAY) {
            throw std::invalid_argument("Direct Cycles material integer array socket type mismatch");
          }
          const std::vector<int> &items = std::get<std::vector<int>>(input.value);
          array<int> values(items.size());
          std::copy(items.begin(), items.end(), values.data());
          node->set(*socket, values);
          break;
        }
        case MaterialValueType::Transform: {
          if (socket->type != SocketType::TRANSFORM) {
            throw std::invalid_argument("Direct Cycles material transform socket type mismatch");
          }
          // This is the same row-vector-to-column-vector transpose as Hydra's GfMatrix4 conversion.
          const auto m = cycles_affine_transform(std::get<TransformSnapshot>(input.value));
          node->set(*socket, make_transform(m[0], m[1], m[2], m[3], m[4], m[5],
                                           m[6], m[7], m[8], m[9], m[10], m[11]));
          break;
        }
        case MaterialValueType::Float:
          if (socket->type != SocketType::FLOAT) {
            throw std::invalid_argument("Direct Cycles material float socket type mismatch");
          }
          node->set(*socket, std::get<float>(input.value));
          break;
        case MaterialValueType::Color:
        case MaterialValueType::Vector: {
          const bool valid_socket = socket->type == SocketType::COLOR ||
                                    socket->type == SocketType::VECTOR ||
                                    socket->type == SocketType::POINT ||
                                    socket->type == SocketType::NORMAL;
          if (!valid_socket) {
            throw std::invalid_argument("Direct Cycles material float3 socket type mismatch");
          }
          node->set(*socket, cycles_float3(std::get<Float3>(input.value)));
          break;
        }
        case MaterialValueType::String:
          if (socket->type != SocketType::STRING) {
            throw std::invalid_argument("Direct Cycles material string socket type mismatch");
          }
          node->set(*socket, ustring(std::get<std::string>(input.value)));
          break;
        case MaterialValueType::EnumToken: {
          const ustring token(std::get<std::string>(input.value));
          if (socket->type != SocketType::ENUM || !socket->enum_values ||
              !socket->enum_values->exists(token))
          {
            throw std::invalid_argument("Direct Cycles material enum token is invalid for socket '" +
                                        input.socket + "'");
          }
          node->set(*socket, token);
          break;
        }
        case MaterialValueType::FloatArray: {
          if (socket->type != SocketType::FLOAT_ARRAY) {
            throw std::invalid_argument("Direct Cycles material float ramp socket type mismatch");
          }
          const std::vector<float> &samples = std::get<std::vector<float>>(input.value);
          array<float> values(samples.size());
          std::copy(samples.begin(), samples.end(), values.data());
          node->set(*socket, values);
          break;
        }
        case MaterialValueType::ColorArray:
        case MaterialValueType::VectorArray: {
          const SocketType::Type expected = input.type == MaterialValueType::ColorArray ?
              SocketType::COLOR_ARRAY : SocketType::VECTOR_ARRAY;
          if (socket->type != expected) {
            throw std::invalid_argument("Direct Cycles material colour/vector table socket type mismatch");
          }
          const std::vector<Float3> &samples = std::get<std::vector<Float3>>(input.value);
          array<packed_float3> values(samples.size());
          for (size_t index = 0; index < samples.size(); ++index) {
            values[index] = cycles_float3(samples[index]);
          }
          node->set(*socket, values);
          break;
        }
      }
    }
    if (PrincipledVolumeNode *principled = dynamic_cast<PrincipledVolumeNode *>(node);
        principled && !principled->get_density_attribute().empty())
    {
      const bool authored_density_attribute = std::any_of(
          source.inputs.begin(), source.inputs.end(), [](const MaterialInputSnapshot &input) {
            return input.socket == "density_attribute";
          });
      if (authored_density_attribute) {
        density_attribute_nodes.insert(principled);
      }
    }
  }

  for (const MaterialEdgeSnapshot &edge : material.graph->edges) {
    const auto source = nodes.find(edge.source_node_id);
    const auto target = nodes.find(edge.target_node_id);
    ShaderOutput *output = source == nodes.end() ? nullptr :
                                                   source->second->output(edge.source_socket.c_str());
    ShaderInput *input = target == nodes.end() ? nullptr :
                                                 target->second->input(edge.target_socket.c_str());
    if (!output || !input) {
      throw std::invalid_argument(
          "Direct Cycles material edge references an unknown runtime node or socket: " +
          edge.source_node_id + "." + edge.source_socket + " -> " + edge.target_node_id + "." +
          edge.target_socket);
    }
    if (input->link) {
      throw std::invalid_argument("Direct Cycles material input has more than one connection: " +
                                  edge.target_node_id + "." + edge.target_socket);
    }
    if ((output->type() == SocketType::CLOSURE) !=
        (input->type() == SocketType::CLOSURE))
    {
      throw std::invalid_argument(
          "Direct Cycles material edge cannot convert between closure and value sockets");
    }
    graph->connect(output, input);
    if (!input->link) {
      throw std::invalid_argument("Direct Cycles material edge was rejected by Cycles");
    }
  }

  /* Cycles' implicit Principled Volume density lookup currently produces an empty closure for
   * Houdini-owned NanoVDB images on CUDA, while the native Attribute node reads the same voxel
   * attribute correctly. Lower the authored grid lookup to explicit native nodes and retain the
   * artist's density multiplier (or an existing linked density expression). */
  for (PrincipledVolumeNode *principled : density_attribute_nodes) {
    ShaderInput *density_input = principled->input("Density");
    ShaderOutput *authored_density = density_input->link;
    if (authored_density) {
      density_input->disconnect();
    }

    AttributeNode *attribute = graph->create_node<AttributeNode>();
    attribute->set_attribute(principled->get_density_attribute());
    MathNode *multiply = graph->create_node<MathNode>();
    multiply->set_math_type(NODE_MATH_MULTIPLY);
    multiply->set_value2(principled->get_density());
    graph->connect(attribute->output("Fac"), multiply->input("Value1"));
    if (authored_density) {
      graph->connect(authored_density, multiply->input("Value2"));
    }
    graph->connect(multiply->output("Value"), density_input);
    principled->set_density_attribute(ustring());
  }

  const auto connect_terminal = [&](const std::optional<MaterialTerminalSnapshot> &terminal,
                                    const char *output_socket) {
    if (!terminal) {
      return;
    }
    const auto node = nodes.find(terminal->node_id);
    ShaderOutput *source = node == nodes.end() ? nullptr :
                                                node->second->output(terminal->socket.c_str());
    ShaderInput *target = graph->output()->input(output_socket);
    if (!source || !target) {
      throw std::invalid_argument("Direct Cycles material terminal references an unknown runtime "
                                  "node or socket");
    }
    if (source->type() != target->type()) {
      throw std::invalid_argument(
          "Direct Cycles material terminal output type does not match its renderer terminal");
    }
    graph->connect(source, target);
    if (!target->link) {
      throw std::invalid_argument("Direct Cycles material terminal was rejected by Cycles");
    }
  };
  connect_terminal(material.graph->surface, "Surface");
  connect_terminal(material.graph->volume, "Volume");
  connect_terminal(material.graph->displacement, "Displacement");
  return graph;
}

}  // namespace ccl::houdini
