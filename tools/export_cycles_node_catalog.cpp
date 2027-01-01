/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */

/* Run against the exact renderer libraries used by the package. This program never infers
 * sockets from source text: NodeType owns their names, flags, defaults and enumeration values. */
#include "graph/node_type.h"
#include "scene/shader_nodes.h"
#include "outline.h"
#include "dome_texture.h"
#include "parallax_occlusion.h"
#include "util/transform.h"

#include <algorithm>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>

namespace {
using namespace ccl;

std::string Quote(const std::string &value)
{
  std::ostringstream out;
  out << '"';
  for (const unsigned char c : value) {
    switch (c) {
      case '"': out << "\\\""; break;
      case '\\': out << "\\\\"; break;
      case '\n': out << "\\n"; break;
      case '\r': out << "\\r"; break;
      case '\t': out << "\\t"; break;
      default:
        if (c < 32) {
          out << "\\u" << std::hex << std::setw(4) << std::setfill('0') << int(c) << std::dec;
        }
        else {
          out << c;
        }
    }
  }
  return out.str() + '"';
}

template<typename T> void Number(std::ostream &out, const T value)
{
  if (!std::isfinite(double(value))) {
    throw std::runtime_error("non-finite socket default cannot be represented as JSON");
  }
  out << std::setprecision(9) << value;
}

void Vector(std::ostream &out, const float3 v)
{
  out << '[';
  Number(out, v.x); out << ','; Number(out, v.y); out << ','; Number(out, v.z);
  out << ']';
}

template<typename T, typename Emit>
void Array(std::ostream &out, const void *value, Emit emit)
{
  out << '[';
  bool first = true;
  for (const auto &v : *static_cast<const array<T> *>(value)) {
    if (!first) out << ',';
    first = false;
    emit(out, v);
  }
  out << ']';
}

void Default(std::ostream &out, const SocketType &socket, const bool output)
{
  const void *value = socket.default_value;
  if (output || !value || socket.type == SocketType::CLOSURE) {
    out << "null";
    return;
  }
  switch (socket.type) {
    case SocketType::BOOLEAN: out << (*static_cast<const bool *>(value) ? "true" : "false"); break;
    case SocketType::FLOAT: Number(out, *static_cast<const float *>(value)); break;
    case SocketType::INT: out << *static_cast<const int *>(value); break;
    case SocketType::UINT: out << *static_cast<const uint *>(value); break;
    case SocketType::UINT64: out << *static_cast<const uint64_t *>(value); break;
    case SocketType::COLOR:
    case SocketType::VECTOR:
    case SocketType::POINT:
    case SocketType::NORMAL: Vector(out, *static_cast<const float3 *>(value)); break;
    case SocketType::STRING: out << Quote(static_cast<const ustring *>(value)->string()); break;
    case SocketType::ENUM:
      if (!socket.enum_values || !socket.enum_values->exists(*static_cast<const int *>(value))) {
        throw std::runtime_error("socket enumeration has no name for its default");
      }
      out << Quote((*socket.enum_values)[*static_cast<const int *>(value)].string());
      break;
    case SocketType::TRANSFORM: {
      const auto &tfm = *static_cast<const Transform *>(value);
      const float *data = reinterpret_cast<const float *>(&tfm);
      out << '[';
      for (int row = 0; row < 3; ++row) {
        if (row) out << ',';
        out << '[';
        for (int column = 0; column < 4; ++column) {
          if (column) out << ',';
          Number(out, data[row * 4 + column]);
        }
        out << ']';
      }
      out << ']';
      break;
    }
    case SocketType::FLOAT_ARRAY:
      Array<float>(out, value, [](auto &o, float v) { Number(o, v); }); break;
    case SocketType::INT_ARRAY:
      Array<int>(out, value, [](auto &o, int v) { o << v; }); break;
    case SocketType::COLOR_ARRAY:
    case SocketType::VECTOR_ARRAY:
    case SocketType::POINT_ARRAY:
    case SocketType::NORMAL_ARRAY:
      Array<packed_float3>(out, value, [](auto &o, const packed_float3 &v) { Vector(o, v); }); break;
    default: out << "null"; break; /* Unsupported types are excluded by the generator. */
  }
}

void Socket(std::ostream &out, const SocketType &socket, const bool output)
{
  out << "{\"name\":" << Quote(socket.name.string())
      << ",\"label\":" << Quote(socket.ui_name.string())
      << ",\"type\":" << Quote(SocketType::type_name(socket.type).string())
      << ",\"direction\":" << Quote(output ? "output" : "input")
      << ",\"linkable\":" << (output || (socket.flags & SocketType::LINKABLE) ? "true" : "false")
      << ",\"default\":";
  Default(out, socket, output);
  out << ",\"flags\":[";
  const std::pair<int, const char *> flags[] = {
      {SocketType::LINKABLE, "LINKABLE"}, {SocketType::ANIMATABLE, "ANIMATABLE"},
      {SocketType::SVM_INTERNAL, "SVM_INTERNAL"}, {SocketType::OSL_INTERNAL, "OSL_INTERNAL"},
      {SocketType::LINK_TEXTURE_GENERATED, "LINK_TEXTURE_GENERATED"},
      {SocketType::LINK_TEXTURE_NORMAL, "LINK_TEXTURE_NORMAL"},
      {SocketType::LINK_TEXTURE_UV, "LINK_TEXTURE_UV"},
      {SocketType::LINK_TEXTURE_INCOMING, "LINK_TEXTURE_INCOMING"},
      {SocketType::LINK_INCOMING, "LINK_INCOMING"}, {SocketType::LINK_NORMAL, "LINK_NORMAL"},
      {SocketType::LINK_POSITION, "LINK_POSITION"}, {SocketType::LINK_TANGENT, "LINK_TANGENT"},
      {SocketType::LINK_OSL_INITIALIZER, "LINK_OSL_INITIALIZER"}};
  bool first = true;
  for (const auto &[flag, name] : flags) {
    if ((socket.flags & flag) || (output && flag == SocketType::LINKABLE)) {
      if (!first) out << ',';
      first = false;
      out << Quote(name);
    }
  }
  out << "],\"enum_values\":[";
  if (socket.enum_values) {
    std::vector<std::pair<std::string, int>> enums;
    for (const auto &[name, number] : *socket.enum_values) enums.emplace_back(name.string(), number);
    std::sort(enums.begin(), enums.end());
    first = true;
    for (const auto &[name, number] : enums) {
      if (!first) out << ',';
      first = false;
      out << "{\"name\":" << Quote(name) << ",\"value\":" << number << '}';
    }
  }
  out << "]}";
}
} // namespace

