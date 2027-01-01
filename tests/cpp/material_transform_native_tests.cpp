/* SPDX-License-Identifier: Apache-2.0 */
#include "node_util.h"
#include "catalog_socket_defaults.h"
#include "houdini/material_graph_translator.h"
#include "houdini/houdini_material_catalog.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "util/transform.h"
#include <pxr/base/gf/matrix4d.h>
#include <pxr/base/js/json.h>
#include <cmath>
#include <iostream>
#include <limits>
#include <stdexcept>

PXR_NAMESPACE_USING_DIRECTIVE
using namespace HdCycles;
using namespace ccl;
using namespace ccl::houdini;

namespace {
void RequirePoint(float3 actual, float3 expected)
{
  if (std::abs(actual.x - expected.x) > 1e-6f || std::abs(actual.y - expected.y) > 1e-6f ||
      std::abs(actual.z - expected.z) > 1e-6f) {
    throw std::runtime_error("Native texture-coordinate transform changed matrix convention");
  }
}
}

int main()
{
  try {
    (void)TextureCoordinateNode::get_node_type();
    const auto &catalog = require_cycles_material_catalog_node("cycles::texture_coordinate::1.0");
    const auto &input = require_cycles_material_catalog_socket(catalog, "ob_tfm", MaterialCatalogSocketDirection::Input);
    if (!input.authorable || input.value_type != MaterialValueType::Transform) {
      throw std::runtime_error("Classic catalog omitted native transform socket");
    }
    // Exercise the exact helper used by native Sdr discovery, including nonidentity defaults.
    auto defaults = hdcycles::CatalogTransformDefault(JsParseString("[[0,-1,0,3],[1,0,0,4],[0,0,1,5]]"));
    auto defaults_graph = make_unique<ShaderGraph>();
    auto *defaults_node = defaults_graph->create_node<TextureCoordinateNode>();
    const auto &defaults_socket = *defaults_node->type->find_input(ustring("ob_tfm"));
    std::string diagnostic;
    if (!TrySetNodeValue(defaults_node, defaults_socket, defaults, &diagnostic)) throw std::runtime_error(diagnostic);
    const auto defaults_transform = defaults_node->get_transform(defaults_socket);
    RequirePoint(transform_point(&defaults_transform, make_float3(2, 1, -1)), make_float3(2, 6, 4));
    TransformSnapshot translated = TransformSnapshot::identity();
    translated.matrix[12] = 3; translated.matrix[13] = 4; translated.matrix[14] = 5;
    const TransformSnapshot rotated{{0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1}};
    TransformSnapshot combined = rotated;
    combined.matrix[12] = 3; combined.matrix[13] = 4; combined.matrix[14] = 5;
    const TransformSnapshot cases[] = {TransformSnapshot::identity(), translated, rotated, combined};
    const float3 expected[] = {make_float3(2, 1, -1), make_float3(5, 5, 4),
                              make_float3(-1, 2, -1), make_float3(2, 6, 4)};
    for (size_t index = 0; index < 4; ++index) {
      MaterialSnapshot source;
      source.graph.emplace();
      source.graph->nodes.push_back({"/coords", "cycles::texture_coordinate::1.0", "texture_coordinate",
          {make_catalog_material_input(catalog, "ob_tfm", cases[index])}});
      auto classic = build_native_material_graph(source);
      ShaderNode *node = nullptr;
      for (ShaderNode *candidate : classic->nodes) {
        if (candidate->type == TextureCoordinateNode::get_node_type()) node = candidate;
      }
      if (!node) throw std::runtime_error("Classic transform node was not constructed");
      const auto &socket = *node->type->find_input(ustring("ob_tfm"));
      const auto &native = node->get_transform(socket);
      RequirePoint(transform_point(&native, make_float3(2, 1, -1)), expected[index]);

      GfMatrix4d matrix(1.0);
      for (size_t row = 0; row < 4; ++row) {
        for (size_t column = 0; column < 4; ++column) matrix[row][column] = cases[index].matrix[row * 4 + column];
      }
      auto hydra_graph = make_unique<ShaderGraph>();
      auto *hydra = hydra_graph->create_node<TextureCoordinateNode>();
      std::string diagnostic;
      if (!TrySetNodeValue(hydra, socket, VtValue(matrix), &diagnostic)) throw std::runtime_error(diagnostic);
      const auto &usd = hydra->get_transform(socket);
      RequirePoint(transform_point(&usd, make_float3(2, 1, -1)), expected[index]);
    }
    auto invalid = combined;
    invalid.matrix[12] = std::numeric_limits<float>::quiet_NaN();
    bool rejected = false;
    try { (void)make_catalog_material_input(catalog, "ob_tfm", invalid); }
    catch (const std::invalid_argument &) { rejected = true; }
    if (!rejected) throw std::runtime_error("Nonfinite transform was accepted");
    std::cout << "Actual classic/Hydra texture-coordinate identity, translation, rotation and composition passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
