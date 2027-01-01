/* SPDX-FileCopyrightText: 2011-2026 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "houdini/houdini_material_catalog.h"

#include "../hdCycles/cycles_node_catalog_generated.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string_view>
#include <unordered_map>
#include <utility>

namespace ccl::houdini {
namespace {

constexpr std::string_view kCyclesPrefix = "cycles::";
constexpr std::string_view kOperatorVersion = "::1.0";

bool catalog_value_type(const std::string_view type,
                        const std::string_view widget,
                        MaterialValueType *value_type)
{
  /* Houdini evaluates each ramp channel into the corresponding native table component.
   * RGB/vector curves use separate components; they must not become a scalar curve. */
  if (type == "float_array" && widget == "float_curve") {
    *value_type = MaterialValueType::FloatArray;
    return true;
  }
  if (type == "color_array" && (widget == "color_ramp" || widget == "color_curve")) {
    *value_type = MaterialValueType::ColorArray;
    return true;
  }
  if (type == "vector_array" && widget == "vector_curve") {
    *value_type = MaterialValueType::VectorArray;
    return true;
  }
  if (type == "int_array" && widget == "integer_array") {
    *value_type = MaterialValueType::IntegerArray;
    return true;
  }
  if (type == "boolean") {
    *value_type = MaterialValueType::Boolean;
    return true;
  }
  if (type == "int") {
    *value_type = MaterialValueType::Integer;
    return true;
  }
  if (type == "uint") {
    *value_type = MaterialValueType::UnsignedInteger;
    return true;
  }
  if (type == "transform") {
    *value_type = MaterialValueType::Transform;
    return true;
  }
  if (type == "float") {
    *value_type = MaterialValueType::Float;
    return true;
  }
  if (type == "color") {
    *value_type = MaterialValueType::Color;
    return true;
  }
  if (type == "vector" || type == "point" || type == "normal") {
    *value_type = MaterialValueType::Vector;
    return true;
  }
  if (type == "string") {
    *value_type = MaterialValueType::String;
    return true;
  }
  if (type == "enum") {
    *value_type = MaterialValueType::EnumToken;
    return true;
  }
  return false;
}

MaterialCatalogSocketDirection catalog_direction(const std::string_view direction)
{
  if (direction == "input") {
    return MaterialCatalogSocketDirection::Input;
  }
  if (direction == "output") {
    return MaterialCatalogSocketDirection::Output;
  }
  throw std::invalid_argument("Direct Cycles catalog contains unsupported socket direction '" +
                              std::string(direction) + "'");
}

std::string operator_runtime_type(const std::string &operator_type)
{
  if (operator_type.rfind(kCyclesPrefix, 0) != 0 ||
      operator_type.size() <= kCyclesPrefix.size() + kOperatorVersion.size() ||
      operator_type.compare(operator_type.size() - kOperatorVersion.size(),
                            kOperatorVersion.size(),
                            kOperatorVersion) != 0)
  {
    throw std::invalid_argument("Direct Cycles material node '" + operator_type +
                                "' is not a versioned Cycles catalog operator");
  }
  std::string runtime_type = operator_type.substr(
      kCyclesPrefix.size(), operator_type.size() - kCyclesPrefix.size() - kOperatorVersion.size());
  if (runtime_type == "principled_surface") {
    runtime_type = "principled_bsdf";
  }
  else if (runtime_type == "mix_shader") {
    runtime_type = "mix_closure";
  }
  return runtime_type;
}

const hdcycles_catalog::CatalogNode *find_catalog_runtime_node(const std::string &runtime_type)
{
  for (const hdcycles_catalog::CatalogNode &node : hdcycles_catalog::kCatalogNodes) {
    if (runtime_type == node.runtime_type) {
      return &node;
    }
  }
  return nullptr;
}

MaterialCatalogNode make_catalog_node(const std::string &operator_type)
{
  const std::string runtime_type = operator_runtime_type(operator_type);
  const hdcycles_catalog::CatalogNode *catalog_node = find_catalog_runtime_node(runtime_type);
  if (!catalog_node) {
    throw std::invalid_argument("Direct Cycles material operator '" + operator_type +
                                "' has no generated catalog entry");
  }

  MaterialCatalogNode result;
  result.operator_type = operator_type;
  result.runtime_type = catalog_node->runtime_type;
  result.label = catalog_node->label;
  result.sockets.reserve(catalog_node->socket_count);
  for (unsigned int index = 0; index < catalog_node->socket_count; ++index) {
    const hdcycles_catalog::CatalogSocket &socket =
        hdcycles_catalog::kCatalogSockets[catalog_node->socket_offset + index];
    MaterialValueType value_type = MaterialValueType::String;
    const bool connection_only = std::string_view(socket.type) == "closure";
    const bool authorable = !connection_only &&
                            catalog_value_type(socket.type, socket.widget, &value_type);
    result.sockets.push_back({socket.raw_name,
                              socket.authoring_name,
                              socket.label,
                              catalog_direction(socket.direction),
                              socket.type,
                              value_type,
                              authorable,
                              socket.enum_json,
                              socket.linkable,
                              connection_only});
  }
  return result;
}

