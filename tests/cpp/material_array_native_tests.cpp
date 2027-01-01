/* SPDX-License-Identifier: Apache-2.0 */
#include "houdini/material_graph_translator.h"
#include "houdini/houdini_material_catalog.h"
#include "kernel/svm/ramp_util.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include <cmath>
#include <iostream>
#include <limits>
#include <stdexcept>

using namespace ccl;
using namespace ccl::houdini;

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

unique_ptr<ShaderGraph> MakeGraph(const char *name, const char *socket, const MaterialValue &value)
{
  const std::string op = std::string("cycles::") + name + "::1.0";
  const auto &catalog = require_cycles_material_catalog_node(op);
  MaterialSnapshot source;
  source.graph.emplace();
  source.graph->nodes.push_back({"/test", op, name,
      {make_catalog_material_input(catalog, socket, value)}});
  return build_native_material_graph(source);
}

ShaderNode *Find(ShaderGraph &graph, const char *name)
{
  for (ShaderNode *node : graph.nodes) {
    if (node->type->name == ustring(name)) return node;
  }
  throw std::runtime_error("Native array node was not constructed");
}

float3 EvaluateChannels(const array<packed_float3> &table, float3 input)
{
  return make_float3(rgb_ramp_lookup(table.data(), input.x, true, true, int(table.size())).x,
                     rgb_ramp_lookup(table.data(), input.y, true, true, int(table.size())).y,
                     rgb_ramp_lookup(table.data(), input.z, true, true, int(table.size())).z);
}
}

int main()
{
  try {
    (void)RGBCurvesNode::get_node_type();
    std::vector<Float3> samples, edited;
    std::vector<float> scalar;
    for (size_t i = 0; i < MATERIAL_RAMP_SAMPLES; ++i) {
      const float t = float(i) / float(MATERIAL_RAMP_SAMPLES - 1);
      samples.push_back({t, 1.0f - t, 2.0f * t - 1.0f});
      edited.push_back({t, t * t, 2.0f * t - 1.0f});
      scalar.push_back(t * t);
    }
    for (const char *name : {"rgb_curves", "vector_curves"}) {
      const auto &catalog = require_cycles_material_catalog_node(std::string("cycles::") + name + "::1.0");
      const auto &socket = require_cycles_material_catalog_socket(catalog, "curves", MaterialCatalogSocketDirection::Input);
      const bool vector = std::string(name) == "vector_curves";
      Require(socket.authorable && socket.value_type == (vector ? MaterialValueType::VectorArray : MaterialValueType::ColorArray),
              "Generated classic curve catalog did not preserve its real array type");
      auto graph = MakeGraph(name, "curves", samples);
      ShaderNode *node = Find(*graph, name);
      const SocketType *native = node->type->find_input(ustring("curves"));
      Require(native && native->type == (vector ? SocketType::VECTOR_ARRAY : SocketType::COLOR_ARRAY),
              "Classic curves changed native socket kind");
      const auto &table = node->get_float3_array(*native);
      Require(table.size() == samples.size(), "Classic curve table length changed");
      for (size_t i = 0; i < table.size(); ++i) {
        Require(table[i].x == samples[i].x && table[i].y == samples[i].y && table[i].z == samples[i].z,
                "Classic curve channel values were collapsed, clamped or reordered");
      }
      auto changed = MakeGraph(name, "curves", edited);
      const auto &other = Find(*changed, name)->get_float3_array(*native);
      const float3 input = make_float3(.2f, .4f, .6f);
      const float3 a = EvaluateChannels(table, input), b = EvaluateChannels(other, input);
      Require(a.x == b.x && a.z == b.z && std::abs(a.y - b.y) > .4f,
              "Editing only the middle curve must change only that channel");
      Require(std::abs(a.x - .2f) < 1e-5f && std::abs(a.y - .6f) < 1e-5f && std::abs(a.z - .2f) < 1e-5f,
              "Native per-channel curve evaluation disagrees with sampled tables");
      auto invalid = samples;
      invalid[0].y = std::numeric_limits<float>::quiet_NaN();
      bool rejected = false;
      try { (void)MakeGraph(name, "curves", invalid); }
      catch (const std::invalid_argument &) { rejected = true; }
      Require(rejected, "Nonfinite curve channel was accepted");
    }
    // Preserve existing scalar-curve and RGB-ramp routes while adding vector curves.
    auto curve = MakeGraph("float_curve", "curve", scalar);
    auto *curve_node = Find(*curve, "float_curve");
    Require(curve_node->get_float_array(*curve_node->type->find_input(ustring("curve")))[100] == scalar[100],
            "Float Curve table changed");
    auto ramp = MakeGraph("rgb_ramp", "ramp", samples);
    auto *ramp_node = Find(*ramp, "rgb_ramp");
    Require(ramp_node->get_float3_array(*ramp_node->type->find_input(ustring("ramp")))[100].z == samples[100].z,
            "RGB Ramp table changed");
    const std::vector<int> tiles = {1001, 1002, 1011, 1100};
    auto image = MakeGraph("image_texture", "tiles", tiles);
    auto *image_node = Find(*image, "image_texture");
    const auto &native_tiles = image_node->get_int_array(*image_node->type->find_input(ustring("tiles")));
    Require(native_tiles.size() == tiles.size(), "UDIM tile array length changed");
    for (size_t i = 0; i < tiles.size(); ++i) Require(native_tiles[i] == tiles[i], "UDIM tile value changed");
    std::cout << "Native classic RGB/vector channels, scalar/ramp controls and UDIM integer arrays passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