int main()
{
  try {
    /* Anchors also force the static shader-node object into a standalone executable. */
    (void)ccl::SceneTimeNode::get_node_type();
    (void)ccl::DomeTextureNode::get_node_type();
    (void)ccl::OutlineNode::get_node_type();
    (void)ccl::ParallaxOcclusionNode::get_node_type();
    auto names = ccl::NodeType::type_names();
    std::sort(names.begin(), names.end(), [](auto a, auto b) { return a.string() < b.string(); });
    std::cout << "{\"schema\":\"cycles_houdini.native_node_reflection.v1\",\"nodes\":[";
    bool first = true;
    for (const auto name : names) {
      const ccl::NodeType *type = ccl::NodeType::find(name);
      if (type->type != ccl::NodeType::SHADER) continue;
      if (!first) std::cout << ',';
      first = false;
      std::cout << "{\"runtime_type\":" << Quote(name.string()) << ",\"inputs\":[";
      bool first_socket = true;
      for (const auto &socket : type->inputs) {
        if (!first_socket) std::cout << ',';
        first_socket = false;
        Socket(std::cout, socket, false);
      }
      std::cout << "],\"outputs\":[";
      first_socket = true;
      for (const auto &socket : type->outputs) {
        if (!first_socket) std::cout << ',';
        first_socket = false;
        Socket(std::cout, socket, true);
      }
      std::cout << "]}";
    }
    std::cout << "]}\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << "Cycles node reflection failed: " << error.what() << '\n';
    return 1;
  }
}