bool value_matches_type(const MaterialValueType type, const MaterialValue &value)
{
  return (type == MaterialValueType::Boolean && std::holds_alternative<bool>(value)) ||
         (type == MaterialValueType::Integer && std::holds_alternative<int>(value)) ||
         (type == MaterialValueType::UnsignedInteger && std::holds_alternative<std::uint32_t>(value)) ||
         (type == MaterialValueType::IntegerArray && std::holds_alternative<std::vector<int>>(value)) ||
         (type == MaterialValueType::Transform && std::holds_alternative<TransformSnapshot>(value)) ||
         (type == MaterialValueType::Float && std::holds_alternative<float>(value)) ||
         ((type == MaterialValueType::Color || type == MaterialValueType::Vector) &&
          std::holds_alternative<Float3>(value)) ||
         ((type == MaterialValueType::String || type == MaterialValueType::EnumToken) &&
          std::holds_alternative<std::string>(value)) ||
         (type == MaterialValueType::FloatArray &&
          std::holds_alternative<std::vector<float>>(value)) ||
         ((type == MaterialValueType::ColorArray || type == MaterialValueType::VectorArray) &&
          std::holds_alternative<std::vector<Float3>>(value));
}

bool finite_value(const MaterialValue &value)
{
  if (const auto *matrix = std::get_if<TransformSnapshot>(&value)) {
    return std::all_of(matrix->matrix.begin(), matrix->matrix.end(), [](float v) { return std::isfinite(v); });
  }
  if (const float *float_value = std::get_if<float>(&value)) {
    return std::isfinite(*float_value);
  }
  if (const Float3 *vector_value = std::get_if<Float3>(&value)) {
    return std::isfinite(vector_value->x) && std::isfinite(vector_value->y) &&
           std::isfinite(vector_value->z);
  }
  if (const auto *samples = std::get_if<std::vector<float>>(&value)) {
    return std::all_of(samples->begin(), samples->end(), [](float v) { return std::isfinite(v); });
  }
  if (const auto *samples = std::get_if<std::vector<Float3>>(&value)) {
    return std::all_of(samples->begin(), samples->end(), [](const Float3 &v) {
      return std::isfinite(v.x) && std::isfinite(v.y) && std::isfinite(v.z);
    });
  }
  return true;
}

bool enum_contains_token(const std::string &enum_json, const std::string &token)
{
  return enum_json.find("\"name\":\"" + token + "\"") != std::string::npos;
}

}  // namespace

const MaterialCatalogNode &require_cycles_material_catalog_node(const std::string &operator_type)
{
  static std::unordered_map<std::string, MaterialCatalogNode> nodes;
  const auto found = nodes.find(operator_type);
  if (found != nodes.end()) {
    return found->second;
  }
  return nodes.emplace(operator_type, make_catalog_node(operator_type)).first->second;
}

const MaterialCatalogSocket &require_cycles_material_catalog_socket(
    const MaterialCatalogNode &node,
    const std::string &authoring_name,
    const MaterialCatalogSocketDirection direction)
{
  const auto found = std::find_if(node.sockets.begin(), node.sockets.end(), [&](const auto &socket) {
    return socket.direction == direction && socket.authoring_name == authoring_name;
  });
  if (found == node.sockets.end()) {
    throw std::invalid_argument("Direct Cycles material node '" + node.operator_type +
                                "' has no matching catalog " +
                                (direction == MaterialCatalogSocketDirection::Input ? "input" : "output") +
                                " socket for authoring connector '" + authoring_name + "'");
  }
  return *found;
}

MaterialInputSnapshot make_catalog_material_input(const MaterialCatalogNode &node,
                                                  const std::string &authoring_name,
                                                  const MaterialValue &value)
{
  const MaterialCatalogSocket &socket = require_cycles_material_catalog_socket(
      node, authoring_name, MaterialCatalogSocketDirection::Input);
  if (!socket.authorable) {
    throw std::invalid_argument("Direct Cycles material input '" + socket.label + "' on '" +
                                node.operator_type + "' has catalog type '" + socket.catalog_type +
                                "' that cannot be represented in the material IR");
  }
  if (!value_matches_type(socket.value_type, value) || !finite_value(value)) {
    throw std::invalid_argument("Direct Cycles material input '" + socket.label + "' on '" +
                                node.operator_type + "' does not match its catalog value type");
  }
  if (socket.value_type == MaterialValueType::EnumToken &&
      !enum_contains_token(socket.enum_json, std::get<std::string>(value)))
  {
    throw std::invalid_argument("Direct Cycles material enum input '" + socket.label + "' on '" +
                                node.operator_type + "' has an unknown token");
  }
  return {socket.raw_name, socket.value_type, value};
}

}  // namespace ccl::houdini
